# -*- coding: utf-8 -*-
"""
tenview_refs.py —— 从「十视图身份圣经卡」派生可锁参考图，并登记进 asset.json 的 views。

为什么需要这个模块
------------------
十视图（ten-view.v1.png）是**拼贴大图**（1920×1080，左区大头 / 中区三视图 / 右区六表情 /
底部微距）。整张丢给 IP-Adapter 当参考图，模型会把拼贴当画面内容，锁不住脸、
甚至把多格内容糊进生成结果 —— 这就是历史上「十视图做了但下游根本用不上」的根因：
1) 十视图根本没登记进 asset.json 的 views，下游按 views 查参考图时看不见它；
2) 即使登记了，整张拼贴图也不适合当身份参考图。

所以本模块做两件事：
  A. 派生两张**单人**参考图（可锁脸、可锁服装），登记进 views：
       ten-view-face → 左区大头照（特写镜头用）
       ten-view-full → 中区正面全身（中/远景镜头用）
     composite 路线：直接复用 parts/ 里的单图（left.png / mid1.png，1024×1792 原图，
                     无裁切损耗、最干净）；没有 parts 才按版式常量裁切（版式受控，可靠）。
     direct 路线：整卡一次生成、**版式不受控**（模型自己画，人物区可能只占 40%，
                 下面全是织物微距区）→ **一律不裁切**，只登记整卡。
                 宁可不给参考图，也不给一张带织物特写的脏参考图。
  B. 把整张十视图也登记进 views['ten-view']（供报告/QC 溯源用，不当出图参考）。

版式坐标（两路一致，见 studio_tenview_spec.py 与 studio_direct.py::ABSOLUTE_LAYOUT）
----------------------------------------------------------------------------------
    composite : 左区 25%（x 0~480）= 大头；中区 45%（x 480~1344）三格，mid1 在 x 480~768
    direct    : BAND1 25%（x 0~480）= 大头；BAND2 15%（x 480~768）= 正面全身
    两者的人物区高度都是画布的 TOP_RATIO=0.85 → y 0~918
    → 裁切坐标统一：face = (0, 0, 480, 918)，full = (480, 0, 768, 918)

用法
----
    python tenview_refs.py <asset.json> [--outdir <角色 default 目录>] [--dry-run]

设计约束
--------
* **幂等**：已存在且非空的目标文件不重写（除非 --force）。
* **零副作用**：不调用任何出图接口，只做本地裁切 + asset.json 字段登记。
* **不改 views 白名单**：asset.json 的 views 由 core.mjs 的 VIEWS 表定义，写入时保持
  与 recordVersion 同构的 {current, versions[]} 结构，下游 pick_char_ref 直接可读。
"""
import argparse
import json
import os
import shutil

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None

# 版式常量（与 studio_tenview_spec.py / studio_direct.py 保持一致）
CANVAS_W, CANVAS_H = 1920, 1080
TOP_RATIO = 0.85
FACE_RATIO = 0.25          # 左区 / BAND1 宽度占比
FULL_RATIO = 0.15          # 中区首格 / BAND2 宽度占比

FACE_BOX = (0, 0, int(CANVAS_W * FACE_RATIO), int(CANVAS_H * TOP_RATIO))
FULL_BOX = (int(CANVAS_W * FACE_RATIO), 0,
            int(CANVAS_W * (FACE_RATIO + FULL_RATIO)), int(CANVAS_H * TOP_RATIO))

VIEW_FACE = 'ten-view-face'
VIEW_FULL = 'ten-view-full'
VIEW_CARD = 'ten-view'

# 分栏线的 x 位置（与版式常量一致）：左区右边界 / 中区右边界 / 右区左边界
GRID_X = (480, 768, 1344)
# 窄亮缝的最小对比度（灰阶）。composite 是 PIL 精确拼接，缝是 1~2px 的浅色硬边，
# 与两侧差 30+；direct 是整卡一次生成，格线是绘画式软过渡，实测差 < 1。
GRID_MIN_CONTRAST = 12.0


def _parts_dir(asset_dir):
    """parts 目录名：studio 路线走 parts-studio/，老版本走 parts/。

    优先 parts-studio/：它是当前 studio_tenview.py 的产出目录，
    parts/ 可能是更早的旧版残留（内容不同）。
    """
    for name in ('parts-studio', 'parts'):
        p = os.path.join(asset_dir, name)
        if os.path.isdir(p):
            return p
    return None


