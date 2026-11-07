# -*- coding: utf-8 -*-
"""story_bible.py —— 世界观设定锚（Story Bible）+ 服化道一致性闸门。

解决的问题（实战复盘）：
  《平安如意渡仙途》里「死士首领」被画成现代刺客——露肩无袖紧身衣、及膝系带皮靴、
  藏绞杀软索。追根究底不是原文没描写，而是**每一环的提示词里都没有"这是古代中国仙侠世界"
  这个约束**：①大纲有 genre=仙侠古风，但 ②角色把 persona 留空，⑥intake 只拿到名字+
  一句 seedNote+画风 id，LLM 只能按"刺客"的通用刻板印象发挥。

本模块提供三样东西，供流水线各环节统一调用：
  1. build_bible(...)  —— 从 outline.params.genre + look 推导「设定锚」字典
  2. bible_block(...)  —— 把设定锚渲染成可直接塞进 LLM 提示词的文本块
  3. lint_costume(...) / apply_fixes(...) —— 确定性服化道越界检查与兜底改写

设计原则：**锚点单一来源**。任何环节需要"世界观/服制/禁现代元素"的约束时，
一律从这里取，不许各写一份（否则又会出现三处不一致的老问题）。
"""

import re

# ---------------------------------------------------------------- 题材画像
# key = 题材关键词（命中即用），value = 该题材的世界观与服化道规范
_ANCIENT_KEYS = ("仙侠", "古风", "武侠", "玄幻", "修仙", "江湖", "古装",
                 "历史", "宫廷", "神话", "志怪", "宗门", "朝堂", "先秦", "大唐", "宋代")

_PROFILE_ANCIENT_CN = {
    "id": "ancient_chinese",
    "era": "架空古代中国（修仙界 / 古装世界），绝非现代，绝非西方",
    "culture": "East Asian, ancient Chinese costume drama",
    "costume": [
        "交领右衽（衣襟右压左），宽袖或窄袖长袍、直裾、道袍、劲装",
        "束发、发冠、发带、发簪、发笄；男子束发不披散乱发（除非剧情设定）",
        "布履、皂靴、革靴（古法制革，软底无系带）",
        "材质为丝、麻、棉、绸、锦、绢、古法皮革",
        "配饰：玉佩、禁步、剑穗、护腕、束带、腰封、门派纹样",
    ],
    "forbidden": [
        "拉链 / zipper / zipped", "纽扣衬衫 / button-up shirt / button-down",
        "T恤 / t-shirt / hoodie / 卫衣", "牛仔裤 / jeans / denim / cargo pants",
        "运动鞋 / sneakers / 战术靴 / tactical boots / 系带皮靴 / lace-up boots",
        "无袖紧身 / sleeveless / tank top / 露肩紧身", "战术背心 / tactical vest / 护甲背心",
        "军装 / uniform / 制服", "西装 / blazer / suit jacket / 领带 / necktie",
        "皮带扣 / 金属插扣 / buckle / 尼龙织带 / nylon / 凯夫拉 / kevlar",
        "墨镜 / 太阳镜 / sunglasses / 护目镜 / goggles", "手表 / wristwatch",
        "西式宽腿西装裤 / 现代长裤 / trousers（应为襦、裤、裈、行縢）",
    ],
    "look_fallback": ("ancient Chinese xianxia character, East Asian features, "
                      "traditional hanfu-style layered robe with crossed collar and wide sleeves, "
                      "hair bound up with a crown or ribbon, cloth boots"),
    "noun_hint": "古装/仙侠造型（可在古装剧组直接穿）",
}

_PROFILE_MODERN = {
    "id": "modern",
    "era": "当代现实世界",
    "culture": "modern East Asian",
    "costume": ["当代日常/职业装", "按人物身份给合理现代着装"],
    "forbidden": ["古代汉服 / hanfu / 古装", "仙侠法术特效力"],
    "look_fallback": "modern East Asian person, contemporary everyday clothing",
    "noun_hint": "现代造型",
}

_PROFILE_REPUBLICAN = {
    "id": "republican",
    "era": "民国时期（1910-1940 年代中国）",
    "culture": "Republican-era China",
    "costume": ["长衫、旗袍、中山装、西装、学生装", "布鞋、皮鞋、礼帽"],
    "forbidden": ["现代（21 世纪）服饰", "智能手机 / smartphone", "现代汽车"],
    "look_fallback": "1930s Republican-era Chinese person, long gown or qipao",
    "noun_hint": "民国造型",
}

