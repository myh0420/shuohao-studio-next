#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""口播（talk）支路的纯函数核心。

设计约束（见 docs/三条支路方案_v1.md §4.3）：
  * 不 import webapp、不 import Pillow、不碰 ffmpeg —— 只吃 dict、吐 dict，可单测；
  * 音频是唯一时长真源：本模块从不发明时长，只按 voice.json 的句子边界编排画面；
  * 全部输出是确定性函数：同样输入必然同样输出，方便断点续跑与回归对比。

对外接口：
  split_sentences(text)                 -> list[str]
  estimate_voice(sentences, ...)        -> dict（voice.json 骨架，stub 引擎）
  classify_prop(text, index)            -> str（9 类命题之一）
  plan_shots(voice, ...)                -> dict（shot_plan.json）
  validate_plan(plan, voice)            -> list[str]（空 = 通过）
"""
from __future__ import annotations

import math
import re

VERSION = 1

# 命题类型 → 图板 ID。新增图板只改这一张表（渲染端按 board 查样式）。
BOARD_OF_PROP = {
    "hook": "hook-title",
    "claim": "claim-board",
    "quote": "quote-card",
    "number": "data-card",
    "compare": "compare-panel",
    "timeline": "timeline-rail",
    "place": "place-map",
    "person": "person-card",
    "chapter": "chapter-card",
    "flow": "flow-steps",
    "route": "route-map",
    "metrics": "stat-grid",
}

PROP_LABEL = {
    "hook": "钩子",
    "claim": "论点",
    "quote": "引文",
    "number": "数据",
    "compare": "对比",
    "timeline": "时间",
    "place": "地点",
    "person": "人物",
    "chapter": "章节",
    "flow": "流程",
    "route": "动线",
    "metrics": "指标",
}

_END_PUNCT = "。！？!?…"
_SOFT_PUNCT = "，、：,;；"
_CLOSERS = "」』”’\"'）)】》"

# 命题分类规则：顺序即优先级，先命中先返回。正则全部预编译，避免逐句重复编译。
_RULES = [
    ("chapter", re.compile(r"(第[一二三四五六七八九十百零〇0-9]+[章节讲部篇集]|"
                           r"^(首先|其次|再次|最后|接下来|下面|另外|回到|再说)|"
                           r"^(一|二|三|四|五|六|七|八|九|十)[、,，])")),
    ("timeline", re.compile(
        # 时间轴板的价值是"两点之间的跨度"。所以不放单点时刻（"凌晨四点"只是时间，
        # 画成 6 个节点的导轨等于凭空造跨度），只收真正带跨度或推进的句子：
        #   a) 两个时段锚 + 到/熬到/守到  →「晚上九点到凌晨四点」
        #   b) 从 X 到 Y，且 X 侧是年/月/号/日/点/时段  →「从二〇一六年到二〇一九年」
        #   c) 先是…后来/接着/然后/最后才  →「先是自己加班，后来整组轮班」
        r"((凌晨|清晨|早上|上午|中午|下午|傍晚|晚上|夜里|深夜|午夜|半夜)"
        r"[^，。！？]{0,10}?(到|直到|熬到|守到|拖到)"
        r"[^，。！？]{0,12}?(凌晨|清晨|早上|上午|中午|下午|傍晚|晚上|夜里|深夜|午夜|半夜|天亮|天黑)"
        r"|从[^，。！？]{0,12}?(年|月|号|日|点|凌晨|早上|晚上|半夜|天亮)"
        r"[^，。！？]{0,10}?到[^，。！？]{0,14}"
        r"|(先是|起初|起先|一开始)[^。！？]{0,24}?(后来|再后来|接着|然后|最后才)"
        r")")),
    ("route", re.compile(
        # 动线板要的是"走过哪几处"。必须同时出现空间锚（门/走廊/楼下…）和"从…到"，
        # 否则「从二〇一六年到二〇一九年」这种时间跨度会被抢走（那是 timeline 的活）。
        r"(从[^，。！？]{0,12}?(门口|门|楼|楼梯|电梯|走廊|楼道|街|路|站|码头|房间|棚|"
        r"小区|车厢|车库|电梯口|巷)[^，。！？]{0,12}?到)"
        r"|((经过|路过|穿过|拐进|走出)[^，。！？]{0,10}[，,][^，。！？]{0,10}(再到|又到|回到))")),
    ("flow", re.compile(
        # 流程板只收"操作序列"：至少两个推进连接词，或显式步骤词。
        # 单说"接下来"属于章节过场，不算流程（chapter 规则在它前面）。
        r"(第[一二三四五六七八九]步|步骤一|流程是|顺序是)"
        r"|(先[^。！？]{0,14}?(再|然后|接着))"
        r"|((再|然后|接着)[^。！？]{0,12}?最后)")),
    ("number", re.compile(r"([0-9０-９]|百分之|百分比|%|％|万|亿|千|百|倍|"
                          r"分钟|小时|秒钟|[0-9]+年|[0-9]+月|[0-9]+[日号])")),
    ("compare", re.compile(r"(不是.{0,12}而是|相比|对比|反而|反之|倒过来|"
                           r"一边.{0,10}一边|VS|vs|前者|后者)")),
    ("quote", re.compile(r"([「『“\"].{2,}[」』”\"]|他说|她说|原话|据.{0,6}说|"
                         r"记录(里|中)?写)")),
    ("place", re.compile(r"(现场|房间|门口|楼下|楼上|街道|屋里|走廊|办公室|"
                         r"车里|地下室|仓库|楼道|小区|路口|码头|车站)")),
    ("person", re.compile(r"(.{1,4}(说|问|答|喊|道)[：:，,]|那个人|对方|他自己|她自己)")),
]


# 数字 token 的唯一口径：两个渲染通道都从这里取，别再各写一份正则。
NUM_TOKEN_PATTERN = (
    r"百分之[一二三四五六七八九十百零〇\d]+"
    r"|[0-9]+(?:\.[0-9]+)?\s*(?:%|％|万|亿|倍|分钟|小时|秒|年|月|天)?"
    r"|[一二三四五六七八九十百千两]+(?:多|余|来)?(?:万|亿|倍|分钟|小时|年|月|天|秒|次|成)")
_NUM_TOKENS = re.compile(NUM_TOKEN_PATTERN)


# ── 图板数据提取（三类新板的"命题 → 元素"翻译）──────────────────────────────
# 放在 core 里而不是各自的渲染器里：Pillow 通道和 HTML 通道要同一份拆解口径，
# 各写一份必然漂移（_NUM_TOKENS / _NUM_TOKEN 原来就是两处正则，靠人工对齐）。
def num_tokens(text, max_n=4):
    """按出现顺序取出数字 token（指标板一格一个）。"""
    out = []
    for m in _NUM_TOKENS.findall(str(text or "")):
        s = m.strip()
        if s and s not in out:
            out.append(s)
    return out[:max_n]


def flow_steps(text, max_n=4):
    """「先倒带，再定位，然后放大」→ ['倒带', '定位', '放大']。

    连接词和标点都是分隔符；拆不出 ≥2 步就返回空（渲染器退回整句），
    因为"只有一步的流程"在画面上就是一张空卡片。
    """
    t = str(text or "").strip()
    if not t:
        return []
    t = re.sub(r"[，。；、！？,;!?…\n]", "|", t)
    t = re.sub(r"(然后|接着|之后|最后|随后|再|先把|先|第[一二三四五六七八九]步)", "|", t)
    out = []
    for seg in t.split("|"):
        s = seg.strip(" 　:：-—")
        if len(s) >= 2:
            out.append(s[:14])
    seen, steps = set(), []
    for s in out:
        if s in seen:
            continue
        seen.add(s)
        steps.append(s)
    return steps[:max_n] if len(steps) >= 2 else []


def route_places(text, max_n=4):
    """「从门口到走廊尽头，再到楼下」→ ['门口', '走廊尽头', '楼下']。

    动线板画的是"走过哪几处"，所以只取地点短语；少于 2 处返回空，交给地点板。
    """
    t = str(text or "").strip().rstrip("。！？!? ")
    if not t:
        return []
    parts = re.split(r"[，。；、！？,;!?…\n]", t)
    parts = [p for seg in parts for p in re.split(
        r"(再到|又到|回到|经过|路过|穿过|拐进|走出|从|到|进了|回了)", seg)]
    conn = ("从", "到", "经过", "路过", "穿过", "拐进", "走出", "进了", "回了",
            "再到", "又到", "回到")
    out = []
    for seg in parts:
        if seg in conn:
            continue
        s = seg.strip(" 　，,。；;、：:的")
        if 2 <= len(s) <= 10:
            out.append(s)
    seen, places = set(), []
    for s in out:
        if s in seen:
            continue
        seen.add(s)
        places.append(s)
    return places[:max_n] if len(places) >= 2 else []


def compare_split(text):
    """「不是 A，而是 B」→ (A, B)。抽不出来就给 ("", "")，绝不硬编造。

    对照板真正有用的信息是 A 与 B 的成对反差；只在两边各放一半句子，
    观众才不需要自己在脑子里做"哪个是被否定的那个"的判断。
    """
    t = str(text or "").strip()
    m = re.search(r"不是(.{1,28}?)\s*[，,;；]?\s*而是(.{1,40})", t)
    if m:
        a = m.group(1).strip("，,。；;、 ")
        b = m.group(2).strip("，,。；;、。！？!? ")
        if a and b:
            return a, b
    return "", ""


def split_sentences(text, min_chars=6, max_chars=48):
    """把一稿到底的口播稿切成句级列表。

    规则：
      1. 句末标点（。！？!?…）与换行是硬边界，后随的引号/括号归上一句；
      2. 分号也切（口播里分号等于换气，比逗号重、比句号轻）；
      3. 短于 min_chars 的碎片并入上一句，避免出现"嗯。""对。"这种 1 秒镜；
      4. 长于 max_chars 的句子先在逗号/顿号处二分，仍超长才硬切。
    """
    if not text:
        return []
    raw = str(text).replace("\r\n", "\n").replace("\r", "\n")
    # 段首序号、项目符号对句子切分没有意义，先削掉行首标记
    raw = re.sub(r"(?m)^\s*(?:[-*•·]|\d+[.、)]|[（(]\d+[）)])\s*", "", raw)

    parts, buf = [], []
    chars = list(raw)
    i = 0
    n = len(chars)
    while i < n:
        ch = chars[i]
        buf.append(ch)
        if ch in _END_PUNCT or ch == "\n" or ch == "；" or ch == ";":
            # 吸收紧随其后的收尾标点与右引号：他说：「走。」← 整句算一句
            j = i + 1
            while j < n and (chars[j] in _END_PUNCT or chars[j] in _CLOSERS):
                buf.append(chars[j])
                j += 1
            seg = "".join(buf).strip()
            if seg:
                parts.append(seg)
            buf = []
            i = j
            continue
        i += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)

    # 合并碎句（保序，不丢字）
    merged = []
    for seg in parts:
        if merged and _plain_len(seg) < min_chars:
            merged[-1] = merged[-1] + seg
        else:
            merged.append(seg)

    # 拆分超长句
    out = []
    for seg in merged:
        out.extend(_split_long(seg, max_chars))
    return [s for s in (x.strip() for x in out) if s]


def _plain_len(s):
    """去掉标点与空白后的字数——用于判断"这句话值不值得单独一镜"。"""
    return len(re.sub(r"[\s" + re.escape(_END_PUNCT + _SOFT_PUNCT + _CLOSERS) + r"「『“\"]", "", s))


def _split_long(seg, max_chars):
    if _plain_len(seg) <= max_chars:
        return [seg]
    # 优先在软标点处切，取最靠近中点的那个，避免切出"的。/但是"
    best = -1
    mid = len(seg) / 2.0
    for k, ch in enumerate(seg):
        if ch in _SOFT_PUNCT:
            if best < 0 or abs(k - mid) < abs(best - mid):
                best = k
    if best >= 4 and len(seg) - best >= 4:
        left, right = seg[:best + 1], seg[best + 1:]
        return _split_long(left, max_chars) + _split_long(right, max_chars)
    # 没有可用软标点：按中点硬切（口播稿通常是长定语，硬切还能忍）
    cut = int(mid)
    return _split_long(seg[:cut], max_chars) + _split_long(seg[cut:], max_chars)


def classify_prop(text, index=0):
    """给一句话定"视觉命题"。

    第 1 句永远是钩子——这是 explainer 品类的开场铁律，不交给正则判断。

    数据板之外还有一个"指标组"：一句话里挤了 ≥2 个数时，挑一个放大等于丢掉其余，
    所以升级成 stat-grid（每个数一格）。只在已经命中了 number 的句子上做这个升级，
    别的命题不碰——否则一句普通的叙述里出现"三年""两次"就会被误伤。
    """
    s = (text or "").strip()
    if index == 0:
        return "hook"
    for prop, rx in _RULES:
        if rx.search(s):
            if prop == "number" and len(_NUM_TOKENS.findall(s)) >= 2:
                return "metrics"
            return prop
    return "claim"


def estimate_voice(sentences, voice="zh-CN-YunxiNeural", cps=5.6, gap=0.18,
                   engine="stub-estimate", rate="+0%"):
    """按字速估算句级时间轴（P0 用；P1 换成真 TTS 后本函数仍是兜底）。

    cps 默认 5.6 字/秒 ≈ 中文口播爆款的中位语速；实测值应由 pace_baseline 校准。
    """
    cps = float(cps or 5.6)
    if cps <= 0:
        cps = 5.6
    gap = max(0.0, float(gap or 0.0))
    rows, cursor = [], 0.0
    for i, text in enumerate(sentences):
        chars = _plain_len(text)
        dur = max(0.6, round(chars / cps, 3))
        start = round(cursor, 3)
        end = round(start + dur, 3)
        rows.append({
            "i": i + 1,
            "text": text,
            "chars": chars,
            "file": "",
            "start": start,
            "dur": round(end - start, 3),
            "end": end,
            "gap_before": round(gap, 3) if i else 0.0,
            "silent": False,
        })
        cursor = end + gap
    total = rows[-1]["end"] if rows else 0.0
    return {
        "version": VERSION,
        "engine": engine,
        "voice": voice,
        "rate": rate,
        "cps": cps,
        "gap": gap,
        "total_sec": round(float(total), 3),
        "sentences": rows,
    }


def plan_shots(voice, style="mystery-dossier", ar="16:9",
               min_shot=4.5, max_shot=12.0):
    """按 voice.json 的句子边界编排镜头。

    硬约束（validate_plan 会校验）：
      * 镜头首尾相接，不重叠、不留空洞；
      * 最后一个镜头严格落在 voice.total_sec；
      * 每镜绑一个 board，不允许"随便配张图"。
    """
    sents = (voice or {}).get("sentences") or []
    if not sents:
        return {"version": VERSION, "ar": ar, "style_set": style,
                "min_shot": min_shot, "max_shot": max_shot, "shots": []}

    total = float(voice.get("total_sec") or sents[-1].get("end") or 0.0)
    # 内容不能被"时间轴塌方"吃掉：voice.total_sec 是实拼音轨长度，一旦某句合成
    # 失败而被跳过，它就会短于最后一句的 end。旧实现直接拿 total 收口，结果末镜
    # in=12.279 > out=7.884 → dur 被 max(0.0, …) 夹成 0.0：镜头表里凭空多出一个
    # 0 秒镜、最后一句从片子里消失（实测 run-1797771630）。这里按句子 end 兜底，
    # 宁可尾部留一点空，也不让内容消失。
    last_end = float(sents[-1].get("end") or 0.0)
    if last_end > total + 0.01:
        total = round(last_end, 3)
    props = [classify_prop(s.get("text", ""), i) for i, s in enumerate(sents)]

    # 1) 同 prop 的连续句子先归成一个 run
    runs, cur = [], None
    for idx, prop in enumerate(props):
        if cur and cur["prop"] == prop:
            cur["ids"].append(idx)
        else:
            cur = {"prop": prop, "ids": [idx]}
            runs.append(cur)

    # 2) run 内按时长装箱：一镜不超过 max_shot
    shots = []
    for run in runs:
        ids = run["ids"]
        run_dur = _span(sents, ids)
        n = max(1, int(math.ceil(run_dur / max_shot))) if max_shot > 0 else 1
        # 均分，且不允许出现"半句"——单个句子永远整体属于某一镜
        per = int(math.ceil(len(ids) / float(n)))
        for k in range(0, len(ids), per):
            chunk = ids[k:k + per]
            shots.append({"prop": run["prop"], "ids": chunk})

    # 3) 碎镜合并：同 prop 且不足 min_shot 的相邻两镜并成一个
    merged = []
    for sh in shots:
        if merged and merged[-1]["prop"] == sh["prop"]:
            dur_prev = _span(sents, merged[-1]["ids"])
            dur_cur = _span(sents, sh["ids"])
            if dur_prev < min_shot or dur_cur < min_shot:
                if dur_prev + dur_cur <= max_shot:
                    merged[-1]["ids"] = merged[-1]["ids"] + sh["ids"]
                    continue
        merged.append(dict(sh))

    # 4) 铺时间轴：in = 首句 start，out = 下一镜首句 start（末镜 = total_sec）
    out_shots = []
    for k, sh in enumerate(merged):
        first = sents[sh["ids"][0]]
        nxt = merged[k + 1]["ids"][0] if k + 1 < len(merged) else None
        t_in = round(float(first.get("start") or 0.0), 3)
        t_out = round(float(sents[nxt].get("start") or 0.0), 3) if nxt is not None else round(total, 3)
        out_shots.append({
            "id": "s%04d" % (k + 1),
            "from_sentence": sh["ids"][0] + 1,
            "to_sentence": sh["ids"][-1] + 1,
            "prop": sh["prop"],
            "board": BOARD_OF_PROP.get(sh["prop"], "claim-board"),
            "in": t_in,
            "out": t_out,
            "dur": round(max(0.0, t_out - t_in), 3),
            "effects": _default_effects(sh["prop"], k == 0),
        })

    # 5) 退化镜收口：dur < 0.6s 的镜头并进前一镜（一句话都不许丢），
    #    然后按合并后的句子区间重铺一遍 in/out，末镜重新落到 total。
    degenerate = [sh["id"] for sh in out_shots if float(sh["dur"]) < 0.6]
    if degenerate and len(out_shots) > 1:
        keep = []
        for sh in out_shots:
            if keep and float(sh["dur"]) < 0.6:
                keep[-1]["to_sentence"] = sh["to_sentence"]
                continue
            keep.append(sh)
        for k, sh in enumerate(keep):
            sh["in"] = round(float(sents[sh["from_sentence"] - 1].get("start") or 0.0), 3)
            if k + 1 < len(keep):
                nxt_in = float(sents[keep[k + 1]["from_sentence"] - 1].get("start") or 0.0)
                sh["out"] = round(nxt_in, 3)
            else:
                sh["out"] = round(total, 3)
            sh["dur"] = round(max(0.0, sh["out"] - sh["in"]), 3)
            sh["id"] = "s%04d" % (k + 1)
        out_shots = keep

    return {
        "version": VERSION,
        "ar": ar,
        "style_set": style,
        "min_shot": min_shot,
        "max_shot": max_shot,
        "total_sec": round(total, 3),
        "shots": out_shots,
    }


def headline(text, board=""):
    """把一句口播稿压成图板上的大字（≤ ~14 字），让大字和底部字幕分工：

    * 大字 = 这句的"抓手"（一个短命题），观众一眼扫到；
    * 字幕 = 整句原文，跟着语音走。
    两者不再重复同一串字。

    规则（故意简单、可预测、可单测）：
      * quote 板：有「」就取引号内全文（引语本身就是抓手）；
      * 其余：按标点切分句 → 丢掉 <6 字的碎语（"换句话说""这个数字"这类）→
        取**最短的合格分句**（短 = 信息密度高 = 适合放大）；
      * 都太短就退回原句，绝不返回空串。
    """
    t = str(text or "").strip()
    if not t:
        return ""
    _inner = None
    if board == "quote-card":
        for a, b in (("「", "」"), ("『", "』"), ("“", "”"), ("\"", "\"")):
            i, j = t.find(a), t.rfind(b)
            if i >= 0 and j > i + 1:
                _inner = t[i + 1:j].strip()
                break
        if _inner is None:
            _inner = t.rstrip("。！？.!?")
        # 引文太长就把最长的那一分句抽出来（那句话才是引子的落点），
        # 整段引语交给底部字幕，免得大字和字幕一字不差地重复。
        if len(_inner) > 12:
            _parts = [p.strip("，。、；：！？,;:!?…— ") for p in
                      re.split(r"[，。、；：！？,;:!?…—\n]", _inner)]
            _parts = [p for p in _parts if p]
            if _parts:
                return max(_parts, key=len).rstrip("，。、；：,;:")
        return _inner.rstrip("，。、；：,;:")
    body = t.rstrip("。！？…—、；;,.!? ")
    parts = [p.strip("」』”\"' ") for p in re.split(r"[，。、；：！？,;:!?…—\n]", body)]
    parts = [p for p in parts if p]
    if not parts:
        return body or t.strip()
    ok = [p for p in parts if len(p) >= 6]
    if board == "data-card":
        # 数据卡的大字就是那个数，短语必须把数字留在画面里
        withnum = [p for p in parts if re.search(r"[0-9]|百分之|第.分|倍|成|折", p)]
        if withnum:
            return max(withnum, key=len)
        return max(parts, key=len)
    pick = min(ok, key=len) if ok else max(parts, key=len)
    return pick or body or t.strip()


def caption_no_number(text):
    """数据卡的副行：取不含数字的那一分句，避免副行把巨号数字又念一遍。

    巨号数字已经从整句里提出来了（"百分之四十七"），副行再写"重合度只有百分之四十七"
    就是同一条信息出现三次（数字 + 副行 + 字幕）。副行留"我们对比了三段频谱"这种语境。
    """
    body = str(text or "").strip().rstrip("。！？…—、；;,.!? ")
    parts = [p.strip("」』”\"' ") for p in re.split(r"[，。、；：！？,;:!?…—\n]", body)]
    parts = [p for p in parts if p]
    cand = [p for p in parts
            if len(p) >= 4 and not re.search(r"[0-9]|百分之|第.分|倍|成|折", p)]
    return max(cand, key=len) if cand else ""


def _default_effects(prop, is_first):
    fx = []
    if is_first:
        fx.append("fade-in")
    if prop == "number":
        fx.append("count-up")
    elif prop == "place":
        fx.append("push-in")
    elif prop == "timeline":
        fx.append("rail-draw")
    else:
        fx.append("cut")
    return fx


def _span(sents, ids):
    if not ids:
        return 0.0
    a = float(sents[ids[0]].get("start") or 0.0)
    b = float(sents[ids[-1]].get("end") or a)
    return max(0.0, b - a)


def validate_plan(plan, voice, tol=0.15):
    """返回问题清单（空 = 通过）。这是 check_talk 的断言核心，纯函数可单测。"""
    problems = []
    shots = (plan or {}).get("shots") or []
    sents = (voice or {}).get("sentences") or []
    if not sents:
        return ["voice.json 没有句子"]
    if not shots:
        return ["shot_plan.json 没有镜头"]

    total = float(voice.get("total_sec") or 0.0)
    # 句覆盖率：每个句子都必须落在某个镜头里
    covered = set()
    for sh in shots:
        for i in range(int(sh["from_sentence"]), int(sh["to_sentence"]) + 1):
            covered.add(i)
    missing = [i for i in range(1, len(sents) + 1) if i not in covered]
    if missing:
        problems.append("句覆盖率不足：缺第 %s 句" % ",".join(str(x) for x in missing[:10]))

    # 首尾相接
    cursor = 0.0
    for sh in shots:
        if abs(float(sh["in"]) - cursor) > 0.001:
            problems.append("镜头 %s 与前镜不相接（应有 in=%.3f，实为 %.3f）"
                            % (sh["id"], cursor, float(sh["in"])))
        if float(sh["out"]) <= float(sh["in"]):
            problems.append("镜头 %s 时长非正" % sh["id"])
        cursor = float(sh["out"])
    if abs(cursor - total) > tol:
        problems.append("总时长偏差 %.3fs（镜头 %.3f / 音轨 %.3f）" % (cursor - total, cursor, total))

    # 碎镜告警（不阻断，但会拖垮观感）
    tiny = [sh["id"] for sh in shots if float(sh["dur"]) < 1.2]
    if tiny:
        problems.append("过短镜头（<1.2s）：%s" % ",".join(tiny[:8]))

    # 每镜必须绑板
    for sh in shots:
        if not sh.get("board"):
            problems.append("镜头 %s 未绑定图板" % sh["id"])
    return problems


def pace_from_baseline(baseline, default_cps=5.6, default_min=4.5, default_max=12.0):
    """把 reverse 支路产出的 pace_baseline.json 折成 talk 的四个参数。

    取值顺序（R2 落地后新增 advice，优先用它）：
      1. `advice.min_shot` / `advice.max_shot` —— R2 已按 p10/p90 夹取过（3–6 / 8–14），
         是"该用什么"的结论，比拿 avg 乘系数稳；
      2. 没有 advice 的老基线 —— 退回 `avg_shot_sec * 0.8 / * 2.6` 的经验系数；
      3. 都没有 —— 用调用方给的默认值。

    `rate` 只在基线语速真的量到字幕时给出（`talk_rate_source == 'baseline'`），
    否则返回 None，让 T2 用表单里的值。
    """
    out = {"cps": default_cps, "min_shot": default_min, "max_shot": default_max,
           "rate": None, "pace_source": "default", "rate_source": "default"}
    if not isinstance(baseline, dict):
        return out
    cps = baseline.get("speech_rate_cps")
    if cps:
        try:
            cps = float(cps)
            if 2.0 <= cps <= 12.0:
                out["cps"] = cps
        except (TypeError, ValueError):
            pass

    adv = baseline.get("advice") if isinstance(baseline.get("advice"), dict) else {}

    def _f(v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        return v if v == v else None      # 挡 NaN

    mn, mx = _f(adv.get("min_shot")), _f(adv.get("max_shot"))
    if mn and mx and 1.5 <= mn <= 12.0 and 1.5 < mx <= 30.0 and mx - mn >= 1.0:
        out["min_shot"] = round(mn, 2)
        out["max_shot"] = round(mx, 2)
        out["pace_source"] = "advice"
    else:
        avg = _f(baseline.get("avg_shot_sec"))
        if avg and 1.0 <= avg <= 20.0:
            out["min_shot"] = max(2.0, round(avg * 0.8, 2))
            out["max_shot"] = max(out["min_shot"] + 2.0, round(avg * 2.6, 2))
            out["pace_source"] = "avg"

    rate = str(adv.get("talk_rate") or "").strip()
    if (adv.get("talk_rate_source") == "baseline" and len(rate) >= 2 and rate[-1] == "%"
            and rate[0] in "+-" and rate[1:-1].isdigit()):
        out["rate"] = rate
        out["rate_source"] = "baseline"
    return out
