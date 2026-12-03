
#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""创作域（P4 从 server.py 抽出，定义与原处逐字一致）：
① 大纲 / ② 角色 intake / 群像合影 / ④ 美术场景 / ⑤ 剧本生成与修复。

依赖方向：app_state + text_utils + llm + job_runtime + story_bible
          → 本模块 → server。本模块不 import server，可独立 import 单测。
"""
import json
import math
import os
import re
import sys
import time
import uuid
import threading
import urllib.request
import urllib.error
from pathlib import Path

_WEBAPP_DIR = Path(__file__).parent.resolve()
if str(_WEBAPP_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBAPP_DIR))

from app_state import NODE, PROJECT_ROOT
from text_utils import (_repair_json, _loads_llm, _sanitize_en,
                         rescue_scenes_from_broken_json)
from llm import (_llm_chat, _llm_spec, _call_agnes_text,
                 llm_concurrency, parallel_map)
from job_runtime import _PipelineCancelled, _current_job_id, run_checked
from story_bible import bible_block, lint_costume, apply_fixes, fallback_rewrite
from runlock import _safe_unlink

from creative_flow import _VISUAL_DELIVERY_WORDS, _BEAT_DEDUP_MIN_LINE  # noqa: F401
from job_runtime import safe_name as _safe_name  # noqa: F401


_DETAIL_SLOTS = ("hair", "neck", "sleeve", "feet")


_DETAIL_PARTS = ("hair", "neck", "hands", "waist", "body", "feet")


_MAX_DETAILS = 8


_GENDER_FEMALE_WORDS = ("女主", "少女", "女子", "姑娘", "女性", "女弟子", "师妹", "小姐",
                        "公主", "皇后", "妃子", "母亲", "女儿", "姐姐", "妹妹", "她")


_GENDER_MALE_WORDS = ("男主", "少年", "男子", "男性", "男弟子", "师兄", "公子", "少爷",
                      "父亲", "儿子", "哥哥", "弟弟", "他")


VOICE_FIELDS = ("timbre", "pitch", "pace", "accent", "emotion", "prompt", "referenceHint")


_CN_DIGITS = {'零': 0, '〇': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4,
              '五': 5, '六': 6, '七': 7, '八': 8, '九': 9}


_PERSONA_SCHEMA_BLOCK = """输出严格 JSON（不要 Markdown 围栏、不要解释）：
{
  "gender": "male 或 female",
  "ageRange": "如 25-30",
  "identity": "一句话身份，中文，40 字内",
  "appearance": "外貌与常服，中文，120 字内；必须符合上面的服制规范，写清发式、衣袍、鞋履、随身配饰",
  "personality": ["性格关键词 3-5 个"],
  "temperament": "气质一句",
  "motivation": "动机一句",
  "relationships": [{"name": "关系对象名，尽量用本批角色里的名字", "relation": "一句关系说明"}],
  "evidence": ["来自原文/大纲的依据短句；无依据的字段写「（原文未描写，按设定锚推断）」"],
  "voice": {
    "timbre": "中文音色描述", "pitch": "中文音高", "pace": "中文语速",
    "accent": "中文口音", "emotion": "中文情绪基调", "referenceHint": "中文类比",
    "prompt": "English TTS voice design prompt, one compact line, no quoted dialogue"
  }
}

硬性要求：
- appearance 里**绝不能**出现现代/西式元素（无袖紧身、系带皮靴、拉链、战术装备、西装等），
  只能是设定锚允许的古代中国服制；刺客/死士要写成「玄色窄袖夜行劲装、交领、布靴、束发表情」
