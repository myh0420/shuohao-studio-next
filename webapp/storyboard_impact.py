"""storyboard_impact.py — 画布写回后的「受影响资产」分析（纯函数）。

背景（2026-11-29）：
    画布连边写回只改 board.json 的 segment 顺序与内容，不重出关键帧/视频。
    关键帧/单段视频按 segment id 命名（frames/E##/<seg>-c#.png、frames/<seg>.mp4），
    **纯改顺序不影响它们**；只有按 board 顺序拼接的合集（frames/episodes/E##.mp4）
    才必须重拼。改了镜头内容（cuts/对白/机位/时长）的段，其关键帧+视频才要重出。

本模块只做只读 diff + 资产存在性检查，不写任何文件；调用方（写回 handler）负责落盘。
纯函数保证可直测、可在没有 8765 的情况下验证。
"""
import json
from pathlib import Path

try:
    from datetime import datetime, timezone
except ImportError:  # pragma: no cover - Python 3. 自带
    datetime = None


SEG_ID_KEYS = ("id",)


def _ep_key(ep):
    """集号排序键：数字优先，None/字符串沉底，避免 None 与 int 比较炸掉。"""
    if isinstance(ep, bool):
        return (2, 0, str(ep))
    if isinstance(ep, int):
        return (0, ep, "")
    if ep is None:
        return (2, 0, "")
    return (1, 0, str(ep))


def _segments(ep_obj):
    """取一集的 segments 数组，过滤掉非 dict 元素（脏数据不参与 diff）。"""
    if not isinstance(ep_obj, dict):
        return []
    return [s for s in (ep_obj.get("segments") or []) if isinstance(s, dict)]


def _seg_signature(seg):
    """segment 内容签名：整对象按 key 排序序列化。

    纯顺序变化不会改单个 segment 对象，所以这里不会把「只换位置」误报成内容变化。
    字段顺序变化（前端 JSON roundtrip）也不影响比较。
    """
    return json.dumps(seg, sort_keys=True, ensure_ascii=False, default=str)


def _changed_fields(old, new):
    """列出发生变化的字段名（只列顶层 key，够用户判断「改了什么」）。"""
    keys = sorted(set(old) | set(new), key=str)
    out = []
    for k in keys:
        if k not in old:
            out.append("+" + str(k))
        elif k not in new:
            out.append("-" + str(k))
        elif _seg_signature(old[k]) != _seg_signature(new[k]):
            out.append(str(k))
    return out


def _asset_status(frames_dir, ep, seg_id):
    """检查某段的关键帧与单段视频是否已落盘。"""
    frames = Path(frames_dir)
    ep_dir = frames / ("E%02d" % int(ep)) if isinstance(ep, int) else None
    keyframes = []
    if ep_dir and ep_dir.is_dir():
        keyframes = sorted(str(p.name) for p in ep_dir.glob("%s-c*.png" % seg_id))
    video = frames / ("%s.mp4" % seg_id)
    return {
        "keyframes": len(keyframes),
        "keyframe_files": keyframes,
        "video": video.is_file(),
    }


def _episode_has_video(frames_dir, ep):
    """合集是否已存在（只做存在性判断，不读内容）。"""
    if not isinstance(ep, int):
        return False
    return (Path(frames_dir) / "episodes" / ("E%02d.mp4" % ep)).is_file()


