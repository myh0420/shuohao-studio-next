#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P36：P30 媒体原语层（`scripts/media`）接进 talk 的 T4/T5。

P30 那层原语做完之后一直没人调（口径散在 T4/T5 各自的 subprocess 里），
这一层就是那条"接线"，规矩只有一条：**每一处接线都必须行为等价可证**——
不是"看起来更好"，而是旧实现和新实现在同一批样本上得出一样的结论。
单测 `tests/lanes/selftest_media_bridge.py` 逐处比对。

接了的三处
----------
1. `probe_clip()` ← 换掉 `talk._probe_video` 里的 ffprobe 调用。
   旧实现的三态必须原样保留：`None`＝没装 ffprobe（调用方退回"文件在就算"）、
   `{"broken": True}`＝读不出来（判坏）、正常＝包数/时长。
2. `loudnorm_measured()` ← 换掉 `talk._loudnorm_af` 里那条量测 ffmpeg。
   仍由 talk 侧拼 af 模板（那是 T5 的口径，不经原语改写）。
3. `cross_check()` ← T5 成片验真的**第二名证人**：`_final_ok` 之外再用
   `media.checker.check` 看黑帧/音轨/时长，只在它给出硬失败时才改判。
   加证人不动原判据：原来的通过条件一个字没改。

评估后**不接**的两处（别再试，理由在这儿）
------------------------------------------
* **字幕烧录**：T5 是"序列/片段 + 独立音轨 + ass"一条命令出片；接
  `media.caption.burn` 等于在全片之外再多一次重编码（1080×1920、180s 约 +60s），
  还要把 `crf/音频参数/ass 相对路径+cwd` 这套已验证的契约换成另一套。
  收益是"统一入口"，代价是算力翻倍，不值。
* **拼接**：`media.concat.concat` 的契约是"若干成品片段 + `-c copy`"，
  T5 是"静帧序列/片段 + 一条独立音轨合成"。硬接＝先拼视频再混音，
  多两遍转码，还会打乱 `fps=30 → ass` 的先后契约（P2 踩过：ass 在 fps 前
  字幕整句不出现）。语义不同，不接。