- 原文没写外貌时，按「角色身份 + 设定锚」合理推断，并在 evidence 里注明是推断
- relationships 必须是 {name, relation} 对象数组，不要写成纯字符串；报告的关系图谱靠 name 连边
- voice 七个字段都要填：前六个中文给人读，prompt 英文喂 TTS 引擎（不写台词、不超过 400 字符）
- 所有字段都要填，不许留空；只输出 JSON"""


def _fill_source(f):
    """给 intake 的某个字段补上合法的 source。"""
    if not isinstance(f, dict):
        return
    if f.get("source") not in ("stated", "inferred", "default"):
        f["source"] = "inferred"


def _detail_slot_guess(d):
    """按 text/en 的关键词猜 slot，猜不出返回 ''. """
    blob = (str(d.get("text", "")) + " " + str(d.get("en", ""))).lower()
    if any(k in blob for k in ("鞋", "靴", "shoe", "boot")):
        return "feet"
    if any(k in blob for k in ("袖", "sleeve", "cuff")):
        return "sleeve"
    if any(k in blob for k in ("领", "巾", "neck", "collar", "scarf")):
        return "neck"
    if any(k in blob for k in ("发", "簪", "hair", "hairpin")):
        return "hair"
    return ""


def _fix_details(x):
    """把 outfit.details 修到能过 intakeProblems：丢无效项、补合法 slot、槽位去重、控制条数。"""
    name = str(x.get("name", "")).strip()
    o = x.get("outfit")
    if not isinstance(o, dict):
        return
    det = o.get("details")
    if not isinstance(det, list):
        o["details"] = []
        return
    seen = set()
    out = []
    custom_n = 0
    for d in det:
        if not isinstance(d, dict):
            continue
        en = str(d.get("en", "")).strip()
        tx = str(d.get("text", "")).strip()
        # en（出图）与 text（报告）都必须非空，缺任一就只能丢弃该项
        if not en or not tx:
            continue
        if name and name in en:
            en = en.replace(name, "the character").strip()
        if not en.startswith("Zoom in to "):
            en = re.sub(r'\b(close-?up|zoom|macro|extreme)\b', '', en, flags=re.I)
            en = re.sub(r'\s{2,}', ' ', en).strip().strip(' ,.;')
        if not en:
            continue
        d["en"] = en
        d["text"] = tx
        _fill_source(d)
        slot = str(d.get("slot", "")).strip()
        cid = str(d.get("id", "")).strip()
        part = str(d.get("part", "")).strip()
        user_custom = (
            slot == "custom"
            and bool(re.fullmatch(r'[a-z0-9-]+', cid))
            and cid not in _DETAIL_SLOTS      # id 不能与默认槽位同名
            and part in _DETAIL_PARTS
            and ("custom:" + cid) not in seen
        )
        if user_custom:
            # 用户在 config/cast-intakes 里手写的自定义槽位：原样保留语义化 id，
            # 别把它改成 extra-N——id 会出现在确认表和报告里，是给人认的。
            key = "custom:" + cid
        elif slot in _DETAIL_SLOTS and slot not in seen:
            d["slot"] = slot
            key = slot
        else:
            g = _detail_slot_guess(d)
            if g in _DETAIL_SLOTS and g not in seen:
                d["slot"] = g
                key = g
            else:
                # 归到自定义槽位：id 只允许小写字母/数字/连字符，part 需在合法列表内
                custom_n += 1
                cid = "extra-%d" % custom_n
                d["slot"] = "custom"
                d["id"] = cid
                d["part"] = "waist" if any(
                    k in (tx + " " + en).lower() for k in ("腰", "waist", "belt")) else "hands"
                key = "custom:%s" % cid
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
        if len(out) >= _MAX_DETAILS:
            break
    o["details"] = out


def _ensure_en_text(x):
    """identity / face / hair / top / bottom 的 en 若被清洗成空，兜底填中性英文，
    避免 intakeProblems 判「缺英文」让整张圣经卡失败（宁可描述朴素也不能整 steps 挂掉）。"""
    ident = x.get("identity") if isinstance(x.get("identity"), dict) else {}
    # 兜底英文描述别写死 male：性别未知时用中性词，避免污染后续锚图提示词
    g = ident.get("gender") or "person"
    try:
        age = int(ident.get("age"))
    except (TypeError, ValueError):
        age = 30
    for k, fb in (("identity", "a %d-year-old %s character" % (age, g)),
                  ("face", "an ordinary %s face" % g),
                  ("hair", "ordinary %s hair" % g),
                  ("backCue", "a plain neutral background")):
        f = x.get(k)
        if isinstance(f, dict):
            if not str(f.get("en", "")).strip():
                f["en"] = fb
            if not str(f.get("text", "")).strip():
                f["text"] = "（模型未给出，自动兜底）"
            _fill_source(f)
    o = x.get("outfit")
    if isinstance(o, dict):
        for sub, fb in (("top", "a simple %s upper garment" % g),
                        ("bottom", "a simple %s lower garment" % g)):
            f = o.get(sub)
            if isinstance(f, dict):
                if not str(f.get("en", "")).strip():
                    f["en"] = fb
                if not str(f.get("text", "")).strip():
                    f["text"] = "（模型未给出，自动兜底）"
                _fill_source(f)


def _normalize_intake(x):
    """把 agnes 产出的 intake 修正为 character-refs 的 INTAKE_TEMPLATE 结构。

    主要修复：details 对象→数组、补 identity.age/gender/source、补各字段 source、
    清理 en 字段中的中文/画风词/推断标记，尽量满足 intakeProblems 校验，
    避免 new 命令因格式不符而崩溃。"""
    if not isinstance(x, dict):
        return None
    x.setdefault("lang", "zh")
    x["lang"] = "zh"

    # identity：补 age / gender / source
    ident = x.get("identity")
    if isinstance(ident, dict):
        g = str(ident.get("gender", "")).strip().lower()
        if g not in ("male", "female"):
            blob = (str(ident.get("text", "")) + " " + str(ident.get("en", ""))).lower()
            g = "female" if any(w in blob for w in ("女", "woman", "female", "girl", "少女", "女子", "女学生", "姑娘", "姐")) else "male"
            ident["gender"] = g
        try:
            age = int(ident.get("age"))
        except (TypeError, ValueError):
            age = None
        if not (isinstance(age, int) and 1 <= age <= 110):
            m = re.search(r'(\d{1,3})\s*岁|(\d{1,3})\s*(?:years|y/o|岁)', str(ident.get("text", "")) + " " + str(ident.get("en", "")), re.I)
            age = int(m.group(1) or m.group(2)) if m else 30
            ident["age"] = max(1, min(110, age))
        if ident.get("source") not in ("stated", "inferred", "default"):
            ident["source"] = "inferred"
        if ident.get("source") == "default":
            ident["source"] = "inferred"
    else:
        x["identity"] = {"age": 30, "gender": "male", "en": "", "text": "", "source": "inferred"}

    for k in ("face", "hair"):
        if not isinstance(x.get(k), dict):
            x[k] = {"en": "", "text": "", "source": "inferred"}
        else:
            _fill_source(x[k])

    # outfit
    o = x.get("outfit")
    if not isinstance(o, dict):
        x["outfit"] = {"id": "default", "label": "常态",
                       "top": {"en": "", "text": "", "source": "inferred"},
                       "bottom": {"en": "", "text": "", "source": "inferred"}, "details": []}
        o = x["outfit"]
    else:
        for sub in ("top", "bottom"):
            if not isinstance(o.get(sub), dict):
                o[sub] = {"en": "", "text": "", "source": "inferred"}
            else:
                _fill_source(o[sub])
        det = o.get("details")
        if isinstance(det, dict):
            arr = []
            for slot, val in det.items():
                if isinstance(val, dict):
                    val.setdefault("slot", slot)
                    _fill_source(val)
                    arr.append(val)
                else:
                    arr.append({"slot": slot, "en": str(val), "text": str(val), "source": "inferred"})
            o["details"] = arr
        elif not isinstance(det, list):
            o["details"] = []
        else:
            for d in o["details"]:
                if isinstance(d, dict):
                    _fill_source(d)

    bc = x.get("backCue")
    if isinstance(bc, dict):
        if not (str(bc.get("en", "")).strip() or str(bc.get("text", "")).strip()):
            # backCue 可省：若模型留空，直接删除，避免 new 命令校验失败
            x.pop("backCue", None)
        else:
            _fill_source(bc)

    _sanitize_en(x)
    _fix_details(x)
    _ensure_en_text(x)
    return x


def _gen_intake_agnes(ch, char_name, look, cfg, spec, bible=None):
    """用 LLM（模型配置里的「对话模型」）从角色基本信息生成 character-refs 的 intake 字段。

    bible：世界观设定锚（story_bible.build_bible 的产物）。注入后模型才知道
    「这是古代中国仙侠世界、死士该穿交领长袍布靴」，否则会按"刺客"的现代刻板印象
    编出露肩无袖+系带皮靴（实战事故：死士首领）。
    """
    if not spec:
        return None
    _bible_txt = bible_block(bible) if bible else ""

    # cast.json 真实结构：{id,name,importance,aliases,oneLiner,persona:{gender,ageRange,
    # identity,appearance,personality,temperament,motivation,arc,relationships,evidence},
    # image:{...},voice:{...},seedNote}
    # 旧代码读的是 ch["role"] / ch["arc"] / ch["tier"] / ch["from"] —— 这四个键在 cast.json
    # 里根本不存在，于是喂给 LLM 的只有角色名，性别只能靠猜（「死士统领」被猜成 female）。
    p = ch.get("persona") or {}
    role = (ch.get("role") or p.get("identity") or ch.get("oneLiner")
            or ch.get("seedNote") or "")
    arc = ch.get("arc") or p.get("arc") or ""
    tier = ch.get("tier") or ch.get("importance") or "support"
    _from_raw = ch.get("from") or ch.get("aliases") or []
    from_src = [str(v) for v in _from_raw] if isinstance(_from_raw, list) else [str(_from_raw)]

    # 已定性别（若有）：LLM 必须照抄，不许改写
    _given_gender = str(p.get("gender") or ch.get("gender") or "").strip().lower()
    given_gender = _given_gender if _given_gender in ("male", "female") else ""
    # 原文/大纲的确定性标注优先级最高：若 ② 把 gender 判错，这里必须能纠正，
    # 否则错误会被「强制照抄」锁死进 asset.json → 十视图 → 关键帧（如意变男的链路）。
    _source_gender = _infer_gender_from_source(
        ch.get("from"), ch.get("aliases"), ch.get("seedNote"), ch.get("oneLiner"),
        p.get("identity"), p.get("appearance"), p.get("temperament"),
        p.get("relationships"), p.get("evidence"))
    if _source_gender:
        given_gender = _source_gender

    def _short(v, n=160):
        if v is None:
            return ""
        if isinstance(v, (list, tuple)):
            parts = []
            for x in v:
                if isinstance(x, dict):
                    parts.append("，".join(str(y) for y in x.values() if y))
                else:
                    parts.append(str(x))
            v = "；".join(parts)
        elif isinstance(v, dict):
            v = "；".join(f"{k}:{y}" for k, y in v.items() if y)
        return str(v).strip()[:n]

    _profile = [
        ("身份", _short(p.get("identity"))),
        ("年龄区间", _short(p.get("ageRange"))),
        ("外貌", _short(p.get("appearance"))),
        ("性情", _short(p.get("personality"))),
        ("气质", _short(p.get("temperament"))),
        ("动机", _short(p.get("motivation"))),
        ("关系", _short(p.get("relationships"))),
        ("原文依据", _short(p.get("evidence"))),
        ("大纲备注", _short(ch.get("seedNote"), 220)),
    ]
    profile_block = "\n".join(f"- {k}：{v}" for k, v in _profile if v)
    if profile_block:
        profile_block = "\n【角色原始资料】\n" + profile_block + "\n"
    # 用户任务设定优先：设定里写死的样貌/穿着/随身物是确定值，不是可自由发挥的参考。
    # 单独升级为「逐字照抄」权威锁，防止 ⑥ 的 LLM 按刻板印象把「藏青夹克+软底皮鞋+
    # 档案柜钥匙」改写成运动鞋/腕表/加戏配饰（实测事故）。没有设定标记的角色零扰动。
    brief_lock = ""
    if p.get("briefSource") == "user_brief" and str(p.get("appearance") or "").strip():
        _habits = str(p.get("habits") or "").strip()
        brief_lock = (
            f"\n【用户权威造型设定 — 逐字照抄，不得改写/增删】\n"
            f"外貌与常服原本：{p['appearance']}\n"
            + (f"习惯姿态：{_habits}\n" if _habits else "")
            + "硬性约束：face / hair / outfit.top / outfit.bottom / outfit.details / backCue 的 "
              "text 与 en 全部必须来自上面这段原文，逐项对应，不许替换单品、不许新增未提及的"
              "配饰/鞋履/腕表/发饰、不许改颜色材质、不许脑补年代错位的物件；原文没提到某个部位"
              "（如颈饰）就留空，绝不自行添加。\n")
    gender_hint = ""
    if given_gender:
        gender_hint = (f"\n【已定性别】{given_gender}（依据原文/大纲的明确标注，identity.gender 必须照抄，"
                       f"不得改写，en/text 两个字段都要与之保持一致）\n")
    else:
        gender_hint = ("\n【性别未定】没有可采信的原文标注，请严格依据原文依据与人物关系判定，"
                       "不要照抄下面 JSON 示例里的占位写法。\n")

    prompt = f"""你是一个角色设定师。请根据下面的角色信息，生成 character-refs 技能需要的 intake JSON（严格遵循下面给定的结构，不要增减字段）。

