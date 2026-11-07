# -*- coding: utf-8 -*-
"""
十视图逐格生成脚本（分块生成，排版交给 build_tenview.py）

用法：
  python scripts/gen_tenview_parts.py                      # 全角色全格子
  python scripts/gen_tenview_parts.py --char 执法长老       # 单角色
  python scripts/gen_tenview_parts.py --char 执法长老 --only expr   # 只生成右区六格
  python scripts/gen_tenview_parts.py --concurrency 3
"""
import os
import sys
import json
import time
import argparse
import shutil
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import base64

from tenview_spec import (  # noqa: E402
    CHARACTERS, MID_CELLS, MID_BACK, EXPR_CELLS, EXPR_STYLE, LEFT_FRAMING, CELL_RATIO, STYLE_SUFFIX,
    EXPR_ANCHOR_FRAMING, EXPR_ANCHOR_DESC, EXPR_LOCK,
)

# 图生图的参考图必须放在 extra_body.image（数组，Data URI 或 URL）。
# 放在顶层 image 字段无效 —— 之前 gen_frames_v3.py 就是错在这里，参考图从未生效。
REF_KEY = 'extra_body'

API_KEY = os.environ.get('AGNES_API_KEY', '')
URL = 'https://apihub.agnes-ai.com/v1/images/generations'
CAST_DIR = r'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/cast'

NEG = ("No text, no watermark, no caption, no border, no UI interface, only one person, "
       "single subject, not a grid, not a collage, not a split screen, "
       "no duplicate heads, correct anatomy.")
# 注意：agnes 文生图队列不支持 negative_prompt 字段（会返回 400），
# 因此所有负面约束一律以自然语言写进 prompt 正文。


def build_tasks(char_name):
    """产出 [(kind, filename, prompt, ratio), ...]"""
    spec = CHARACTERS[char_name]
    ident = spec['identity']
    tasks = []

    # 左区大头照：用上半身版身份（不含裤/鞋）+ 可见特征景别锁
    # 之前用完整 identity（含 trousers / shoes）时，平安与玄衡叟的左区被画成了全身。
    tasks.append(('left', 'left.png',
                  f"{LEFT_FRAMING} Portrait of {spec['identity_upper']}. {spec['left_desc']} "
                  f"{STYLE_SUFFIX}",
                  CELL_RATIO['left']))

    # 中区全身三视图（mid3 使用按角色定制的背面描述，避免把正面装饰镜像到背面）
    for fname, desc in MID_CELLS:
        if fname == 'mid3':
            desc = MID_BACK.get(char_name, desc)
        tasks.append(('mid', fname + '.png',
                      f"Single framed shot, one person only. {ident} {desc} {STYLE_SUFFIX}",
                      CELL_RATIO['mid']))

    # 右区六格表情：锚图驱动。expr1 = 锚图本身（不单独生成），expr2-6 以锚图为参考图。
    for fname, desc in EXPR_CELLS:
        if desc is None:          # 平静格 = 锚图，由 ensure_anchor 复制而来
            continue
        tasks.append(('expr', fname + '.png',
                      f"{EXPR_LOCK}{desc}. {EXPR_STYLE}",
                      CELL_RATIO['expr']))

    # 底部六格物品微距
    # 关键：一律定义成「脱离身体的独立道具，放在灰底上的产品摄影」。
    # 之前只写 "Extreme macro of the leather cord binding the ponytail" 时，
    # 模型画成了「带着头皮的发髻」；只写 ankle wrappings 时画成了「缠布的手臂」。
    # 必须显式声明 "detached from the body"，才能真正得到纯物品。
    MACRO_PREFIX = (
        "Studio product photography of ONE DETACHED costume prop lying alone on a plain gray "
        "surface, entirely removed from the body, shown as a standalone object: "
    )
    MACRO_SUFFIX = (
        " Absolutely NO skin, NO scalp, NO hair strands, NO face, NO neck, NO fingers, NO arm, "
        "NO torso, NO person - the object alone fills the frame. " + STYLE_SUFFIX
    )
    for i, desc in enumerate(spec['macro'], 1):
        tasks.append(('macro', f'macro{i}.png',
                      f"{MACRO_PREFIX}{desc}{MACRO_SUFFIX}",
                      CELL_RATIO['macro']))
    return tasks


