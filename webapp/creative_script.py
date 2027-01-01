#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P183 从 creative.py 拆出的剧本生成线：反派计划、单集要件、结构化生成

拆出原因：creative.py 到 3200 行、39 个函数，改一处要翻半本书。按函数级依赖图
（0 个强连通分量）切成 core / outline / script / script_trim 四块，本文件是
script 块。函数体与原文件逐字一致，只是搬了位置。

依赖：只 import creative_core（常量与 _episode_seconds），不 import 兄弟模块，
      所以四块之间无环。对外统一由 creative.py 门面 re-export，调用方不用改。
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

# P183：LLM 调用一律走 llm.xxx(...)，打桩点收敛到 llm 一处（说明见 creative.py 门面顶部）。
import llm
from app_state import NODE, PROJECT_ROOT
from text_utils import (_repair_json, _loads_llm, _sanitize_en,
                         rescue_scenes_from_broken_json)
from llm import (_llm_chat, _llm_spec, _call_agnes_text,
                 llm_concurrency, parallel_map)
from job_runtime import _PipelineCancelled, _current_job_id, run_checked
from story_bible import bible_block, lint_costume, apply_fixes, fallback_rewrite
from runlock import _safe_unlink

from creative_flow import ensure_scene_action, dedupe_scene_flow, merge_new_beats, split_oversize_scenes, remap_hook_beat  # noqa: F401

from creative_core import (  # noqa: F401  常量与时长口径只由 core 提供
    SCRIPT_CPS,
    SCRIPT_ACTION_SEC,
    SCRIPT_TOL,
    _DUR_EPS,
    _SHORTFALL_RE,
    _OVERRUN_RE,
    _DIALOGUE_SHORT_RE,
    _ACTION_EMBEDDED_SPEECH_RE,
    _episode_seconds,
)