角色名：{char_name}
定位：{role}
人物弧：{arc or '（可省）'}
分档：{tier}
来源：{', '.join(from_src) if from_src else '原创'}
画风：{look}
{profile_block}{brief_lock}{gender_hint}{_bible_txt}

输出严格 JSON，不要任何 Markdown 围栏、不要解释文字。结构如下：
{{
  "name": "{char_name}",
  "lang": "zh",
  "source": "出处，可省",
  "identity": {{
    "age": 30,
    "gender": "按判定填 male 或 female",
    "en": "一句完整英文人物介绍：年龄、性别、族裔、年代、身份（纯英文）",
    "text": "中文版：年龄、性别、族裔、年代、身份",
    "source": "stated"
  }},
  "face": {{
    "en": "脸型、眼、眉、鼻、嘴、肤色、有辨识度的面部特征（纯英文）",
    "text": "中文版",
    "source": "inferred"
  }},
  "hair": {{
    "en": "发色、长短、发型、发饰（纯英文）",
    "text": "中文版",
    "source": "inferred"
  }},
  "outfit": {{
    "id": "default",
    "label": "常态",
    "top": {{"en": "上装、领口、袖子状态（纯英文）", "text": "中文版", "source": "inferred"}},
    "bottom": {{"en": "下装与鞋袜（纯英文，可省则空串）", "text": "中文版（可省则空串）", "source": "inferred"}},
    "details": [
      {{"slot": "hair", "en": "发饰细节（纯英文）", "text": "发饰细节", "source": "inferred"}},
      {{"slot": "neck", "en": "颈饰细节（纯英文）", "text": "颈饰细节", "source": "inferred"}},
      {{"slot": "sleeve", "en": "袖子细节（纯英文）", "text": "袖子细节", "source": "inferred"}},
      {{"slot": "feet", "en": "鞋袜细节（纯英文）", "text": "鞋袜细节", "source": "inferred"}}
    ]
  }},
  "backCue": {{
    "en": "背面才看到的东西（纯英文，可省则空串）",
    "text": "中文版（可省则空串）",
    "source": "inferred"
  }}
}}

硬性要求（违反会导致后续出错）：
- identity.age 必须是整数（1-110），gender 只能是 "male" 或 "female"
- **性别判定（最容易错，务必按顺序）**：① 若上面给了「已定性别」，直接照抄，不许改；
  ② 若角色资料 / 原文依据里明确写了性别（女主/男主、他/她、少女/少年、女子/男子、兄弟/姐妹等），
  一律按原文，**绝不允许把「女主 / 少女 / 姑娘 / 她」判成 male**；
  ③ 都没有时，才按称谓与身份合理推断：古风仙侠语境下「统领」「首领」「队长」「长老」「宗主」
  「掌门」「死士」「护卫」「掌柜」「师父」等中性偏男性称谓可推 male（防止「死士统领」被猜成 female），
  但情形 ③ 不得覆盖 ①/② 的任何明确线索。情形 ③ 时 identity.source 标 "inferred"
- identity.en / identity.text 里的性别描述必须与 identity.gender 一致（male 用 man/he/his，female 用 woman/she/her），
  面部描述（face）也要与性别一致，不得出现「棱角男性面庞」配 female 这种自相矛盾
- **服化道必须符合上面的【世界观设定锚】**：outfit.top / bottom / details、hair、face、backCue 里写的每一件
  衣物配饰，都要是该时代该地域真实存在的东西。**严禁**出现设定锚「绝对禁止出现」清单里的任何元素
  （尤其：无袖/露肩紧身、系带皮靴/战术靴、拉链、纽扣衬衫、牛仔裤、战术装备、西装领带）。
  若要表现"刺客/死士"，用「玄色窄袖夜行劲装 + 交领 + 布靴 + 束发蒙面巾」这类古制说法，
  绝不能用现代特工/忍者/西幻刺客的造型词汇（sleeveless / tactical / lace-up boots 等一律禁止）
- details 必须是数组（用 [ ]），每个元素含 slot / en / text / source 四个字段；slot 用 hair / neck / sleeve / feet（或 custom）
- 所有 en 字段必须是纯英文，绝不能出现中文、绝不能出现角色名（{char_name}）、绝不能出现画风词（anime、photorealistic、cinematic、realistic 等）、绝不能出现 "(inferred)" 这类标记文字
- 所有 text 字段用中文
- source 字段只能是 "stated" 或 "inferred"（身份三件套 age/gender/年代不能用 default）
- 严格输出 JSON，不要任何前缀后缀"""

    last_err = "未知错误"
    for attempt in range(3):
        try:
            # 单角色服装 intake：一个角色的 wardrobe/身份 JSON，实际 ~0.5k token，
            # 8192 是逐本全覆盖遗留值，降到 4096 让 out_max 小的免费模型也能承接。
            content = _llm_chat(prompt, cfg, spec, max_tokens=4096)
            intake = _repair_json(content)
            if intake is not None:
                return _normalize_intake(intake)
            last_err = f"JSON 解析失败（截断或格式错误）: {content[:120]}"
        except Exception as e:
            last_err = str(e)
        sys.stderr.write(f"[intake-gen] {char_name} 第 {attempt + 1} 次尝试失败: {last_err}\n")
    return None


def _repair_intake_costume(intake, bible, cfg, spec, char_name=""):
    """服化道闸门（确定性 + LLM 兜底）：拦下 intake 里的现代/西式元素。

    返回 (ok, note)。ok=False 表示仍有残留（记 warn，不阻断流水线）。
    """
    if not intake or not bible or not bible.get("is_ancient_cn"):
        return True, ""
    issues = lint_costume(intake)
    if not issues:
        return True, ""
    _hits = "、".join(sorted({h for i in issues for h in (i["hard"] + i["soft"])}))
    n_llm = 0
    # ① LLM 定向改写：只重写越界字段，保持原意（刺客→夜行劲装，皮靴→布靴）
    if spec:
        try:
            fields = "\n".join(f'- `{i["path"]}`: {i["value"]}' for i in issues)
            prompt = f"""你是古装/仙侠剧组服装指导。下面这个角色的英文造型描述里混进了现代或西式元素，