def call_api(prompt, ratio, retries=3, ref_path=None, size=None):
    payload = {
        "model": "agnes-image-2.5-flash",
        "prompt": f"{prompt} {NEG}",
        "n": 1,
    }
    if ref_path:
        # 图生图：参考图走 extra_body.image（Data URI Base64）
        with open(ref_path, 'rb') as f:
            b64 = base64.b64encode(f.read()).decode('utf-8')
        payload['size'] = size or '1024x1024'
        payload['extra_body'] = {
            "image": [f"data:image/png;base64,{b64}"],
            "response_format": "url",
        }
    else:
        payload['ratio'] = ratio
    last_err = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(
                URL,
                data=json.dumps(payload).encode('utf-8'),
                headers={'Content-Type': 'application/json',
                         'Authorization': f'Bearer {API_KEY}'},
                method='POST')
            with urllib.request.urlopen(req, timeout=180) as resp:
                result = json.loads(resp.read().decode('utf-8'))
            img_url = result['data'][0]['url']
            img = urllib.request.urlopen(img_url, timeout=120).read()
            if len(img) < 5000:
                raise RuntimeError(f'image too small: {len(img)}B')
            return img
        except Exception as e:
            last_err = e
            body = ''
            try:
                body = e.read().decode()[:200]
            except Exception:
                pass
            if attempt < retries - 1:
                print(f'      retry {attempt+1}: {e} {body}', flush=True)
                time.sleep(3 * (attempt + 1))
    raise RuntimeError(f'{last_err} {body}')


def parts_dir(char_name):
    d = os.path.join(CAST_DIR, char_name, 'default', 'parts')
    os.makedirs(d, exist_ok=True)
    return d


def ensure_anchor(char_name, force):
    """生成/复用标准正面中性锚图；第 1 格「平静」直接复制锚图，保证绝对一致。"""
    d = parts_dir(char_name)
    anchor = os.path.join(d, 'anchor.png')
    spec = CHARACTERS[char_name]
    if os.path.exists(anchor) and not force:
        return anchor, 'skip'
    prompt = (f"{EXPR_ANCHOR_FRAMING}Portrait of {spec['identity_upper']}. "
              f"{EXPR_ANCHOR_DESC}{EXPR_STYLE}")
    data = call_api(prompt, CELL_RATIO['expr'])
    with open(anchor, 'wb') as f:
        f.write(data)
    return anchor, 'ok'


def run_task(char_name, task, force, ref_path=None):
    kind, fname, prompt, ratio = task
    out_path = os.path.join(parts_dir(char_name), fname)

    if os.path.exists(out_path) and not force:
        return kind, fname, 'skip', out_path

    try:
        data = call_api(prompt, ratio, ref_path=ref_path)
        with open(out_path, 'wb') as f:
            f.write(data)
        return kind, fname, 'ok', out_path
    except Exception as e:
        return kind, fname, f'FAIL {e}', out_path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--char', default=None, help='角色名，缺省为全部')
    ap.add_argument('--only', default=None,
                    choices=['left', 'mid', 'expr', 'macro', 'back'], help='只生成某一区（back=仅中区背面图）')
    ap.add_argument('--concurrency', type=int, default=3)
    ap.add_argument('--force', action='store_true')
    args = ap.parse_args()

    if not API_KEY:
        print('ERR: 缺少 AGNES_API_KEY'); sys.exit(1)

    chars = [args.char] if args.char else list(CHARACTERS.keys())
    t0 = time.time()
    total_ok = total_skip = total_fail = 0

    for char in chars:
        # 表达式区需要锚图：先确保标准正面中性锚图存在（缺则生成，--force 则重生成）
        anchor_path = None
        if args.only in (None, 'expr'):
            anchor_path, a_status = ensure_anchor(char, args.force)
            print(f'  锚图 {a_status} -> {os.path.basename(anchor_path)}', flush=True)
            # 第 1 格「平静」= 锚图本身，复制一份，保证六格绝对一致
            expr1 = os.path.join(parts_dir(char), 'expr1.png')
            shutil.copyfile(anchor_path, expr1)
            print(f'  expr1.png(平静) <- anchor', flush=True)

        tasks = build_tasks(char)
        if args.only:
            if args.only == 'back':
                tasks = [t for t in tasks if t[1] == 'mid3.png']
            else:
                tasks = [t for t in tasks if t[0] == args.only]
        print(f'\n=== {char}  共 {len(tasks)} 格 ===', flush=True)

        with ThreadPoolExecutor(max_workers=args.concurrency) as ex:
            futs = {}
            for t in tasks:
                kind = t[0]
                # 表达式格（expr2-6）以锚图为图生图参考图，只改表情
                ref = anchor_path if kind == 'expr' else None
                futs[ex.submit(run_task, char, t, args.force, ref)] = t
            done = 0
            for fu in as_completed(futs):
                kind, fname, status, path = fu.result()
                done += 1
                if status == 'ok':
                    total_ok += 1
                    print(f'  [{done}/{len(tasks)}] OK   {fname}', flush=True)
                elif status == 'skip':
                    total_skip += 1
                    print(f'  [{done}/{len(tasks)}] skip {fname}', flush=True)
                else:
                    total_fail += 1
                    print(f'  [{done}/{len(tasks)}] !!   {fname}  {status}', flush=True)

    print(f'\n完成  ok={total_ok} skip={total_skip} fail={total_fail}  用时 {time.time()-t0:.0f}s')


if __name__ == '__main__':
    main()