_PROFILE_WESTERN_FANTASY = {
    "id": "western_fantasy",
    "era": "架空西方奇幻世界",
    "culture": "Western European fantasy",
    "costume": ["中世纪/奇幻欧式装束", "皮甲、斗篷、长靴"],
    "forbidden": ["汉服 / hanfu", "中国古装元素（除非设定为东方世界）"],
    "look_fallback": "Western European fantasy character, medieval-style attire",
    "noun_hint": "西幻造型",
}

_PROFILE_SCIFI = {
    "id": "scifi",
    "era": "未来 / 科幻世界",
    "culture": "near-future / sci-fi",
    "costume": ["未来感机能装、制服、义体/机甲", "科技材质"],
    "forbidden": ["古代汉服 / 古装（除非穿越设定）"],
    "look_fallback": "sci-fi character in futuristic functional gear",
    "noun_hint": "科幻造型",
}

_MODERN_KEYS = ("都市", "职场", "现代", "校园", "悬疑", "犯罪", "言情",
                "现实", "商战", "医疗", "刑侦")
_REPUBLICAN_KEYS = ("民国", "谍战", "旧上海", "抗战")
_WESTERN_KEYS = ("西幻", "克苏鲁", "中世纪", "魔幻")
_SCIFI_KEYS = ("末世", "无限流", "赛博", "科幻", "太空")


def detect_profile(genre: str, era_hint: str = "") -> dict:
    """按题材词判断该用哪套世界观画像。默认（判断不出）走古代中国，
    因为短剧绝大多数是古装/仙侠；明确是现代/民国/西幻/科幻的才切走。"""
    g = f"{genre or ''} {era_hint or ''}"
    if any(k in g for k in _SCIFI_KEYS):
        return _PROFILE_SCIFI
    if any(k in g for k in _WESTERN_KEYS):
        return _PROFILE_WESTERN_FANTASY
    if any(k in g for k in _REPUBLICAN_KEYS):
        return _PROFILE_REPUBLICAN
    if any(k in g for k in _MODERN_KEYS):
        return _PROFILE_MODERN
    return _PROFILE_ANCIENT_CN


def build_bible(genre: str = "", look: str = "", era_hint: str = "",
                culture: str = "zh") -> dict:
    """构造设定锚。参数都可省，缺省按"仙侠古风 + xianxia-cinematic"处理。

    返回：{profile, genre, look, era, culture, costume_rules, forbidden,
           look_fallback, noun_hint}
    """
    prof = detect_profile(genre, era_hint)
    return {
        "profile": prof["id"],
        "genre": (genre or "").strip() or ("仙侠古风" if prof["id"] == "ancient_chinese" else "未指定"),
        "look": (look or "").strip(),
        "era": prof["era"],
        "culture": prof["culture"],
        "costume_rules": list(prof["costume"]),
        "forbidden": list(prof["forbidden"]),
        "look_fallback": prof["look_fallback"],
        "noun_hint": prof["noun_hint"],
        "is_ancient_cn": prof["id"] == "ancient_chinese",
    }


def bible_block(bible: dict) -> str:
    """渲染成可直接拼进 LLM 提示词的中文约束块。"""
    if not bible:
        return ""
    rules = "；".join(bible.get("costume_rules") or [])
    forbid = "、".join(bible.get("forbidden") or [])
    return (
        "\n【世界观设定锚（最高优先级，任何通用套路联想都不得覆盖它）】\n"
        f"- 题材：{bible.get('genre')}\n"
        f"- 时代与地域：{bible.get('era')}\n"
        f"- 服化道规范：{rules}\n"
        f"- 绝对禁止出现：{forbid}\n"
        f"- 判定标准：这套造型必须能直接在「{bible.get('noun_hint')}」里使用；"
        "宁可朴素，也不许混入其他时代/地域的剪裁与配件。\n"
    )