请在不改变人物身份、气质、功能（刺客/护卫/长老等）的前提下，把它们改写成该世界观里真实存在的古制说法。

{bible_block(bible)}

需要改写的字段：
{fields}

要求：
- 只输出 JSON 对象，键是字段路径（原样照抄，如 "outfits.default.bottom"），值是改写后的纯英文描述
- 保留原描述里的颜色、材质倾向、装饰位置，只替换不符合古代中国服制的剪裁/鞋靴/配件
- 例：sleeveless fitted assassin tunic → 玄色交领窄袖夜行劲装；
  knee-high black leather boots → 黑色布制皂靴；
  tactical harness → 束带；garrote wires → 细索（藏于袖中）
- 不要解释，不要 Markdown 围栏

只输出 JSON："""
            content = _llm_chat(prompt, cfg, spec, max_tokens=1600)
            data = _repair_json(content)
            if isinstance(data, dict):
                n_llm = apply_fixes(intake, {k: v for k, v in data.items()
                                             if isinstance(v, str) and k in {i["path"] for i in issues}})
        except Exception:
            n_llm = 0
    # ② 确定性兜底：LLM 没改掉的，按替换表硬换
    left = lint_costume(intake)
    n_fb = fallback_rewrite(intake, left) if left else 0
    left = lint_costume(intake)
    parts = []
    if n_llm:
        parts.append(f"LLM改写{n_llm}处")
    if n_fb:
        parts.append(f"兜底替换{n_fb}处")
    note = f"{char_name}: 拦截 {len(issues)} 处越界（{_hits}）→ " + ("、".join(parts) or "无改动")
    if left:
        note += f"；仍残留 {len(left)} 处"
        return False, note
    return True, note


def _fit_contain(im, cw, ch):
    """把图等比缩放到 (cw,ch) 内（contain），居中贴到白底，返回新图。"""
    from PIL import Image  # 独立函数内自行导入：模块级没有 Image（_compose_mob_sheet 才局部 import）
    im = im.copy()
    im.thumbnail((cw, ch), Image.LANCZOS)
    bg = Image.new("RGB", (cw, ch), (255, 255, 255))
    bg.paste(im, ((cw - im.width) // 2, (ch - im.height) // 2))
    return bg


def _mob_sheet_valid(sheet_path, n):
    """判断已存在的 mob-sheet 是「真有成员图」还是「只有编号条、格子全灰」的坏表。

    历史事故：gen 输出的是 front-full.v3/v4，而旧版写死读 front-full.v1.png，
    12 次生图全白跑 → 合成出 6 个纯灰格（约 8KB）却照样登记成功；续跑逻辑
    见 sheet 存在就 skip，坏表永远修不好。这里用「内容区像素方差」识别并强制重拼。
    """
    from PIL import Image, ImageStat
    import os as _os
    try:
        p = str(sheet_path)
        # 不能按文件大小判：白底人像表压缩后也可能很小，但内容是真的。
        # 纯靠每个格子的像素方差识别「灰格占位」。
        if not _os.path.exists(p) or _os.path.getsize(p) == 0:
            return False
        im = Image.open(p).convert("RGB")
        n = max(1, int(n or 6))
        cell_w, cell_h, pad, label_h = 360, 460, 14, 30
        cols = max(1, min(3 if n > 4 else 2, (im.width - pad) // (cell_w + pad)))
        good = 0
        for idx in range(n):
            c, r = idx % cols, idx // cols
            x = pad + c * (cell_w + pad)
            y = pad + r * (cell_h + label_h + pad) + label_h
            if x + cell_w > im.width or y + cell_h > im.height:
                break
            st = ImageStat.Stat(im.crop((x, y, x + cell_w, y + cell_h)).resize((60, 60)))
            if max(st.stddev) > 3:   # 纯灰格 stddev≈0；真实人像 >>3
                good += 1
        return good >= max(1, (n + 1) // 2)
    except Exception:
        return False


def _mob_sheet_version_file(vpath):
    """从 gen 回写的 asset.json 里取本次真正产出的 front-full 文件名。

    gen 的 recordVersion 会按资产里已有版本递增（deepcopy 自已有 v1/v2 的主资产
    → 实际写 front-full.v3.png，补跑再写 v4）。旧版写死 v1 导致一张都拿不到。
    """
    try:
        a = json.loads(Path(vpath).read_text(encoding="utf-8"))
        vers = ((a.get("outfits") or {}).get("default", {}).get("views") or {}).get("front-full", {}).get("versions") or []
        f = (vers[-1].get("file") or "").replace("\\", "/")
        return f or None
    except Exception:
        return None


def _compose_mob_sheet(member_paths, sheet_path, n):
    """把 N 张成员定妆图拼成一张带编号的 contact sheet（mob-sheet.v1.png）。
    每个群演只占 1 张参考图额度；编号供关键帧按镜头哈希指定「本镜以第 k 张脸为主」。
    n 应传「实际成功生成的成员数」，避免 focal 指向空格。"""
    from PIL import Image, ImageDraw, ImageFont
    import os as _os
    cols = 3 if n > 4 else 2
    rows = (n + cols - 1) // cols
    cell_w, cell_h = 360, 460
    pad = 14
    label_h = 30
    canvas_w = cols * cell_w + (cols + 1) * pad
    canvas_h = rows * (cell_h + label_h) + (rows + 1) * pad
    canvas = Image.new("RGB", (canvas_w, canvas_h), (238, 238, 238))
    draw = ImageDraw.Draw(canvas)
    font = None
    # 字体候选：Windows 字体目录从 %SystemRoot% 推导（不写死 C:，Windows 装其他盘也能找到）
    _win_fonts = _os.path.join(_os.environ.get("SystemRoot", r"C:\Windows"), "Fonts")
    for _fp in (
        _os.path.join(_win_fonts, "arial.ttf"),
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        if _os.path.exists(_fp):
            try:
                font = ImageFont.truetype(_fp, 20)
                break
            except Exception:
                font = None
    if font is None:
        font = ImageFont.load_default()
    for idx in range(n):
        mp = member_paths[idx] if idx < len(member_paths) else None
        c = idx % cols
        r = idx // cols
        x = pad + c * (cell_w + pad)
        y = pad + r * (cell_h + label_h + pad)
        draw.rectangle([x, y, x + cell_w, y + label_h], fill=(205, 205, 205))
        draw.text((x + 10, y + 4), str(idx + 1), fill=(20, 20, 20), font=font)
        im_y = y + label_h
        if mp and _os.path.exists(mp):
            im = Image.open(mp).convert("RGB")
            im = _fit_contain(im, cell_w, cell_h)
            canvas.paste(im, (x, im_y))
        else:
            canvas.paste(Image.new("RGB", (cell_w, cell_h), (220, 220, 220)), (x, im_y))
    sheet_path = Path(sheet_path)
    sheet_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(sheet_path)


def _gen_mob_members(cast_dir, char_name, asset_path, mjs, agnes_pool, env, run_fn, cfg, steps, notify):
    """为群体角色生成 N 个共享同款服制、但脸型/发型/年龄各异的成员定妆图，
    再合成成**一张**带编号的 contact sheet（mob-sheet.v1.png）作为唯一参考图，
    使每个群演只占 1 张参考图额度（而非 N 张），解决「传入参考图数量有限」的约束；
    关键帧端按镜头哈希指定「本镜以第 k 张脸为主」，保留跨镜头差异。

    N 由 config.mob_members 控制（默认 6）。合成成功后删除独立成员图，最小化体积。
    重启续跑时若 mob-sheet 已存在则整步跳过；缺失成员自动补跑后重拼。
    PIL 不可用时兜底：退回登记 member-01..N 视图（旧逻辑），保证仍可用。
    """
    import shutil as _shutil
    from copy import deepcopy as _deepcopy
    # P2：群演每类至少两个不同变体（否则三个路人都长主角的脸）。
    # 下限可配置，默认 2；与 config.example.json 的 min_mob_variants 对齐。
    try:
        _min_variants = max(2, int(cfg.get("min_mob_variants", 2) or 2))
    except (TypeError, ValueError):
        _min_variants = 2
    n = max(_min_variants, int(cfg.get("mob_members", 6) or 6))
    out_dir = cast_dir / _safe_name(char_name) / "default"
    out_dir.mkdir(parents=True, exist_ok=True)
    sheet_path = out_dir / "mob-sheet.v1.png"
    try:
        asset = json.loads(Path(asset_path).read_text(encoding="utf-8"))
    except Exception as e:
        steps.append({"name": f"③mob-{char_name}", "status": "warn", "stderr": f"读 asset 失败: {e}"})
        notify()
        return
    # 续跑判定：sheet 存在、已登记视图、且人数与当前配置一致 → 跳过。
    # 若只改了 config.mob_members，旧 sheet 的人数对不上，删掉重拼（避免配置改了却不生效）。
    _registered = ((asset.get("outfits") or {}).get("default", {}).get("views") or {}).get("mob-sheet")
    _old_n = int((asset.get("mob") or {}).get("sheetCount", 0) or 0)
    if sheet_path.exists() and _registered:
        # 空白灰格表（历史上 src 版本写错造成的假成功）必须作废重拼，不能因为
        # 「文件存在 + 已登记」就 skip，否则坏表永远修不好。
        _valid = _mob_sheet_valid(sheet_path, _old_n or n)
        if _valid and _old_n in (0, n):  # 0 = 历史 sheet（未记人数），按当前配置信任
            steps.append({"name": f"③mob-{char_name}", "status": "skip",
                          "stdout": f"群体成员表已合并为单张参考图（{n} 人），跳过"})
            notify()
            return
        try:
            _safe_unlink(sheet_path)
            steps.append({"name": f"③mob-{char_name}", "status": "ok",
                          "stdout": ("旧成员表为空白灰格（未拿到成员图），作废并重拼"
                                     if not _valid else f"人数由 {_old_n} 改为 {n}，旧成员表作废并重拼")})
            notify()
        except Exception as e:
            sys.stderr.write(f"[mob-sheet] 删除旧表失败: {e}\n")
    faces = ["round", "oval", "long", "square", "heart-shaped", "angular"]
    hairs = ["short neat hair", "medium hair in a topknot", "long hair tied back",
             "close-cropped hair", "hair with a short forelock", "shoulder-length hair"]
    ages = [22, 28, 35, 41, 25, 31, 38, 46]
    zh_face = ["圆脸", "鹅蛋脸", "长脸", "方脸", "心形脸", "棱角脸"]
    zh_hair = ["短发利落", "发髻中发", "长发束后", "寸头", "额前短刘海", "及肩发"]
    # 每任务独立临时目录：固定名 _mob_tmp 会在 finally 里 rmtree，
    # 并行任务会把对方刚写好的 member-*-asset.json 一起删掉。
    tmp_root = cast_dir / _safe_name(char_name) / ("_mob_tmp-%s-%s"
                                       % (_current_job_id() or "cli", uuid.uuid4().hex[:6]))
    tmp_root.mkdir(parents=True, exist_ok=True)
    try:
        for i in range(1, n + 1):
            dst = out_dir / ("member-%02d.v1.png" % i)
            if dst.exists():
                continue
            variant = _deepcopy(asset)
            vid = variant.setdefault("layers", {}).setdefault("identity", {})
            fi = faces[(i - 1) % len(faces)]
            hi = hairs[(i - 1) % len(hairs)]
            ai = ages[(i - 1) % len(ages)]
            vid["en"] = (f"A single {char_name} disciple of the same sect, variant {i} of {n}: "
                         f"{fi} face, {hi}, about {ai} years old, dressed in the identical sect uniform "
                         f"as the other disciples but with a distinct face")
            vid["text"] = (f"同一支队伍中第 {i} 名弟子（与群像同款服制），面貌各异："
                           f"{zh_face[(i - 1) % len(zh_face)]}、{zh_hair[(i - 1) % len(zh_hair)]}、约 {ai} 岁")
            vpath = tmp_root / ("member-%02d-asset.json" % i)
            Path(vpath).write_text(json.dumps(variant, ensure_ascii=False, indent=1), encoding="utf-8")
            if agnes_pool:
                env["AGNES_API_KEY"] = agnes_pool.pick()
            run_fn(f"③gen-{char_name}(member-{i:02d})",
                   [NODE, mjs, "gen", str(vpath), "front-full"], strict=False, timeout=900)
            # gen 按资产已有版本递增写文件（v3/v4…），不能写死 v1。
            _vf = _mob_sheet_version_file(vpath)
            src = (tmp_root / _vf) if _vf else None
            if src and src.exists() and src.stat().st_size > 10000:
                _shutil.copy(src, dst)
        # 补跑缺失成员（agnes 偶发 503）
        for i in range(1, n + 1):
            dst = out_dir / ("member-%02d.v1.png" % i)
            if dst.exists():
                continue
            time.sleep(20)
            vpath = tmp_root / ("member-%02d-asset.json" % i)
            if not vpath.exists():
                continue
            if agnes_pool:
                env["AGNES_API_KEY"] = agnes_pool.pick()
            run_fn(f"③补跑-{char_name}(member-{i:02d})",
                   [NODE, mjs, "gen", str(vpath), "front-full"], strict=False, timeout=900)
            _vf = _mob_sheet_version_file(vpath)
            src = (tmp_root / _vf) if _vf else None
            if src and src.exists() and src.stat().st_size > 10000:
                _shutil.copy(src, dst)
        # 3) 只把「真实拿到」的成员图拼进 sheet；缺的格不占位，避免 focal 指向空白格。
        member_paths = [out_dir / ("member-%02d.v1.png" % i) for i in range(1, n + 1)]
        valid_paths = [p for p in member_paths
                       if p.exists() and p.stat().st_size > 10000]
        made = len(valid_paths)
        if made == 0:
            # 一张都没拿到：绝不生成/登记「六个灰格」的假成功表（历史事故根因）。
            # 清掉可能已存在的坏表与 mob-sheet 视图，让下游回退 front-full 并明确告警。
            _safe_unlink(sheet_path)
            try:
                _a = json.loads(Path(asset_path).read_text(encoding="utf-8"))
                _v = _a.setdefault("outfits", {}).setdefault("default", {}).setdefault("views", {})
                _v.pop("mob-sheet", None)
                _a.setdefault("mob", {})["sheetCount"] = 0
                Path(asset_path).write_text(json.dumps(_a, ensure_ascii=False, indent=1), encoding="utf-8")
            except Exception as e:
                sys.stderr.write(f"[mob-sheet] 清理坏表登记失败: {e}\n")
            steps.append({"name": f"③mob-{char_name}", "status": "warn",
                          "stderr": f"0/{n} 张成员图落盘（gen 未产出或文件为空），已作废空白成员表；"
                                    f"关键帧将回退 front-full。检查 ③gen-{char_name}(member-*) 的报错"})
            notify()
            return
        sheet_ok = False
        try:
            _compose_mob_sheet(valid_paths, sheet_path, made)
            sheet_ok = sheet_path.exists() and _mob_sheet_valid(sheet_path, made)
        except Exception as e:
            sys.stderr.write(f"[mob-sheet] {char_name} 合成失败: {e}\n")
        if not sheet_ok:
            # 兜底：PIL 不可用时按旧逻辑登记 member-* 视图
            asset2 = json.loads(Path(asset_path).read_text(encoding="utf-8"))
            views = asset2.setdefault("outfits", {}).setdefault("default", {}).setdefault("views", {})
            for i in range(1, n + 1):
                fn = "member-%02d.v1.png" % i
                key = "member-%02d" % i
                if (out_dir / fn).exists() and key not in views:
                    views[key] = {
                        "current": 1,
                        "versions": [{"v": 1, "id": f"{char_name}/default/{key}/v1", "file": f"default/{fn}",
                                      "model": "custom:agnes", "seed": 0,
                                      "prompt": "", "negativePrompt": "", "refs": [], "notes": [], "gates": []}],
                    }
            Path(asset_path).write_text(json.dumps(asset2, ensure_ascii=False, indent=1), encoding="utf-8")
            steps.append({"name": f"③mob-{char_name}", "status": "warn" if made < n else "ok",
                          "stdout": f"群体成员 {made}/{n} 人（PIL 不可用，退回登记 member-* 视图）"})
            notify()
            return
        # 4) 合成成功：删除独立成员图，只保留合成表，最小化体积与参考图数量
        for mp in member_paths:
            _safe_unlink(mp)
        asset2 = json.loads(Path(asset_path).read_text(encoding="utf-8"))
        views = asset2.setdefault("outfits", {}).setdefault("default", {}).setdefault("views", {})
        # 清掉旧版遗留的 member-* 视图：分图已删，留着会变成悬空引用，
        # 也会让「只登记 1 张参考图」的意图落空（历史 run 重跑时尤其需要）。
        for k in [k for k in views if k.startswith("member-")]:
            views.pop(k, None)
        fn = "mob-sheet.v1.png"
        if "mob-sheet" not in views:
            views["mob-sheet"] = {
                "current": 1,
                "versions": [{"v": 1, "id": f"{char_name}/default/mob-sheet/v1", "file": f"default/{fn}",
                              "model": "custom:agnes", "seed": 0,
                              "prompt": "", "negativePrompt": "", "refs": [], "notes": [], "gates": []}],
            }
        # 记录「实际成功」的成员数，供关键帧按镜头哈希轮选「本镜以第 k 张脸为主」。
        # 用 made 而非 n：缺图时 focal 不会落在空白格上。
        asset2.setdefault("mob", {})["sheetCount"] = made
        Path(asset_path).write_text(json.dumps(asset2, ensure_ascii=False, indent=1), encoding="utf-8")
        steps.append({"name": f"③mob-{char_name}", "status": "ok" if made == n else "warn",
                      "stdout": f"群体成员合并为单张参考图 mob-sheet（{made}/{n} 张各异面孔，仅占 1 张参考图额度）"})
        notify()
    finally:
        try:
            _shutil.rmtree(tmp_root, ignore_errors=True)
        except SystemExit:
            # safe-delete 守卫的 SystemExit 不是 OSError，ignore_errors 挡不住；
            # 漏过去会杀掉整个 job 线程。临时目录删不掉就留着。
            pass


def _infer_gender_from_source(*texts):
    """从原文/大纲/角色卡的确定性线索判性别，返回 'male' / 'female' / ''（无线索或冲突）。"""
    blob = " ".join(str(t) for t in texts if t)
    # 「其他/他人」里的「他」不是性别线索，先剔除，避免把中性文本误判成 male
    for w in ("其他", "其它", "他人", "他方", "排他"):
        blob = blob.replace(w, "")
    f = any(w in blob for w in _GENDER_FEMALE_WORDS)
    m = any(w in blob for w in _GENDER_MALE_WORDS)
    if f and not m:
        return "female"
    if m and not f:
        return "male"
    return ""


def _fix_cast_gender(cast, outline=None, steps=None, notify=None):
    """②角色档案填充后的**性别自愈门**：persona.gender 与原文/大纲线索矛盾时按原文纠正。

    只认确定性线索（女主/男主/少女/少年/女子/男子…），线索冲突或全无时保持原值不动，
    避免把「死士统领」这类中性称谓硬改成女性。纠正结果会作为 ② 的一个步骤显示。
    """
    o_chars = {c.get("name"): c for c in ((outline or {}).get("characters") or [])}
    fixed = []
    for c in cast.get("characters", []):
        name = c.get("name") or c.get("id")
        p = c.setdefault("persona", {})
        # 用户任务设定里 `姓名｜男/女` 是最高优先级的确定性事实，直接信用户、跳过自愈。
        # 否则会被 appearance/habits 里的亲属称谓带偏（实测：赵凯「证件夹里夹着女儿的照片」
        # 命中「女儿」→ 被自愈从 male 改成 female）。这是确定值，不需要词表再猜一遍。
        if p.get("briefSource") == "user_brief" and str(p.get("gender") or "").strip():
            continue
        oc = o_chars.get(name) or {}
        g = _infer_gender_from_source(
            oc.get("from"), oc.get("role"), oc.get("arc"),
            c.get("from"), c.get("aliases"), c.get("seedNote"), c.get("oneLiner"),
            p.get("identity"), p.get("appearance"), p.get("temperament"),
            p.get("motivation"), p.get("arc"), p.get("relationships"), p.get("evidence"))
        cur = str(p.get("gender") or "").strip().lower()
        if g and cur != g:
            p["gender"] = g
            fixed.append(f"{name}: {cur or '空'}→{g}")
    if fixed and steps is not None:
        steps.append({"name": "②角色档案(性别自愈)", "status": "ok",
                      "stdout": "依据原文/大纲纠正性别：" + "、".join(fixed)})
        if notify:
            notify()
    return fixed


def _rel_from_text(text, names=()):
    """把「一句一条」的关系文本转成 schema.md 约定的 {name, relation} 对象。

    报告渲染器和关系图谱都按对象读；字符串会被渲染成空 <dt>/<dd>，图谱 0 条边。
    """
    text = str(text).strip()
    if not text:
        return None
    for nm in sorted((str(n) for n in names if n), key=len, reverse=True):
        if nm in text:
            return {"name": nm, "relation": text}
    m = re.match(r'^([^：:—\-，,]{1,14})[：:]\s*(.+)$', text)
    if m:
        return {"name": m.group(1).strip(), "relation": m.group(2).strip()}
    return {"name": "其他", "relation": text}


def _ensure_voice(ch):
    """voice 七字段确定性兜底（只补空，不覆盖已有内容）。

    与 novel-characters.mjs 的 deriveVoice 同口径：② 历史版本没有音色生成步骤，
    导致报告「声音」卡片整块空白；这里按性别/年龄/性情推导一份可用的默认值。
    """
    p = ch.get("persona") or {}
    v = ch.setdefault("voice", {})
    g = str(p.get("gender") or "").lower()
    female = ("female" in g) or ("女" in g)
    m = re.search(r'\d+', str(p.get("ageRange") or ""))
    yrs = int(m.group(0)) if m else 0
    old, young = yrs >= 50, 0 < yrs <= 25
    temper = re.split(r'[。；;]', str(p.get("temperament") or ""))[0].strip()
    traits = "、".join([str(x) for x in (p.get("personality") or []) if str(x).strip()][:2])
    if female:
        timbre = "偏低沉、略带沙哑的女中音" if old else ("清亮柔和的少女音" if young else "清润平和的女中音")
        pitch = "中偏低" if old else "中等偏高"
        en_tone = "low, slightly husky contralto" if old else "clear, soft mezzo-soprano"
    else:
        timbre = "低沉沙哑、带喉音的男中低音" if old else ("清朗干净的青年男声" if young else "沉稳扎实的男中音")
        pitch = "低" if old else "中偏低"
        en_tone = "low, gravelly bass-baritone" if old else "steady, grounded baritone"
    en_age = "older" if old else ("young" if young else "middle-aged")
    derived = {
        "timbre": timbre,
        "pitch": pitch,
        "pace": "偏快，句尾收得利落" if re.search(r'急|烈|躁|锐|厉', traits + temper) else "平稳舒缓，句间留有气口",
        "accent": "标准官话，不带明显地域口音，咬字清楚",
        "emotion": traits or (temper[:16] or "克制内敛"),
        "referenceHint": (f"像「{re.sub(r'^如', '', temper)[:20]}」那样的人" if temper else "与人物气质相符的沉静叙述声"),
        "prompt": (f"A {en_age} {'female' if female else 'male'} voice, {en_tone}. "
                   "Measured pace, clear diction, restrained emotion, neutral accent, no exaggerated acting."),
    }
    for k in VOICE_FIELDS:
        if not str(v.get(k) or "").strip():
            v[k] = derived[k]
    return v


def _normalize_cast_existing(ch, names=()):
    """② 重跑时对已成型角色做轻量修正（不调 LLM）：关系转对象、voice 补空。"""
    p = ch.setdefault("persona", {})
    rs = p.get("relationships")
    if isinstance(rs, list) and any(isinstance(x, str) for x in rs):
        out = []
        for x in rs:
            if isinstance(x, dict) and str(x.get("name") or "").strip():
                out.append({"name": str(x["name"]).strip(), "relation": str(x.get("relation") or "").strip()})
            else:
                r = _rel_from_text(x, names)
                if r:
                    out.append(r)
        p["relationships"] = out
    _ensure_voice(ch)


def _fill_cast_persona(cast_file, outline_file, bible, cfg, spec, steps, notify=None,
                       should_stop=None, novel_text=None):
    from creative_flow import parse_task_brief, _apply_task_brief, _cast_batch_size, _persona_intro_block, _apply_persona_data  # noqa: F401
    """②角色 的 LLM 填充步：把 cast.json 里空着的 persona 补全。

    为什么必须有这一步：② seed 只写 seedNote，persona.identity/appearance 全空；
    下游 ③圣经卡（intake）和 ⑦分镜（角色 look）都从这里取外貌，取到空串就只能让模型
    自由发挥——这是「死士首领被画成现代刺客」「分镜画面跑偏」的源头。

    请求数优化（2026-11-10）：从「每角色一次 LLM」改为「每 K 个角色一次批量 LLM」，
    请求数 N → ceil(N/K)（K 由 cfg.cast_persona_batch 控制，默认 4，1=旧串行）。
    整批失败 / 解析失败 / 模型漏吐某角色 → 该角色自动降级为单角色串行重试，
    因此批量省请求不以牺牲补全率为代价。steps 按原角色顺序追加，前端无感。

    用户设定优先（2026-11-10）：若 novel_text 里带「任务设定 / 人物档案」区（书名/题材/
    样貌/穿着/声音/小动作/随身物），先用纯代码解析并确定性回填——这些是用户写死的确定值，
    不该让 LLM 凭空推断（实测把「藏青夹克+左眉旧疤+档案柜钥匙」编成「运动鞋+腕表」）。
    设定已完整覆盖的角色跳过 LLM，只有没写到的角色/字段才走上面的分批提取。
    唯一仍需 LLM 的是把「声音中文描述」中译英成 TTS 的 voice.prompt，合并成 1 次批量调用。
    """
    try:
        cast = json.loads(Path(cast_file).read_text(encoding="utf-8"))
    except Exception as e:
        return 0, f"读取 cast.json 失败: {e}"
    try:
        outline = json.loads(Path(outline_file).read_text(encoding="utf-8"))
    except Exception:
        outline = {}
    o_chars = {c.get("name"): c for c in (outline.get("characters") or [])}
    characters = cast.get("characters", [])
    names = [str(x.get("name") or "") for x in characters]
    bible_txt = bible_block(bible)
    outline_dirty = False

    # ── 阶段 0：用户任务设定优先（纯代码，不调 LLM）──────────────────
    brief_filled, need_voice = set(), []
    parsed = parse_task_brief(novel_text) if novel_text else {}
    if parsed.get('profiles') or parsed.get('top'):
        brief_filled, need_voice = _apply_task_brief(cast, outline, parsed)
        outline_dirty = bool(parsed.get('top'))
        if brief_filled:
            sys.stderr.write(
                f"[persona-fill] 用户设定区覆盖 {len(brief_filled)} 个角色档案："
                f"{'、'.join(sorted(brief_filled))}（跳过其 LLM 提取）\n")

    # 无 LLM 配置时：设定回填已生效也要全部写回，不能因缺 spec 就整段 return 丢掉
    if not spec:
        if outline_dirty:
            try:
                Path(outline_file).write_text(
                    json.dumps(outline, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception as e:
                sys.stderr.write(f"[persona-fill] 写回大纲失败: {e}\n")
        if brief_filled:
            try:
                Path(cast_file).write_text(
                    json.dumps(cast, ensure_ascii=False, indent=1), encoding="utf-8")
            except Exception as e:
                sys.stderr.write(f"[persona-fill] 写回 cast 失败: {e}\n")
        return len(brief_filled), "（无 LLM 配置，仅采用用户任务设定）" if brief_filled \
            else "（无 LLM 配置，跳过 persona 填充）"

    # ── 阶段 1：确定性预处理 + 收集待填角色 ──────────────────────────
    # 即使档案已齐也顺手修正宽格式关系与空 voice（纯确定性、不调 LLM）；
    # 与旧版一致：这一步对所有角色都做，然后已有 identity+appearance 的跳过。
    pending = []   # [(c, oc, declared_gender, name), ...] 仅含真正要调 LLM 的角色
    already = []   # [(name, c), ...] 已齐、无需调用的角色（仍要记 step）
    for c in characters:
        if should_stop and should_stop():
            raise _PipelineCancelled("用户取消（②角色档案 LLM 填充中断）")
        name = c.get("name") or c.get("id")
        p = c.setdefault("persona", {})
        _normalize_cast_existing(c, names)
        if (p.get("identity") or "").strip() and (p.get("appearance") or "").strip():
            # 用户设定覆盖的角色也进 already，但单独标注来源（前端 step 文案区分）
            already.append((name, c))
            continue
        oc = o_chars.get(name) or {}
        # 大纲 characters[].from 里的「女主 / 男主」是结构化事实，直接定性别，
        # 不让 LLM 按「神子/天才弟子」这类中性称谓去猜（如意被判成 male 的根因）。
        declared_gender = _infer_gender_from_source(
            oc.get("from"), oc.get("role"), oc.get("arc"),
            c.get("from"), c.get("seedNote"), c.get("oneLiner"))
        if declared_gender:
            p["gender"] = declared_gender
        pending.append((c, oc, declared_gender, name))

    K = _cast_batch_size(cfg)
    ok_map = {}    # id(cast条目) -> bool  每个待填角色是否补齐
    llm_calls = 0  # 实际 LLM 请求数（用于日志/验证）

    # ── 阶段 2：单角色降级/串行路径（K=1 或整批失败时复用）──────────
    def _fill_single(c, oc, declared_gender, name):
        """旧版行为：一个角色两次机会，每次一次单角色 LLM 调用。返回是否补齐。"""
        nonlocal llm_calls
        p = c.setdefault("persona", {})
        intro = _persona_intro_block(c, oc, declared_gender)
        prompt = (
            "你是短剧角色设定师。请补全下面这个角色的档案（persona），供后续生成角色形象与分镜使用。\n\n"
            f"{intro}\n{bible_txt}\n{_PERSONA_SCHEMA_BLOCK}")
        for attempt in range(2):
            if should_stop and should_stop():
                raise _PipelineCancelled("用户取消（②角色档案 LLM 填充中断）")
            try:
                llm_calls += 1
                content = _llm_chat(prompt, cfg, spec, max_tokens=1600)
                if _apply_persona_data(c, _repair_json(content), declared_gender, names):
                    return True
            except Exception as e:
                sys.stderr.write(f"[persona-fill] {name} 第 {attempt+1} 次失败: {e}\n")
        _ensure_voice(c)  # 彻底失败也别留空 voice 卡片
        return bool((p.get("appearance") or "").strip())

    # ── 阶段 3：分批合并 ──────────────────────────────────────────────
    # 每批一次 LLM，要求返回 {"characters":[{"id":..., ...persona}, ...]}，按 id 对齐回填。
    # 单批 max_tokens = K×1600（cap 12000），与单角色 1600 同口径线性放大。
    for bi in range(0, len(pending), K):
        if should_stop and should_stop():
            raise _PipelineCancelled("用户取消（②角色档案 LLM 填充中断）")
        batch = pending[bi:bi + K]
        if K == 1:
            c, oc, dg, name = batch[0]
            ok_map[id(c)] = _fill_single(c, oc, dg, name)
            continue
        # 构造批量 prompt：共享 schema/bible/硬性要求只写一次，K 个角色各自注入个性化片段
        intros = []
        for idx, (c, oc, dg, name) in enumerate(batch, 1):
            intros.append(f"【角色 {idx}】\nid: {c.get('id') or name}\n{_persona_intro_block(c, oc, dg)}")
        id_list = "、".join(f"`{c.get('id') or nm}`" for c, _oc, _dg, nm in batch)
        prompt = (
            f"你是短剧角色设定师。请**一次性**补全下面 {len(batch)} 个角色的档案（persona），"
            "供后续生成角色形象与分镜使用。\n\n"
            + "\n\n".join(intros) + f"\n\n{bible_txt}\n"
            + _PERSONA_SCHEMA_BLOCK.replace(
                '输出严格 JSON（不要 Markdown 围栏、不要解释）：',
                '输出严格 JSON（不要 Markdown 围栏、不要解释）：**顶层必须是对象，含 characters 数组**，'
                f'每个元素是该角色的完整档案且**必须带 id 字段**（取值只能是本批 id 之一：{id_list}），'
                '严格按给定 id 对应角色，不得漏项、不得串角：\n'
                '{"characters": [{"id": "本批某个id", "gender": "...", ...其余字段同下}, ...]}\n\n'
                '字段规范（对每个元素生效）：')
        )
        # 整批一次调用（含 2 次内部重试由 _llm_chat 负责）
        batch_data = None
        for attempt in range(2):
            try:
                llm_calls += 1
                content = _llm_chat(prompt, cfg, spec, max_tokens=min(K * 1600 + 400, 12000))
                parsed = _repair_json(content)
                if isinstance(parsed, dict) and isinstance(parsed.get("characters"), list):
                    batch_data = parsed["characters"]
                    break
                if isinstance(parsed, list):  # 容错：模型直接吐数组
                    batch_data = parsed
                    break
            except Exception as e:
                sys.stderr.write(f"[persona-fill] 第 {bi//K+1} 批 第 {attempt+1} 次失败: {e}\n")
        # 按 id 对齐：id -> data；重复 id 取第一个。缺 id / 未知 id 的项丢弃。
        by_id = {}
        if batch_data:
            for item in batch_data:
                if isinstance(item, dict):
                    _id = str(item.get("id") or "").strip()
                    if _id and _id not in by_id:
                        by_id[_id] = item
        # 回填成功的标记；未补齐的角色进降级队列
        need_fallback = []
        for c, oc, dg, name in batch:
            _key = str(c.get("id") or name)
            data = by_id.get(_key)
            if data is not None and _apply_persona_data(c, data, dg, names):
                ok_map[id(c)] = True
            else:
                need_fallback.append((c, oc, dg, name))
        # 批级失败 / 模型漏吐 → 逐个串行重试（保证补全率不因合并而下降）
        if need_fallback:
            sys.stderr.write(
                f"[persona-fill] 第 {bi//K+1} 批有 {len(need_fallback)} 个角色未补齐，降级逐角色重试\n")
            for c, oc, dg, name in need_fallback:
                ok_map[id(c)] = _fill_single(c, oc, dg, name)

    # ── 阶段 3.5：用户设定角色的「声音」中译英 → voice.prompt（合并成 1 次批量 LLM）──
    # 这是设定区唯一仍需生成的东西：TTS 引擎吃英文 voice.prompt，而用户只给了中文描述。
    # 失败/漏吐不阻断——_ensure_voice 已按性别/年龄给了确定性英文兜底。
    by_name = {str(c.get('name') or c.get('id')): c for c in characters}
    if need_voice and spec:
        _voice_items = [(n, t) for n, t in need_voice if n in by_name]
        if _voice_items:
            _vp_lines = "\n".join(f"- {n}：{t}" for n, t in _voice_items)
            _vp_prompt = (
                "你是配音音色设计师。把下面每个角色的中文声音描述，转写为一条紧凑的英文 "
                "TTS voice design prompt，供音色生成引擎使用。只描述音色/音高/语速/情绪基调，"
                "不要写任何台词、不要引号、不要人名，每条不超过 350 字符。\n\n"
                "输出严格 JSON（不要 Markdown 围栏、不要解释）：\n"
                '{"voices": [{"name": "角色名", "prompt": "English voice design prompt"}, ...]}\n\n'
                f"角色声音描述：\n{_vp_lines}")
            try:
                llm_calls += 1
                _vp = _repair_json(_llm_chat(_vp_prompt, cfg, spec, max_tokens=1800))
                _vp_map = {}
                if isinstance(_vp, dict) and isinstance(_vp.get('voices'), list):
                    for it in _vp['voices']:
                        if isinstance(it, dict) and str(it.get('name') or '').strip():
                            _vp_map[str(it['name']).strip()] = str(it.get('prompt') or '').strip()
                for n, _t in _voice_items:
                    if _vp_map.get(n):
                        by_name[n].setdefault('voice', {})['prompt'] = _vp_map[n]
            except Exception as e:
                sys.stderr.write(f"[persona-fill] voice.prompt 批量中译英失败（用确定性兜底）: {e}\n")

    # ── 阶段 4：按原角色顺序记 step（前端无感）+ 二级性别自愈 + 写回 ──
    filled = 0
    if steps is not None:
        for name, c in already:
            _from_brief = (c.get("persona", {}).get("briefSource") == "user_brief")
            steps.append({"name": f"②角色档案-{name}", "status": "ok",
                          "stdout": ("采用用户设定：" if _from_brief else "")
                                    + (c.get("persona", {}).get("appearance") or "")[:80]})
        for c, _oc, _dg, name in pending:
            ok = ok_map.get(id(c), False)
            if ok:
                filled += 1
            steps.append({"name": f"②角色档案-{name}", "status": "ok" if ok else "warn",
                          "stdout": (c.get("persona", {}).get("appearance") or "")[:80]})
        if notify:
            notify()
    else:
        filled = sum(1 for c, _o, _d, _n in pending if ok_map.get(id(c), False))
    # 二级自愈：即使 LLM 把 gender 写反，也按原文/大纲/evidence 的确定性线索纠正回来。
    # 放在写回之前，保证 ③圣经卡读到的是正确性别。设定里已带精确性别的角色不会被推翻
    # （_fix_cast_gender 只在有确定性反证时才改，用户设定本身就是最高优先级证据）。
    _fix_cast_gender(cast, outline, steps, notify)
    try:
        Path(cast_file).write_text(json.dumps(cast, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:
        sys.stderr.write(f"[persona-fill] 写回失败: {e}\n")
    if outline_dirty:
        try:
            Path(outline_file).write_text(
                json.dumps(outline, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            sys.stderr.write(f"[persona-fill] 写回大纲(题材/书名)失败: {e}\n")
    _mode = "串行(K=1)" if K == 1 else f"批量(K={K})"
    _brief_note = f"；用户设定优先 {len(brief_filled)} 角色" if brief_filled else ""
    return (filled + len(brief_filled),
            f"补全 {filled + len(brief_filled)} 个角色的 persona（{_mode}，"
            f"{len(pending)} 待填 / {llm_calls} 次 LLM 调用{_brief_note}）")


