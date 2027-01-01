#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""codev_draft：把「一句大白话」起草成一份**合法剪辑表**（P123）。

为什么要有这一层
----------------
C1–C6 六步一直要求人自己写 `{"shots":[{"type":...}]}`。写表这件事对熟悉的人是
几十秒，对不熟悉的人是半小时起步——而这恰好是 Fotor 那类工具最省事的一环。P111
当时否掉的是"一句话直出整片"（那会把门去掉）；这里只做**起草**：出草稿、人改字、
照旧过门、照旧逐镜可查。门一步没少。

三条边界
--------
1. **不落库、不建任务**：本模块只在内存里拼 prompt、解析、归一，调用方拿到 JSON
   自己决定要不要用。起草失败不影响任何既有能力。
2. **管线仍零网络**：C1–C6 一步都没变。这一层是"提交前"的可选辅助，LLM 不在时
   直接回错误，退回手写表。
3. **机器起草的自动修正必须留痕**：LLM 常把柱子值写成 65（要 0–1）、把镜数写超、
   把总时长写飘。这里会修，但每修一次往 `notes` 里记一条，页面照原样显示——
   静默改数是 P100 明确否过的做法。
"""
from __future__ import annotations

import json
import re

import codev_plan

# 起草的时间预算：太短装不下一个观点，太长一条短片变成长视频。
SEC_MIN = codev_plan.TOTAL_MIN          # 15
SEC_MAX = codev_plan.TOTAL_MAX          # 60
SEC_DEF = 25
SHOTS_DEF = 8
SHOTS_MIN = 3
SHOTS_MAX = 12
TOPIC_MAX = 200
BRIEF_MAX = 800
# 改稿模式（P124）：上一版草稿塞进 prompt 的字符上限、以及"要改什么"那一句的上限。
# 4000 字够装 12 镜的紧凑 JSON（约 1.6k 字）还留余量；一句改动要求 200 字足够。
PREV_MAX = 4000
TWEAK_MAX = 200
# 改稿兜底（P125）：模型没报 touched 时，按"内容有没有变"比对出它动过哪几镜。
# 动过的镜超过这个比例，就不当"改了几镜"看，而是"它把整张表重写了一遍"。
TWEAK_DIFF_MAX = 0.6

# 起草阶段就夹死上下限（别等 build 拒表再说"第几镜越界"）：
# 模型不知道 SHOT_MAX=12，但它知道"一个镜头别超过 12 秒"这句话。
DUR_MIN = codev_plan.SHOT_MIN
DUR_MAX = codev_plan.SHOT_MAX

# 各类型的建议时长（只用于"模型没给 dur 时"补一个合理的数）
DUR_HINT = {"title": 3.0, "kpi": 4.0, "bars": 4.5, "line": 4.5, "steps": 4.0, "quote": 3.5}

_SCHEMA = """\
每镜是一个对象，`type` 只能是这六种之一，字段如下（超长会被截断，请自己控制在长度内）：
- title：{"type":"title","dur":3,"title":"主标题≤26字","kicker":"眉题≤22字","sub":"副标题≤42字"}
- kpi：  {"type":"kpi","dur":4,"num":7.5,"label":"指标名≤18字","unit":"小时","cap":"注解≤48字"}
- bars： {"type":"bars","dur":4.5,"title":"小标题≤32字","items":[{"k":"项名≤14字","v":0.9}]}
         items 要 2–8 条；v 是**0 到 1 的占比**（90% 写成 0.9，不要写 90）
- line： {"type":"line","dur":4.5,"title":"小标题≤32字","points":[6,7.5,9],"labels":["6h","7.5h","9h"]}
         points 要 2–12 个真实数值（程序会自己归一，不用你换算成 0–1）
- steps：{"type":"steps","dur":4,"title":"小标题≤32字","items":["第一步≤16字","第二步≤16字"]}
         items 要 2–5 条
