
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

_VISUAL_DELIVERY_WORDS = ("盯着", "凝视", "望向", "后仰", "前倾", "逼近",
                          "皱眉", "抬头", "低头", "转身", "抬手", "侧身",
                          "看向", "看了一眼", "目光", "眼神")


_BEAT_DEDUP_MIN_LINE = 8


def ensure_scene_action(flow):
    """给纯对白场补一个最小、不臆造剧情的动作拍，返回 flow（就地改）。
    ① 优先从该场台词已有的**可视 delivery**（盯着…/微微后仰…）派生——表演提示
       本就是画面信息；② 无可视 delivery → 用本场第一个角色 + 通用画面兜底
       「{角色}看着对方，继续说」（任何对白场都成立；动作拍没有音色问题，
       只是给美术一个画面锚点，不是给台词猜说话人）。"""
    if not isinstance(flow, list) or not flow:
        return flow
    has_action = any(
        isinstance(f, dict) and isinstance(f.get("action"), str)
        and f.get("action").strip() and not f.get("line")
        for f in flow)
    if has_action:
        return flow
    visual = None
    for f in flow:
        if not isinstance(f, dict):
            continue
        dl = str(f.get("delivery") or "").strip()
        hit = next((w for w in _VISUAL_DELIVERY_WORDS if w in dl), None)
        if hit:
            visual = dl
            break
    if not visual:
        who = next((f.get("speaker") for f in flow
                    if isinstance(f, dict) and f.get("speaker")), None)
        visual = f"{who}看着对方，继续说" if who else "众人相对而立，继续交谈"
    flow.insert(0, {"action": visual})
    return flow


def _beat_key(beat, min_line_chars=_BEAT_DEDUP_MIN_LINE):
    """一拍的去重指纹；返回 None = 这一拍不参与去重。

    动作拍按原文认，台词拍按「说话人 + 台词」认且只认 ≥8 字的（短应答允许重复）。
    delivery 不参与指纹：同一句台词换一条表演提示仍算复述（画面/台词都重复了）。
    """
    if not isinstance(beat, dict):
        return None
    act = beat.get("action")
    if isinstance(act, str) and act.strip():
        return ("a", act.strip())
    line = beat.get("line")
    if isinstance(line, str) and len(line.strip()) >= max(1, int(min_line_chars)):
        return ("l", str(beat.get("speaker") or ""), line.strip())
    return None


def dedupe_scene_flow(flow, min_line_chars=_BEAT_DEDUP_MIN_LINE):
    """把同一场里**完全重复**的拍只留第一处（相邻与隔几拍都算），返回新列表。

    为什么：模型写长戏时会「复述」——同一条动作、同一句台词过几拍再抄一遍。
    实测《门没锁》EP2 第 1 场 10 拍里 2 拍是前文原文复制；EP10 一整场 32 拍里
    8 拍是复制。留着只会让估时虚高、画面重复。
    刻意不动的：短台词（< 8 字，如「……」「嗯。」）允许重复；台词相同但说话人
    不同不算重复（那是两个人各说一遍，可能是有意的）。
    """
    if not isinstance(flow, list) or not flow:
        return flow
    seen = set()
    out = []
    for b in flow:
        k = _beat_key(b, min_line_chars)
        if k is not None:
            if k in seen:
                continue
            seen.add(k)
        out.append(b)
    return out


def merge_new_beats(existing, incoming, min_line_chars=_BEAT_DEDUP_MIN_LINE):
    """补拍合并前的过滤：丢掉与已有节拍重复、以及本批自己重复的拍。

    返回 (kept, dropped)。补拍端是「复述式注水」的重灾区——模型为了让时长够，
    会把原剧本的动作原文抄回来再加一句一个词的台词（实测「陆沉快步走到档案架前…
    / 位置。」「…/ 盒。」）。这种拍必须丢掉：它不推进剧情，却把估时算够了。
    """
    seen = set()
    for b in (existing or []):
        k = _beat_key(b, min_line_chars)
        if k is not None:
            seen.add(k)
    kept = []
    dropped = 0
    for b in (incoming or []):
        k = _beat_key(b, min_line_chars)
        if k is not None:
            if k in seen:
                dropped += 1
                continue
            seen.add(k)
        kept.append(b)
    return kept, dropped


