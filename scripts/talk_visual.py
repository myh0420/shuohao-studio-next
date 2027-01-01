# -*- coding: utf-8 -*-
"""P82 第一步：给每一镜补上「画什么」，并装配插画提示词。

背景：口播片现在的画面只有版式（信息图板）。`frames.json` 每镜只有
`id / file / dur / board`，没有地点、主体、动作 —— 于是"插画"这一层根本无从下手。

这一版只做三件不花钱的事：
1. `guess_visual()`：从这一镜的口播文字里抽 `subject / setting / action / mood / avoid`；
   抽不到就按板型兜底，并标记来源（`text` / `board`），方便回看"哪几镜其实是瞎猜的"。
2. `build_prompt()`：风格前缀 + 本镜 visual + 负面词，拼成一条能直接给出图模型的提示词。
3. `plan_run()`：按板型的"该不该配画"优先级 + 覆盖率档，决定哪几镜出图，算出缓存键。

不做的事：不调模型、不合成、不改 T4/T5。跑出来的是一份 `visual_plan.json` 侧车文件，
下一步（P83）才把它接进 T4 的背景层。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path

DEFAULT_STYLE = "mystery-dossier"

# P110：一条片子里最多配几张插画。这个数是"张数上限"，不是"花费"——
# 现在的插画由代码渲染（不调模型），但用户如果自己拿去给外部模型出图，
# 张数就是花钱的笔数。所以给一个默认 6，可在 plan 里改、也可用 `--max` 覆盖。
# 0 表示不限（老行为）。
ART_MAX_DEFAULT = 6

# 六套风格：前缀是三段提示词里的第一段，负面词统一带"不要文字/水印/UI"
STYLE_ART = {
    "mystery-dossier": {
        "name": "悬疑档案",
        "prefix": "cinematic still, cold archive interior, single amber practical light, deep black shadows, "
                  "35mm film grain, desaturated palette, large negative space on the right, no text",
        "negative": "text, letters, watermark, logo, ui, modern devices, cartoon",
    },
    "ink-wash": {
        "name": "水墨留白",
        "prefix": "chinese ink wash painting, rice paper texture, wet ink bleeding, sparse composition, "
                  "large empty paper area on the right, muted grey and sepia, no text",
        "negative": "text, letters, watermark, logo, photo, 3d render, saturated color",
    },
    "isometric-scene": {
        "name": "等距现场",
        "prefix": "isometric cutaway illustration, dark navy background, cyan wireframe lines, top-down 45 degree view, "
                  "human figures as silhouettes only, clean geometry, no text",
        "negative": "text, letters, watermark, logo, photorealistic, close-up face",
    },
    "editorial-paper": {
        "name": "纸感编辑",
        "prefix": "editorial collage on warm off-white paper, halftone dots, vermilion accent shapes, torn paper edges, "
                  "flat print texture, no text",
        "negative": "text, letters, watermark, logo, glossy photo, neon",
    },
    "neo-noir": {
        "name": "赛博霓虹",
        "prefix": "neo-noir city night, wet asphalt reflections, cyan and magenta practical lights, fog, "
                  "shallow depth of field, no readable signage, no text",
        "negative": "text, letters, watermark, logo, daylight, cartoon",
    },
    "doc-film": {
        "name": "纪实胶片",
        "prefix": "documentary film still, natural available light, low saturation, shallow depth of field, "
                  "slight overexposure, handheld framing, no text",
        "negative": "text, letters, watermark, logo, illustration, neon",
    },
}

AR_HINT = {
    "16:9": "wide 16:9 composition, subject off-center, lower third kept simple",
    "9:16": "vertical 9:16 composition, subject in upper two thirds, bottom third kept simple",
}

# 板型 → (该不该配画, 兜底画面)。优先级只解决"覆盖率有限时先画哪几镜"。
BOARD_PRIORITY = {
    "hook-title": 0.95,
    "place-map": 0.90,
    "person-card": 0.85,
    "chapter-card": 0.80,
    "quote-card": 0.70,
    "route-map": 0.65,
    "flow-steps": 0.45,
    "compare-panel": 0.40,
    "claim-board": 0.35,
    "timeline-rail": 0.30,
    "stat-grid": 0.20,
    "data-card": 0.15,
}

BOARD_FALLBACK = {
    "hook-title": {"subject": "一把空椅子", "subject_en": "an empty chair and a desk lamp",
                   "setting": "夜里的暗房间", "setting_en": "a dark room at night",
                   "action": "静止不动，光里浮着灰", "action_en": "nothing moving, dust in the light",
                   "mood": "冷、安静、在等", "mood_en": "cold, quiet, waiting",
                   "avoid": "people, faces"},
    "place-map": {"subject": "从角落看过去的房间", "subject_en": "a room seen from a corner",
                  "setting": "旧录音棚内景", "setting_en": "an old studio interior",
                  "action": "空着，门虚掩", "action_en": "empty space, door ajar",
                  "mood": "一盏实用光", "mood_en": "dim practical light",
                  "avoid": "maps, arrows, labels"},
    "person-card": {"subject": "一个背对镜头的人", "subject_en": "a person seen from behind",
                    "setting": "黄昏的办公室", "setting_en": "an office at dusk",
                    "action": "站着不动，手插在口袋", "action_en": "standing still, hands in pockets",
                    "mood": "克制、疲惫", "mood_en": "restrained, tired",
                    "avoid": "clear face, uniform, badge"},
    "quote-card": {"subject": "支架上的麦克风", "subject_en": "a microphone on a stand",
                   "setting": "录音间", "setting_en": "a sound booth",
                   "action": "很近，空气不动", "action_en": "close, still air",
                   "mood": "私密、压低声音", "mood_en": "intimate, hushed",
                   "avoid": "text, speech bubbles"},
    "chapter-card": {"subject": "只亮一扇门的走廊", "subject_en": "a corridor with one lit door",
                     "setting": "老楼里", "setting_en": "an old building",
                     "action": "有人走远", "action_en": "walking away",
                     "mood": "过渡、不安", "mood_en": "transitional, uneasy",
                     "avoid": "faces, numbers"},
    "claim-board": {"subject": "摊着文件的一张桌子", "subject_en": "a table with documents",
                    "setting": "下班后的办公室", "setting_en": "an office after hours",
                    "action": "纸张摊开，其中一页翻着", "action_en": "papers spread out, one turned over",
                    "mood": "分析、冷静", "mood_en": "analytic, cold",
                    "avoid": "readable text, charts"},
}

# 关键词表故意很短，而且中文词要带英文写法：出图模型吃英文，
# 直接把「录音棚」丢进提示词它也能懂，但同一套风格里中英混排会让画面跑偏。
# 抽不到就交给板型兜底 —— 别为了"聪明"写一大堆规则。
PLACE_WORDS = {
    "录音棚": "an old recording studio", "审讯室": "an interrogation room",
    "法庭": "a courtroom", "档案室": "a paper archive room", "走廊": "a narrow corridor",
    "码头": "a foggy pier", "医院": "a hospital corridor", "学校": "a school hallway",
    "办公室": "an office", "车里": "inside a parked car", "雨夜": "a rainy night street",
    "城西": "the west side of the city", "现场": "a scene being examined",
    "地下室": "a basement", "仓库": "a warehouse", "站台": "a train platform",
    "楼道": "a stairwell",
}
SUBJECT_WORDS = {
    "技术员": "a technician in a worn sweater", "鉴定人": "a forensic examiner",
    "警察": "a police officer", "法医": "a medical examiner", "记者": "a reporter",
    "女人": "a woman", "男人": "a man", "老人": "an elderly person", "孩子": "a child",
    "卡座": "a reel-to-reel tape deck", "磁带": "a magnetic tape reel",
    "母带": "a master tape on a desk", "频谱": "a printed spectrum plot",
    "录音机": "a portable recorder", "麦克风": "a microphone",
    "门": "a half-open door", "窗": "a rain-streaked window", "灯": "a single desk lamp",
}
ACTION_WORDS = {
    "倒回": "rewinding the tape", "听见": "leaning in to listen", "对比": "comparing two traces side by side",
    "描述": "gesturing while explaining", "推门": "pushing a door open", "走过": "walking past",
    "凝视": "staring at something off-frame", "按下": "pressing a button", "播放": "playback in progress",
    "记录": "writing notes", "翻": "turning a page", "递": "handing over a folder",
    "抬头": "looking up", "停下": "stopping mid-step", "关门": "closing a door", "开灯": "switching on a lamp",
}
MOOD_WORDS = {
    "冬": "cold winter air", "夜": "night", "雨": "rain", "雪": "snow", "雾": "fog",
    "闷": "airless", "冷": "cold", "安静": "silent", "吵": "noisy", "亮": "harsh light",
    "暗": "low light", "黄昏": "dusk", "凌晨": "early hours",
}


def _first(text, table):
    """按表里的顺序找第一个命中的词，返回 (中文, 英文)。"""
    for zh, en in table.items():
        if zh and zh in text:
            return zh, en
    return "", ""


def guess_visual(text, board):
    """从一镜的文字里抽五个短字段（中文给人看、英文给模型），抽不到用板型兜底。"""
    t = str(text or "")
    s_zh, s_en = _first(t, SUBJECT_WORDS)
    p_zh, p_en = _first(t, PLACE_WORDS)
    a_zh, a_en = _first(t, ACTION_WORDS)
    m_zh, m_en = _first(t, MOOD_WORDS)
    fb = BOARD_FALLBACK.get(board) or BOARD_FALLBACK["claim-board"]
    src = "text" if (s_zh or p_zh) else "board"
    return {
        "subject": s_zh or fb["subject"], "subject_en": s_en or fb["subject_en"],
        "setting": p_zh or fb["setting"], "setting_en": p_en or fb["setting_en"],
        "action": a_zh or fb["action"], "action_en": a_en or fb["action_en"],
        "mood": m_zh or fb["mood"], "mood_en": m_en or fb["mood_en"],
        "avoid": fb.get("avoid", "text, faces"),
        "from": src,
    }


def build_prompt(visual, style_id=DEFAULT_STYLE, ar="16:9"):
    """三段拼：风格前缀 + 本镜 visual（英文）+ 画幅提示；负面词单独返回。"""
    st = STYLE_ART.get(style_id) or STYLE_ART[DEFAULT_STYLE]
    parts = [
        st["prefix"],
        str(visual.get("setting_en") or ""),
        str(visual.get("subject_en") or ""),
        str(visual.get("action_en") or ""),
        str(visual.get("mood_en") or ""),
        AR_HINT.get(ar, AR_HINT["16:9"]),
    ]
    prompt = ", ".join(p.strip().strip(",") for p in parts if p and p.strip())
    neg = st["negative"]
    avoid = str(visual.get("avoid") or "").strip()
    if avoid and avoid.lower() not in neg.lower():
        neg = neg + ", " + avoid
    return prompt, neg


def prompt_hash(style_id, prompt, negative=""):
    raw = "%s|%s|%s" % (style_id, prompt, negative)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _read_json(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return {}


def plan_run(run_dir, style_id=DEFAULT_STYLE, ar=None, cover=0.3, max_n=ART_MAX_DEFAULT):
    """读一个已有 run 的 narration + shot_plan，产出每镜的 visual / 提示词 / 是否出图。

    `max_n`（P110）：这一片最多配几张插画，0 = 不限。覆盖率档先算"想画几张"，
    再被这个上限压一道——"覆盖率 60% × 15 镜 = 9 张"和"最多 6 张"是两回事，
    只写覆盖率的话，镜数一多就悄悄画出十几张，人回头只看到账上一堆图。
    """
    run_dir = Path(run_dir)
    narration = _read_json(run_dir / "narration.json")
    plan = _read_json(run_dir / "shot_plan.json")
    sentences = {int(s.get("i") or 0): str(s.get("text") or "")
                 for s in (narration.get("sentences") or [])}
    ar = ar or plan.get("ar") or "16:9"
    shots = plan.get("shots") or []
    rows = []
    for s in shots:
        a = int(s.get("from_sentence") or 0)
        b = int(s.get("to_sentence") or a)
        text = "".join(sentences.get(i, "") for i in range(a, b + 1))
        board = str(s.get("board") or "claim-board")
        visual = guess_visual(text, board)
        prompt, neg = build_prompt(visual, style_id, ar)
        rows.append({
            "id": s.get("id"),
            "board": board,
            "dur": s.get("dur"),
            "text": text,
            "visual": visual,
            "priority": BOARD_PRIORITY.get(board, 0.3),
            "prompt": prompt,
            "negative": neg,
            "cache_key": prompt_hash(style_id, prompt, neg),
            "will_draw": False,
        })
    n = len(rows)
    n_draw = 0 if cover <= 0 else min(n, int(math.ceil(n * float(cover))))
    n_want = n_draw
    # P110：再压一道张数上限。0 = 不限（老行为），负数当不限处理。
    try:
        _mx = int(max_n or 0)
    except (TypeError, ValueError):
        _mx = 0
    if _mx > 0:
        n_draw = min(n_draw, _mx)
    n_cut = max(0, n_want - n_draw)
    # 同优先级按镜序，保证同一条稿子每次选出来的镜头完全一致（可复现）
    order = sorted(range(n), key=lambda i: (-rows[i]["priority"], i))
    for i in order[:n_draw]:
        rows[i]["will_draw"] = True
    return {
        "version": 1,
        "run": run_dir.name,
        "style": style_id,
        "style_name": (STYLE_ART.get(style_id) or STYLE_ART[DEFAULT_STYLE])["name"],
        "ar": ar,
        "cover": cover,
        # P110：张数上限与"被上限砍掉几张"一起落盘，页面/账上一眼看得出是覆盖率不够还是上限压的。
        "max_n": _mx,
        "n_want": n_want,
        "n_cut": n_cut,
        "shots": rows,
        "n_shots": n,
        "n_draw": n_draw,
        "n_from_text": sum(1 for r in rows if r["visual"]["from"] == "text"),
    }


def write_plan(run_dir, out=None, style_id=DEFAULT_STYLE, ar=None, cover=0.3,
               max_n=ART_MAX_DEFAULT):
    data = plan_run(run_dir, style_id=style_id, ar=ar, cover=cover, max_n=max_n)
    out = Path(out) if out else Path(run_dir) / "visual_plan.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    data["out"] = str(out)
    return data


def main(argv=None):
    ap = argparse.ArgumentParser(description="口播镜头 visual 字段 + 插画提示词（只读 run，不调模型）")
    ap.add_argument("--run", required=True, help="口播 run 目录（含 narration.json / shot_plan.json）")
    ap.add_argument("--style", default=DEFAULT_STYLE, choices=sorted(STYLE_ART))
    ap.add_argument("--ar", default=None, choices=sorted(AR_HINT))
    ap.add_argument("--cover", type=float, default=0.3, help="覆盖率档：0/0.3/0.6")
    # P110：张数上限。这是"一片最多配几张"，防的是镜数多时覆盖率悄悄放大张数。
    ap.add_argument("--max", type=int, default=ART_MAX_DEFAULT,
                    help="这一片最多配几张插画（0 = 不限），默认 %d" % ART_MAX_DEFAULT)
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    d = write_plan(a.run, out=a.out, style_id=a.style, ar=a.ar, cover=a.cover,
                   max_n=a.max)
    print("镜数 %d · 出图 %d · 文字抽到 %d · 风格 %s · 画幅 %s"
          % (d["n_shots"], d["n_draw"], d["n_from_text"], d["style_name"], d["ar"]))
    if d.get("n_cut"):
        print("覆盖率档想画 %d 张，被上限 %d 张压掉 %d 张（--max 可改，0 = 不限）"
              % (d["n_want"], d["max_n"], d["n_cut"]))
    for r in d["shots"]:
        flag = "DRAW" if r["will_draw"] else " -- "
        print("%s %s %-13s pri=%.2f %s" % (flag, r["id"], r["board"], r["priority"],
                                           (r["text"] or "")[:26]))
    draws = [r for r in d["shots"] if r["will_draw"]]
    if draws:
        print("\n首个出图提示词：\n" + draws[0]["prompt"])
        print("\n负面词：\n" + draws[0]["negative"])
    print("\n写入 " + d["out"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