- quote：{"type":"quote","dur":3.5,"text":"一句引用≤60字","by":"出处≤16字"}
每个镜头都可以带 "trans"：`dissolve`（默认）/ `cut` / `wipe`。
"""

_RULES = """\
硬约束（不满足会被程序拒掉）：
1. 输出**只有 JSON**，不要解释、不要客套，不要 markdown 代码围栏。形如 {"title":"...","shots":[...]}；
2. 总时长 {sec} 秒左右，各镜 dur 之和要接近它（{secmin}–{secmax} 秒之间都算合法）；
3. 每个镜头 dur 在 {dmin}–{dmax} 秒之间，一共 {shots} 个镜头左右（{smin}–{smax} 个都行）；
4. 每个镜头只讲一件事，字要少：屏幕上的字是给人扫一眼的，不是给人读的；
5. 数字必须真实存在且自洽，别编一个看起来像的数字；
6. 第一镜用 title 起势，最后一镜用 title 或 quote 收尾；
7. 旁白会念屏幕上的字，所以每镜的字要能念通顺。
"""


def _clip(s, n):
    s = re.sub(r"\s+", " ", str(s or "")).strip()
    return s if len(s) <= n else s[:n - 1] + "…"


def norm_seconds(v):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return SEC_DEF
    if x != x:                    # nan
        return SEC_DEF
    return max(SEC_MIN, min(SEC_MAX, round(x, 1)))


def norm_shots(v):
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return SHOTS_DEF
    return max(SHOTS_MIN, min(SHOTS_MAX, n))


def build_prompt(topic, brief="", seconds=SEC_DEF, shots=SHOTS_DEF, style=None, ar="9:16",
                 prev=None, tweak="", pin=None):
    """拼一份"只要 JSON"的 prompt。纯函数，便于单测逐字比对关键约束在不在。

    `prev` + `tweak`（P124）：改稿模式。把上一版草稿整份塞进去，只让它按一句话改。
    为什么不让它重新发散：同一个主题再起一回，它会把"已经确认过的那几镜"换掉，
    人越改越远。改稿模式下明确写"没被点名的镜头一个字都别动"。

    `pin`（P126）：人自己在页面上点了「只改这镜」，镜号是确定的。这时把话说到最死——
    "只许动第 X 镜，别的一律不许碰"，并且不再要求模型自报 touched（清单由人给，
    程序按它过滤，模型报什么都不作数）。
    """
    topic = _clip(topic, TOPIC_MAX)
    brief = _clip(brief, BRIEF_MAX)
    sec = norm_seconds(seconds)
    n = norm_shots(shots)
    style = codev_plan.style_of(style)
    ar = str(ar or "9:16")
    _pin = []
    for x in (pin if isinstance(pin, list) else []):
        try:
            v = int(str(x).strip())
        except (TypeError, ValueError):
            continue
        if v >= 1 and v not in _pin:
            _pin.append(v)
    head = ("你是短视频的分镜编剧。把下面这个主题写成一条「代码视频」的剪辑表。\n"
            "这种片子不是实拍：画面全部由程序画出来，只有六种镜头可用"
            "（标题 / 大数字 / 横向条形对比 / 折线 / 步骤 / 引用）。\n")
    body = "主题：%s\n" % topic
    if brief:
        body += "要点（照这个讲，别自己加料）：%s\n" % brief
    rev = ""
    if isinstance(prev, dict) and prev.get("shots") and str(tweak or "").strip():
        rev = ("\n这是上一版草稿（已经过校验器，能直接跑）：\n%s\n"
               "这次只按下面这一句改：%s\n"
               "没被点名的镜头一个字都别动；改完仍是同一个 JSON 形状，镜数尽量不变。\n"
               % (_clip(json.dumps(prev, ensure_ascii=False, separators=(",", ":")),
                        PREV_MAX), _clip(tweak, TWEAK_MAX)))
        if _pin:
            rev += ("（这次是**定点改**：只允许动第 %s 镜，其余镜会被程序按上一版整镜还原，"
                    "写了也白写——别浪费篇幅去重写它们。）\n"
                    % "、".join(str(x) for x in _pin))
        else:
            rev += ("另外在 JSON 顶层加一个 \"touched\"：把你**实际动过**的镜号（从 1 数）列出来，"
                    "一镜没动就写空数组。程序会按这个清单把没被点名的镜整镜还原。\n")
    rules = _RULES
    # 不用 str.format：模板里全是 JSON 的字面花括号（{"type":...}），format 会把它们
    # 当占位符。这里只替换我们自己的几个 token，别的括号原样留着。
    for k, v in (("sec", int(sec)), ("secmin", int(SEC_MIN)), ("secmax", int(SEC_MAX)),
                 ("dmin", int(DUR_MIN)), ("dmax", int(DUR_MAX)),
                 ("shots", n), ("smin", SHOTS_MIN), ("smax", SHOTS_MAX)):
        rules = rules.replace("{%s}" % k, str(v))
    tail = "画幅 %s，配色 %s。\n\n%s\n%s" % (ar, style, _SCHEMA, rules)
    return head + "\n" + body + rev + "\n" + tail


def extract_json(text):
    """从模型输出里抠出第一个完整的 JSON 对象。

    三件事按顺序试：去围栏 → 扫描括号配对（跳过字符串里的括号）→ 直接 loads。
    返回 (obj, err)；obj 一定是 dict，否则 obj=None 并给一句人话错因。
    """
    s = str(text or "")
    if not s.strip():
        return None, "模型没有返回内容"
    # 1) 去 ```json ... ``` 围栏
    m = re.search(r"```(?:json)?\s*(.+?)```", s, re.S | re.I)
    if m:
        s = m.group(1)
    # 2) 括号配对扫描：从第一个 { 起，数花括号，字符串里的不算
    start = s.find("{")
    if start < 0:
        return None, "输出里没有 JSON（找不到左花括号）"
    depth = 0
    in_str = False
    esc = False
    end = -1
    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                end = i + 1
                break
    if end < 0:
        return None, "JSON 没闭合（右花括号缺失或被截断）"
    frag = s[start:end]
    # 3) 先用原样；不行再去掉尾逗号这类常见毛病
    for cand in (frag, re.sub(r",\s*([}\]])", r"\1", frag)):
        try:
            obj = json.loads(cand)
        except Exception:
            continue
        if isinstance(obj, dict):
            return obj, ""
        return None, "JSON 顶层不是对象（拿到的是 %s）" % type(obj).__name__
    return None, "JSON 解析失败（可能被截断或有语法错）"


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def coerce(doc, seconds=SEC_DEF, shots_max=SHOTS_MAX, renorm=True):
    """把模型给的草稿揉成能过 C1 的形状。返回 (doc, notes)。

    只做四类修：裁镜数、补 dur/trans、把柱子的百分数换成占比、把总时长按比例
    拉到目标值。**每一类修都写一条 note**，不静默。

    `renorm=False`（P125 改稿专用）：不做最后那步"总时长归一"。原因是归一按比例
    缩放**每一镜**的 dur——而改稿的规矩恰恰是"没被点名的镜一个数都别动"。改稿时
    一旦跑了归一，第 2 镜改长一点，其余四镜就都被缩短，代码看着合规、人看着全变了。
    代价是改稿后的总时长可能和上一版不再相等，所以 `draft()` 会把差额写进回话。
    """
    notes = []
    if not isinstance(doc, dict):
        return None, ["草稿不是对象"]
    out = {"title": _clip(doc.get("title") or "", 40)}
    shots = doc.get("shots")
    if not isinstance(shots, list):
        return None, ["草稿里没有 shots 数组"]
    rows = [x for x in shots if isinstance(x, dict)]
    if len(rows) != len(shots):
        notes.append("丢掉了 %d 个不是对象的镜头" % (len(shots) - len(rows)))
    # 裁镜数：模型爱写 10 条以上。多出来的从尾部砍——尾部通常是"总结"，砍了不伤主线。
    cap = max(SHOTS_MIN, min(int(shots_max or SHOTS_MAX), SHOTS_MAX))
    if len(rows) > cap:
        notes.append("镜头 %d 个超出上限，砍掉末尾 %d 个" % (len(rows), len(rows) - cap))
        rows = rows[:cap]
    fixed = []
    for i, sh in enumerate(rows, 1):
        one = dict(sh)
        typ = str(one.get("type") or "").strip().lower()
        if typ not in codev_plan.SHOT_TYPES:
            notes.append("第 %d 镜类型 %r 不认识，已丢弃" % (i, typ))
            continue
        one["type"] = typ
        d = _num(one.get("dur"))
        if d is None or d <= 0:
            one["dur"] = DUR_HINT.get(typ, 4.0)
            notes.append("第 %d 镜没给时长，按 %s 秒补" % (i, one["dur"]))
        else:
            one["dur"] = max(DUR_MIN, min(DUR_MAX, round(d, 2)))
        if not str(one.get("trans") or "").strip():
            one["trans"] = codev_plan.TRANS_DEFAULT
        # 柱子的百分数：全都在 (1, 100] 之间才认成"写成了百分数"，
        # 只要有一条本来就 ≤1 就不动它（否则会把 0.9 和 90 混在一张表里改坏）。
        if typ == "bars" and isinstance(one.get("items"), list):
            vs = [_num(it.get("v")) for it in one["items"] if isinstance(it, dict)]
            vs = [v for v in vs if v is not None]
            if vs and all(v > 1.0 for v in vs) and all(v <= 100.0 for v in vs):
                one["items"] = [dict(it, v=round(_num(it.get("v")) / 100.0, 4))
                                if isinstance(it, dict) and _num(it.get("v")) is not None else it
                                for it in one["items"]]
                notes.append("第 %d 镜柱子值写成了百分数，已按 ÷100 换成占比" % i)
        fixed.append(one)
    if len(fixed) < SHOTS_MIN:
        return None, notes + ["有效镜头只有 %d 个，少于下限 %d" % (len(fixed), SHOTS_MIN)]
    # 总时长归一到目标：按比例缩放，残差给最后一镜（它最好是收尾镜头，差个零点几秒看不出来）
    target = norm_seconds(seconds)
    total = sum(x["dur"] for x in fixed)
    if renorm and total > 0 and abs(total - target) > 0.05:
        k = target / total
        for x in fixed:
            x["dur"] = max(DUR_MIN, min(DUR_MAX, round(x["dur"] * k, 2)))
        drift = round(target - sum(x["dur"] for x in fixed), 2)
        if abs(drift) >= 0.05:
            last = fixed[-1]
            last["dur"] = max(DUR_MIN, min(DUR_MAX, round(last["dur"] + drift, 2)))
        notes.append("总时长 %.1fs 与目标 %.1fs 不一致，已按比例缩放" % (total, target))
    out["shots"] = fixed
    return out, notes


def _shot_key(sh):
    """比镜头"内容"用的指纹：排除时长与转场。

    为什么排除这两个：模型改稿时爱顺手把 dur 圆一下、把 trans 补一遍，那不是"改内容"；
    把它们算进差异，会让"只改第 2 镜的字"看起来像"动了五镜"。
    """
    if not isinstance(sh, dict):
        return ""
    d = {k: v for k, v in sh.items() if k not in ("dur", "trans", "i", "t0", "t1")}
    return json.dumps(d, ensure_ascii=False, sort_keys=True, default=str)


def apply_tweak(prev, doc, touched=None):
    """改稿过滤（P125）：只认被点名的镜，其余**整镜**回填上一版原值。

    这是 P124 留下的那条"软保证"的收口。P124 只能靠提示词说"没被点名的别动"，
    真机撞到模型照样改别人的时长。这里改成按清单办事：模型自报 `touched`，代码只放行
    这几镜，别的镜连 dur 与 trans 一起还原。

    三条兜底，都不静默：
      * 模型自报的镜号越界/重复/一个都没有 → 按"内容比对"算出它到底动了哪几镜；
      * 比对出来动过的镜超过 `TWEAK_DIFF_MAX` → 判定"整张表被重写"，专门记一条提醒；
      * 镜数比上一版多或少的 → 多的砍掉、少的用上一版补上，都记一条。

    返回 (doc2, notes, info)。info 里有 `touched` / `filled` / `by`，页面照原样显示。
    """
    notes = []
    if not isinstance(prev, dict) or not isinstance(doc, dict):
        return doc, notes, {"touched": [], "filled": [], "by": "none"}
    pshots = [x for x in (prev.get("shots") or []) if isinstance(x, dict)]
    n = len(pshots)
    if not n:
        return doc, notes, {"touched": [], "filled": [], "by": "none"}
    fresh = [x for x in (doc.get("shots") or []) if isinstance(x, dict)]
    # 镜数先对齐：多的砍尾（模型爱加一个"总结"镜），少的补上一版的后几镜。
    if len(fresh) > n:
        notes.append("模型多给了 %d 镜，按上一版的 %d 镜砍掉末尾 %d 个"
                     % (len(fresh), n, len(fresh) - n))
        fresh = fresh[:n]
    elif len(fresh) < n:
        notes.append("模型只给了 %d 镜，后 %d 镜按上一版补齐"
                     % (len(fresh), n - len(fresh)))
        fresh = fresh + [dict(x) for x in pshots[len(fresh):]]

    # 清洗自报清单：1 基、去重、只留落在范围里的。
    t = []
    for x in (touched if isinstance(touched, list) else []):
        try:
            v = int(str(x).strip())
        except (TypeError, ValueError):
            continue
        if 1 <= v <= n and v not in t:
            t.append(v)
    t.sort()
    by = "model"
    if not t:
        # 没报清单（老模型 / 漏写）：按内容差异算。dur 与 trans 不算差异。
        t = [i + 1 for i in range(n) if _shot_key(fresh[i]) != _shot_key(pshots[i])]
        by = "diff" if t else "none"
        if t:
            notes.append("模型没报改哪几镜，按内容比对认了第 %s 镜"
                         % "、".join(str(x) for x in t))
        if len(t) > max(1, int(n * TWEAK_DIFF_MAX)):
            notes.append("模型几乎重写了整张表（%d/%d 镜的内容都变了）——这一稿建议别用，"
                         "要么再说清一点，要么重新起草" % (len(t), n))

    out_shots = []
    filled = []
    for i in range(n):
        if (i + 1) in t:
            out_shots.append(dict(fresh[i]))
        else:
            out_shots.append(dict(pshots[i]))
            # 只把"模型确实动过、又被我们按回去"的镜记下来：没动过的镜回填是无声的。
            if _shot_key(fresh[i]) != _shot_key(pshots[i]):
                filled.append(i + 1)
    if filled:
        notes.append("另有 %d 镜（第 %s 镜）模型动过、已按上一版回填"
                     % (len(filled), "、".join(str(x) for x in filled)))
    doc2 = dict(doc)
    doc2.pop("touched", None)
    doc2["shots"] = out_shots
    return doc2, notes, {"touched": t, "filled": filled, "by": by}


def check(doc, ar="9:16", fps=None, style=None):
    """用真正的 C1 校验器过一遍，返回 (edit, problems)。

    起草层不自己判"这表能不能跑"，一律交给 `codev_plan.build`——两套判据必然会
    漂，而 C1 才是唯一权威。
    """
    kw = {"ar": ar or "9:16", "style": style}
    if fps:
        kw["fps"] = fps
    try:
        edit = codev_plan.build(json.dumps(doc, ensure_ascii=False), **kw)
        return edit, []
    except codev_plan.EditError as e:
        return None, list(getattr(e, "problems", []) or [str(e)])
    except Exception as e:                     # noqa: BLE001 - 起草层不该因意外崩
        return None, ["校验时出错：%s" % str(e)[:160]]


_RETRY_HINT = ("\n\n【上一次的输出不能直接用】%s\n"
               "这次请**只输出一个 JSON 对象**：不要任何解释、不要 markdown 代码围栏、"
               "不要前后缀，字段严格按上面的格式，长度控制在预算内（宁可少一镜，也别写到一半断掉）。")


def draft(topic, chat, brief="", seconds=SEC_DEF, shots=SHOTS_DEF, style=None,
          ar="9:16", fps=None, tries=2, prev=None, tweak="", pin=None):
    """起草一次。`chat(prompt) -> str` 由调用方注入（便于单测塞假模型）。

    返回 dict：`ok` / `edit`（过完 C1 的表）/ `doc`（归一后的原始表）/ `problems` /
    `notes`（机器改了什么）/ `prompt_chars` / `raw_chars` / `tries`（用了几次）。

    `tries>1` 的理由是真机撞出来的：模型偶尔会先写一段"好的，我来分析……"再给 JSON，
    或者写到一半被输出预算截断。一次就放弃，等于把"模型今天话多"变成"这支路不能用"。
    重试只改一句约束（只输出 JSON），不重新发散主题——第二次出来的还是同一件事。

    `pin`（P126）：「只改这镜」这条路上，被点名的镜号由**人**给，不由模型报。
    这样模型就算多改了别的镜，也会被 apply_tweak 按这份清单整镜还原——省掉
    "模型猜自己改了哪几镜"这一步，改稿结果从"大概率只改一镜"变成"一定只改这几镜"。
    """
    topic = _clip(topic, TOPIC_MAX)
    if not topic:
        return {"ok": False, "edit": None, "doc": None, "problems": ["主题是空的"],
                "notes": [], "prompt_chars": 0, "raw_chars": 0, "tries": 0}
    _tw = _clip(tweak, TWEAK_MAX) if isinstance(prev, dict) and prev.get("shots") else ""
    # 人点的镜号：只在改稿模式下有意义；越界的直接丢掉（宁可退回"按模型自报"，
    # 也不要拿一个不存在的镜号把整张表按回上一版）
    _pin = []
    if _tw:
        _np = len((prev or {}).get("shots") or [])
        for x in (pin if isinstance(pin, list) else []):
            try:
                v = int(str(x).strip())
            except (TypeError, ValueError):
                continue
            if 1 <= v <= _np and v not in _pin:
                _pin.append(v)
        _pin.sort()
    # 改稿不动节奏（P124 真机撞出来的）：页面上的秒数/镜数还是上次那份表单值
    # （常常是 25 秒 / 8 镜），而上一版稿子是 15 秒 / 5 镜。若照表单归一，
    # 每一镜的 dur 都会被按比例缩放一遍——那就不是"只改被点名的那几镜"了。
    # 所以改稿时以**上一版的实际节奏**为准；人真想改时长，就先起草一次新的。
    _keep = {}
    if _tw:
        try:
            _pt = sum(float(s.get("dur") or 0) for s in (prev.get("shots") or []))
        except (TypeError, ValueError):
            _pt = 0.0
        if _pt > 0 and abs(_pt - norm_seconds(seconds)) > 0.05:
            _keep["sec"] = (norm_seconds(seconds), round(_pt, 2))
            seconds = round(_pt, 2)
        _nprev = len(prev.get("shots") or [])
        if _nprev and _nprev != norm_shots(shots):
            _keep["shots"] = (norm_shots(shots), _nprev)
            shots = _nprev
    base = build_prompt(topic, brief=brief, seconds=seconds, shots=shots,
                        style=style, ar=ar, prev=prev, tweak=_tw, pin=_pin or None)
    problems = []
    raw_chars = 0
    for k in range(max(1, int(tries))):
        prompt = base if k == 0 else (base + _RETRY_HINT % (problems[0] if problems else "格式不对"))
        text = chat(prompt)
        raw_chars = len(str(text or ""))
        doc, err = extract_json(text)
        if doc is None:
            problems = [err]
            continue
        doc2, notes = coerce(doc, seconds=seconds, shots_max=shots, renorm=not _tw)
        if doc2 is None:
            problems = notes
            continue
        # 改稿过滤（P125）：只放行模型自报的那几镜，其余整镜回填上一版。
        # 放在 coerce 之后、check 之前——check 要验的是"最终这张表"。
        info = {"touched": [], "filled": [], "by": "none"}
        if _tw:
            # touched 要从**模型原始输出**里取：coerce 只留 title 与 shots，别的键会丢。
            # 人点了「只改这镜」时，清单以人为准（pin），模型报什么都不作数。
            doc2, tw_notes, info = apply_tweak(prev, doc2,
                                               touched=(_pin if _pin else doc.get("touched")))
            if _pin:
                info["by"] = "pin"
            notes = list(notes or []) + list(tw_notes or [])
            # 过滤后总时长可能与上一版不同（被点名那镜改长了）。不归一、也不掩饰：
            # 直接算出来交给回话，人一眼看到"这几秒是哪来的"。
            try:
                _now = round(sum(float(s.get("dur") or 0) for s in (doc2.get("shots") or [])), 2)
            except (TypeError, ValueError):
                _now = 0.0
            info["total_after"] = _now
        edit, probs = check(doc2, ar=ar, fps=fps, style=style)
        if probs:
            problems = probs
            continue
        notes = list(notes or [])
        if _keep:
            _bits = []
            if "sec" in _keep:
                _bits.append("总时长按上一版的 %.1f 秒（表单里是 %d）" % (_keep["sec"][1], _keep["sec"][0]))
            if "shots" in _keep:
                _bits.append("镜数按上一版的 %d（表单里是 %d）" % (_keep["shots"][1], _keep["shots"][0]))
            notes.insert(0, "改稿没动节奏：" + "；".join(_bits))
        return {"ok": True, "edit": edit, "doc": doc2, "problems": [], "notes": notes,
                "prompt_chars": len(prompt), "raw_chars": raw_chars, "tries": k + 1,
                "tweak": bool(_tw), "touched": info.get("touched") or [],
                "filled": info.get("filled") or [], "tweak_by": info.get("by") or "none",
                "pin": _pin, "total_after": info.get("total_after")}
    return {"ok": False, "edit": None, "doc": None, "problems": problems, "notes": [],
            "prompt_chars": len(base), "raw_chars": raw_chars,
            "tries": max(1, int(tries)), "tweak": bool(_tw)}
