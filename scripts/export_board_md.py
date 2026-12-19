# -*- coding: utf-8 -*-
"""分镜.md 单向导出（2026-12-19，借 drama-skills「先预览再花钱」的人审环节）

board.json 是机器事实，但人审时难读：字段是英文、镜头散在 JSON 里、提示词几百字。
本脚本把 board.json + script.json 拼成一份**人可直接读、可直接批注**的分镜表：

  · 总览表：几集几段多少秒几镜
  · 每段一个块：段号 / 时长 / 镜数 / 场景 / 站位 / 音效配乐 / 参考图
  · 每镜一个小块：秒数 / 景别 / 机位 / 构图 / 画面 / 表演 / 情绪 / 台词时长
  · 每集末尾一张台词表（按场次顺序，带字数）

关于台词：board 的 `cut.dlg` **不是句子序号、也不是布尔**，而是该镜的**台词时长（秒）**
（实测值 0 / 2.7 / 2.9 / 5.6）。逐句绑定在 board 里不存在，硬绑会错位
（上一版就把「眼部特写」绑上了别场的台词）。所以段内只标台词时长，整集台词集中成表。

**严格单向**：只读 board.json、只写 分镜.md。改了 md 不会回灌，board.json 永远是事实源。
（有意与 drama-skills「五份 Markdown 即事实」相反：那套会把断点续跑废掉。）

用法：
  python scripts/export_board_md.py --run output/run-1797644660-711a6773
  python scripts/export_board_md.py --board <board.json> [--script <script.json>] [--out <md>]
  python scripts/export_board_md.py --selftest
"""
import argparse
import json
import os
import sys

SIZE_CN = {
    "long": "远景", "wide": "广角", "full": "全景", "medium": "中景",
    "close": "近景", "close-up": "近景", "closeup": "近景",
    "extreme-close": "大特写", "extreme close": "大特写", "extreme closeup": "大特写",
    "extreme-closeup": "大特写",
}
MAX_FRAME_CHARS = 160
_BLANK = " "


