#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""lane=cut：真写盘的轻剪辑（P34）。

和 reverse 的分工，写死在代码里：

  reverse 只读：读一条参考片，出画像；源目录一个字节都不碰。
  cut     才写盘：按你给的剪辑单真切、真拼，产物全在自己这条任务的 output_dir 里。

四个步骤，每一步后面都跟着一次**独立探测**（不信 ffmpeg 的退出码）：

  C1 校验剪辑单  0-3.2 / 0:03.2-0:07.8 / 20.4-end → plan.json（越界、重叠、零长一律拒）
  C2 切段        每段重编码成同一规格（copy 切不到帧，且提示词里常出现半帧偏差）
  C3 拼成片      concat 解复用；拼完 probe：总时长必须 ≈ Σ段长
  C4 素材包      bundle/ + edit.json（可交给外部剪辑工具接着做）

三条不许省的检查，都是踩过的坑：
  1. ffmpeg 退 0 不等于产物合格（0 字节、无音轨、截断片段都可能退 0）→ 每段/成片都 probe；
  2. copy 拼接对规格敏感 → C2 强制统一 w/h/fps/采样率/声道，不一致就不拼；
  3. 源目录只读 → C1 记指纹，C4 再算一遍，变了就报。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from pipeline import Step
import publish                       # P57：临时文件 → 校验 → 原子换名

SCRIPTS_DIR = Path(__file__).resolve().parent.parent.parent / "scripts"
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".flv", ".ts"}
RANGE_TOL = 0.12          # 单段允许多少秒误差（30fps 一帧 0.033s，这里松到 3–4 帧）
TOTAL_TOL = 0.35          # 成片总时长允许多少秒误差（段数越多累积越大）


# ── 小工具 ────────────────────────────────────────────────────────────────
def _cfg(ctx, key, default=None):
    try:
        v = ctx.cfg.get(key, default)
        return default if v is None else v
    except Exception:
        return default


# P166：工具路径走 media.base 的进程级缓存。
# 原来这里是裸 `shutil.which`，而它在 Windows 上要遍历 PATH×PATHEXT（本机 7 千多次
# exists、单次 1.1 秒，项目还在机械盘），详情页一开就要问好几次。
try:  # scripts/ 不一定在路径里（个别单测只把 webapp 放进去），失败退回原实现
    from media.base import which_cached as _which
except Exception:  # noqa: BLE001
    _which = shutil.which


def _exe(name):
    return _which(name) or name


# P44：源片探针的短期缓存。体检（GET /api/lanes/precheck）和提交（POST /api/run）
# 探的是同一条源片、同一份文件；以前各起一次 ffprobe，实测每次墙钟 180–1000ms
# （机器满负载时更差），而两处只隔一两秒。这里按 (路径, 字节数, mtime_ns) 记住结果：
# 文件一改，键就变，不存在"拿旧结论判断新文件"；TTL 只用于防内存长草。
PROBE_TTL = 300.0
PROBE_CACHE_MAX = 64
_PROBE_CACHE = {}


def clear_probe_cache():
    """给单测和「我确实换了同尺寸文件」这种极端场景留的手动开关。"""
    _PROBE_CACHE.clear()


def _probe_key(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    try:
        real = str(Path(path).resolve())
    except Exception:
        real = str(path)
    return (real, int(st.st_size), int(st.st_mtime_ns))


def _probe_cached(path):
    """命中计数/内容供诊断用（boot 与时间账都不依赖它，只是方便核对确实省了）。"""
    hit = _PROBE_CACHE.get(_probe_key(path) or ())
    return bool(hit) and (time.time() - hit[0]) < PROBE_TTL


def _probe(path):
    import subprocess
    key = None if os.environ.get("SHUOHAO_NO_PROBE_CACHE") == "1" else _probe_key(path)
    if key:
        hit = _PROBE_CACHE.get(key)
        if hit and (time.time() - hit[0]) < PROBE_TTL:
            return dict(hit[1])
    try:
        r = subprocess.run(
            [_exe("ffprobe"), "-v", "error", "-show_streams", "-show_format",
             "-of", "json", str(path)],
            capture_output=True, text=True, errors="replace", timeout=120)
        doc = json.loads(r.stdout or "{}")
    except Exception:
        return {}
    streams = doc.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), {})
    a = next((s for s in streams if s.get("codec_type") == "audio"), {})
    try:
        dur = float((doc.get("format") or {}).get("duration") or 0)
    except Exception:
        dur = 0.0
    fps = 0.0
    try:
        num, _, den = str(v.get("r_frame_rate") or "0/1").partition("/")
        fps = float(num) / float(den or 1)
    except Exception:
        fps = 0.0
    # 旋转元数据：手机竖拍常带 rotate=90。ffmpeg 默认会按它自动转，转完宽高就换了。
    # 所以对外只报「显示尺寸」（rot 为 90/270 时 w/h 换位），另留 w_store/h_store 记盘上存储尺寸：
    # 滤镜该不该套要看存储尺寸 vs 目标尺寸，产物规格要看显示尺寸。
    rot = 0
    for sd in (v.get("side_data_list") or []):
        try:
            rot = int(float(sd.get("rotation") or 0))
        except (TypeError, ValueError):
            rot = 0
        if rot:
            break
    if not rot:
        try:
            rot = int(float((v.get("tags") or {}).get("rotate") or 0))
        except (TypeError, ValueError):
            rot = 0
    w_store, h_store = int(v.get("width") or 0), int(v.get("height") or 0)
    w, h = w_store, h_store
    if abs(rot) % 180 == 90:
        w, h = h_store, w_store
    info = {"dur": round(dur, 3), "w": w, "h": h, "w_store": w_store, "h_store": h_store,
            "fps": round(fps, 3), "has_video": bool(v), "has_audio": bool(a),
            "sar": str(v.get("sample_aspect_ratio") or ""), "rot": rot,
            "vcodec": str(v.get("codec_name") or ""), "acodec": str(a.get("codec_name") or ""),
            "size": int((doc.get("format") or {}).get("size") or 0)}
    if key:
        # 只缓存成功解析出来的结果：ffprobe 挂掉/超时那种空 dict 不进缓存，
        # 否则一次环境抖动会在 5 分钟内被当成"这片读不出来"。
        if info.get("dur") or info.get("has_video") or info.get("size"):
            _PROBE_CACHE[key] = (time.time(), dict(info))
            if len(_PROBE_CACHE) > PROBE_CACHE_MAX:
                for k in sorted(_PROBE_CACHE, key=lambda x: _PROBE_CACHE[x][0])[:len(_PROBE_CACHE) - PROBE_CACHE_MAX]:
                    _PROBE_CACHE.pop(k, None)
    return info