def _detect_code_layout(path):
    """判断这张十视图是不是「代码拼贴」（composite）出来的。

    为什么必须分清：两条路线的版式来源完全不同——
      composite  版式由 studio_tenview.py 用 PIL 精确拼接，格与格之间有
                 1~2px 的浅色硬缝，**人物区严格占 y 0~918**，固定裁切框可靠；
      direct     整卡一次生成，格线由模型自己画（软过渡），**人物区高度
                 完全不受控**（实测 1312 宽的直出图里人物区只占约 40%，
                 下面 60% 是织物微距区）。此时按固定框 (0,0,480,918) 裁切，
                 必然把底部织物特写一起裁进参考图——IP-Adapter 会把织物
                 当成画面内容，正是本模块要避免的。

    判据：分栏线 x=480/768/1344 三处，至少两处出现「窄亮缝」
    （该列均值比缝两侧高出 ≥ GRID_MIN_CONTRAST 个灰阶）。

    返回 True=代码拼贴（可裁切）/ False=整卡生成（不可裁切）。
    """
    if Image is None:
        return False
    try:
        im = Image.open(path).convert('L')
    except Exception:
        return False
    try:
        w, h = im.size
        if w < 1400 or h < 600:
            return False

        def col_mean(x):
            """列均值（隔行采样，纯 Python 也够快）。"""
            s = n = 0
            for y in range(0, h, 4):
                s += im.getpixel((x, y))
                n += 1
            return s / float(n or 1)

        hits = 0
        for x in GRID_X:
            if x < 12 or x >= w - 12:
                continue
            # 缝窗口 [x-3, x+3]；背景取缝外左右各 4 列里更亮的一侧（更严的基线）
            peak = max(col_mean(cx) for cx in range(x - 3, x + 4))
            left_bg = sum(col_mean(cx) for cx in range(x - 8, x - 4)) / 4.0
            right_bg = sum(col_mean(cx) for cx in range(x + 4, x + 8)) / 4.0
            if peak - max(left_bg, right_bg) >= GRID_MIN_CONTRAST:
                hits += 1
        return hits >= 2
    except Exception:
        return False


def _crop(src, dst, box):
    if Image is None:
        return False
    try:
        im = Image.open(src)
    except Exception:
        return False
    w, h = im.size
    box = (max(0, box[0]), max(0, box[1]), min(w, box[2]), min(h, box[3]))
    if box[2] <= box[0] or box[3] <= box[1]:
        return False
    try:
        im.crop(box).convert('RGB').save(dst, 'PNG')
        return True
    except Exception:
        return False


def derive_refs(asset_dir, force=False, log=print):
    """从十视图派生可锁参考图。

    返回 dict: {'ten-view-face': path|None, 'ten-view-full': path|None, 'ten-view': path|None}
    """
    card = os.path.join(asset_dir, 'ten-view.v1.png')
    if not os.path.exists(card):
        log('  ⚠ 缺 ten-view.v1.png，跳过派生')
        return {}

    out = {}
    parts = _parts_dir(asset_dir)
    face_dst = os.path.join(asset_dir, 'ten-view-face.v1.png')
    full_dst = os.path.join(asset_dir, 'ten-view-full.v1.png')

    # —— face：优先用 parts/left.png（composite 原图，1024×1792，无裁切损耗）
    face_done = False
    if parts:
        left = os.path.join(parts, 'left.png')
        if os.path.exists(left):
            if force or not os.path.exists(face_dst):
                shutil.copyfile(left, face_dst)
            out[VIEW_FACE] = face_dst
            face_done = True
            log('  · ten-view-face ← parts/left.png（原图，无裁切）')

    # —— full：优先用 parts/mid1.png（composite 原图，正面全身）
    full_done = False
    if parts:
        mid1 = os.path.join(parts, 'mid1.png')
        if os.path.exists(mid1):
            if force or not os.path.exists(full_dst):
                shutil.copyfile(mid1, full_dst)
            out[VIEW_FULL] = full_dst
            full_done = True
            log('  · ten-view-full ← parts/mid1.png（原图，无裁切）')

    # —— 两张没都拿到 → 要么按版式常量裁切（仅限代码拼贴），要么放弃派生
    if not (face_done and full_done):
        if not _detect_code_layout(card):
            # 整卡一次生成（direct）：版式不受控，按固定框裁必然把底部织物微距
            # 一起裁进参考图（IP-Adapter 会把织物当画面内容）。
            # 与其产出一张脏参考图，不如不派生——下游 pick_char_ref 自动回落 classic。
            log('  ⚠ 这张十视图是整卡生成（版式不受控），跳过裁切派生（避免把织物微距裁进参考图）')
            # 清掉早先按固定框裁出来的脏派生图：它们一定是含织物微距的，
            # 留着会被 register_views 登记成可用参考图。
            for _stale in (face_dst, full_dst):
                if os.path.exists(_stale):
                    try:
                        os.remove(_stale)
                        log('  · 已清理旧版脏派生图 %s' % os.path.basename(_stale))
                    except OSError:
                        pass
            out[VIEW_CARD] = card
            return out
        if not face_done:
            if force or not os.path.exists(face_dst):
                _crop(card, face_dst, FACE_BOX)
            if os.path.exists(face_dst):
                out[VIEW_FACE] = face_dst
                log('  · ten-view-face ← 十视图左区裁切 %s' % (FACE_BOX,))
        if not full_done:
            if force or not os.path.exists(full_dst):
                _crop(card, full_dst, FULL_BOX)
            if os.path.exists(full_dst):
                out[VIEW_FULL] = full_dst
                log('  · ten-view-full ← 十视图中区裁切 %s' % (FULL_BOX,))

    out[VIEW_CARD] = card
    return out


