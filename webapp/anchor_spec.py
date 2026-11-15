# -*- coding: utf-8 -*-
"""anchor_spec.py —— 角色「锚点串」的确定性规范与自愈（文章 P0）。

【要解决的问题】
同一角色在第 3 镜和第 9 镜换脸，根因不是描述不够细，而是没有「唯一来源」。
文章的做法：40–80 字、四槽位（年龄体型 / 三处面部特征 / 发型 / 服装标志物），
全片只写一次，任何镜头原样复制；面部特征恰好三处，且避开
「浓眉 / 大眼 / 高鼻 / 瓜子脸」这四个训练数据里的高频无效词。

【本项目的中英文冲突怎么解】
character-refs 的 `*.en` 字段是**出图提示词**（出图模型吃英文最稳），
`*.text` 是给人看的中文。锚点串是中文自然语言，若把它塞进出图提示词，
就会和英文外貌字段形成两段互相打架的描述（注意力被摊薄、脸反而更飘）。
所以这里定的边界是：

    · 锚点串 = 中文权威身份文本，存 intake.anchor / asset.json 顶层 anchor；
      **不注入任何出图提示词**，英文 en 字段一个字不动；
    · 锚点三处面部特征作为「重点比对线索」注入 ⑩ 漂移检测（VLM 提示词本来就是中文）；
    · anchorSlots 是结构化的唯一来源，anchor 字符串由它确定性生成，
      检查/修复都不靠 NLP 猜语义，纯函数、幂等、可单测。

【新增门必须带修复端】
check_anchor() 只诊断；repair_anchor() 是确定性修复端：从 intake 的中文 text 字段
拆槽位、补三处特征、替换高频无效词、把长度收敛到 40–80 字、重建不一致的 anchor。
⑥ 生成链在写 intake 之前调用一次，旧 run 不追溯修改。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ANCHOR_MIN = 40
ANCHOR_MAX = 80
FACE_FEATURE_N = 3
ANCHOR_VERSION = 1
SLOT_KEYS = ("ageBuild", "face", "hair", "outfitMark")

# 四个「写等于没写」的高频词 → 更具体的等价写法（确定性替换，不新造外貌）
BANNED_FACE_WORDS = {
    "浓眉": "眉尾略散",
    "大眼": "眼形偏长",
    "高鼻": "鼻梁偏直",
    "瓜子脸": "下颌线偏窄",
}

# 兜底特征：只用在「中文 face.text 不足三处」时，全部是中性且可画的描述，
# 不引入疤/痣/不对称这类会改变定妆照的新外貌（那属于人工设定的权限）。
FALLBACK_FACE = ("眉骨略高", "眼尾略下垂", "下颌线偏方")

# 补字用的「一致性约束」，不是新外貌；即使复制进任何镜头也不改脸
PAD_TEXTS = (
    "以上外观字段全片固定不变",
    "换机位只改出场点名不改人物段",
    "发型与服装标志物沿用定妆照",
    "三处面部特征逐镜原样复制不得改写",
)

_CJK = re.compile(r"[\u4e00-\u9fff]")
_SEP = re.compile(r"[，,、；;。：:！!？?\n\r\t]+")
_WORD = re.compile(r"[\u4e00-\u9fff]|[A-Za-z0-9]+")


def anchor_len(s):
    """「字数」口径：汉字逐字 + 连续英数串算 1，标点空白不算。"""
    return len(_WORD.findall(str(s or "")))


def _text(field):
    """取字段里给人看的中文 text；字段可能是 dict / str / None。"""
    if isinstance(field, dict):
        return str(field.get("text") or field.get("zh") or "").strip()
    if isinstance(field, str):
        return field.strip()
    return ""


def _clauses(s, limit=4, width=18):
    """把一段中文拆成短句，去掉空项并限长；纯确定性、不猜语义。"""
    out = []
    for raw in _SEP.split(str(s or "")):
        t = re.sub(r"[\s\u3000]+", "", raw).strip("（）()[]【】 　")
        if not t:
            continue
        out.append(t[:width])
        if len(out) >= limit:
            break
    return out


def _clean_face(s):
    """替换高频无效词；不去重、不改其它内容。"""
    t = str(s or "").strip()
    for bad, good in BANNED_FACE_WORDS.items():
        t = t.replace(bad, good)
    return t


def _field_clauses(intake, key, limit=4, width=18):
    return _clauses(_text((intake or {}).get(key)), limit, width)


def derive_slots(intake, name=""):
    """从 intake 的中文 text 字段确定性拆出四槽位。

    绝不虚构新外貌：缺信息时用「与定妆照一致」这类约束句占位，
    由人工在 config/cast-intakes/<角色>.json 里补精确描述。
    """
    x = intake if isinstance(intake, dict) else {}
    ident = x.get("identity") if isinstance(x.get("identity"), dict) else {}

    # ── 槽 1 年龄体型 ────────────────────────────────
    ab = _field_clauses(x, "identity", 2, 16) + _field_clauses(x, "build", 1, 12)
    if not ab:
        age = ident.get("age")
        try:
            age = int(age)
        except (TypeError, ValueError):
            age = 0
        gender = "女性" if str(ident.get("gender") or "").lower() == "female" else "男性"
        ab = [f"{age}岁{gender}" if 1 <= age <= 110 else f"成年{gender}", "身形匀称"]
    age_build = "，".join(dict.fromkeys(ab))[:26]

    # ── 槽 2 恰好三处面部特征 ────────────────────────
    face = []
    for c in _field_clauses(x, "face", 6, 12):
        c = _clean_face(c)
        if c and c not in face:
            face.append(c)
    for c in FALLBACK_FACE:
        if len(face) >= FACE_FEATURE_N:
            break
        if c not in face:
            face.append(c)
    face = face[:FACE_FEATURE_N]

    # ── 槽 3 发型 ───────────────────────────────────
    hair_c = _field_clauses(x, "hair", 2, 12)
    hair = "，".join(hair_c)[:18] if hair_c else "发型与定妆照一致"

    # ── 槽 4 服装标志物 ──────────────────────────────
    outfit = x.get("outfit") if isinstance(x.get("outfit"), dict) else {}
    marks = _clauses(_text(outfit.get("top")), 1, 16)
    det = outfit.get("details")
    if isinstance(det, list):
        for d in det[:2]:
            marks += _clauses(_text(d), 1, 14)
    elif isinstance(det, dict):
        for k in list(det)[:2]:
            marks += _clauses(_text(det.get(k)), 1, 14)
    if not marks:
        marks = _clauses(_text(outfit.get("bottom")), 1, 16)
    outfit_mark = "，".join(dict.fromkeys(marks))[:30] if marks else "服装形制与配色沿用定妆照"

    return {"ageBuild": age_build, "face": face, "hair": hair, "outfitMark": outfit_mark}


def build_anchor(slots):
    """四槽位 → 40–80 字中文锚点串；纯函数，同一 slots 永远同一输出。"""
    s = slots if isinstance(slots, dict) else {}
    ab = str(s.get("ageBuild") or "").strip()
    face = [str(f).strip() for f in (s.get("face") or []) if str(f).strip()][:FACE_FEATURE_N]
    hair = str(s.get("hair") or "").strip()
    om = str(s.get("outfitMark") or "").strip()
    parts = [p for p in (ab, *face, hair, om) if p]
    out = "，".join(parts)

    # 补到下限：追加「一致性约束」，不添新外貌
    for pad in PAD_TEXTS:
        if anchor_len(out) >= ANCHOR_MIN:
            break
        out += "，" + pad
    if anchor_len(out) < ANCHOR_MIN:
        out += "，全片任何镜头不得重描或改写该角色外观"

    # 压到上限：优先在逗号处断，绝不产生半截词
    if anchor_len(out) > ANCHOR_MAX:
        kept = []
        n = 0
        for p in out.split("，"):
            w = anchor_len(p)
            if n + w > ANCHOR_MAX and kept:
                break
            kept.append(p)
            n += w
        out = "，".join(kept)
        if anchor_len(out) > ANCHOR_MAX:
            out = "".join(_WORD.findall(out))[:ANCHOR_MAX]
    return out


def check_anchor(slots, anchor):
    """只诊断，返回 [{code, detail}]；空列表 = 合格。"""
    problems = []
    s = slots if isinstance(slots, dict) else {}
    a = str(anchor or "").strip()
    if not a:
        problems.append({"code": "missing-anchor", "detail": "缺 anchor 锚点串"})
    n = anchor_len(a)
    if a and not (ANCHOR_MIN <= n <= ANCHOR_MAX):
        problems.append({"code": "length", "detail": f"锚点串 {n} 字，要求 {ANCHOR_MIN}–{ANCHOR_MAX} 字"})
    for k in SLOT_KEYS:
        v = s.get(k)
        if not v:
            problems.append({"code": "slot-empty", "detail": f"四槽位缺 {k}"})
    face = [str(f).strip() for f in (s.get("face") or []) if str(f).strip()]
    if len(face) != FACE_FEATURE_N:
        problems.append({"code": "face-count", "detail": f"面部特征 {len(face)} 处，要求恰好 {FACE_FEATURE_N} 处"})
    if len(set(face)) != len(face):
        problems.append({"code": "face-duplicate", "detail": "三处面部特征有重复"})
    blob = " ".join([str(s.get(k) or "") for k in SLOT_KEYS] + [a])
    hit = [w for w in BANNED_FACE_WORDS if w in blob]
    if hit:
        problems.append({"code": "banned-word", "detail": "出现高频无效词：" + "、".join(hit)})
    if a and face and a != build_anchor(s):
        problems.append({"code": "anchor-mismatch", "detail": "anchor 与 anchorSlots 生成结果不一致"})
    return problems


def anchor_problems(intake, name=""):
    """对一份 intake 做完整诊断（slots + anchor 一起查）。"""
    x = intake if isinstance(intake, dict) else {}
    return check_anchor(x.get("anchorSlots"), x.get("anchor"))


def repair_anchor(intake, name=""):
    """确定性修复端：补齐 slots / 替换无效词 / 收敛长度 / 重建 anchor。

    幂等：第二次跑 changes 为空。只写 anchorSlots / anchor / anchorVersion 三个新字段，
    English `en` 字段与既有服装/外貌字段一个字不动（出图零扰动）。
    """
    if not isinstance(intake, dict):
        raise ValueError("intake 必须是 dict")
    changes = []
    slots = intake.get("anchorSlots")
    if not isinstance(slots, dict):
        slots = derive_slots(intake, name)
        changes.append("从中文 text 字段建四槽位")
    else:
        slots = dict(slots)
    # 槽位补齐（缺失项只从设定里取，不虚构）
    base = derive_slots(intake, name)
    for k in SLOT_KEYS:
        if not slots.get(k) and base.get(k):
            slots[k] = base[k]
            changes.append(f"补槽位 {k}")
    face = [_clean_face(str(f).strip()) for f in (slots.get("face") or []) if str(f).strip()]
    face = list(dict.fromkeys(face))
    for bad, good in BANNED_FACE_WORDS.items():
        if any(bad in f for f in face):
            changes.append(f"高频无效词「{bad}」→「{good}」")
    for f in FALLBACK_FACE:
        if len(face) >= FACE_FEATURE_N:
            break
        if f not in face:
            face.append(f)
            changes.append(f"面部特征补足 {len(face)}/{FACE_FEATURE_N}")
    slots["face"] = face[:FACE_FEATURE_N]
    # 其它槽位里的无效词同样替换
    for k in ("ageBuild", "hair", "outfitMark"):
        v = str(slots.get(k) or "")
        for bad, good in BANNED_FACE_WORDS.items():
            if bad in v:
                v = v.replace(bad, good)
                changes.append(f"{k} 去高频无效词「{bad}」")
        slots[k] = v
    slots = {k: slots.get(k) for k in SLOT_KEYS}

    want = build_anchor(slots)
    if intake.get("anchor") != want:
        changes.append(f"重建 anchor（{anchor_len(want)} 字，四槽位 / 三处面部特征）")
    if intake.get("anchorSlots") != slots:
        changes.append("规范 anchorSlots 结构")
    intake["anchorSlots"] = slots
    intake["anchor"] = want
    if intake.get("anchorVersion") != ANCHOR_VERSION:
        intake["anchorVersion"] = ANCHOR_VERSION
        changes.append(f"标 anchorVersion={ANCHOR_VERSION}")
    return intake, changes


def face_hints(intake_or_asset):
    """给 ⑩ 漂移检测 L2 用的三处面部特征线索（中文，VLM 提示词本来就是中文）。"""
    x = intake_or_asset if isinstance(intake_or_asset, dict) else {}
    s = x.get("anchorSlots") if isinstance(x.get("anchorSlots"), dict) else {}
    return [str(f).strip() for f in (s.get("face") or []) if str(f).strip()][:FACE_FEATURE_N]


# ------------------------------------------------------------------ CLI
def _selftest():
    cases = 0

    def ok(cond, label):
        nonlocal cases
        cases += 1
        if not cond:
            raise AssertionError("FAIL " + label)

    intake = {
        "name": "周砚",
        "identity": {"age": 30, "gender": "male", "en": "a porter leader", "text": "三十岁上下的挑夫领队，身形精瘦"},
        "face": {"en": "narrow face", "text": "窄脸，颧骨高，左眉尾一道旧疤，浓眉"},
        "hair": {"en": "short crop", "text": "短寸发"},
        "outfit": {"top": {"en": "rough tunic", "text": "粗布短褂束腰带"},
                   "bottom": {"en": "trousers", "text": "粗布长裤"},
                   "details": [{"text": "肩上搭一条旧毛巾"}]},
    }
    fixed, ch = repair_anchor(intake, "周砚")
    ok(len(ch) >= 3, "首次修复有变更")
    ok(ANCHOR_MIN <= anchor_len(fixed["anchor"]) <= ANCHOR_MAX, "锚点串长度 40–80")
    ok(len(fixed["anchorSlots"]["face"]) == 3, "恰好三处面部特征")
    ok("浓眉" not in fixed["anchor"], "高频无效词被替换")
    ok(fixed["anchor"] == build_anchor(fixed["anchorSlots"]), "anchor 与 slots 一致")
    ok(anchor_problems(fixed) == [], "修复后诊断为空")
    ok("narrow face" == fixed["face"]["en"], "英文 en 字段零改动")
    fixed2, ch2 = repair_anchor(fixed, "周砚")
    ok(ch2 == [] and fixed2["anchor"] == fixed["anchor"], "幂等：第二次无变更")

    bad = dict(fixed)
    bad["anchor"] = "太短"
    ok(any(p["code"] == "length" for p in anchor_problems(bad)), "过短被拦")
    bad["anchorSlots"] = dict(fixed["anchorSlots"], face=["浓眉", "大眼"])
    ok(any(p["code"] in ("banned-word", "face-count") for p in anchor_problems(bad)), "无效词/特征数被拦")
    ok(ANCHOR_MIN <= anchor_len(build_anchor(derive_slots({}, "空"))) <= ANCHOR_MAX, "空 intake 也能确定性兜底")
    ok(face_hints(fixed) == fixed["anchorSlots"]["face"], "三处特征线索可取")
    print(f"SELF_TEST PASS ({cases} 项)")
    return cases


def main(argv):
    cmd = (argv[0] if argv else "selftest").lower()
    if cmd == "selftest":
        _selftest()
        return 0
    if len(argv) < 2:
        print("用法：anchor_spec.py check|fix <intake.json> [--write] | selftest", file=sys.stderr)
        return 2
    path = Path(argv[1])
    data = json.loads(path.read_text(encoding="utf-8"))
    if cmd == "check":
        probs = anchor_problems(data, data.get("name") or "")
        if probs:
            for p in probs:
                print(f"✗ [{p['code']}] {p['detail']}")
            print(f"共 {len(probs)} 项不合格")
            return 1
        print(f"✓ 锚点串合格（{anchor_len(data.get('anchor'))} 字，四槽位 / 三处面部特征）")
        return 0
    if cmd == "fix":
        fixed, changes = repair_anchor(data, data.get("name") or "")
        for c in changes:
            print("  · " + c)
        if "--write" in argv:
            tmp = path.with_suffix(path.suffix + ".anchor.tmp")
            tmp.write_text(json.dumps(fixed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(path)
            print(f"✓ 已写回 {path}（{len(changes)} 处变更）")
        else:
            print(f"（只读预览，加 --write 写回；{len(changes)} 处变更）")
        return 0
    print("未知子命令：" + cmd, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