def _is_action_beat(beat):
    return (isinstance(beat, dict) and isinstance(beat.get("action"), str)
            and bool(beat["action"].strip()) and not beat.get("line"))


def split_oversize_scenes(episode, max_beats=20):
    """把单场拍数超过上限的场次就地拆成多个**同 sceneId** 的连续场次（原地改）。

    为什么要拆：提示词已写「单场堆 20 拍以上不算合格」，模型仍会一口气写 30+ 拍
    （实测 EP10 一场 32 拍，把大纲里的四处地点压进同一个置景）。一场 30 多拍在
    分镜阶段就是 30 多个镜头挂同一个场景锚点，节奏与出图都糊。
    只切 flow，场次字段（sceneId / lighting / characters / props）原样复制——
    sceneId 不变，美术锚点、场景图、分镜对场景的引用全不受影响，等于把一场按
    机位拆成几段。切点尽量落在动作拍上（每段开头是画面动作），每段保证有动作拍。
    返回拆出来的场次数（0 = 没有场次需要拆）。
    """
    if not isinstance(episode, dict):
        return 0
    scenes = episode.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        return 0
    try:
        cap = max(1, int(max_beats))
    except (TypeError, ValueError):
        cap = 20
    out = []
    splits = 0
    for sc in scenes:
        flow = sc.get("flow") if isinstance(sc, dict) else None
        if not isinstance(flow, list) or len(flow) <= cap:
            out.append(sc)
            continue
        n_parts = (len(flow) + cap - 1) // cap
        action_starts = [i for i, b in enumerate(flow) if i > 0 and _is_action_beat(b)]
        cuts = []
        for k in range(1, n_parts):
            target = (k * len(flow)) // n_parts
            if action_starts:
                cut = min(action_starts, key=lambda i: (abs(i - target), i))
            else:
                cut = target
            if 0 < cut < len(flow):
                cuts.append(cut)
        cuts = sorted(set(cuts))
        if not cuts:
            out.append(sc)
            continue
        parts, start = [], 0
        for c in cuts + [len(flow)]:
            parts.append(flow[start:c])
            start = c
        # 每段都得有动作拍（否则 has-action 门会红）；纯台词的尾段并回上一段。
        merged = []
        for p in parts:
            if merged and not any(_is_action_beat(b) for b in p):
                merged[-1].extend(p)
            else:
                merged.append(list(p))
        # 头段纯台词（切点全落在第一个动作拍之前）也一样处理：并进下一段，保住顺序。
        while len(merged) > 1 and not any(_is_action_beat(b) for b in merged[0]):
            merged[1] = merged[0] + merged[1]
            merged.pop(0)
        if len(merged) <= 1:
            out.append(sc)
            continue
        for p in merged:
            seg = dict(sc)
            seg["flow"] = p
            out.append(seg)
        splits += len(merged) - 1
    if splits:
        episode["scenes"] = out
    return splits


def remap_hook_beat(episode, beat):
    """拆场后把 hookBeat 认领跟着那一拍对象走到新位置（按身份找，不按序号猜）。

    拆场会重排场号/拍号，认领必须跟着节拍本体走；找不到（那一拍被别的修复端删了）
    就原样保留，交给 `_fix_script_gates` 的兜底逻辑改回 [1, 1]。
    """
    if beat is None or not isinstance(episode, dict):
        return (episode or {}).get("hookBeat")
    for si, sc in enumerate(episode.get("scenes") or []):
        fl = sc.get("flow") if isinstance(sc, dict) else None
        if not isinstance(fl, list):
            continue
        for bi, b in enumerate(fl):
            if b is beat:
                episode["hookBeat"] = [si + 1, bi + 1]
                return episode["hookBeat"]
    return episode.get("hookBeat")