def _sha256_file(path):
    import hashlib
    h = hashlib.sha256()
    try:
        with open(path, 'rb') as f:
            for chunk in iter(lambda: f.read(65536), b''):
                h.update(chunk)
    except OSError:
        return ''
    return h.hexdigest()


def register_views(asset_path, refs, oid='default', log=print):
    """把派生的参考图登记进 asset.json 的 views（结构与 core.mjs::recordVersion 同构）。

    幂等：同一 file 已登记过就不重复加版本；只更新 current 指向最新。
    """
    if not refs:
        return False
    try:
        with open(asset_path, 'r', encoding='utf-8') as f:
            asset = json.load(f)
    except Exception as e:
        log('  ⚠ 读 asset.json 失败: %s' % e)
        return False

    outfit = (asset.get('outfits') or {}).get(oid)
    if not isinstance(outfit, dict):
        log('  ⚠ asset.json 无 outfits.%s，跳过登记' % oid)
        return False
    views = outfit.setdefault('views', {})
    char_name = asset.get('name') or os.path.basename(os.path.dirname(os.path.abspath(asset_path)))

    changed = False
    for view, path in refs.items():
        if not path or not os.path.exists(path):
            continue
        rel = os.path.relpath(path, os.path.dirname(os.path.abspath(asset_path))).replace('\\', '/')
        slot = views.setdefault(view, {'current': 0, 'versions': []})
        vers = slot.setdefault('versions', [])
        # 已登记同一文件 → 只确保 current 指向它（幂等）
        hit = next((x for x in vers if x.get('file') == rel), None)
        if hit is None:
            v = max([0] + [int(x.get('v') or 0) for x in vers]) + 1
            hit = {
                'v': v,
                'id': '%s/%s/%s/v%d' % (char_name, oid, view, v),
                'file': rel,
                'sha256': _sha256_file(path),
                'model': 'derived-from-ten-view',
                'seed': None,
                'prompt': '',
                'negative': '',
                'refs': [],
                'notes': ['从 ten-view.v1.png 派生的单人参考图（非直接出图）'],
                'gates': [],
                'createdAt': None,
            }
            vers.append(hit)
            changed = True
        slot['current'] = hit.get('v') or 0
        changed = True
        log('  · views.%s → %s (v%s)' % (view, rel, hit.get('v')))

    if changed:
        try:
            tmp = asset_path + '.tmp-refs'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(asset, f, ensure_ascii=False, indent=2)
                f.write('\n')
            os.replace(tmp, asset_path)
        except Exception as e:
            log('  ⚠ 写回 asset.json 失败: %s' % e)
            return False
    return changed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('asset', help='asset.json 路径')
    ap.add_argument('--outdir', default=None,
                    help='角色 default 目录（缺省用 asset.json 同级/<第一个 outfit>）')
    ap.add_argument('--force', action='store_true', help='已存在的派生图也重写')
    ap.add_argument('--dry-run', action='store_true', help='只派生，不写回 asset.json')
    ap.add_argument('--no-register', action='store_true', help='只派生，不登记 views')
    args = ap.parse_args()

    asset_path = os.path.abspath(args.asset)
    if not os.path.exists(asset_path):
        print('ERR: 找不到 asset.json: %s' % asset_path)
        return 1
    with open(asset_path, 'r', encoding='utf-8') as f:
        asset = json.load(f)

    if args.outdir:
        asset_dir = os.path.abspath(args.outdir)
    else:
        oid = next(iter(asset.get('outfits') or {'default': 1}), 'default')
        asset_dir = os.path.join(os.path.dirname(asset_path), oid)
    os.makedirs(asset_dir, exist_ok=True)

    print('十视图派生参考图: %s' % asset_dir)
    refs = derive_refs(asset_dir, force=args.force)
    if not refs:
        print('  ✗ 没有可派生的产物（缺 ten-view.v1.png？）')
        return 2
    if args.no_register or args.dry_run:
        print('  （未登记 views）')
        return 0
    ok = register_views(asset_path, refs, log=print)
    print('✓ 派生完成（views 登记 %s）' % ('已更新' if ok else '无变化'))
    return 0


if __name__ == '__main__':
    import sys
    sys.exit(main())