def compute_writeback_impact(old_board, new_board, frames_dir, now=None):
    """对比新旧 board，返回结构化影响清单。

    Args:
        old_board: 写回前的 board dict（不会被修改）
        new_board: 写回后的 board dict（不会被修改）
        frames_dir: run 的 frames 目录，用于资产存在性检查
        now: 可选 ISO 时间字符串（测试注入，保证输出确定）

    Returns:
        dict:
          version, generated_at
          reordered_episodes: [{ep, before:[ids], after:[ids], changed_positions:[ids]}]
          changed_segments:   [{id, ep, fields, assets:{keyframes,video,...}}]
          actions:            [{kind, ep?, segment?, reason}]
          summary:            {reconcat_eps:[...], regen_segments:[...], unchanged:bool}
    """
    old_board = old_board if isinstance(old_board, dict) else {}
    new_board = new_board if isinstance(new_board, dict) else {}
    frames_dir = Path(frames_dir)

    old_eps = {}
    for e in (old_board.get("episodes") or []):
        if isinstance(e, dict) and e.get("ep") is not None:
            old_eps.setdefault(e.get("ep"), e)
    new_eps = {}
    for e in (new_board.get("episodes") or []):
        if isinstance(e, dict) and e.get("ep") is not None:
            new_eps.setdefault(e.get("ep"), e)

    reordered = []
    changed = []
    reconcat_eps = set()
    regen_segments = set()

    for ep in sorted(set(old_eps) | set(new_eps), key=_ep_key):
        old_segs = _segments(old_eps.get(ep))
        new_segs = _segments(new_eps.get(ep))
        old_order = [s.get("id") for s in old_segs]
        new_order = [s.get("id") for s in new_segs]

        # ① 纯顺序变化：ids 相同但次序不同 → 只需重拼该集合集
        if old_order != new_order and set(old_order) == set(new_order):
            moved = [sid for i, sid in enumerate(new_order)
                     if i >= len(old_order) or sid != old_order[i]]
            reordered.append({
                "ep": ep,
                "before": old_order,
                "after": new_order,
                "changed_positions": moved,
                "episode_video": _episode_has_video(frames_dir, ep),
            })
            reconcat_eps.add(ep)
        elif old_order != new_order:
            # id 集合变了（理论上 handler 护栏会先拒绝；这里只做提示，不猜）
            reordered.append({
                "ep": ep,
                "before": old_order,
                "after": new_order,
                "changed_positions": new_order,
                "episode_video": _episode_has_video(frames_dir, ep),
                "note": "segment id 集合发生变化（非纯换序）",
            })
            reconcat_eps.add(ep)

        # ② 内容变化：同 id 的 segment 对象不同 → 关键帧+视频要重出，该集合集也要重拼
        old_by_id = {}
        for s in old_segs:
            sid = s.get("id")
            if sid is not None and sid not in old_by_id:
                old_by_id[sid] = s
        for s in new_segs:
            sid = s.get("id")
            if sid is None or sid not in old_by_id:
                continue
            if _seg_signature(old_by_id[sid]) != _seg_signature(s):
                fields = _changed_fields(old_by_id[sid], s)
                changed.append({
                    "id": sid,
                    "ep": ep,
                    "fields": fields,
                    "assets": _asset_status(frames_dir, ep, sid),
                })
                regen_segments.add(sid)
                reconcat_eps.add(ep)

    actions = []
    for ep in sorted(reconcat_eps, key=_ep_key):
        actions.append({
            "kind": "reconcat",
            "ep": ep,
            "reason": "镜头顺序或内容变化，合集 episodes/E%02d.mp4 需按新顺序重拼" % ep
                      if isinstance(ep, int) else "镜头顺序或内容变化，合集需重拼",
        })
    for item in sorted(changed, key=lambda x: (str(x.get("ep")), str(x.get("id")))):
        has_asset = item["assets"]["keyframes"] or item["assets"]["video"]
        actions.append({
            "kind": "regen",
            "segment": item["id"],
            "ep": item["ep"],
            "has_asset": bool(has_asset),
            "reason": "镜头内容变化（%s）：关键帧与单段视频需重出" % "/".join(item["fields"]),
        })

    if now is None:
        if datetime is not None:
            now = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        else:  # pragma: no cover
            now = ""
    return {
        "version": 1,
        "generated_at": now,
        "reordered_episodes": reordered,
        "changed_segments": changed,
        "actions": actions,
        "summary": {
            "reconcat_eps": [e for e in sorted(reconcat_eps, key=_ep_key)],
            "regen_segments": sorted(regen_segments, key=str),
            "unchanged": not reordered and not changed,
        },
    }


def _cli():
    import argparse
    ap = argparse.ArgumentParser(description="画布写回影响分析（只读 diff）")
    ap.add_argument("--old", required=True, help="写回前 board.json")
    ap.add_argument("--new", required=True, help="写回后 board.json")
    ap.add_argument("--frames", required=True, help="run 的 frames 目录")
    ap.add_argument("--out", help="结果 json（默认 stdout）")
    args = ap.parse_args()
    old = json.loads(Path(args.old).read_text(encoding="utf-8"))
    new = json.loads(Path(args.new).read_text(encoding="utf-8"))
    impact = compute_writeback_impact(old, new, args.frames)
    text = json.dumps(impact, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    else:
        print(text, end="")


if __name__ == "__main__":
    _cli()