def _sha256(path, cap=8 * 1024 * 1024):
    h = hashlib.sha256()
    n = 0
    with open(path, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
            n += len(b)
            if n >= cap:
                break
    return h.hexdigest()[:32]


# P40：内容哈希的总预算与单文件上限。目的不是"省一点"，是把这一步的代价从
# "源目录多大就多贵"变成"有上限"。判断力主要靠 stat，内容哈希只在需要时上。
FP_BUDGET_BYTES = 32 * 1024 * 1024
FP_FILE_CAP = 8 * 1024 * 1024
# 只按字节封顶还不够：5000 个 4KB 小文件总字节才 20MB，却在预算内，逐个 open+read
# 反而要 8s（实测）。所以内容哈希还要按"文件个数"封顶，并用 focus 保证源片自己一定被覆盖。
FP_FILE_COUNT = 200


def _stat_rows(p):
    """只读 stat 的目录清单：[(名字, 字节, mtime_ns)]，按名字排序。"""
    rows = []
    if p.is_dir():
        for f in sorted(p.iterdir()):
            if f.is_file():
                try:
                    st = f.stat()
                except OSError:
                    continue
                rows.append((f.name, int(st.st_size), int(st.st_mtime_ns)))
    return rows


def _digest_of(rows):
    h = hashlib.sha256()
    for n, s, t in rows:
        h.update(("%s|%d|%s\n" % (n, s, t)).encode("utf-8"))
    return h.hexdigest()[:32]


def fingerprint(folder, budget=FP_BUDGET_BYTES, focus=None, max_files=FP_FILE_COUNT):
    """源目录指纹（P40）：先只读 stat，内容哈希按预算+个数来，不再整库全读。

    为什么改：C1 与 C4 各算一遍，旧实现是"每个文件读最多 8MB 做 sha256"。
    样片目录只有一个 3MB 文件时不痛，换成几百个文件的素材库，光这两步就能
    吃掉几分钟——而它们要回答的问题只有一个：**这条支路有没有往源目录里写过**。

    现在的口径（三档，逐档加钱）：
      ① 名字 + 大小 + mtime（永远做，纯 stat，几千个文件也就几十毫秒）
      ② 内容 sha256（受 budget 32MB / max_files 200 限制，没覆盖到的记 content_skipped）
      ③ 真出现"大小没变、时间变了"时，才只给被碰过的那几个补算内容
    focus 里的文件名（源片自己）优先算，保证"最要紧的那个"永远在覆盖范围内。
    判断逻辑在 `_zero_write_verdict()`，指纹函数只负责如实交代自己覆盖了多少。
    """
    p = Path(folder)
    rows = _stat_rows(p)
    quick = _digest_of(rows)
    sizes = {n: s for n, s, _t in rows}
    mtimes = {n: t for n, _s, t in rows}
    order, content, hashed, skipped = [], {}, 0, 0
    for n in (focus or []):
        if n in sizes and n not in order:
            order.append(n)
    order.extend(n for n, _s, _t in rows if n not in order)
    for n in order:
        cost = min(sizes[n], FP_FILE_CAP)
        if len(content) >= max_files or (content and hashed + cost > budget):
            skipped += 1
            continue
        try:
            content[n] = _sha256(p / n, cap=FP_FILE_CAP)
        except OSError:
            skipped += 1
            continue
        hashed += cost
    return {"dir": str(p), "count": len(rows),
            # digest 现在是"身份指纹"（stat 口径）；内容哈希单独放 content / content_digest
            "digest": quick, "quick": quick,
            "mode": "quick+content" if not skipped else "quick+partial-content",
            "files": [r[0] for r in rows], "sizes": sizes, "mtimes": mtimes,
            "bytes_total": sum(sizes.values()),
            "content": content, "content_hashed_bytes": hashed,
            "content_files": len(content), "content_skipped": skipped,
            "content_digest": _digest_of([(n, sizes[n], content[n]) for n in sorted(content)])}


def _content_of(folder, names, budget=FP_BUDGET_BYTES, max_files=FP_FILE_COUNT):
    """只给指定文件算内容哈希（P40 的第二次进来只补算"被碰过"的那几个）。

    mtime 变了的文件通常只有个位数，这时不该为了判"内容有没有变"去重算整个目录。
    """
    p = Path(folder)
    out, hashed, skipped = {}, 0, 0
    for n in names:
        try:
            size = (p / n).stat().st_size
        except OSError:
            skipped += 1
            continue
        cost = min(size, FP_FILE_CAP)
        if len(out) >= max_files or (out and hashed + cost > budget):
            skipped += 1
            continue
        try:
            out[n] = _sha256(p / n, cap=FP_FILE_CAP)
        except OSError:
            skipped += 1
            continue
        hashed += cost
    return out, hashed, skipped


def fingerprint_full(folder):
    """旧口径（P34–P39）：整目录逐文件 sha256，digest 就是内容哈希。

    只为**旧任务兼容**保留：老 plan.json 里的 src_fp 没有 quick 键，C4 必须能用
    同一套算法把"现在的源目录"重算一遍再比，否则老任务会被判成"源目录被改了"。
    """
    p = Path(folder)
    rows = []
    if p.is_dir():
        for f in sorted(p.iterdir()):
            if f.is_file():
                try:
                    rows.append((f.name, f.stat().st_size, _sha256(f)))
                except OSError:
                    continue
    h = hashlib.sha256()
    for n, s, d in rows:
        h.update(("%s|%d|%s\n" % (n, s, d)).encode("utf-8"))
    return {"dir": str(p), "count": len(rows), "digest": h.hexdigest()[:32],
            "mode": "content-full", "files": [r[0] for r in rows]}


def _zero_write_verdict(fp0, fp1):
    """源目录有没有被写过：返回 (结论, 级别, 一句话)。

    结论三态，不许含糊：
      True   确认没写（快速指纹一致，或时间变了但逐字内容一致）
      False  确认被改（增删、大小变、内容变）
      None   验不成（超预算、旧数据缺项）——这时页面必须显示"没验成"，不能显示"零写入"
    """
    if not isinstance(fp0, dict) or not fp0:
        return None, "warn", "C1 没留下源目录指纹（旧任务或指纹失败），这次没法验"
    if not fp0.get("quick") or not fp1.get("quick"):
        # 旧口径：两边都按整目录内容哈希比
        f_now = fingerprint_full(fp1.get("dir") or "")
        same = (fp0.get("digest") == f_now.get("digest")
                and fp0.get("count") == f_now.get("count"))
        return (True, "ok", "按旧口径整目录内容哈希比对一致（%d 个文件）" % f_now.get("count")) \
            if same else (False, "fail", "按旧口径整目录内容哈希不一致：%s → %s"
                          % (fp0.get("digest"), f_now.get("digest")))

    if fp0["quick"] == fp1["quick"]:
        return True, "ok", ("快速指纹一致（%d 个文件：名字/大小/mtime 都没变，"
                            "没有重算内容哈希）" % int(fp1.get("count") or 0))

    add = sorted(set(fp1.get("files") or []) - set(fp0.get("files") or []))
    rem = sorted(set(fp0.get("files") or []) - set(fp1.get("files") or []))
    if add or rem:
        return False, "fail", "源目录条目变了：新增 %s，删除 %s" % (add[:3] or "—", rem[:3] or "—")

    s0, s1 = fp0.get("sizes") or {}, fp1.get("sizes") or {}
    sz = [n for n in s1 if n in s0 and s0[n] != s1[n]]
    if sz:
        return False, "fail", "文件大小变了：%s" % "；".join(
            "%s %d→%d" % (n, s0[n], s1[n]) for n in sz[:3])

    c0, c1 = fp0.get("content") or {}, fp1.get("content") or {}
    covered = [n for n in (fp1.get("files") or []) if n in c0 and n in c1]
    diff = [n for n in covered if c0[n] != c1[n]]
    if diff:
        return False, "fail", "内容变了（大小没变）：%s" % (diff[:3],)

    # 名字/大小都没变，只有时间变了。这时不可能整库都动过，先看是谁的 mtime 变了，
    # 只补算这几个的内容——不做"重算整个目录"这种事。
    t0, t1 = fp0.get("mtimes") or {}, fp1.get("mtimes") or {}
    if t0 and t1:
        touched = [n for n in (fp1.get("files") or []) if n in t0 and n in t1 and t0[n] != t1[n]]
        if not touched:
            return None, "warn", "快速指纹变了，但逐个文件的 mtime 都一样，无法判定原因"
        # 只有 C1 时留过内容哈希的那几个才比得了；没留的只能记"无法判定"
        need = [n for n in touched if n in c0]
        fresh, _h, _s = _content_of(fp1.get("dir") or "", need) if need else ({}, 0, 0)
        bad, unknown = [], []
        for n in touched:
            if n not in c0:
                unknown.append(n)
                continue
            now = fresh.get(n)
            if now is None:          # 被碰的太多，超出补算预算/个数，不硬算
                unknown.append(n)
                continue
            if c0[n] != now:
                bad.append(n)
        if bad:
            return False, "fail", "内容变了（大小没变）：%s" % (bad[:3],)
        if unknown:
            return None, "warn", ("只有 %d 个文件的 mtime 变了，但其中 %d 个不在 C1 的内容预算内，"
                                  "无法判定内容是否变" % (len(touched), len(unknown)))
        return True, "warn", ("只有时间戳变了（%d 个被碰过的文件逐个重算过，内容一致；"
                              "其余 %d 个文件 stat 未动）"
                              % (len(touched), max(0, int(fp1.get("count") or 0) - len(touched))))

    if covered and len(covered) == len(fp1.get("files") or []):
        return True, "warn", ("只有时间戳/属性变了，逐字内容一致（覆盖 %d/%d 个文件）"
                              % (len(covered), int(fp1.get("count") or 0)))
    return None, "warn", ("时间戳变了，但只有 %d/%d 个文件在内容比对预算内，"
                          "剩下那些无法判定内容是否变" % (len(covered),
                                                         int(fp1.get("count") or 0)))


# ── 剪辑单解析 ────────────────────────────────────────────────────────────
_TC = re.compile(r"^(\d+):(\d+(?:\.\d+)?)$")


def _secs(tok):
    """0:03.2 / 3.2 / 3.2s / 3 → 秒；end/末 表示到片尾。"""
    s = str(tok or "").strip().lower().rstrip("s秒")
    if s in ("end", "末", "结尾", "到片尾"):
        return "end"
    m = _TC.match(s)
    if m:
        return int(m.group(1)) * 60 + float(m.group(2))
    try:
        return float(s)
    except Exception:
        return None


def parse_edits(text, dur):
    """把剪辑单解析成 [{i,start,end,dur,label}]；有错就整单拒绝（不半截开跑）。

    支持一行一条或逗号/分号分隔：0-3.2 / 0:03.2-0:07.8 / 7.8-12 / 20.4-end
    """
    raw = str(text or "").replace("\r", "")
    items = [x.strip() for x in re.split(r"[,，;；\n]+", raw) if x.strip()]
    if not items:
        return [], "剪辑单是空的（一行一条：0-3.2）"
    out, errs = [], []
    for i, it in enumerate(items, 1):
        m = re.match(r"^\s*([^~\-–—]+?)\s*(?:-|–|—|~|至|到)\s*([^~\-–—]+?)\s*$", it)
        if not m:
            errs.append("第 %d 条看不懂：%s（要 起-止，如 0-3.2）" % (i, it))
            continue
        a, b = _secs(m.group(1)), _secs(m.group(2))
        if a is None or b is None:
            errs.append("第 %d 条时间不是数字：%s" % (i, it))
            continue
        if b == "end":
            b = dur
        if b <= a:
            errs.append("第 %d 条结束不晚于开始：%s" % (i, it))
            continue
        if a < 0 or b > dur + 1e-6:
            errs.append("第 %d 条超出片长（%.2fs）：%s" % (i, dur, it))
            continue
        if b - a < 0.10:
            errs.append("第 %d 条太短（%.2fs，切不出东西）：%s" % (i, b - a, it))
            continue
        out.append({"i": len(out) + 1, "start": round(float(a), 3), "end": round(float(b), 3),
                    "dur": round(float(b) - float(a), 3), "label": it})
    # 重叠会让拼接后时长和剪辑单对不上，而且用户八成是手滑。
    # 先排序再查：即便前面有条目已经报错，这里也要把重叠一起说出来——
    # 一次只报一个错，用户改一版再交还是被拒，白跑两轮。
    out.sort(key=lambda x: x["start"])
    overlaps = []
    for i in range(1, len(out)):
        if out[i]["start"] < out[i - 1]["end"] - 1e-6:
            overlaps.append("第 %d 条和第 %d 条重叠（%.2f < %.2f）：先定谁在前" % (
                out[i - 1]["i"], out[i]["i"], out[i]["start"], out[i - 1]["end"]))
    if errs or overlaps:
        return [], "；".join(errs + overlaps)
    for k, r in enumerate(out, 1):
        r["i"] = k
    return out, ""


def resolve_src(ctx):
    raw = str(_cfg(ctx, "cut_src", "") or "").strip().strip('"')
    if not raw:
        inlet = ctx.output_path / "input.txt"
        if inlet.exists():
            for line in inlet.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.strip():
                    raw = line.strip().strip('"')
                    break
    if not raw:
        return None, "没有源片路径（config.cut_src 与 input.txt 都为空）"
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = SCRIPTS_DIR.parent / p
    if not p.exists():
        return None, "源片不存在：%s" % p
    if p.is_dir():
        return None, "给的是目录不是文件：%s" % p
    if p.suffix.lower() not in VIDEO_EXT:
        return None, "不是视频文件：%s" % p.name
    return p.resolve(), ""


def resolve_edits(ctx):
    raw = str(_cfg(ctx, "cut_edits", "") or "")
    if raw.strip():
        return raw, ""
    f = ctx.output_path / "edits.txt"
    if f.exists():
        return f.read_text(encoding="utf-8", errors="replace"), ""
    return "", "没有剪辑单（config.cut_edits 与 edits.txt 都为空）"


# ── C1 校验剪辑单 ─────────────────────────────────────────────────────────
def _c1_plan(ctx):
    name = "C1 校验剪辑单"
    # P39：`_now()` 写在 append 里两次，会让这一步永远显示 0s——而它要 probe 源片、
    # 还要给整个源目录算指纹（每个文件最多 8MB 的 sha256）。时间账里最贵的一段
    # 显示 0s，差额就全落进"未归类"，等于没账。进入即取 t0，落库时才取 t1。
    t0 = _now()
    src, why = resolve_src(ctx)
    if src is None:
        ctx.steps.append({"name": name, "status": "fail", "started_at": _now(),
                          "finished_at": _now(), "stderr": why})
        ctx.errors.append("%s: %s" % (name, why))
        ctx.notify()
        return
    raw, why2 = resolve_edits(ctx)
    if why2:
        ctx.steps.append({"name": name, "status": "fail", "started_at": _now(),
                          "finished_at": _now(), "stderr": why2})
        ctx.errors.append("%s: %s" % (name, why2))
        ctx.notify()
        return

    info = _probe(src)
    if not info.get("has_video"):
        ctx.steps.append({"name": name, "status": "fail", "started_at": _now(),
                          "finished_at": _now(),
                          "stderr": "源片没有视频轨，切不了：%s" % src.name})
        ctx.errors.append("%s: 源片没有视频轨" % name)
        ctx.notify()
        return

    ranges, err = parse_edits(raw, info["dur"])
    if err:
        ctx.steps.append({"name": name, "status": "fail", "started_at": _now(),
                          "finished_at": _now(), "stderr": err[:2000]})
        ctx.errors.append("%s: %s" % (name, err))
        ctx.notify()
        return

    plan = {
        "version": 1, "lane": "cut", "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "src": str(src), "src_dir": str(src.parent),
        "src_media": info, "ranges": ranges,
        "src_fp": fingerprint(src.parent, focus=[src.name]),
        "edits_raw": raw,
    }
    (ctx.output_path / "plan.json").write_text(
        json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

    total = round(sum(r["dur"] for r in ranges), 3)
    ctx.steps.append({
        "name": name, "status": "ok", "started_at": t0, "finished_at": _now(),
        "stdout": "%d 段 / 切出 %.2fs / 源片 %.2fs（%dx%d %.2f fps%s）" % (
            len(ranges), total, info["dur"], info["w"], info["h"], info["fps"],
            " 有音轨" if info["has_audio"] else " 无音轨"),
    })
    ctx.notify()


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _plan_or_skip(ctx, name):
    """读 C1 落下的 plan.json。

    读不到就 **skip**，不是 fail：C1 已经把自己的错写清楚了，后面三步再各报一条
    "FileNotFoundError + 绝对路径栈"只会把真正的原因埋掉（P34 首跑实测踩到）。
    """
    pj = ctx.output_path / "plan.json"
    if not pj.is_file():
        ctx.steps.append({"name": name, "status": "skip",
                          "started_at": _now(), "finished_at": _now(),
                          "stderr": "C1 没通过（没有 plan.json），这一步没跑"})
        ctx.notify()
        return None, None
    try:
        return json.loads(pj.read_text(encoding="utf-8")), pj
    except Exception as e:
        ctx.steps.append({"name": name, "status": "fail",
                          "started_at": _now(), "finished_at": _now(),
                          "stderr": "plan.json 读不出来（%s）" % str(e)[:200]})
        ctx.errors.append("%s: plan.json 读不出来" % name)
        ctx.notify()
        return None, None


# ── C2 切段 ───────────────────────────────────────────────────────────────
# P41：并发路数。12 核实测 4 路最好（4 段 7.25s→5.4s），再往上收益就没了，
# 反而和别的任务抢核。段数少时按段数来，机器小就退到 2 路。
C2_MAX_WORKERS = 4


def _c2_workers(n_seg, cores=None):
    """几路并发切段。段数不够就不硬凑，单核机器不并发。"""
    n_seg = max(1, int(n_seg or 1))
    try:
        cores = int(cores or os.cpu_count() or 1)
    except Exception:
        cores = 1
    if cores <= 1:
        return 1
    return max(1, min(C2_MAX_WORKERS, n_seg, max(2, cores // 2)))


def _c2_needs_filter(info, want_w, want_h, want_fps):
    """源片规格已经等于目标规格时，scale/pad/setsar/-r 这四件事都是白花钱。

    P41 实测：4 段 1080×1920@30 的合规样片，7.25s → 5.86s，产物时长一字不差。
    不合规（尺寸/比例/帧率不同）时必须照旧套滤镜，否则拼出来的段规格不一致。
    """
    sar = str(info.get("sar") or "").strip().lower()
    fps = float(info.get("fps") or 0)
    try:
        rot = int(info.get("rot") or 0)
    except (TypeError, ValueError):
        rot = 0
    return not (
        int(info.get("w_store", info.get("w")) or 0) == int(want_w)
        and int(info.get("h_store", info.get("h")) or 0) == int(want_h)
        and sar in ("", "n/a", "1:1", "0:1", "1/1")
        and abs(fps - float(want_fps or 0)) < 0.01
        and not rot          # 带旋转的必须套：ffmpeg 会自动转，宽高就换了
    )


def _c2_seg_args(src, out, info, r, crf, use_filter, vf, fps):
    """一段的 ffmpeg 命令。抽出来是为了能单测：并发不许改变每一段的参数。"""
    args = [_exe("ffmpeg"), "-y", "-hide_banner", "-v", "error",
            "-ss", "%.3f" % max(0.0, r["start"]),
            "-t", "%.3f" % r["dur"],
            "-i", str(src),
            "-map", "0:v:0"]
    if info["has_audio"]:
        args += ["-map", "0:a:0"]
    if use_filter:
        args += ["-vf", vf, "-r", "%.3f" % fps]
    args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p"]
    if info["has_audio"]:
        args += ["-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2"]
    # P57：产物先写成 `<段号>.mp4.part`，fps 之后显式给容器（扩展名不再是 .mp4，
    # 靠 -f mp4 推断），换名那一步由 publish.publish_staged 做。
    args += ["-movflags", "+faststart", "-t", "%.3f" % r["dur"], "-f", "mp4", str(out)]
    return args


def _c2_cut(ctx):
    name = "C2 切段"
    t0 = _now()          # P39：组步骤也要真区间（它下面还有写 plan.json 的活）
    plan, pj = _plan_or_skip(ctx, name)
    if plan is None:
        return

    src, ranges = plan["src"], plan["ranges"]
    info = plan["src_media"]
    parts = ctx.output_path / "parts"
    parts.mkdir(parents=True, exist_ok=True)
    # P57：只删"这一轮用不到"的分段，用得到的（01..NN）一个都不动。
    # 老做法是开跑前 `glob("*.mp4")` 全删，然后才逐段重渲——中途崩一次，上一轮
    # 合格的分段就没了，"续跑"实质是从零开始，而且没人会去查那 8 个文件何时消失。
    _keep = ["%02d.mp4" % r["i"] for r in ranges]
    _gone = publish.prune_stale(parts, "[0-9][0-9].mp4", keep_names=_keep)
    if _gone:
        print("   [C2] 清掉 %d 个这一轮用不到的分段：%s" % (len(_gone), "、".join(_gone)),
              flush=True)
    # 上一轮被杀留下的半成品（.mp4.part）无条件清：它们不可能被 concat 收进去
    publish.prune_stale(parts, "*.mp4.part")

    # 规格钉死：copy 拼接只认参数一致的片段，所以这里统一重编码，不吃源片差异
    vf = ("scale=%d:%d:force_original_aspect_ratio=decrease,"
          "pad=%d:%d:(ow-iw)/2:(oh-ih)/2,setsar=1" % (info["w"], info["h"], info["w"], info["h"]))
    fps = info["fps"] or 30.0
    crf = _cfg(ctx, "cut_crf", 20)
    # P41：合规源片不套滤镜；段与段并行（ctx.run 本来就是并发安全的）
    use_filter = _c2_needs_filter(info, info["w"], info["h"], fps)
    workers = _c2_workers(len(ranges), _cfg(ctx, "cut_workers", 0) or None)

    def one_seg(r):
        final = parts / ("%02d.mp4" % r["i"])
        # P57：先渲到 .mp4.part，校验过了再一步换名成正式分段。
        # 好处是"03.mp4 这个位置永远是一段完整可读的视频"——进程在渲第 3 段时被杀，
        # 盘上不会出现半截 03.mp4 被后面的 concat 当成合格片段收进去。
        out = Path(publish.staged_name(final))
        st_name = "%s · 第 %d 段" % (name, r["i"])
        if ctx.is_cancelled():
            return
        args = _c2_seg_args(src, out, info, r, crf, use_filter, vf, fps)
        # 走 ctx.run：取消、超时、日志、进度广播都是它管的；
        # strict=False 是因为"退 0 也不算过"——合格与否由下面的 probe 决定。
        ctx.run(st_name, args, strict=False, timeout=1800)
        st = None
        for cand in reversed(ctx.steps):     # 并发时 steps[-1] 可能是别人的
            if cand.get("name") == st_name:
                st = cand
                break
        if st is None:
            return
        if ctx.is_cancelled():
            return
        # 换名前的完整性校验：太小的临时文件不发布（0 字节/只有头部都算失败）
        _pub_err = ""
        try:
            publish.publish_staged(out, final, verify_min=1024)
        except Exception as e:
            _pub_err = "发布没成：%s" % e
        pinfo = _probe(final) if final.is_file() else {}
        got = float(pinfo.get("dur") or 0)
        ran_ok = st.get("status") == "ok"
        ok = (ran_ok and final.is_file() and final.stat().st_size > 1024
              and pinfo.get("has_video") and (not info["has_audio"] or pinfo.get("has_audio"))
              and abs(got - r["dur"]) <= RANGE_TOL)
        if ok:
            r["actual_dur"] = round(got, 3)
            r["bytes"] = final.stat().st_size
            r["file"] = final.name
            st.update({"status": "ok", "finished_at": _now(),
                       "stdout": "%.2fs → 实测 %.2fs（%.2f MB）" % (
                           r["dur"], got, final.stat().st_size / 1048576.0)})
        else:
            why = _pub_err or ("" if ran_ok else ("子进程 %s" % st.get("status")))
            if not final.is_file() or final.stat().st_size <= 1024:
                why += " 产物 0 字节/不存在"
            elif not pinfo.get("has_video"):
                why += " 产物没有视频轨"
            elif info["has_audio"] and not pinfo.get("has_audio"):
                why += " 产物没有音轨"
            elif abs(got - r["dur"]) > RANGE_TOL:
                why += " 时长对不上（要 %.2f 实得 %.2f，差 %.2f > %.2f）" % (
                    r["dur"], got, abs(got - r["dur"]), RANGE_TOL)
            st.update({"status": "fail", "finished_at": _now(),
                       "stderr": (why + " | " + str(st.get("stderr") or "")[:600])[:2000]})
            r["_why"] = why.strip()
        ctx.notify()

    if workers > 1 and len(ranges) > 1:
        with ThreadPoolExecutor(max_workers=workers) as ex:
            list(ex.map(one_seg, ranges))
    else:
        for r in ranges:
            one_seg(r)
            if ctx.is_cancelled():
                return

    produced = [r for r in ranges if r.get("file")]
    bad = ["第 %d 段：%s" % (r["i"], (r.get("_why") or "不合格")) for r in ranges if not r.get("file")]

    plan["ranges"] = ranges
    plan["parts_done"] = len(produced)
    plan["c2"] = {"workers": workers if len(ranges) > 1 else 1,
                  "filter": bool(use_filter), "segments": len(ranges)}
    pj.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

    how = "；".join([x for x in (
        ("%d 路并发" % workers) if (workers > 1 and len(ranges) > 1) else "逐段",
        "源片规格已合规，未套滤镜" if not use_filter else "按目标规格缩放过") if x])
    if bad:
        # 有段失败就整条停：拼一半的成片比没有成片更糟（时长账单会全部错位）
        ctx.errors.append("C2 切段: %d / %d 段不合格 —— %s" % (
            len(bad), len(ranges), "；".join(bad[:3])))
        ctx.steps.append({"name": name, "status": "fail", "started_at": t0,
                          "finished_at": _now(),
                          "stderr": "%d/%d 段失败：%s（%s）" % (
                              len(bad), len(ranges), "；".join(bad[:3]), how)})
        ctx.notify()
        return
    ctx.steps.append({"name": name, "status": "ok", "started_at": t0,
                      "finished_at": _now(),
                      "stdout": "%d 段全部实测通过（每段误差 ≤ %.2fs；%s）" % (
                          len(produced), RANGE_TOL, how)})
    ctx.notify()


# ── C3 拼成片 ─────────────────────────────────────────────────────────────
def _c3_concat(ctx):
    name = "C3 拼成片"
    plan, pj = _plan_or_skip(ctx, name)
    if plan is None:
        return
    ranges = [r for r in plan["ranges"] if r.get("file")]
    want = round(sum(float(r.get("actual_dur") or r["dur"]) for r in ranges), 3)
    if not ranges:
        ctx.steps.append({"name": name, "status": "skip", "started_at": _now(),
                          "finished_at": _now(), "stderr": "没有可用片段（C2 没切成功），没拼"})
        ctx.notify()
        return

    # 拼接前逐段再核一遍规格：规格不一致时 concat 会静默截断，只警告不报错
    specs = {}
    for r in ranges:
        pi = _probe(ctx.output_path / "parts" / r["file"])
        sig = (pi.get("w"), pi.get("h"), round(float(pi.get("fps") or 0), 2),
               bool(pi.get("has_audio")))
        specs.setdefault(sig, []).append(r["i"])
    if len(specs) > 1:
        ctx.steps.append({"name": name, "status": "fail", "started_at": _now(),
                          "finished_at": _now(),
                          "stderr": "片段规格不一致，拒绝拼接：%s" % specs})
        ctx.errors.append("%s: 片段规格不一致" % name)
        ctx.notify()
        return

    lst = ctx.output_path / "concat.txt"
    lst.write_text("".join("file '%s'\n" % (ctx.output_path / "parts" / r["file"]).as_posix()
                           for r in ranges), encoding="utf-8")
    final_dir = ctx.output_path / "final"
    final_dir.mkdir(parents=True, exist_ok=True)
    dst = final_dir / "E01.mp4"
    if dst.exists():
        dst.unlink()

    ctx.run(name, [_exe("ffmpeg"), "-y", "-hide_banner", "-v", "error",
                   "-f", "concat", "-safe", "0", "-i", str(lst),
                   "-c", "copy", "-movflags", "+faststart", str(dst)], timeout=1800)

    pi = _probe(dst) if dst.is_file() else {}
    got = float(pi.get("dur") or 0)
    problems = []
    if not dst.is_file() or dst.stat().st_size <= 1024:
        problems.append("成片不存在或是 0 字节")
    if not pi.get("has_video"):
        problems.append("成片没有视频轨")
    if plan["src_media"].get("has_audio") and not pi.get("has_audio"):
        problems.append("源片有音轨，成片没有（拼接把音轨丢了）")
    if abs(got - want) > TOTAL_TOL:
        problems.append("总时长对不上：剪辑单 %.2fs，成片 %.2fs（差 %.2fs > %.2fs）" % (
            want, got, abs(got - want), TOTAL_TOL))

    plan["final"] = {"file": "final/E01.mp4", "dur": round(got, 3),
                     "want_dur": want, "bytes": dst.stat().st_size if dst.is_file() else 0,
                     "has_audio": bool(pi.get("has_audio")),
                     "w": pi.get("w"), "h": pi.get("h"), "fps": pi.get("fps")}
    plan["concat"] = {"file": "concat.txt", "parts": len(ranges)}
    pj.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

    if problems:
        ctx.steps[-1]["status"] = "fail"
        ctx.steps[-1]["stderr"] = ("子进程退 0 但成片不合格：" + "；".join(problems))[:2000]
        ctx.errors.append("%s: %s" % (name, "；".join(problems)))
        ctx.notify()
        return
    ctx.steps[-1]["stdout"] = ("剪辑单 %.2fs → 成片 %.2fs（差 %+.2fs，容差 %.2fs）· %d 段 · %.2f MB" % (
        want, got, got - want, TOTAL_TOL, len(ranges),
        (dst.stat().st_size / 1048576.0) if dst.is_file() else 0))
    ctx.notify()


# ── C4 素材包 + edit.json ─────────────────────────────────────────────────
def _c4_pack(ctx):
    name = "C4 素材包"
    # P39：这一步最容易被记成 0s——它把每段 copy2 进 bundle、逐段算 sha256、
    # 再给源目录算一遍指纹（零写入复核）。这三件事正是时间账里的十几秒。
    t0 = _now()
    plan, pj = _plan_or_skip(ctx, name)
    if plan is None:
        return
    ranges = plan.get("ranges") or []
    bundle = ctx.output_path / "bundle"
    if bundle.exists():
        shutil.rmtree(bundle, ignore_errors=True)
    (bundle / "parts").mkdir(parents=True, exist_ok=True)

    entries = []
    for r in ranges:
        pf = ctx.output_path / "parts" / str(r.get("file") or "")
        if not pf.is_file():
            continue
        dst = bundle / "parts" / pf.name
        shutil.copy2(pf, dst)
        entries.append({
            "i": r["i"], "label": r["label"],
            "src": plan["src"], "start": r["start"], "end": r["end"],
            "want_dur": r["dur"], "actual_dur": r.get("actual_dur"),
            "file": "parts/" + pf.name, "bytes": pf.stat().st_size,
            "sha256": _sha256(pf),
        })
    edit = {
        "version": 1, "tool": "shuohao-studio-lanes / lane=cut",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "source": {"path": plan["src"], "dur": plan["src_media"]["dur"],
                   "w": plan["src_media"]["w"], "h": plan["src_media"]["h"],
                   "fps": plan["src_media"]["fps"],
                   "sha256_16m": _sha256(plan["src"])},
        "ranges": entries,
        "sum_want_dur": round(sum(float(e["want_dur"]) for e in entries), 3),
        "sum_actual_dur": round(sum(float(e.get("actual_dur") or 0) for e in entries), 3),
        "final": plan.get("final"),
        "note": "parts/ 是统一重编码过的片段（可直接拖进剪辑软件）；final/E01.mp4 是 concat 结果。",
    }
    (bundle / "edit.json").write_text(json.dumps(edit, ensure_ascii=False, indent=2),
                                      encoding="utf-8")
    (bundle / "cutlist.txt").write_text(
        "\n".join("%s  %s-%s  %.2fs" % (e["file"], e["start"], e["end"], e["actual_dur"] or 0)
                  for e in entries) + "\n", encoding="utf-8")
    shutil.copy2(ctx.output_path / "plan.json", bundle / "plan.json")

    # 源目录零写入：C1 存的指纹 vs 现在。P40 起走三态判定（True/False/None），
    # 不再拿"两个哈希不等就喊被改了"——那既可能冤枉（只碰了 mtime），
    # 也会让"没验成"伪装成"验过了"。
    fp0 = plan.get("src_fp") or {}
    # focus 与 C1 保持一致：源片自己一定要在内容覆盖内，否则"它被改过"这种最要紧的
    # 情况反而可能因为超预算被跳过。
    _focus = [Path(plan.get("src") or "").name]
    fp1 = fingerprint(plan["src_dir"], focus=_focus)
    zero_write, zw_level, zw_why = _zero_write_verdict(fp0, fp1)
    plan["src_fp_after"] = fp1
    plan["src_zero_write"] = zero_write
    plan["src_zero_write_note"] = zw_why
    plan["src_fp_cost"] = {"hashed_bytes": fp1.get("content_hashed_bytes"),
                           "hashed_files": fp1.get("content_files"),
                           "skipped": fp1.get("content_skipped"),
                           "total_bytes": fp1.get("bytes_total"),
                           "files": fp1.get("count"),
                           "mode": fp1.get("mode")}
    pj.write_text(json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8")

    if zero_write is False:
        ctx.steps.append({"name": name, "status": "fail", "started_at": t0,
                          "finished_at": _now(),
                          "stderr": "%s（这条支路不许碰源目录）" % zw_why})
        ctx.errors.append("%s: 源目录被改动了 —— %s" % (name, zw_why))
        ctx.notify()
        return
    if zero_write is None:
        # 验不成也要说：绿勾会把"没验"说成"验过了"
        ctx.warnings.append("%s: 源目录零写入没验成 —— %s" % (name, zw_why))
        ctx.steps.append({"name": name, "status": "warn", "started_at": t0,
                          "finished_at": _now(),
                          "stdout": "bundle/ %d 段 + edit.json + cutlist.txt" % len(entries),
                          "stderr": "源目录零写入没验成：%s" % zw_why})
        ctx.notify()
        return
    ctx.steps.append({"name": name, "status": "ok", "started_at": t0,
                      "finished_at": _now(),
                      "stdout": "bundle/ %d 段 + edit.json + cutlist.txt（源目录零写入：%s）" % (
                          len(entries), zw_why)})
    ctx.notify()


# ── 交付自检 ──────────────────────────────────────────────────────────────
def checks_cut(steps, output_path, include_delivery=False):
    """cut 的交付自检：成片/片段/剪辑单/零写入四件事都要**量出来对得上**。

    不认「文件在、非空」：一条 0.4s 的截断片段同样满足那条判据，而它的时长账单会让
    成片和剪辑单差出好几秒——这正是最该被页面喊出来的情况。
    """
    out = Path(output_path)
    if any(s.get("status") in ("cancelled", "timeout") for s in (steps or [])):
        steps.append({"name": "交付自检(轻剪辑)", "status": "skip",
                      "stderr": "任务已取消，不判产物完整度"})
        return
    plan = None
    try:
        plan = json.loads((out / "plan.json").read_text(encoding="utf-8"))
    except Exception:
        pass
    if not plan:
        steps.append({"name": "交付自检(轻剪辑)", "status": "fail",
                      "stderr": "plan.json 读不出来：剪辑单都没落住，这条不算做完"})
        return

    problems, facts = [], []
    ranges = [r for r in (plan.get("ranges") or []) if r.get("file")]
    want = 0.0
    for r in ranges:
        pf = out / "parts" / r["file"]
        pi = _probe(pf) if pf.is_file() else {}
        got = float(pi.get("dur") or 0)
        need = float(r.get("dur") or 0)
        want += float(r.get("actual_dur") or 0)
        if not pf.is_file() or pf.stat().st_size <= 1024:
            problems.append("第 %d 段产物缺失/0 字节" % r["i"])
        elif not pi.get("has_video"):
            problems.append("第 %d 段没有视频轨" % r["i"])
        elif abs(got - need) > RANGE_TOL:
            problems.append("第 %d 段时长对不上（要 %.2f 实得 %.2f）" % (r["i"], need, got))
    if ranges:
        facts.append("%d 段片段逐一 probe 通过" % len(ranges))

    fin = plan.get("final") or {}
    fpath = out / "final" / "E01.mp4"
    fi = _probe(fpath) if fpath.is_file() else {}
    if not fpath.is_file() or fpath.stat().st_size <= 1024:
        problems.append("成片 final/E01.mp4 不存在或是 0 字节")
    else:
        got = float(fi.get("dur") or 0)
        if not fi.get("has_video"):
            problems.append("成片没有视频轨")
        if plan.get("src_media", {}).get("has_audio") and not fi.get("has_audio"):
            problems.append("源片有音轨但成片没有")
        if abs(got - want) > TOTAL_TOL:
            problems.append("成片总时长 %.2fs 与片段之和 %.2fs 差 %.2fs（容差 %.2fs）" % (
                got, want, abs(got - want), TOTAL_TOL))
        else:
            facts.append("成片 %.2fs ≈ 片段之和 %.2fs（差 %+.2fs）" % (got, want, got - want))

    ej = None
    try:
        ej = json.loads((out / "bundle" / "edit.json").read_text(encoding="utf-8"))
    except Exception:
        problems.append("bundle/edit.json 读不出来")
    if ej:
        got_n = len(ej.get("ranges") or [])
        if got_n != len(ranges):
            problems.append("edit.json 里有 %d 段，成品有 %d 段" % (got_n, len(ranges)))
        else:
            facts.append("edit.json %d 段，与成品段数一致" % got_n)
        bad_hash = [e["i"] for e in (ej.get("ranges") or [])
                    if (out / "bundle" / e["file"]).is_file()
                    and _sha256(out / "bundle" / e["file"]) != e["sha256"]]
        if bad_hash:
            problems.append("素材包里有片段哈希对不上：第 %s 段" % bad_hash)

    if plan.get("src_zero_write") is False:
        problems.append("源目录被改动了：%s（这条支路只许写自己的 output_dir）"
                        % (plan.get("src_zero_write_note") or "条目/内容变了"))
    elif plan.get("src_zero_write") is None and plan.get("src_fp"):
        problems.append("源目录零写入没验成：%s"
                        % (plan.get("src_zero_write_note") or "缺少指纹"))
    elif plan.get("src_zero_write") is True:
        facts.append("源目录零写入（%s）" % (plan.get("src_zero_write_note")
                                          or (plan.get("src_fp") or {}).get("digest")))

    if problems:
        steps.append({"name": "交付自检(轻剪辑)", "status": "fail" if not ranges else "warn",
                      "stderr": "；".join(problems)})
    else:
        steps.append({"name": "交付自检(轻剪辑)", "status": "ok",
                      "stdout": "；".join(facts)})


CUT_PIPELINE = [
    Step("C1 校验剪辑单", _c1_plan),
    Step("C2 切段", _c2_cut),
    Step("C3 拼成片", _c3_concat),
    Step("C4 素材包", _c4_pack),
]