def _sec(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _fmt_sec(v):
    return ("%g" % _sec(v)) + "s"


def _clip(s, n=MAX_FRAME_CHARS):
    s = _BLANK.join(str(s or "").split())
    return s if len(s) <= n else s[:n] + "…"


def _scene_lines(script):
    """(集号, 场序 1 起) → (场 id, [(角色, 台词)])，按剧本顺序。
    **用场序而不是 sceneId 作键**：② 产出的剧本存在两场同叫 S01 的情况（评分器已报
    「sceneId 重复」），按 id 建字典会让第二场整场覆盖第一场，台词表凭空少一半。
    """
    out = {}
    for ep in (script or {}).get("episodes") or []:
        for si, sc in enumerate(ep.get("scenes") or [], 1):
            items = []
            for b in sc.get("flow") or []:
                if not isinstance(b, dict):
                    continue
                if b.get("line"):
                    items.append((b.get("speaker") or "", str(b["line"]).strip()))
                elif isinstance(b.get("dlg"), dict):
                    for spk, v in b["dlg"].items():
                        if str(v or "").strip():
                            items.append((spk, str(v).strip()))
            out[(ep.get("ep"), si)] = (sc.get("sceneId") or ("S%02d" % si), items)
    return out


def _dlg_label(v):
    """dlg 是台词时长（秒）。返回展示文本。"""
    if isinstance(v, dict):
        t = "；".join(str(x) for x in v.values() if str(x or "").strip())
        return t or "—"
    s = _sec(v)
    if s > 0:
        return "约 %gs" % s
    return "—"


def _refs_of(frames_dir, seg_id):
    if not frames_dir:
        return []
    p = os.path.join(frames_dir, seg_id, "agnes-prompt.json")
    if not os.path.exists(p):
        return []
    try:
        d = json.loads(open(p, encoding="utf-8").read())
    except Exception:
        return []
    return list(((d.get("refs") or {}).get("images")) or [])


def render(board, script=None, frames_dir=None):
    src = board.get("source") or ""
    ratio = board.get("aspectRatio") or ""
    eps = board.get("episodes") or []
    scene_lines = _scene_lines(script)
    out = []
    tot_seg = sum(len(e.get("segments") or []) for e in eps)
    tot_sec = sum(_sec(c.get("seconds")) for e in eps
                  for s in e.get("segments") or [] for c in s.get("cuts") or [])

    out.append("# 分镜表%s" % ((" · " + str(src)) if src else ""))
    out.append("")
    out.append("> %d 集 / %d 段 / %s ｜ 画幅 %s ｜ 由 board.json 自动导出，**只读不改**；"
               "要改分镜请改 board.json 后重新导出。" % (len(eps), tot_seg, _fmt_sec(tot_sec), ratio or "-"))
    out.append("")
    out.append("| 集 | 段数 | 时长 | 镜数 |")
    out.append("|---|---|---|---|")
    for e in eps:
        segs = e.get("segments") or []
        sec = sum(_sec(c.get("seconds")) for s in segs for c in s.get("cuts") or [])
        cuts = sum(len(s.get("cuts") or []) for s in segs)
        out.append("| 第 %s 集 | %d | %s | %d |" % (e.get("ep"), len(segs), _fmt_sec(sec), cuts))
    out.append("")

    for e in eps:
        segs = e.get("segments") or []
        sec = sum(_sec(c.get("seconds")) for s in segs for c in s.get("cuts") or [])
        cuts_n = sum(len(s.get("cuts") or []) for s in segs)
        out.append("## 第 %s 集（%d 段 / %s / %d 镜）" % (e.get("ep"), len(segs), _fmt_sec(sec), cuts_n))
        out.append("")
        for s in segs:
            cuts = s.get("cuts") or []
            ssec = sum(_sec(c.get("seconds")) for c in cuts)
            out.append("### %s ｜%s ｜%d 镜" % (s.get("id"), _fmt_sec(ssec), len(cuts)))
            out.append("")
            scene_ids = []
            for c in cuts:
                sid = c.get("sceneId")
                if sid and sid not in scene_ids:
                    scene_ids.append(sid)
            out.append("**场景**：%s" % ("、".join(str(x) for x in scene_ids) or "-"))
            if s.get("blocking"):
                out.append("")
                out.append("- **站位**：%s" % _clip(s.get("blocking"), 220))
            extra = []
            if s.get("soundscape"):
                extra.append("音效：" + _clip(s.get("soundscape"), 80))
            if s.get("music"):
                extra.append("配乐：" + _clip(s.get("music"), 40))
            if extra:
                out.append("- **声音**：%s" % " ｜ ".join(extra))
            refs = _refs_of(frames_dir, str(s.get("id")))
            if refs:
                out.append("- **参考图**：%s" % "、".join("`%s`" % r for r in refs[:6]))
            out.append("")
            for i, c in enumerate(cuts, 1):
                size = SIZE_CN.get(str(c.get("size") or "").lower(), c.get("size") or "")
                head = ["镜 %d" % i, _fmt_sec(c.get("seconds")), str(size or "-"),
                        str(c.get("cameraPosition") or "-"), str(c.get("composition") or "-")]
                out.append("**%s**" % " ｜ ".join(str(x) for x in head))
                if c.get("note"):
                    out.append("- 走位：%s" % _clip(c.get("note"), 140))
                if c.get("frame"):
                    out.append("- 画面：%s" % _clip(c.get("frame")))
                if c.get("acting"):
                    emo = ("（情绪：%s）" % _clip(c.get("emotion"), 40)) if c.get("emotion") else ""
                    out.append("- 表演：%s%s" % (_clip(c.get("acting"), 120), emo))
                out.append("- 台词：%s" % _dlg_label(c.get("dlg")))
                out.append("")
            prom = os.path.join(frames_dir, str(s.get("id")), "agnes-prompt.json") if frames_dir else ""
            if prom and os.path.exists(prom):
                try:
                    pl = json.loads(open(prom, encoding="utf-8").read()).get("prompt") or ""
                except Exception:
                    pl = ""
                if pl:
                    out.append("<sub>本段提示词 %d 字：`%s`</sub>"
                               % (len(pl), os.path.join("frames", str(s.get("id")), "agnes-prompt.json")))
                    out.append("")
        # 集末台词表：逐句集中，避免在镜头里硬绑错位
        rows = []
        seen_scenes = []
        for s in segs:
            si = s.get("sceneIndex")
            if si and si not in seen_scenes:
                seen_scenes.append(si)
        group = []
        for si in seen_scenes:
            sid, items = scene_lines.get((e.get("ep"), si), ("S%02d" % si, []))
            group.append((si, sid, items))
        # 同集内 sceneId 重复（② 的老毛病）时按「场」加 #序号，既分得清也把缺陷暴露出来
        sid_ge = {}
        for _si, sid, _items in group:
            sid_ge[sid] = sid_ge.get(sid, 0) + 1
        seq = {}
        for si, sid, items in group:
            seq[sid] = seq.get(sid, 0) + 1
            label = ("%s#%d" % (sid, seq[sid])) if sid_ge[sid] > 1 else sid
            for spk, line in items:
                rows.append((label, spk, line))
        if rows:
            chars = sum(len("".join(line.split())) for _s, _p, line in rows)
            out.append("#### 第 %s 集台词表（%d 句 / %d 字）" % (e.get("ep"), len(rows), chars))
            out.append("")
            out.append("| 场 | 角色 | 台词 | 字 |")
            out.append("|---|---|---|---|")
            for sid, spk, line in rows:
                out.append("| %s | %s | %s | %d |" % (sid, spk or "-", line.replace("|", "／"),
                                                       len("".join(line.split()))))
            out.append("")
    return "\n".join(out).rstrip() + "\n"


# ── 自测 ────────────────────────────────────────────
def _selftest():
    passed, fails = 0, []

    def ck(cond, label, detail=""):
        nonlocal passed
        if cond:
            passed += 1
        else:
            fails.append(label + (" " + detail if detail else ""))

    board = {"source": "声纹追凶", "aspectRatio": "16:9", "episodes": [{"ep": 1, "segments": [
        {"id": "E01-01", "sceneIndex": 1, "blocking": "平安站在中央", "soundscape": "风声", "music": "无",
         "cuts": [{"sceneId": "S01", "beats": [1, 1], "seconds": 4, "size": "medium", "dlg": 0,
                   "cameraPosition": "C03+平视", "composition": "对角线", "frame": "老道举鞭",
                   "acting": "下颌紧绷", "emotion": "想展示权力", "note": "前台三人"},
                  {"sceneId": "S01", "beats": [2, 2], "seconds": 5, "size": "extreme-close", "dlg": 2.9,
                   "frame": "女子后退", "acting": "双手微举"}]},
    ]}]}
    script = {"episodes": [{"ep": 1, "scenes": [{"sceneId": "S01", "flow": [
        {"action": "长老扬鞭"},
        {"speaker": "C05", "line": "如意，你已触犯门规，受死！"},
        {"speaker": "C02", "line": "长老这一鞭含死气三成。"}]}]}]}

    md = render(board, script)
    ck("# 分镜表 · 声纹追凶" in md, "标题含片名")
    ck("| 第 1 集 | 1 | 9s | 2 |" in md, "总览表含集数/段数/时长/镜数")
    ck("### E01-01 ｜9s ｜2 镜" in md, "段标题含时长与镜数")
    ck("**镜 1 ｜ 4s ｜ 中景 ｜ C03+平视 ｜ 对角线**" in md, "镜头行字段正确")
    ck("｜ 大特写 ｜" in md, "extreme-close 译为大特写",
       [l for l in md.splitlines() if "**镜 2" in l][0] if any("**镜 2" in l for l in md.splitlines()) else "无镜 2")
    ck("- 台词：—" in md, "dlg=0 显示破折号")
    ck("- 台词：约 2.9s" in md, "dlg=2.9 显示台词时长")
    ck("想展示权力" in md, "情绪随表演输出")
    ck("只读不改" in md, "声明单向导出")
    ck("#### 第 1 集台词表（2 句 / 24 字）" in md, "集末台词表统计正确",
       [l for l in md.splitlines() if "台词表" in l][0] if "台词表" in md else "无台词表")
    ck("| S01 | C05 | 如意，你已触犯门规，受死！ | 13 |" in md, "台词表逐句带角色与字数")
    ck("2.9s" in md and "2.900000" not in md, "秒数不带多余小数")

    # 长文本截断
    lb = json.loads(json.dumps(board))
    lb["episodes"][0]["segments"][0]["cuts"][0]["frame"] = "字" * 400
    ck("…" in render(lb, script), "超长画面截断加省略号")

    # 边界
    ck("# 分镜表" in render({"episodes": []}), "空 board 也能导出")
    ck("台词表" not in render(board), "无 script 时不出台词表")

    # 旧 dlg 字典结构兼容
    old = {"episodes": [{"ep": 1, "segments": [{"id": "E01-01", "cuts": [
        {"sceneId": "S01", "seconds": 3, "dlg": {"C01": "先走。"}}]}]}]}
    ck("先走。" in render(old), "兼容 dlg 为字典的旧结构")

    print("\n分镜导出自测：%d 项通过，%d 项失败" % (passed, len(fails)))
    for f in fails:
        print("  FAIL " + f)
    return 0 if not fails else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run")
    ap.add_argument("--board")
    ap.add_argument("--script")
    ap.add_argument("--frames")
    ap.add_argument("--out")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()

    if a.selftest:
        sys.exit(_selftest())

    bp = a.board or (os.path.join(a.run, "storyboard", "board.json") if a.run else None)
    if not bp or not os.path.exists(bp):
        ap.error("需要 --run 或 --board，且文件存在")
    sp = a.script or (os.path.join(a.run, "script", "script.json") if a.run else None)
    fr = a.frames or (os.path.join(a.run, "frames") if a.run else None)
    board = json.loads(open(bp, encoding="utf-8").read())
    script = json.loads(open(sp, encoding="utf-8").read()) if sp and os.path.exists(sp) else None
    md = render(board, script, fr)
    out = a.out or os.path.join(os.path.dirname(bp), "分镜.md")
    old = ""
    if os.path.exists(out):
        try:
            old = open(out, encoding="utf-8").read()
        except Exception:
            old = ""
    open(out, "w", encoding="utf-8").write(md)
    print("已导出 %s ｜ %d 字符 %s" % (out, len(md), "（内容有更新）" if old != md else "（无变化）"))


if __name__ == "__main__":
    main()