def _villain_plan(chars, n):
    """算出「哪一集让 L2 赢」「哪几集给 L4 留痕」。

    从 ② 里提出来做成模块级，是为了能单测：这两个集号决定提示词里塞什么，
    算错了模型再听话也没用（比如 winEp 落到最后一集，来不及翻盘）。
    """
    l2 = [c for c in chars if isinstance(c, dict)
          and re.search(r"(?:【|\[)\s*L\s*2\s*(?:】|\])", str(c.get("role") or ""))]
    l4 = [c for c in chars if isinstance(c, dict)
          and re.search(r"(?:【|\[)\s*L\s*4\s*(?:】|\])", str(c.get("role") or ""))]
    plan = {}
    if l2 and n >= 2:
        # 放在全剧中段偏前：太早主角还没立起来，观众不心疼；太晚来不及翻盘。
        plan["l2"] = {"id": l2[0].get("id"), "name": l2[0].get("name"),
                      "winEp": max(2, min(n - 1, int(round(n * 0.45))))}
    if l4:
        # 与 check_villains 的口径对齐（至少 3 次），且**间隔硬性不超过 3 集**。
        # 第一版用首尾等距（(n-1)/(need-1)），8 集会算出 [1,5,8]——1 到 5 空了 4 集，
        # 「每 3 集留一次痕」在后半段就名存实亡了。改成步长封顶 3。
        need = min(max(min(3, n), (n + 2) // 3), n)
        if need <= 1:
            trace = [n]
        else:
            step = min(3.0, (n - 1) / (need - 1))
            trace = sorted({1 + int(round(i * step)) for i in range(need)})
        plan["l4"] = {"id": l4[0].get("id"), "name": l4[0].get("name"),
                      "traceEps": trace}
    return plan


def _ep_villain_requirements(plan, ep_no):
    """本集必须做到的反派动作。空列表 = 这集不承担反派任务。"""
    reqs = []
    _p2 = (plan or {}).get("l2")
    if _p2 and ep_no == _p2["winEp"]:
        reqs.append(
            f'【本集必做·中反派出手】{_p2["name"]}（{_p2["id"]}）这集必须真正赢一次主角：'
            f'主角要付出**看得见的实质代价**——受伤流血、失去某样东西、计划落空、被当众压制或护不住人。'
            f'这个代价必须是 action 拍里**演出来的画面**，不许只用台词形容「他很强」「你斗不过他」。'
            f'结尾可以扳回一点，但损失已经发生且不可挽回。')
    _p4 = (plan or {}).get("l4")
    if _p4 and ep_no in _p4["traceEps"]:
        reqs.append(
            f'【本集必做·隐藏反派留痕】本集必须有 {_p4["name"]}（{_p4["id"]}）的一次痕迹：'
            f'只给代称或局部——一道幽光、一个背影、一声从暗处来的话、第三方转述它的意志。'
            f'**不许露真身、不许给正面镜头、不许让主角认出它是谁**。'
            f'这条痕迹要让观众记得住，后面揭底时能对回这一集。')
    return reqs


def _ep_has_substance(ep, min_beats=10):
    """这一集是不是「真生成出来的」而不是骨架占位。

    骨架（_fallback_episode）固定 4 条 action、没有台词拍；真剧本每集几十拍。
    取 10 拍做门槛：既能排掉骨架，也不会把「写得偏短但完整」的集误判成骨架。
    """
    if not isinstance(ep, dict):
        return False
    n = 0
    for sc in (ep.get("scenes") or []):
        if isinstance(sc, dict):
            n += len([f for f in (sc.get("flow") or []) if isinstance(f, dict)])
    return n >= min_beats


def _generate_script_agnes(outline_file, script_file, cfg, spec, should_stop=None, only_eps=None):
    """用 LLM（模型配置里的「对话模型」）从 outline.json 生成完整剧本（填充 scenes/beats）。

    逐集生成（每集一次调用）。之前是一次性让模型吐全部集的 JSON，
    集数一多必然撞 max_tokens 被截断（实测 10 集时输出停在 `"ep`），整份剧本作废。
    现在按集循环：单集失败重试 3 次，仍失败只把那一集换成骨架，其余集照常产出。

    only_eps：只重生指定集（P3-4.3 单集 ⑤）。其它集从现有 script.json 原样保留，
    不会被重新调用、也不会被改写。
    """
    if not spec:
        return False, "未配置可用的对话模型（LLM）"

    try:
        if hasattr(outline_file, 'read_text'):
            outline = json.loads(outline_file.read_text(encoding="utf-8"))
        else:
            outline = json.loads(Path(outline_file).read_text(encoding="utf-8"))
    except Exception as e:
        return False, f"读取 outline.json 失败: {e}"

    # 骨架（⑤剧本 seed 已产出）：作为容器，保留 params / 集数 / 单集兜底
    try:
        skeleton = json.loads(Path(script_file).read_text(encoding="utf-8"))
    except Exception:
        skeleton = {}

    # 每集目标秒数统一由 _episode_seconds() 给出（秒），不再自己 ×60。
    # 旧代码读 outline 根级的 minutesPerEpisode（实际在 params 里）恒为 0 → 一直回退 cfg。
    _target = _episode_seconds(cfg, outline)
    # 校验器估时方式：动作节拍约 2.5s/拍、台词约 3.2 字符/秒（2026-12-19 起）。
    #
    # 为什么把 4.5 改成 3.2：4.5 是「中文口语偏快档」，比这批成片的实测快 40%，引发两个
    # 连锁错误 ——
    #   ① 同样时长预算里，模型被允许写更多台词，实际念不完 → 赶词、字幕跟不上；
    #   ② 反过来，剧本只写几十个字时，4.5 又把 90 秒估成 70 秒，系统判「欠时长」去补
    #      动作拍，越补动作越多、台词越少。
    # 实测（run-1797427721-5c72a912，10 集 / 900 秒）：全剧台词 885 字 = 0.98 字/秒
    # = 59 字/分，只有行业基准（3 字/秒 / 180 字/分）的三分之一；单集最快段 3.38 字/秒。
    # 3.2 落在「实测最快 3.38」与「printfilm 口径 3.0」之间。
    _cps = SCRIPT_CPS
    _min_chars = int(_target * 1.9)          # 台词字符数硬下限（90s → 171）

    # 动作拍上限：最多占总时长 50%（90s → 18 拍）。
    # 旧版按 1.1 倍目标时长算到 39 拍，等于默认「这一集几乎没有对白」，模型为凑拍数会
    # 疯狂写动作 —— 这是台词被挤空的主因（实测每集 20~29 拍，吃掉 65~72 秒）。
    # 取 50% 而不是更狠的 35%：台词下限 171 字已经要 53 秒，若动作只给 30 秒，
    # 两者相加 83 秒贴着目标下限走，模型几乎必然判「欠时长」→ 又要补拍，形成来回拉锯。
    # 50%（18 拍 / 45 秒）+ 171 字（53 秒）= 98 秒，正好落在 90±15% 带内，两条约束才互不打架。
    _max_beats = max(6, int(_target * 0.5 / SCRIPT_ACTION_SEC))

    # 总拍数下限仍按「动作 + 台词合计」：动作被限死 12 拍后，这条会强制补约 20 句台词。
    _min_beats = max(4, int(_target / SCRIPT_ACTION_SEC * 0.9))
    _lo = int(round(_target * 0.85))
    _hi = int(round(_target * 1.15))

    # ── id 目录：让模型只从既有 id 里挑，避免自造 S09/C12 之类 ──
    def _catalog(items, label):
        parts = []
        for it in items or []:
            if not isinstance(it, dict):
                continue
            iid = str(it.get("id") or "").strip()
            if not iid:
                continue
            nm = str(it.get("name") or "").strip()
            parts.append(f"{iid}={nm}" if nm else iid)
        return f"{label}: " + "、".join(parts) if parts else ""

    catalog = "\n".join(x for x in (
        _catalog(outline.get("characters"), "角色"),
        _catalog(outline.get("scenes"), "场景"),
        _catalog(outline.get("props"), "道具"),
    ) if x) or "（大纲未提供 id 清单，按 S01/C01/P01 顺序自行编号并保持一致）"

    # ── 允许的 sceneId 集合：只认大纲给出的纯 S+数字 id。
    #    根因修复：模型有时把同一置景拆成多机位场次时，自造 S03A/S03B 之类带字母后缀的
    #    sceneId（prompt 的 3c/3d 要求「拆多场」但只给一个 sceneId，模型为区分就加后缀）。
    #    这些越界 id 写进 script.json 后，下游美术锚点（art.json 只按基础 id 存）整体 miss。
    #    故在生成源头把关：凡不在允许集合、但能剥出基础 id（S03A→S03）的，一律归一化回基础 id。
    allowed_scene_ids = {str(s.get("id") or "").strip() for s in (outline.get("scenes") or [])
                         if str(s.get("id") or "").strip()}
    _SCENEID_SUFFIX_RE = re.compile(r'^(S\d+)[A-Za-z0-9_.-]*$')
    def _norm_scene_id(sid):
        sid = str(sid or "").strip()
        if not sid:
            return sid
        if sid in allowed_scene_ids:
            return sid
        m = _SCENEID_SUFFIX_RE.match(sid)
        if m and m.group(1) in allowed_scene_ids:
            return m.group(1)
        return sid

    # ── 大纲里每集的资料：synopsis/hook/suspense/sceneIds/characterIds/propIds ──
    out_eps = {}
    for _i, _e in enumerate(outline.get("episodes") or [], 1):
        if not isinstance(_e, dict):
            continue
        try:
            _no = int(_e.get("ep") or _i)
        except (TypeError, ValueError):
            _no = _i
        out_eps[_no] = _e

    # 集数以骨架为准（用户填的集数），大纲缺该集时用空 dict
    skel_eps = [e for e in (skeleton.get("episodes") or []) if isinstance(e, dict)]
    ep_numbers = []
    for e in skel_eps:
        try:
            ep_numbers.append(int(e.get("ep")))
        except (TypeError, ValueError):
            continue
    if not ep_numbers:
        ep_numbers = sorted(out_eps) or [1]
    _only = None
    if only_eps is not None:
        try:
            _only = {int(x) for x in only_eps}
        except (TypeError, ValueError):
            return False, "only_eps 必须是整数集号列表"
        _missing = sorted(_only - set(ep_numbers))
        if _missing:
            return False, "第 %s 集不在当前剧本里" % "、".join(map(str, _missing))
        if not _only:
            return False, "only_eps 不能为空"
        _target_numbers = [e for e in ep_numbers if e in _only]
    else:
        _target_numbers = list(ep_numbers)
    total = len(ep_numbers)

    # ── 断点续跑：上一次跑到一半留下的集不重烧 ──
    # 网关现在一集 1–3 分钟，8 集崩一次就全量重来代价太大。每集完成已即时落盘，
    # 这里把「已有实质内容」的集从本轮目标里剔掉；要强制重生某一集，用 only_eps 指定。
    _resumed = []
    if not _only:
        _have = {}
        for _e in skel_eps:
            try:
                _n = int(_e.get("ep"))
            except (TypeError, ValueError):
                continue
            if _ep_has_substance(_e):
                _have[_n] = _e
        if _have:
            _resumed = [e for e in _target_numbers if e in _have]
            _target_numbers = [e for e in _target_numbers if e not in _have]

    # ── 反派剧情计划：把 V2「中反派赢一次」和 V3「隐藏反派留痕」落到具体集号 ──
    # check_villains 只能事后判「没做到」；要在 ② 让它做到，就得告诉模型「你这集必须干什么」。
    # 只说「中反派要有威胁」这种泛规则，实测出来的全是台词里的形容，action 里一次实质损失都没有。
    _vplan = _villain_plan(outline.get("characters") or [], total)

    def _ep_requirements(ep_no):
        return _ep_villain_requirements(_vplan, ep_no)

    def _build_prompt(ep_no, eo):
        _reqs = _ep_requirements(ep_no)
        _req_block = ("\n".join(_reqs) + "\n") if _reqs else ""
        scene_ids = eo.get("sceneIds") or []
        char_ids = eo.get("characterIds") or []
        prop_ids = eo.get("propIds") or []
        ep_info = {
            "ep": ep_no,
            "synopsis": eo.get("synopsis") or "",
            "hook": eo.get("hook") or "",
            "suspense": eo.get("suspense") or "",
            "sceneIds": scene_ids,
            "characterIds": char_ids,
            "propIds": prop_ids,
            "crowdPlan": eo.get("crowdPlan") or "",
        }
        return f"""你是一个短剧剧本师。这次只写【第 {ep_no} 集 / 共 {total} 集】的 scenes 与 beats。

输出严格 JSON（一个单集对象），不要 Markdown 围栏、不要解释文字。结构：
{{
  "ep": {ep_no},
  "targetSeconds": {_target},
  "hook": "开场钩子说明（不是台词，是效果描述）",
  "cliff": "结尾悬念说明",
  "beatsClaimed": ["爽点类型"],
  "hookBeat": [场号, 拍号],
  "scenes": [
    {{
      "sceneId": "S01",
      "lighting": "光照状态名（可省略）",
      "characters": ["C01"],
      "props": ["P01"],
      "flow": [
        {{"action": "叙述体画面描述，一拍一件事，只写画面里发生的事，不写人物说的话"}},
        {{"speaker": "C01", "line": "台词本体，单句≤35字", "delivery": "表演提示（可省略）"}}
      ]
    }}
  ]
}}

⚠️ flow 只有上面两种节拍，每拍二选一，绝不能有第三种写法：
  · 动作拍 {{"action": "..."}}：只写画面/动作/神态，纯叙述体。
  · 台词拍 {{"speaker": "C0X", "line": "..."}}：凡是人物开口说的话，一句一拍。
  ✗ 错误示范（下面这些写法会让台词整句丢失，下游「台词本」显示整集没人说话）：
     {{"action": "平安淡淡开口：念力外泄非罪"}}           ← 台词不许夹在动作里用冒号引出
     {{"action": "玄衡叟质问「你究竟是谁门下」"}}         ← 台词不许夹在动作里用引号
     {{"action": "执法长老艰难吐出几个字：你的境界……"}}  ← 换个说法也一样不许
  ✓ 正确写法：把说这句话的人拆成独立台词拍 ——
     {{"action": "平安在台中站定，抬眼看向执法长老"}},
     {{"speaker": "C01", "line": "念力外泄非罪"}}
  一句话铁律：**只要有人开口说话，就必须单独写一条台词拍**；action 里一个字的人物对白都不许留（画面里写着的字，如纸上/屏幕/招牌，属于画内文字，可以留在 action，但那不是人物说的话）。

本集大纲：
{json.dumps(ep_info, ensure_ascii=False, indent=2)}

{_req_block}可用 id 清单（只能用这些 id，不得自造）：
{catalog}

硬规则：
1. targetSeconds 必须是 {_target}（= 单集时长 {_target} 秒，来自大纲 secondsPerEpisode），不许写成别的值
2. 必须有 hook（开场钩子效果说明）和 cliff（结尾悬念说明）
3. 至少 1 个 scene，每个 scene 至少 1 个动作节拍
3b. 【本集时长预算 {_lo}~{_hi} 秒（目标 {_target} 秒 ±15%），必须落在这个区间】
    估时口径：动作拍 2.5 秒/拍；台词 3.2 字/秒（1 秒 ≈ 3.2 字，标点也占时间）。
    动作拍**最多 {_max_beats} 拍**（不超过总时长三分之一），剩下的时间必须给台词。
    台词字符数**不得少于 {_min_chars}**（硬下限，不是建议）。
    两档推荐配比（都落在 {_target} 秒上下）：
      · 动作 {_max_beats} 拍 + 台词 {_min_chars}~{_min_chars + 40} 字          ← 标准集
      · 动作 {_max_beats - 4} 拍 + 台词 {_min_chars + 40}~{_min_chars + 80} 字  ← 对峙/辩驳戏
    严禁「动作 20 多拍 + 台词几十字」：那是动作展示片，不是短剧。动作拍超上限、
    或台词不足 {_min_chars} 字的输出，会被直接判不合格要求重写。
3c. 本集至少 3 个 scene（同一场景内的连续戏可拆成 2-3 个机位场次），**每场至少 1 个动作拍**；
    拆出的多场全部写同一个 sceneId，不要用 A/B/C 之类后缀去区分场次。
    单场一次性堆 20 拍以上不算合格（超过 20 拍的场会被系统拆开，你的分场意图就丢了）。
    全集节拍（动作 + 台词）合计不少于 {_min_beats} 拍。
    **一场只写一个地点、一个时间**：换地点（办公室→走廊→会议室）或时间跳跃，必须另起一场。
    把两处地点的戏塞进同一个 scene 的 flow，等于让同一张场景图去画两个地方——人物会
    跑到不属于他的场地里（实测事故：本集该在「嘉誉办公室」被带走的角色，被写进「档案科」的场次）。
3d. 若大纲只给了 1 个 sceneId，就重复用这个 sceneId 写满预算（拆成多个连续场次，全部用同一个 sceneId，严禁加 A/B/C 后缀），
    不要因为"只有一个场景"就只写十几拍。但**若本集梗概/crowdPlan 出现了大纲没给 sceneId 的地点，
    那个地点不要写**——宁可只写给出的场景，也不要硬塞进别的场景里。
3e. 输出前自检（必须按口径算一遍）：动作拍数 × 2.5 + 台词总字数 ÷ 3.2 = 本集秒数。
    若 > {_hi}，先砍动作拍（动作必须 ≤ {_max_beats} 拍），再微压台词；
    若 < {_lo}，优先补台词（不要靠加动作拍，动作已近上限），仍不足才补到 {_max_beats} 拍。
    必须落在 {_lo}~{_hi} 之间，同时满足：台词 ≥ {_min_chars} 字、动作 ≤ {_max_beats} 拍、
    全集节拍（动作 + 台词）不少于 {_min_beats} 拍。
4. 动作节拍一拍一件事，纯叙述体，**只写画面里发生的事**；人物说的每一句话都必须单独写成台词拍（见上面 flow 说明），**绝不许把人物对白用冒号、引号、"开口"、"吐出几个字"等任何方式夹进 action**（画面里写着的字属于画内文字，可留在 action，但那不是人物对白）
5. 台词节拍：speaker 是角色 id（C01 格式），line 单句 ≤35 字
6. 最后一拍必须是悬念（没说完的话、没解释的动作、来历不明的响）
7. 钩子要在运动中给（奔跑、追赶、挣脱、猛地按住），不是静物特写
8. hookBeat 认领钩子位置，格式 [场号, 拍号]，必须在前 3 拍内
9. beatsClaimed 里的每个爽点，这一集里必须有连续节拍在兑现
10. 场次切换要合理，人物位置不能跳变（上一拍还在 A，下一拍不能已经在 B）
11. 台词短、动作密，超过四句连续对白就闷
12. 本集只用大纲给出的 sceneIds/characterIds/propIds，其它 id 一律不许出现；sceneId 只许是大纲给的纯「S+数字」（如 S03），绝不许写成 S03A、S03-2、S03_2 这类带字母/符号的变体——同一置景拆成多机位场次时仍统一写同一个 sceneId。
13. 每一句台词（speaker/line/delivery）都必须写进所属 scene 的 flow 数组里，绝不能把台词写成与 flow 并列的 scene 层级键（例如 scene 上直接挂 speaker/line）。
14. **每场（scene）characters 里的每个角色 ID，在本场 flow 里必须至少有一条 speaker=该角色的 line 节拍**。如果某角色只在动作里被提到（如「玄衡叟居高临下」）却没说过话，必须补一条他的台词拍（哪怕只有一句「嗯。」或「……」），不允许让任何一场 character 全程哑巴。此条比时长门优先级更高——宁可超几秒也不漏人。
15. 输出前最后自检：逐条扫 flow，**任何 action 字段里都不许出现「：」后面跟着人物说的话**；凡是写了「谁开口说了什么」，那句话必须已经在某条台词拍的 line 里。整集台词拍不许为 0。若发现对白还夹在 action 里，就地改成「动作拍 + 台词拍」两拍再输出。
16. **反派威胁必须落成画面**：如果本集有反派出手，必须有至少一个 action 拍是「主角真的吃了亏」的具体画面（流血、失物、失手、被压制、救不下人）。只有台词在形容威胁、画面上主角毫发无伤的，本集不合格。
17. **隐藏反派的痕迹只给局部**：凡本集出现上层幕后者，只许用代称、背影、幽光、转述，绝不给正面、绝不让主角认出身份；也不许把它的名字写成谁都知道的公开信息。

只输出这一集的 JSON 对象。"""

    def _pick_episode(obj):
        """从模型返回的对象里抠出单集对象。"""
        if isinstance(obj, list):
            for it in obj:
                got = _pick_episode(it)
                if got:
                    return got
            return None
        if not isinstance(obj, dict):
            return None
        for key in ("episodes", "episode", "script", "data", "result"):
            v = obj.get(key)
            if isinstance(v, (dict, list)):
                got = _pick_episode(v)
                if got:
                    return got
        return obj if obj.get("scenes") else None

    def _clean_episode(ep_obj, ep_no):
        """规范化单集：补 ep/targetSeconds，过滤非法 scene/flow，确保非空。"""
        if not isinstance(ep_obj, dict):
            return None
        scenes = [s for s in (ep_obj.get("scenes") or []) if isinstance(s, dict) and s.get("sceneId")]
        if not scenes:
            return None
        # 动 flow 之前先把 hookBeat 认领的那一拍对象记下来：整场去重会让后面的拍
        # 前移，按序号认领会认到别人身上；按对象认领才不会错位（模型也可能把
        # hookBeat 写成 ["S03", 2]，这里一并解析）。
        _raw_hb = ep_obj.get("hookBeat")
        _raw_hb_beat = None
        if isinstance(_raw_hb, list) and len(_raw_hb) == 2:
            try:
                if isinstance(_raw_hb[0], str):
                    _hi = next((i for i, sc in enumerate(scenes)
                                if str(sc.get("sceneId") or "").strip() == _raw_hb[0].strip()), None)
                else:
                    _hi = int(_raw_hb[0]) - 1
                if _hi is not None and 0 <= _hi < len(scenes):
                    _raw_hb_beat = (scenes[_hi].get("flow") or [])[int(_raw_hb[1]) - 1]
            except Exception:
                _raw_hb_beat = None
        clean_scenes = []
        for s in scenes:
            s = dict(s)
            # 根因修复：归一化 sceneId（S03A→S03），剥掉模型自造的字母/符号后缀，
            # 防止越界 id 写进 script.json 后下游美术锚点整体 miss。
            _sid = _norm_scene_id(s.get("sceneId"))
            if not _sid:
                continue
            s["sceneId"] = _sid
            flow = []
            for f in (s.get("flow") or []):
                if not isinstance(f, dict):
                    continue
                if f.get("action") or (f.get("speaker") and f.get("line")):
                    flow.append(f)
                # ── 修复（2026-11-17）：模型偶尔把「画面动作」和「人物台词」塞进同一拍
                #（{"action": "...", "speaker": "C01", "line": "..."}）。
                # schema 规定 action 与 line 二选一（下游只认「动作拍」或「台词拍」），
                # 同拍会让 validate 报「既不是动作也不是台词」、也让估时算不准
                #（动作拍 2.5s 与台词字数÷SCRIPT_CPS 混在一拍里）。这里确定性拆成两拍：
                # 动作拍在前、台词拍紧随其后（台词紧贴触发它的动作，语义不变）。
                if isinstance(f.get("action"), str) and f.get("action").strip() \
                        and isinstance(f.get("line"), str) and f.get("line").strip():
                    _ab = {k: v for k, v in f.items() if k != "line" and k != "speaker"}
                    _lb = {"speaker": f.get("speaker"), "line": f.get("line")}
                    if f.get("delivery"):
                        _lb["delivery"] = f.get("delivery")
                    flow.append(_ab)
                    flow.append(_lb)
            # ── 修复：模型偶尔把台词写成 scene 层级的 stray 键（漏进 flow），三种表现：
            #   ① 整条台词（speaker+line+delivery）全在 scene 层 → 台词整句丢失；
            #   ② 台词在 flow 内、仅 delivery 漏在 scene 层 → 语气提示丢失；
            #   ③ 用 dialogue/lines 整块键放台词 → 被整体忽略。
            #   下游只扫 flow，scene 层的这些键会被忽略，故统一在此归位。
            _stray_sp = s.pop("speaker", None)
            _stray_ln = s.pop("line", None)
            _stray_dl = s.pop("delivery", None)
            if _stray_ln and (_stray_sp or _stray_dl):
                # 整条台词漏在 scene 层 → 作为新 flow 项补回（否则该句对白凭空消失）
                flow.append({"speaker": _stray_sp, "line": _stray_ln, "delivery": _stray_dl})
            elif _stray_dl and flow and isinstance(flow[-1], dict) and flow[-1].get("speaker") \
                    and not flow[-1].get("delivery"):
                # 仅 delivery 漏出，且最后一条 flow 是同人台词 → 归位到那条台词
                flow[-1]["delivery"] = _stray_dl
            for _dk in ("dialogue", "lines", "dialog"):
                _blk = s.pop(_dk, None)
                if isinstance(_blk, list):
                    for _d in _blk:
                        if isinstance(_d, dict) and (_d.get("line") or _d.get("speaker")):
                            flow.append({"speaker": _d.get("speaker"),
                                         "line": _d.get("line"),
                                         "delivery": _d.get("delivery")})
            if not flow:
                continue
            # ── 完全重复的拍只留一个（2026-11-17 相邻去重 → 2026-11-28 扩到整场）──
            # 模型偶尔把同一拍连写两遍（实测《门没锁》第 3 集：「屏幕特写：转账金额…」
            # +「备注写的这几个字」连着出现两遍）；也会隔几拍再抄一遍（EP2/EP10 实测）。
            # 完全相同的动作拍/长台词留着只会让估时虚高、画面重复。
            # 只删指纹相同的（动作原文 / 说话人+≥8 字台词），不改任何内容。
            _dedup = dedupe_scene_flow(flow)
            if len(_dedup) != len(flow):
                flow = _dedup
            # 纯对白场补动作拍（has-action 门修复端，见 ensure_scene_action）
            ensure_scene_action(flow)
            s["flow"] = flow
            clean_scenes.append(s)
        if not clean_scenes:
            return None
        ep_obj = dict(ep_obj)
        ep_obj["ep"] = ep_no
        try:
            ep_obj["targetSeconds"] = int(ep_obj.get("targetSeconds") or _target)
        except (TypeError, ValueError):
            ep_obj["targetSeconds"] = _target
        ep_obj["scenes"] = clean_scenes
        ep_obj.pop("episodes", None)
        # ── 集级字段补全（2026-11-17 夜）────────────────────────────
        # 坏 JSON 抢救出来的集只有 scenes（`_gen_one` 里只传了 {"ep","scenes"}），
        # 缺 hook / cliff / beatsClaimed → validate 报「缺 beatsClaimed」
        # 与「开场钩子与结尾悬念都落在纸面」。这里一律从**大纲**补齐：
        # 大纲是这集的唯一真相源（钩子/悬念本来就写在那里）。
        _eo = out_eps.get(ep_no) or {}
        if not (isinstance(ep_obj.get("hook"), str) and ep_obj.get("hook").strip()):
            ep_obj["hook"] = _eo.get("hook") or _eo.get("synopsis") or ""
        if not (isinstance(ep_obj.get("cliff"), str) and ep_obj.get("cliff").strip()):
            ep_obj["cliff"] = (_eo.get("suspense") or _eo.get("hook")
                               or _eo.get("synopsis") or "")
        if not isinstance(ep_obj.get("beatsClaimed"), list):
            ep_obj["beatsClaimed"] = []
        # hookBeat 归一化（2026-11-18）：模型有时写成 ["S03", 2]（**sceneId** + 拍号），
        # schema 要求 [场序号(1-based), 拍序号(1-based)] → 把 sceneId 换成本集里的序号。
        # 不修就是 validate 报「缺 hookBeat（[场, 拍]）」+ 钩子门直接红。
        _hb = ep_obj.get("hookBeat")
        if (isinstance(_hb, list) and len(_hb) == 2
                and isinstance(_hb[0], str) and _hb[0].strip()):
            _sid = _hb[0].strip()
            _pos = _hb[1] if isinstance(_hb[1], int) else (
                int(_hb[1]) if str(_hb[1]).isdigit() else 1)
            for _i, _sc in enumerate(clean_scenes, 1):
                if str(_sc.get("sceneId") or "") == _sid:
                    ep_obj["hookBeat"] = [_i, max(1, _pos)]
                    break
            else:
                ep_obj["hookBeat"] = [1, 1]
        if not (isinstance(ep_obj.get("hookBeat"), list) and len(ep_obj["hookBeat"]) == 2
                and all(isinstance(x, int) and x >= 1 for x in ep_obj["hookBeat"])):
            ep_obj["hookBeat"] = [1, 1]
        # 整场去重可能删掉认领点前面的拍 → 按对象把认领拨回正确位置（找不到就不动）
        remap_hook_beat(ep_obj, _raw_hb_beat)
        # ── 拆场：单场超 20 拍 → 拆成多个同 sceneId 的连续场（2026-11-28）──
        # 提示词要求过「单场堆 20 拍以上不算合格」，模型仍会一场写 30+ 拍（EP10 实测
        # 32 拍）。放在 hookBeat 归一化之后做：拆完场号会变，认领必须跟着节拍走，
        # 所以先记下 hookBeat 指向的那一拍对象，拆完再按对象反查新位置。
        _hb_beat = None
        try:
            _hs, _hb_i = int(ep_obj["hookBeat"][0]) - 1, int(ep_obj["hookBeat"][1]) - 1
            _hb_beat = ep_obj["scenes"][_hs]["flow"][_hb_i]
        except Exception:
            _hb_beat = None
        if split_oversize_scenes(ep_obj) and _hb_beat is not None:
            remap_hook_beat(ep_obj, _hb_beat)
        return ep_obj

    def _fallback_episode(eo, ep_no):
        """单集彻底失败时的骨架：大纲信息拼一条最小可跑的集，保证下游不中断。"""
        sid = (eo.get("sceneIds") or ["S01"])[0]
        chars = [c for c in (eo.get("characterIds") or []) if c][:2]
        synopsis = (eo.get("synopsis") or eo.get("hook") or "").strip()
        flow = [
            {"action": (synopsis or "本集开场的动作画面")[:80]},
            {"action": "人物在此场推进本集主要冲突"},
            {"action": "冲突升级，局面暂时失控"},
            {"action": "留下未解释的动作或声响收尾"},
        ]
        return {
            "ep": ep_no,
            "targetSeconds": _target,
            "hook": eo.get("hook") or "",
            "cliff": eo.get("suspense") or eo.get("hook") or "",
            "beatsClaimed": [],
            "hookBeat": [1, 1],
            "scenes": [{"sceneId": sid, "characters": chars, "props": [], "flow": flow}],
            "_fallback": True,
        }

    # ── 逐集 LLM 调用：集与集之间零依赖，按 llm_concurrency 并发执行 ──
    # 单集 prompt 只吃该集大纲资料 + 静态 id 清单，不引用其它集的产出。
    # 结果先由 worker 各自返回，主线程再按 ep_numbers 顺序组装，
    # 保证 script.json 的 episodes 顺序与旧串行版本完全一致。
    _conc = llm.llm_concurrency(cfg)
    _log_lock = threading.Lock()

    def _script_params():
        # 口径不继承 skeleton：旧 run 的 script.json 钉的是当时的语速，reuse_from 会把它
        # 原样带过来，把新代码的校准静默顶回去（实测：新 run 仍按 4.5 校验，108 字 / 22 拍
        # 被判「79s 达标」，按 3.2 其实是 88.8s）。只继承与口径无关的排版参数。
        return {
            **(skeleton.get("params") or {}),
            "charsPerSecond": SCRIPT_CPS,
            "actionSeconds": SCRIPT_ACTION_SEC,
            "tolerance": SCRIPT_TOL,
            "maxLineChars": int((skeleton.get("params") or {}).get("maxLineChars") or 35),
        }

    _flush_lock = threading.Lock()

    def _flush_ep(ep_no, ep_obj):
        """每集成功即落盘（原子替换）：中途崩溃/停止/被杀，已完成的集不丢。

        2026-12-19 实测：8 集跑了 11 分钟，网关每请求要 attempt 6 才成功，
        中途停掉后 .tmp/full8 里一个文件都没有——和 ⑨ 当初「提交即释放、一崩就丢」
        是同一个病。这里每集出来就写一次。

        并发 worker 会同时进来：用锁串行化，且读-改-写而不是整份覆盖，
        才不会把别的 worker 刚写进去的集冲掉。未完成的集补骨架占位——
        否则下次续跑时 skeleton 只有已完成的几集，total 会被算成几集，越跑越少。
        """
        with _flush_lock:
            try:
                p = Path(script_file)
                eps = {}
                if p.exists():
                    try:
                        for e in (json.loads(p.read_text(encoding="utf-8")).get("episodes") or []):
                            if isinstance(e, dict):
                                try:
                                    eps[int(e.get("ep"))] = e
                                except (TypeError, ValueError):
                                    pass
                    except Exception:
                        eps = {}
                eps[ep_no] = ep_obj
                sk = {}
                for e in (skel_eps or []):
                    try:
                        sk[int(e.get("ep"))] = e
                    except (TypeError, ValueError):
                        continue
                full = [eps.get(n) or sk.get(n) or _fallback_episode(out_eps.get(n) or {}, n)
                        for n in ep_numbers]
                payload = {
                    "source": skeleton.get("source") or outline.get("source") or "",
                    "lang": skeleton.get("lang") or "zh",
                    "params": _script_params(),
                    "episodes": full,
                }
                p.parent.mkdir(parents=True, exist_ok=True)
                tmp = p.with_name(p.name + ".tmp")
                tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(str(tmp), str(p))
            except Exception as _e:
                # 落盘失败不能影响生成本身（盘满/权限），最终还会再整份写一次
                _log(f"[script-gen] 第 {ep_no} 集落盘失败（不影响继续生成）：{str(_e)[:100]}")

    def _log(msg):
        # 同时写进程 stderr 与任务 run.log：前者给控制台看，后者让报告页/日志页
        # 能查到「哪一集失败、为什么失败」——以前只写 stderr，run.log 里搜不到
        # 任何 script-gen 行，失败原因在事后完全不可见。
        with _log_lock:
            sys.stderr.write(msg + "\n")
            try:
                sys.stderr.flush()
            except Exception:
                pass
        try:
            from job_runtime import runlog_line as _rl
            _rl(_current_job_id(), msg)
        except Exception:
            pass

    def _dump_fail(ep_no, attempt, content, err):
        """失败时把 LLM 原始正文落盘到 <run>/staging/。

        为什么必须留原文：坏 JSON 事后无从查证——错误信息只有「正文 4172 字」，
        看不出到底是少一个逗号、字符串里有未转义引号，还是被 max_tokens 截断。
        有了原文才能精确定位（2026-11-17 实测：第 8 集连续 5 次「JSON 不可用」，
        就是靠原文才发现「内容其实完整、只是整体语法坏掉」，才有了抢救器）。
        """
        try:
            _d = Path(script_file).parent.parent / "staging"
            _d.mkdir(parents=True, exist_ok=True)
            (_d / ("script-fail-ep%02d-attempt%d.txt" % (int(ep_no), int(attempt)))).write_text(
                ("[err] %s\n[chars] %d\n\n" % (err, len((content or "").strip())))
                + (content or ""), encoding="utf-8")
        except Exception:
            pass

    # 逐集单集 max_tokens=4096（不是 8192 全覆盖）：单集节拍有 _max_beats 天花板、产出有上限，
    # 实测 LLM 填充成功的完整单集最大 2133 token（中位 ~1050，90s 目标时长）。8192 是
    # 「一次出整本」时代的遗留值，逐集化后纯浪费，还被网关 P14/P6 当 need 去筛模型——
    # out_max<8192 的一批可用免费模型会被预筛直接跳过（need 8192 > out_max X，不发请求）。
    # 降到 4096 让 out_max=4096 的免费模型也进候选池。单集时长配到 150s+ 时再调回 8192。
    def _gen_one(ep_no, rounds=3, min_beats=None, max_tokens=4096, extra_note=""):
        """单集 worker：只碰局部变量，不写文件 / 不改 steps / 不调通知。

        rounds/min_beats：第 2 轮起放宽节拍下限（rounds>1 时用 min_beats），
        给「模型这一集写得偏短但结构完整」的集第二次机会——以前 3 次用同一个
        严格下限，模型连续写短就被判截断，整集直接退化成骨架顶替。
        max_tokens/extra_note：抢救轮用更大的输出预算 + 更强的「只输出 JSON」约束，
        专治「content 为空 / 返回非 JSON 文本」这类集（实测第 6、8 集）。
        """
        eo = out_eps.get(ep_no) or {}
        prompt = _build_prompt(ep_no, eo)
        if extra_note:
            prompt = prompt + "\n\n" + extra_note
        # 结构纠偏提示词：仅当上一轮被体检判「台词夹进 action」时，下一轮才追加。
        # 不猜说话人、不在本地改数据，只让 LLM 按规范把整集重新拆对白 —— 这样
        # 说话人由模型按语义正确归属，从根上杜绝「整集零台词拍」的坏剧本流出。
        _struct_fix_note = (
            "\n\n【上一轮结构不合格·必须纠正】你上一次把人物对白夹进了 action 字段"
            "（例如「平安淡淡开口：够了」「执法长老吐出几个字：……」），导致这一集"
            "台词拍缺失、下游「台词本」整集空白。请重新完整输出本集，严格遵守："
            "flow 只有「动作拍 {\"action\":...}」与「台词拍 {\"speaker\":..,\"line\":..}」两种；"
            "凡是人物开口说的每一句话，都必须单独写成一条台词拍（speaker 填说话人的"
            "角色 id，line 填那句话本身）；action 里绝不许出现冒号/引号引出的人物对白。"
            "把每句被夹住的对白都拆出来，speaker 按「到底是谁在说」填写，别张冠李戴。"
        )
        ep_obj, last_err = None, ""
        _need_struct_fix = False
        # 结构体检不合格但正文可解析的最后一版：连续重生成仍不合格时兜底保留。
        # 它至少是完整剧本（对白只是被夹在 action 里，报告仍能看到画面），
        # 比退化成 4 拍骨架好得多；若丢弃，下游会用骨架顶替，时长门必红。
        _struct_bad = None
        floor = _min_beats if min_beats is None else min_beats
        for attempt in range(rounds):
            content = ""
            _attempt_prompt = prompt + (_struct_fix_note if _need_struct_fix else "")
            try:
                content = llm._llm_chat(_attempt_prompt, cfg, spec, max_tokens=max_tokens)
                ep_obj = _clean_episode(_pick_episode(_repair_json(content)), ep_no)
                if not ep_obj:
                    # 整体 JSON 语法坏掉（少逗号 / 未转义引号 / 中间截断），
                    # 但里面往往嵌着几个**完整可解析的场次**——整份丢弃太浪费。
                    # 实测《门没锁》第 8 集连续 5 次「JSON 不可用（正文 4172 字）」，
                    # 整集退化成 4 拍骨架（估 10s，目标 90s），时长门必然红。
                    # 这里把坏文本里能单独解析出来的场次捡回来，凑够就当成功。
                    _rescued = rescue_scenes_from_broken_json(content)
                    if _rescued:
                        _ep = _clean_episode({"ep": ep_no, "scenes": _rescued}, ep_no)
                        if _ep:
                            ep_obj = _ep
                            _log(f"[script-gen] 第 {ep_no} 集：整体 JSON 坏了，"
                                 f"从坏文本里抢救回 {len(_rescued)} 个场次")
                            _dump_fail(ep_no, attempt + 1, content,
                                       "整体 JSON 语法坏掉，已抢救出场次（原文留档）")
                if ep_obj:
                    # 救回来的残缺集：输出没以 }/] 收尾且节拍数远低于下限 → 重试
                    _beats = sum(len(s.get("flow") or []) for s in ep_obj["scenes"])
                    _tail = (content or "").strip().rstrip("`").rstrip()
                    if not _tail.endswith(("}", "]")) and _beats < floor:
                        ep_obj = None
                        last_err = f"疑似被截断（仅 {_beats} 拍 < {floor}），重试"
                if ep_obj:
                    # ── 结构体检（根治「台词写进 action」）──────────────
                    # 整集把对白夹在 action 里 / 全片零台词拍 → 判本集不合格，
                    # 下一轮带纠偏提示词让 LLM 重生成（不在本地猜说话人拆台词）。
                    _sp = _episode_structure_problem(ep_obj)
                    if _sp:
                        _struct_bad = ep_obj
                        last_err = f"结构不合格：{_sp}，带纠偏提示词重生成"
                        ep_obj = None
                        _need_struct_fix = True
                        _log(f"[script-gen] 第 {ep_no} 集第 {attempt + 1} 次结构体检不合格：{_sp}")
                if ep_obj:
                    break
                # 记录正文长度：空正文（0 字）与「返回了非 JSON 文本」是两种病，
                # 以前都报「JSON 不可用」看不出区别。
                _clen = len((content or "").strip())
                last_err = last_err or (f"JSON 不可用（正文 {_clen} 字，前120字符: {content[:120]}）"
                                        if _clen else "JSON 不可用（正文为空，模型未产出内容）")
            except Exception as e:
                last_err = str(e)[:160]
            _dump_fail(ep_no, attempt + 1, content, last_err)
            _log(f"[script-gen] 第 {ep_no} 集第 {attempt + 1} 次失败: {last_err}")
            if attempt < rounds - 1:
                time.sleep(3 * (attempt + 1))
        if ep_obj is None and _struct_bad is not None:
            # 连续几轮都改不掉「对白夹在 action 里」：保留最后一版完整剧本。
            # 宁可台词本不全，也不要退化成骨架（骨架会让时长门必红、整集白跑）。
            ep_obj = _struct_bad
            last_err = (f"结构体检 {rounds} 轮均不合格（{last_err}），"
                        f"保留最后一版可解析剧本，台词本可能不完整")
            _log(f"[script-gen] 第 {ep_no} 集结构体检始终不合格，保留最后一版可解析剧本（不用骨架顶替）")
        if ep_obj:
            # 每集一出来就落盘，不等整批（崩了/停了/被杀，前面的集还在）
            _flush_ep(ep_no, ep_obj)
        return ep_obj, last_err

    _log(f"[script-gen] 并发路数={_conc}，共 {total} 集"
         + (f"，本次只重生第 {'、'.join(map(str, _target_numbers))} 集" if _only else "")
         + (f"，断点续跑跳过第 {'、'.join(map(str, _resumed))} 集（已有内容；要重生请指定 only_eps）"
            if _resumed else ""))
    _res = llm.parallel_map(_target_numbers, _gen_one, _conc, should_stop=should_stop)
    # 用户点「停止」：批间已停止提交新集，这里统一抛取消。已发出的 HTTP 请求
    # 无法中断，最多多跑当前这一批，不会像旧版那样继续把剩余集全部生成完。
    if should_stop and should_stop():
        raise _PipelineCancelled("用户取消（⑤剧本 LLM 填充中断）")

    episodes_out = []
    failed = []
    last_err = ""
    fail_reasons = []          # 每集失败的真实原因（原来只有一句「生成失败」，查不到为什么）
    _results = {}
    for ep_no, r in zip(_target_numbers, _res):
        if r is None:
            ep_obj, err = None, "并发调度异常（worker 抛错或取消未提交）"
        else:
            ep_obj, err = r
        _results[ep_no] = (ep_obj, err)

    # ── 抢救轮（2026-11-17 新增）──────────────────────────────────
    # 主轮每集已试 3 次；仍失败的集再给一轮机会，同时改三件事：
    #   ① 放宽节拍下限（模型有时只是这一集写得偏短，结构完整但拍数不够，
    #      用同一个严格下限连判 3 次截断 → 整集退化成 4 拍骨架）；
    #   ② max_tokens 加大（主轮 4096 → 8192）：抢救专治主轮没出完整 JSON 的集；
    #      单集实际产出有 _max_beats 天花板（实测最大 ~2133 token），4096 常规够用，
    #      抢救给到 8192 已绰绰有余，不再用 16384 这类全覆盖值——那会反过来把网关
    #      候选池里 out_max<16384 的可用模型整批筛掉（P14/P6 预筛）。
    #   ③ 追加「只输出 JSON」的硬约束：模型有时先写一段说明再写 JSON，
    #      或只输出 reasoning 文本 → 前面都判「JSON 不可用」。
    _still_bad = [e for e in _target_numbers if not (_results.get(e) or (None, ""))[0]]
    if _still_bad:
        _log(f"[script-gen] 抢救轮：{len(_still_bad)} 集主轮失败，放宽节拍下限 + 加大输出预算再试")
        _rescue_note = ("【输出要求】只输出一个 JSON 对象，不要任何解释、前言、注释或 Markdown 围栏。"
                        "第一个字符必须是 {，最后一个字符必须是 }。")
        _rescue = llm.parallel_map(_still_bad,
                               lambda n: _gen_one(n, rounds=2,
                                                   min_beats=max(4, int(_min_beats * 0.6)),
                                                   max_tokens=8192, extra_note=_rescue_note),
                               _conc, should_stop=should_stop)
        for ep_no, r in zip(_still_bad, _rescue):
            if r and r[0]:
                _results[ep_no] = (r[0], r[1])
                _log(f"[script-gen] 第 {ep_no}/{total} 集 ✓（抢救轮成功，{len(r[0]['scenes'])} 场）")

    _old_eps = {}
    for _e in skel_eps:
        try:
            _old_eps[int(_e.get("ep"))] = _e
        except (TypeError, ValueError):
            continue
    for ep_no in ep_numbers:
        if ep_no not in _target_numbers:
            # 单集重生：非目标集原样搬回，绝不因为本次生成而丢内容。
            old_ep = _old_eps.get(ep_no)
            episodes_out.append(old_ep if old_ep is not None else _fallback_episode(
                out_eps.get(ep_no) or {}, ep_no))
            continue
        ep_obj, err = _results.get(ep_no) or (None, "")
        if ep_obj:
            episodes_out.append(ep_obj)
            _log(f"[script-gen] 第 {ep_no}/{total} 集 ✓（{len(ep_obj['scenes'])} 场）")
        else:
            failed.append(ep_no)
            episodes_out.append(_fallback_episode(out_eps.get(ep_no) or {}, ep_no))
            last_err = err or last_err
            fail_reasons.append(f"第 {ep_no} 集：{err}")
            _log(f"[script-gen] 第 {ep_no}/{total} 集 ✗ 用骨架顶替: {err}")

    script = {
        "source": skeleton.get("source") or outline.get("source") or "",
        "lang": skeleton.get("lang") or "zh",
        "params": _script_params(),
        "episodes": episodes_out,
    }
    sf = Path(script_file) if not hasattr(script_file, 'write_text') else script_file
    sf.parent.mkdir(parents=True, exist_ok=True)
    sf.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")

    if failed and len(failed) == len(_target_numbers):
        return False, f"本次 {len(_target_numbers)} 集 LLM 生成全部失败：{last_err}"
    if failed:
        # 带上每集的真实失败原因：原来只说「生成失败，已用骨架顶替」，
        # 事后完全查不到是超时、截断还是 JSON 不可用。
        return True, (f"第 {'、'.join(map(str, failed))} 集生成失败，已用骨架顶替"
                      f"（{'; '.join(fail_reasons)}）")
    return True, None


def _episode_structure_problem(ep_obj):
    """体检单集是否把人物对白塞进了 action（而非独立台词拍）。

    只检测、绝不修改、绝不猜说话人。返回问题描述字符串，或 None（合格）。
    两条跨题材通用、零误伤的结构信号，命中任一即判「本集结构不合格」：
      A. action 拍里出现「说话/发声动词 + 冒号 + 内容」——对白被夹进画面叙述；
      B. 整集 line 台词拍为 0 但动作拍 >= 4——全片无人说话，台词本必空。
    只要 A 命中一条就足以判整集重生成（重生成会把所有对白正确拆开），
    所以正则可以收得很保守，逐条漏检不影响根治效果。"""
    if not isinstance(ep_obj, dict):
        return "单集不是对象"
    line_beats = 0
    action_beats = 0
    embedded = 0
    for sc in (ep_obj.get("scenes") or []):
        if not isinstance(sc, dict):
            continue
        for b in (sc.get("flow") or []):
            if not isinstance(b, dict):
                continue
            act = b.get("action")
            ln = b.get("line")
            if isinstance(ln, str) and ln.strip():
                line_beats += 1
            elif isinstance(act, str) and act.strip():
                action_beats += 1
                if _ACTION_EMBEDDED_SPEECH_RE.search(act):
                    embedded += 1
    if line_beats == 0 and action_beats >= 4:
        return f"整集 {action_beats} 个动作拍、0 句台词拍（台词本会整集空白）"
    # 阈值 3：偶发一句被正则误判（「说不出的滋味：」这类叙述）不值得推翻整集，
    # 但达到 3 条就已不是偶然，属于系统性把对白写进画面叙述。
    if embedded >= 3:
        return f"{embedded} 个动作拍里夹了冒号对白（对白未拆成独立台词拍）"
    return None