# ---------------------------------------------------------------- 服化道越界检查
# 分两档：HARD = 明确现代/西式，必须改写；SOFT = 容易画歪，建议改写
_HARD = [
    (r"\bzip(per|ped|s)?\b", "拉链"),
    (r"\bbutton[- ]?(up|down|front)\b", "纽扣衬衫"),
    (r"\bt[- ]?shirt\b", "T恤"),
    (r"\bhoodie\b|\bhooded sweatshirt\b", "卫衣"),
    (r"\bjeans\b|\bdenim\b", "牛仔"),
    (r"\bcargo (pants|trousers)\b", "工装裤"),
    (r"\bsneaker", "运动鞋"),
    (r"\btactical\b", "战术装备"),
    (r"\bkevlar\b|\bnylon\b|\bneoprene\b", "化纤战术材质"),
    (r"\buniform\b", "制服"),
    (r"\bblazer\b|\bsuit jacket\b|\bneck[- ]?tie\b", "西装领带"),
    (r"\bsleeveless\b|\btank top\b|\bopen[- ]shoulder", "无袖/露肩"),
    (r"\bsunglasses\b|\bgoggles\b", "墨镜/护目镜"),
    (r"\bwristwatch\b|\bsmartwatch\b", "手表"),
    (r"\bbuckle\b|\bcarabiner\b", "金属扣具"),
    (r"\blace[- ]?up\b|\bcombat boots?\b", "系带/战斗靴"),
    (r"\bharness\b", "绑带挂具"),
]
_SOFT = [
    (r"\bleather boots?\b", "皮靴"),
    (r"\btrousers\b|\bpants\b", "现代长裤"),
    (r"\bbelt\b", "皮带"),
    (r"\bvest\b", "背心"),
    (r"\bjacket\b|\bcoat\b", "外套（古装应为袍/氅）"),
]

# 兜底替换表（LLM 改写失败时用，宁可粗糙也不能留现代词）
_FALLBACK_SUBS = [
    (r"with open shoulders? and sleeveless cut", "with a crossed collar and long wide sleeves"),
    (r"open[- ]shoulder(ed)?", "crossed-collar"),
    (r"sleeveless design", "long wide sleeves"),
    (r"sleeveless", "long-sleeved"),
    (r"knee[- ]high black leather boots", "black cloth boots"),
    (r"lace[- ]?up boots?", "cloth boots"),
    (r"combat boots?", "cloth boots"),
    (r"leather boots?", "cloth boots"),
    (r"boots", "cloth boots"),
    (r"trousers", "silk leggings"),
    (r"pants", "silk leggings"),
    (r"tactical", "martial"),
    (r"zipper|zipped|zip", "sash tie"),
    (r"belt buckle", "sash"),
    (r"buckle", "knot"),
    (r"uniform", "robes"),
]


def _cleanup(s: str) -> str:
    """收拾替换后的病句：重复词、with with、多余空格。"""
    s = re.sub(r"\b(\w+)( \1\b)+", r"\1", s, flags=re.I)
    s = re.sub(r"\bwith with\b", "with", s, flags=re.I)
    s = re.sub(r"\b(cloth boots)\b(?=.*\bcloth boots\b)", "", s, flags=re.I)
    s = re.sub(r"\s{2,}", " ", s)
    s = re.sub(r"\s+([,.;])", r"\1", s)
    return s.strip()


def _scan(text: str, table):
    hits = []
    low = (text or "").lower()
    for pat, label in table:
        if re.search(pat, low):
            hits.append(label)
    return hits


def lint_text(text: str):
    """检查单段英文描述，返回 (hard_hits, soft_hits)。"""
    return _scan(text, _HARD), _scan(text, _SOFT)