def parse_task_brief(novel_text):
    """从用户提供的「任务设定」原文里确定性提取顶层设定 + 人物档案，纯代码不调 LLM。

    识别两块（都可选，识别不到就返回空、由调用方优雅降级回全 LLM）：
      1) 顶层：书名 / 题材 / 总字数 / 一句话简介（形如 `题材：都市现实悬疑`）
      2) 人物档案区：以含「人物档案」的行开头，角色头 `姓名｜性别，年龄`（也兼容 `姓名|性别，NN岁`），
         其后 `样貌/穿着/声音/小动作/随身物：...` 归到该角色，直到下一个角色头或区块结束。
      另取「人物简要」区里的 `姓名：一句定位` 作为 identity 候选。

    返回：{"top": {"title","genre","wordCount","oneLiner"}, "profiles": {name: {...}},
           "briefs": {name: "一句定位"}}
    profiles[name] = {"gender":"male|female","age":int|None,"样貌","穿着","声音","小动作","随身物"}
    """
    out = {"top": {}, "profiles": {}, "briefs": {}}
    text = str(novel_text or '')
    lines = text.splitlines()

    # ── 1) 顶层键值（整篇扫描，取首次非空）──
    top_keys = {'书名': 'title', '题材': 'genre', '总字数': 'wordCount', '一句话简介': 'oneLiner'}
    for ln in lines:
        s = ln.strip()
        if '：' not in s and ':' not in s:
            continue
        k, _, v = s.partition('：') if '：' in s else s.partition(':')
        k, v = k.strip(), v.strip()
        if k in top_keys and v and top_keys[k] not in out['top']:
            out['top'][top_keys[k]] = v

    # ── 2) 区块边界：「人物简要」区 + 「人物档案」区 ──
    brief_start = brief_end = None
    prof_start = None
    for i, ln in enumerate(lines):
        s = ln.strip()
        if '人物简要' in s and brief_start is None:
            brief_start = i + 1
        elif ('人物档案' in s or '人物设定' in s or '角色档案' in s) and prof_start is None:
            prof_start = i + 1
            if brief_start is not None and brief_end is None:
                brief_end = i
    if brief_start is not None and brief_end is None:
        brief_end = prof_start if prof_start is not None else len(lines)

    # ── 3) 人物简要：姓名：定位（排除“书名/题材/简介”等顶层键）──
    if brief_start is not None:
        for ln in lines[brief_start:brief_end]:
            s = ln.strip()
            if not s or '：' not in s:
                continue
            k, _, v = s.partition('：')
            k, v = k.strip(), v.strip()
            if not k or not v or k in top_keys or any(t in k for t in ('简要', '非正文', '说明')):
                continue
            if len(k) <= 12 and re.fullmatch(r'[\u4e00-\u9fa5A-Za-z·\s]{1,12}', k):
                out['briefs'].setdefault(k, v)

    # ── 4) 人物档案区 ──
    if prof_start is None:
        return out
    head_re = re.compile(r'^\s*([^｜|\s][^｜|]{0,20}?)\s*[｜|]\s*(男|女)\s*[，,\s]\s*([^，,\s]{1,10}?岁)')
    field_keys = ('样貌', '外貌', '穿着', '着装', '衣着', '声音', '小动作', '习惯', '随身物', '随身物品')
    cur = None
    for ln in lines[prof_start:]:
        s = ln.strip()
        if not s:
            continue
        hm = head_re.match(s)
        if hm:
            name, gender_cn, age_cn = hm.group(1).strip(), hm.group(2), hm.group(3)
            out['profiles'][name] = {
                'gender': 'female' if gender_cn == '女' else 'male',
                'age': _cn_age_to_int(age_cn),
                '样貌': '', '穿着': '', '声音': '', '小动作': '', '随身物': '',
            }
            cur = name
            continue
        fk, _, fv = s.partition('：') if '：' in s else s.partition(':')
        fk, fv = fk.strip(), fv.strip()
        if cur and fk in field_keys and fv:
            # 把「外貌/着装/衣着/习惯」归并到标准键
            std = {'外貌': '样貌', '着装': '穿着', '衣着': '穿着',
                   '习惯': '小动作', '随身物品': '随身物'}.get(fk, fk)
            out['profiles'][cur][std] = (out['profiles'][cur].get(std, '') + ' ' + fv).strip()

    # 丢弃完全没有正文细节的空壳（只匹配到角色头但没跟字段）
    out['profiles'] = {k: v for k, v in out['profiles'].items()
                       if any(v.get(f) for f in ('样貌', '穿着', '声音', '小动作', '随身物'))}
    return out