硬规矩（沿用 P30 避坑清单）
--------------------------
* 原语层不许自己起线程池/信号量；本桥接层也**不持有**任何并发对象。
* 不许 mock ffmpeg（单测真跑）。
* 只在 lanes 内部；不碰 16 步短剧管线。
"""
from __future__ import annotations

import sys
from pathlib import Path

# `scripts/` 在 PYTHONPATH 里时 `import media` 直接可用；这里再兜一层，
# 免得在只把 webapp 放进路径的场景（比如某些单测）下 import 失败。
_ROOT = Path(__file__).resolve().parents[2]
_SCRIPTS = str(_ROOT / "scripts")
if _SCRIPTS not in sys.path:
    sys.path.append(_SCRIPTS)

_ERR = ""


def _mod(name):
    """取原语层的**子模块**。

    坑：`media/__init__.py` 把 `probe`/`check`/`cut` 这些函数提到包命名空间了，
    所以 `from media import probe as pr` 拿到的是**函数**，不是模块——`pr.probe(...)`
    会 AttributeError，被这里的 except 吞掉后整条探针都变成"读不出来"，
    看起来像"接线成功"，其实是所有片子一律判坏（P36 实测踩到，已由单测钉住）。
    """
    import importlib
    return importlib.import_module("media." + name)


def available():
    """原语层能不能用。不用就返回 (False, 原因)，调用方一律退回旧实现。"""
    global _ERR
    try:
        import media  # noqa: F401
        _mod("probe"), _mod("checker"), _mod("audio")  # noqa: B018
        _ERR = ""
        return True, ""
    except Exception as e:  # noqa: BLE001
        _ERR = str(e)
        return False, "原语层不可用（%s）：退回 talk 里的旧实现" % _ERR


def probe_clip(path):
    """探一条中间片段/成片。返回 None＝量不了（没装 ffprobe）→ 调用方退回旧判据。

    必须与 `talk._probe_video` 的三态语义一字节不差：
      * `None`                 没装 ffprobe / 原语不可用
      * `{"broken": True, ...}` 文件在但读不出来（无 moov、无视频流、0 字节）
      * `{"packets","dur","sec"}` 正常（`sec` 按 30fps 折算，与旧实现同口径）
    """
    ok, _ = available()
    if not ok:
        return None
    pr = _mod("probe")
    from media.base import ffprobe_exe

    if not ffprobe_exe():
        return None                      # 没装 ffprobe：和旧实现一样返回 None
    p = str(path)
    if not Path(p).is_file():
        return {"packets": 0, "dur": 0.0, "sec": 0.0, "broken": True}
    try:
        r = pr.probe(p, count_packets=True)
    except Exception:  # noqa: BLE001
        return {"packets": 0, "dur": 0.0, "sec": 0.0, "broken": True}
    if not r.ok:
        # 文件在还读不出来（moov 没写完 / 无视频流 / 读不到时长）＝ broken，与旧实现同判
        return {"packets": 0, "dur": 0.0, "sec": 0.0, "broken": True}
    meta = r.meta or {}
    if not meta.get("has_video"):
        return {"packets": 0, "dur": 0.0, "sec": 0.0, "broken": True}
    n = int(((meta.get("video") or {}).get("packets")) or 0)
    if n <= 0:
        return {"packets": 0, "dur": 0.0, "sec": 0.0, "broken": True}
    dur = float(meta.get("dur") or 0)
    return {"packets": n, "dur": dur, "sec": n / 30.0}


def loudnorm_measured(src, target=-14.0, tp=-1.5, lra=11.0):
    """量一遍响度，返回 {input_i,input_tp,input_lra,input_thresh,target_offset}。

    量不出来（无音轨 / -inf / 没装 ffmpeg）返回 None，由 talk 侧退回单遍 loudnorm。
    """
    ok, _ = available()
    if not ok:
        return None
    audio = _mod("audio")
    try:
        r = audio.measure(src, target=target, tp=tp)
    except Exception:  # noqa: BLE001
        return None
    if not r.ok:
        return None
    raw = (r.meta or {}).get("raw") or {}
    if "input_i" not in raw:
        return None
    return dict(raw, _lufs=(r.meta or {}).get("lufs"), _seconds=(r.seconds or 0))


def cross_check(path, want_dur=None):
    """成片第二名证人。返回 (verdict, note)，verdict ∈ {"ok","warn","bad",None}。

    `None`＝原语不可用，不出意见（调用方保持原判据）。

    分工写清楚，免得两套判据打架：
      * **时长归 `_final_ok`**（它按帧数判"画面到没到"）。这里的证人**不判时长**，
        只在"和预期差超过 1s"时记一句 warn —— 短片的容差比 `_final_ok` 还紧，
        让它判时长会把原本合格的短片推翻（这是接线的坑，不是能力的进步）。
      * **结构归证人**：没有视频流 / 空文件 / 读不出来 / 黑帧过半（只采样前 60s）
        → bad。这四类正是"exit 0 但产出不能用"的形态，`_final_ok` 看不出来。
    """
    ok, _ = available()
    if not ok:
        return None, ""
    checker = _mod("checker")
    try:
        r = checker.check(path, black_check=True, expect_video=True)
    except Exception as e:  # noqa: BLE001
        return None, "第二名证人没跑成（%s）" % e
    meta = r.meta or {}
    # 早退分支（0 字节 / 不存在）只带 error，不写 meta.issues，必须把 error 也算上
    issues = "；".join(meta.get("issues") or []) or ("" if r.ok else (r.error or ""))
    bad = []
    if meta.get("has_video") is False or "没有视频流" in issues or "既没有画面" in issues:
        bad.append("没有画面")
    if "空文件" in issues or "不存在" in issues or "读不出来" in issues or "读不到产出" in issues:
        bad.append(issues or "读不出来")
    blk = meta.get("black_ratio")
    if blk is not None and float(blk) >= 0.5:
        bad.append("黑帧占 %.0f%%" % (float(blk) * 100))
    warns = list(meta.get("notes") or [])
    d = meta.get("dur")
    if want_dur and d and abs(float(d) - float(want_dur)) > 1.0:
        warns.append("时长 %.2fs 与预期 %.2fs 差 %.2fs" % (float(d), float(want_dur),
                                                        float(d) - float(want_dur)))
    if bad:
        return "bad", "；".join(bad)
    if warns or not r.ok:
        return "warn", "；".join(warns)[:200] or issues[:200]
    return "ok", "%.2fs / %s" % (float(meta.get("dur") or 0), meta.get("bytes_text") or "")
