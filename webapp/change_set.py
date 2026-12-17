# -*- coding: utf-8 -*-
"""变更集：判断「这一轮 ⑦ 分镜到底改了哪些段」，让 ⑨ 可以只重跑受影响段。

背景：⑦ 每跑一次都会重写整份 board.json。之后重跑 ⑨ 时，默认会把所有段重新
提交视频生成——即使 9/10 的段一个字都没改，白烧配额（上游还经常 503）。
这里给每段算一个内容指纹，只把新增/改动/删除的段挑出来。

指纹只覆盖「会进入视频提示词与参考图选择」的字段：
  sceneIndex / blocking / soundscape / music / cuts 的景别、运镜、人物、道具、
  画面正文、表演、情绪、构图量化字段、秒数、认领节拍。
不含 id 与顺序以外的排版信息；段 id 变了按「新增+删除」处理（段号是段的身份）。

纯函数、标准库、零网络，可脱离流水线单测。
"""
import hashlib
import json
import sys
import time
from pathlib import Path

# 会影响视频成片（提示词 / 参考图 / 时长）的 cut 字段白名单。
# 改这里等于改「什么算一段变了」：只加真正影响出片的字段，别把 note 之类也算进去。
CUT_FIELDS = (
    "size", "camera", "characters", "props", "frame", "shot",
    "acting", "emotion",
    "lens", "cameraPosition", "composition", "eyeline", "focus", "stability",
    "seconds", "beats", "recipe",
)
SEG_FIELDS = ("sceneIndex", "blocking", "soundscape", "music")

HASHES_FILE = "segment-hashes.json"
CHANGE_FILE = "change-set.json"


def _canon(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def segment_fingerprint(seg):
    """一段的内容指纹（12 位 sha1）。同一段内容 → 同一指纹，跨轮稳定。"""
    payload = {k: seg.get(k) for k in SEG_FIELDS}
    payload["cuts"] = [
        {k: (cut or {}).get(k) for k in CUT_FIELDS}
        for cut in (seg.get("cuts") or [])
    ]
    return hashlib.sha1(_canon(payload).encode("utf-8")).hexdigest()[:12]


def board_fingerprints(board):
    """{段 id: 指纹}；同 id 重复出现时保留第一份（重复本身由硬校验负责拦）。"""
    out = {}
    for ep in board.get("episodes") or []:
        for seg in ep.get("segments") or []:
            sid = seg.get("id")
            if sid and sid not in out:
                out[sid] = segment_fingerprint(seg)
    return out


def diff_hashes(prev, cur):
    """{added, changed, removed, unchanged}，各为按段号排序的列表。"""
    prev = prev or {}
    cur = cur or {}
    added = sorted(set(cur) - set(prev))
    removed = sorted(set(prev) - set(cur))
    changed = sorted(sid for sid in (set(cur) & set(prev)) if cur[sid] != prev[sid])
    unchanged = sorted(sid for sid in (set(cur) & set(prev)) if cur[sid] == prev[sid])
    return {"added": added, "changed": changed, "removed": removed, "unchanged": unchanged}


def load_hashes(storyboard_dir):
    p = Path(storyboard_dir) / HASHES_FILE
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        segs = data.get("segments")
        return segs if isinstance(segs, dict) else {}
    except Exception:
        return {}


def record(board, storyboard_dir, prev=None):
    """对比上一轮的指纹 → 写回 segment-hashes.json + change-set.json，返回变更集。

    prev 显式给出时以它为准（⑦ 一轮会重写多次 board：以「本轮开始前的磁盘指纹」
    作基准，才不会被上一轮重试污染）。没有上一轮文件时：全部段记为 added。
    """
    d = Path(storyboard_dir)
    if prev is None:
        prev = load_hashes(d)
    cur = board_fingerprints(board)
    diff = diff_hashes(prev, cur)
    # 首次记录（没有上一轮指纹）：全部段都算「新增」，但这不是「改了很多」，
    # 调用方/看板要能区分「建基线」和「真改动」，所以单给一个 first 标记。
    diff["first"] = not prev
    diff["total"] = len(cur)
    diff["changed_total"] = len(diff["added"]) + len(diff["changed"])
    diff["generated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        d.mkdir(parents=True, exist_ok=True)
        (d / HASHES_FILE).write_text(
            json.dumps({"generated_at": diff["generated_at"], "segments": cur},
                       ensure_ascii=False, indent=2), encoding="utf-8")
        (d / CHANGE_FILE).write_text(json.dumps(diff, ensure_ascii=False, indent=2),
                                     encoding="utf-8")
    except Exception as e:
        print("[change-set] 写盘失败（不阻断）：%s" % e, file=sys.stderr)
    return diff


def changed_segments(storyboard_dir):
    """读 change-set，返回需要重跑的段 id 列表（新增+改动）；读不到返回 None。

    None 与 [] 语义不同：None = 没有变更集（旧 run），调用方应保持原行为全量跑；
    [] = 明确没有段变化。
    """
    p = Path(storyboard_dir) / CHANGE_FILE
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    ids = [str(x) for x in (data.get("added") or []) + (data.get("changed") or [])]
    return sorted(set(ids))


def summarize(diff):
    """一行中文摘要（步骤行/报告都能直接用）。"""
    if diff.get("first"):
        return "%d 段：首次建立变更集基线（后续只看本轮真实改动）" % diff.get("total", 0)
    return ("%d 段：新增 %d / 改动 %d / 删除 %d / 未变 %d"
            % (diff.get("total", 0), len(diff.get("added") or []),
               len(diff.get("changed") or []), len(diff.get("removed") or []),
               len(diff.get("unchanged") or [])))