def _apply_brief_top_to_outline(outline_file, novel_text):
    """①大纲一落地就用 input.txt 顶层设定（书名/题材）确定性覆盖 outline.json。

    前移到 ①b 世界观锚之前，让 build_bible 拿到用户写死的题材（如「都市现实悬疑」
    而不是 LLM 猜的「都市悬疑」），题材锁/服制约束方向才正确。幂等、只改这两个键、
    失败不阻断。返回实际改动说明（供 step 显示），没改返回空串。
    """
    if not novel_text:
        return ""
    top = (parse_task_brief(novel_text) or {}).get('top') or {}
    if not (top.get('title') or top.get('genre')):
        return ""
    try:
        p = Path(outline_file)
        ol = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        sys.stderr.write(f"[brief-top] 读 outline 失败: {e}\n")
        return ""
    changed = []
    if top.get('title') and ol.get('source') != top['title']:
        ol['source'] = top['title']
        changed.append(f"书名={top['title']}")
    if top.get('genre'):
        params = ol.setdefault('params', {})
        if isinstance(params, dict) and params.get('genre') != top['genre']:
            params['genre'] = top['genre']
            changed.append(f"题材={top['genre']}")
    if changed:
        try:
            p.write_text(json.dumps(ol, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as e:
            sys.stderr.write(f"[brief-top] 写回 outline 失败: {e}\n")
            return ""
    return "、".join(changed)


def _apply_task_brief(cast, outline, parsed):
    """把 parse_task_brief 的结果确定性地回填进 cast / outline（纯代码，不调 LLM）。

    只覆盖「设定里确实写了」的字段，缺的留给后续 LLM 流程。返回：
      filled_names: set[str]  已被设定完整覆盖（identity+appearance 都有）的角色名，
                              调用方据此把它们从 pending 里剔除、跳过 LLM。
      need_voice:  list[(name, 声音中文原文)]  需要中译英生成 voice.prompt 的角色。

    字段映射（对齐 cast schema，见 references/schema.md）：
      样貌 + 穿着 + 随身物 → persona.appearance（外貌与常服；随身物是可画细节，十视图 ZONE B 也吃）
      小动作               → persona.habits（schema 明确=习惯动作/随身小动作，③/⑦ 读它做角色区分）
      声音                 → persona.temperament（气质，report 读）+ voice 中文六字段粗填
      精确年龄 / 性别       → persona.ageRange / gender（不再被 LLM 压成区间/猜错）
      人物简要一句         → persona.identity
      顶层书名 / 题材       → outline.source / outline.params.genre（世界观锚、题材锁方向正确）
    并打 persona.briefSource="user_brief" 标记，供 ⑥intake 出图时升级为「逐字照抄」权威锁。
    """
    filled, need_voice = set(), []
    if not isinstance(parsed, dict):
        return filled, need_voice
    top = parsed.get('top') or {}
    profiles = parsed.get('profiles') or {}
    briefs = parsed.get('briefs') or {}

    # ── 顶层：题材/书名覆盖（用用户确定值，覆盖 LLM 从原文猜的）──
    if isinstance(outline, dict):
        if top.get('title'):
            outline['source'] = top['title']
        if top.get('genre'):
            params = outline.setdefault('params', {})
            if isinstance(params, dict):
                params['genre'] = top['genre']

    by_name = {str(c.get('name') or c.get('id')): c for c in (cast.get('characters') or [])}
    for name, pf in profiles.items():
        c = by_name.get(name)
        if c is None:
            continue  # 设定里有、大纲里没有的角色：忽略（大纲决定谁进谁不进）
        p = c.setdefault('persona', {})
        # appearance：样貌 + 穿着 + 随身物，原文照抄不改写
        appearance = ' '.join(str(pf.get(k) or '').strip() for k in ('样貌', '穿着', '随身物')).strip()
        if appearance:
            p['appearance'] = appearance
        if pf.get('小动作'):
            p['habits'] = pf['小动作'].strip()
        if pf.get('声音'):
            p['temperament'] = pf['声音'].strip()
        if pf.get('gender'):
            p['gender'] = pf['gender']
        if pf.get('age'):
            p['ageRange'] = f"{pf['age']}岁"
        if briefs.get(name):
            p['identity'] = briefs[name].strip()
        # voice 中文六字段：从声音描述粗填关键词，保证 report/⑥ 不空；英文 prompt 另由一次 LLM 补
        voice_txt = str(pf.get('声音') or '').strip()
        if voice_txt:
            v = c.setdefault('voice', {})
            v['timbre'] = voice_txt
            if re.search(r'中低音|低沉|男中|低\b', voice_txt):
                v['pitch'] = '中偏低'
            elif re.search(r'清亮|高|女中|偏清', voice_txt):
                v['pitch'] = '中等偏高'
            if re.search(r'语速快|语速急|快而急|快，', voice_txt):
                v['pace'] = '偏快，句间紧凑'
            elif re.search(r'语速慢|慢条斯理|句尾向下压', voice_txt):
                v['pace'] = '偏慢，句尾下沉'
            v['emotion'] = v.get('emotion') or '克制'
            need_voice.append((name, voice_txt))
        # 证据 + 来源标记：⑥ 出图据此把 appearance 升级为权威逐字照抄
        ev = p.setdefault('evidence', [])
        if isinstance(ev, list):
            src_note = f"来自用户提供的任务设定（{name} 人物档案，非推断）"
            if src_note not in ev:
                ev.insert(0, src_note)
        p['briefSource'] = 'user_brief'
        # image.prompt 同步（只读 image.prompt 的下游也拿到设定）
        if appearance:
            img = c.setdefault('image', {})
            if not str(img.get('prompt') or '').strip():
                img['prompt'] = appearance

        if str(p.get('identity') or '').strip() and str(p.get('appearance') or '').strip():
            filled.add(name)
    return filled, need_voice


def _persona_intro_block(c, oc, declared_gender):
    """单个角色的「个性化上下文」片段：批量/单角色两种 prompt 共用，保证字段同源。"""
    name = c.get("name") or c.get("id")
    p = c.get("persona") or {}
    gender_block = (
        f"\n【已定性别】{declared_gender}（原文/大纲明确标注，gender 必须照抄，"
        f"identity / appearance / evidence 都不得与之矛盾）\n" if declared_gender else "")
    return (
        f"角色：{name}（{c.get('id')}，{c.get('importance') or oc.get('tier') or 'support'}）\n"
        f"大纲定位：{oc.get('role') or p.get('identity') or c.get('seedNote') or '（未提供）'}\n"
        f"人物弧：{oc.get('arc') or p.get('arc') or '（可省）'}\n"
        f"来源：{'、'.join(oc.get('from') or c.get('aliases') or []) or '原创'}"
        f"{gender_block}")


def _apply_persona_data(c, data, declared_gender, names):
    from creative_cast import _rel_from_text, VOICE_FIELDS, _ensure_voice, _CN_DIGITS  # noqa: F401
    """把一个角色读到的 persona dict 回填到 cast 条目（含全部确定性兜底）。

    批量与单角色降级共用同一实现，确保两条路径的字段处理**完全一致**。
    返回 True 表示 appearance 已补齐（算成功），False 表示仍需降级重试。
    """
    if not isinstance(data, dict):
        return False
    p = c.setdefault("persona", {})
    for k in ("gender", "ageRange", "identity", "appearance", "temperament", "motivation"):
        v = data.get(k)
        if isinstance(v, str) and v.strip():
            p[k] = v.strip()
    for k in ("personality", "relationships", "evidence"):
        v = data.get(k)
        if not (isinstance(v, list) and v):
            continue
        if k == "relationships":
            rels = []
            for x in v:
                if isinstance(x, dict):
                    nm = str(x.get("name") or "").strip()
                    rl = str(x.get("relation") or "").strip()
                    if nm or rl:
                        rels.append({"name": nm or "其他", "relation": rl or nm})
                else:
                    r = _rel_from_text(x, names)
                    if r:
                        rels.append(r)
            if rels:
                p[k] = rels
        else:
            p[k] = [str(x) for x in v if str(x).strip()]
    vd = data.get("voice")
    if isinstance(vd, dict):
        vv = c.setdefault("voice", {})
        for vk in VOICE_FIELDS:
            sv = str(vd.get(vk) or "").strip()
            if sv:
                vv[vk] = sv
    _ensure_voice(c)  # LLM 漏字段时按画像确定性补齐，不留空白卡片
    # 原文标注优先于 LLM 输出：LLM 偶尔会忽略【已定性别】重新猜一遍
    if declared_gender:
        p["gender"] = declared_gender
    if p.get("appearance"):
        # 顺手把 image.prompt 也补上，供只读 image.prompt 的下游使用
        img = c.setdefault("image", {})
        if not (img.get("prompt") or "").strip():
            img["prompt"] = p["appearance"]
        return True
    return False


def _cast_batch_size(cfg=None):
    """②角色档案「分批合并」的每批角色数 K（减少 LLM 请求数，非并发）。

    K 个角色的档案一次 LLM 调用批量补全 → 请求数从 N 降到 ceil(N/K)。
    - cfg["cast_persona_batch"] > 环境变量 SHUOHAO_CAST_PERSONA_BATCH > 默认 4
    - 1 = 完全退回旧的「每角色一次」串行行为（100% 兼容）
    - cap 8：单批输出 = K×单角色 schema，太大必撞 max_tokens 截断（见 _PERSONA_SCHEMA_BLOCK）
    """
    v = None
    if isinstance(cfg, dict):
        v = cfg.get("cast_persona_batch")
    if v in (None, ""):
        v = os.environ.get("SHUOHAO_CAST_PERSONA_BATCH")
    try:
        n = int(v)
    except (TypeError, ValueError):
        n = 4
    return max(1, min(8, n))


def _cn_age_to_int(text):
    from creative_cast import _rel_from_text, VOICE_FIELDS, _ensure_voice, _CN_DIGITS  # noqa: F401
    """中文/阿拉伯年龄 → 精确 int；取不到返回 None。支持 三十四/五十一/二十/十八/34 岁。"""
    s = str(text or '')
    m = re.search(r'(\d{1,3})\s*岁', s)
    if m:
        return max(1, min(110, int(m.group(1))))
    m = re.search(r'([零〇一二两三四五六七八九十]{1,4})\s*岁', s)
    if not m:
        return None
    cn = m.group(1)
    if cn == '十':
        n = 10
    elif '十' in cn:
        a, b = cn.split('十', 1)
        n = (_CN_DIGITS.get(a, 1) if a else 1) * 10 + (_CN_DIGITS.get(b, 0) if b else 0)
    else:
        n = 0
        for ch in cn:
            n = n * 10 + _CN_DIGITS.get(ch, 0)
    return max(1, min(110, n)) if n else None