def _walk_en_fields(intake: dict):
    """遍历 intake / asset 里所有 en 文本字段，产出 (path, value) 便于回写。

    兼容三种结构（实测踩过坑）：
      · intake.json:  outfit 是**单个** dict（有 top/bottom/details，带 id/label）
      · asset.json:   outfits 是 {oid: {...}} 的分组 dict，且 identity 等在 layers 下
      · 混合:         顶层 outfit + layers
    """
    if not isinstance(intake, dict):
        return
    prefix = "layers." if isinstance(intake.get("layers"), dict) else ""
    root = intake.get("layers") if prefix else intake
    for key in ("identity", "face", "hair", "backCue"):
        v = (root or {}).get(key)
        if isinstance(v, dict) and isinstance(v.get("en"), str):
            yield f"{prefix}{key}", v["en"]

    # 找 outfit(s)：优先 layers 内，其次顶层
    cont_key, cont = None, None
    for ck in ("outfits", "outfit"):
        if isinstance((root or {}).get(ck), dict):
            cont_key, cont = ck, root[ck]
            break
    if cont is None:
        for ck in ("outfits", "outfit"):
            if isinstance(intake.get(ck), dict):
                cont_key, cont, prefix = ck, intake[ck], ""
                break
    if cont is None:
        return

    # 单个 outfit 对象 vs 按 id 分组
    if any(k in cont for k in ("top", "bottom", "details", "outer", "cape")):
        items = [("", cont)]
    else:
        items = [(k, v) for k, v in cont.items() if isinstance(v, dict)]
    for oid, o in items:
        base = f"{prefix}{cont_key}" + (f".{oid}" if oid else "")
        for slot in ("top", "bottom", "outer", "skirt", "cape"):
            sv = o.get(slot)
            if isinstance(sv, dict) and isinstance(sv.get("en"), str):
                yield f"{base}.{slot}", sv["en"]
        for i, d in enumerate(o.get("details") or []):
            if isinstance(d, dict) and isinstance(d.get("en"), str):
                yield f"{base}.details[{i}]", d["en"]


def _set_path(intake: dict, path: str, value: str):
    node = intake
    for part in re.split(r"\.", path):
        m = re.match(r"(.+)\[(\d+)\]$", part)
        if m:
            node = node[m.group(1)][int(m.group(2))]
        else:
            node = node[part]
    node["en"] = value


def lint_costume(intake: dict):
    """扫描 intake 全部英文描述，返回越界清单：
    [{'path': 'outfits.default.bottom', 'value': '...', 'hard': [...], 'soft': [...]}]
    """
    out = []
    for path, val in _walk_en_fields(intake):
        hard, soft = lint_text(val)
        if hard or soft:
            out.append({"path": path, "value": val, "hard": hard, "soft": soft})
    return out


def apply_fixes(intake: dict, fixes: dict):
    """把 {path: new_en} 写回 intake；返回实际写入条数。"""
    n = 0
    for path, val in (fixes or {}).items():
        if not val:
            continue
        try:
            _set_path(intake, path, val)
            n += 1
        except Exception:
            continue
    return n


def fallback_rewrite(intake: dict, issues: list):
    """确定性兜底：把现代/西式词按替换表逐个替换掉（LLM 改写也不可用时的最后一道）。"""
    n = 0
    for item in issues or []:
        path, val = item["path"], item["value"]
        new = val
        for pat, rep in _FALLBACK_SUBS:
            new = re.sub(pat, rep, new, flags=re.I)
        new = _cleanup(new)
        if new != val:
            try:
                _set_path(intake, path, new)
                n += 1
            except Exception:
                pass
    return n


def generic_look(bible: dict, char_name: str = "") -> str:
    """当 persona.appearance 为空时，给下游（⑦分镜等）一个不空的外貌兜底，
    避免出现 look="" 导致模型完全自由发挥。"""
    if not bible:
        return ""
    who = f"{char_name}，" if char_name else ""
    return f"{who}造型：{bible.get('look_fallback')}"


# ---------------------------------------------------------------- 自测
if __name__ == "__main__":
    b = build_bible("仙侠古风", "xianxia-cinematic")
    print(bible_block(b))
    demo = {"layers": {"identity": {"en": "A 30-year-old male assassin"},
                       "face": {"en": "cold eyes"}},
            "outfits": {"default": {
                "top": {"en": "Fitted dark assassin's tunic with open shoulders and sleeveless cut"},
                "bottom": {"en": "Wide-leg trousers tucked into knee-high black leather boots"},
                "details": [{"slot": "sleeve", "en": "Sleeveless design with garrote wires"}]}}}
    issues = lint_costume(demo)
    print("越界:", [(i["path"], i["hard"] + i["soft"]) for i in issues])
    print("兜底改写条数:", fallback_rewrite(demo, issues))
    print("改后 top:", demo["outfits"]["default"]["top"]["en"])
    print("改后 bottom:", demo["outfits"]["default"]["bottom"]["en"])
    print("再检:", lint_costume(demo))
