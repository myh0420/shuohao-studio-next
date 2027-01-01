#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P183 从 creative.py 拆出的大纲与角色线：章节分批、抽提、分集、角色重写

拆出原因：creative.py 到 3200 行、39 个函数，改一处要翻半本书。按函数级依赖图
（0 个强连通分量）切成 core / outline / script / script_trim 四块，本文件是
outline 块。函数体与原文件逐字一致，只是搬了位置。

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

def _drop_orphan_scenes(outline):
    """删掉大纲里「定义了却没被任何一集 sceneIds 引用」的空转场景（原地修改 outline）。

    为什么需要：novel-outline 的 `refs` 门要求「每个场景至少用一次」，而 LLM 生成
    大纲时偶发多列一个场景却忘了排进任何一集（实战：run-8c1684cc 的 S07 江畔酒店，
    7 个场景只用了 6 个 → ①大纲校验 refs 门挂「场景 S07 从未被用到」）。这种场景
    在 outline 内部除 `scenes[].id` 外无其它引用（beats 按 episode、props 按 beatIds），
    ③ seed 又是从 `outline.scenes` 建场景资产的，删掉既修门、又避免 ③ 白出一张废图。

    边界（刻意收敛，避免误伤）：
    - 只处理「用 0 次」的场景；「用 1 次但缺 reusePlan」归 `once-scene` 门，不碰。
    - 至少保留 1 个场景（LLM 极端情况下只给空转场景时不能把 scenes 删空）。
    - 只作用于 LLM 生成路径（`_generate_outline_agnes` 落盘前）；用户上传的大纲
      不过这个函数，绝不替用户删创作内容。

    返回被删的场景 id 列表（供步骤日志说明，便于追溯）。
    """
    scenes = outline.get("scenes")
    if not isinstance(scenes, list) or not scenes:
        return []
    used = set()
    for ep in (outline.get("episodes") or []):
        for sid in (ep.get("sceneIds") or []):
            if isinstance(sid, str):
                used.add(sid.strip())
    keep, dropped = [], []
    for s in scenes:
        sid = str((s or {}).get("id") or "").strip() if isinstance(s, dict) else ""
        if sid and sid not in used:
            dropped.append(sid)
        else:
            keep.append(s)
    # 兜底：不能把所有场景删空（否则 outline 直接不合法）
    if not keep and dropped:
        keep, dropped = scenes, []
    if dropped:
        outline["scenes"] = keep
    return dropped


def _drop_orphan_props(outline):
    """删掉大纲里「定义了却没被任何一集 propIds 引用」的空转道具（原地修改 outline）。

    与 `_drop_orphan_scenes` 完全对称：novel-outline 的 `refs-props` 门用
    `episodes[].propIds` 给 props 计数，用 0 次就报「道具 Pxx 从未在任何一集出现」。
    LLM 生成大纲时偶发在 props 里多列一件道具（如录音笔 P05）却忘了排进任何一集，
    这件道具在 outline 内部除 `props[].id` 外无其它引用（关联爽点靠 beatIds，
    但 beatIds 只校验「爽点存在」，不构成道具被用到）。删掉即修门，且不影响剧情。

    边界（刻意收敛，避免误伤）：
    - 只处理「用 0 次」的道具；计数来自 episodes[].propIds，与校验门同口径。
    - 至少保留 1 件道具（LLM 极端情况下只给空转道具时不能把 props 删空）。
    - props 缺失或非 list 时直接返回 []（旧大纲没有这个可选字段，照常通过）。
    - 只作用于 LLM 生成路径（`_generate_outline_agnes` 落盘前）；用户上传的大纲
      不过这个函数，绝不替用户删创作内容。

    返回被删的道具 id 列表（供步骤日志说明，便于追溯）。
    """
    props = outline.get("props")
    if not isinstance(props, list) or not props:
        return []
    used = set()
    for ep in (outline.get("episodes") or []):
        for pid in (ep.get("propIds") or []):
            if isinstance(pid, str):
                used.add(pid.strip())
    keep, dropped = [], []
    for pr in props:
        pid = str((pr or {}).get("id") or "").strip() if isinstance(pr, dict) else ""
        if pid and pid not in used:
            dropped.append(pid)
        else:
            keep.append(pr)
    # 兜底：不能把所有道具删空（否则 props 门虽过，但等于整份清单白写）
    if not keep and dropped:
        keep, dropped = props, []
    if dropped:
        outline["props"] = keep
    return dropped


def _fix_orphan_characters(outline):
    """把「定义了却没被任何一集 characterIds 引用」的失业角色修回剧集（原地修改）。

    与场景/道具的「直接删」刻意不对称：角色常是剧情核心。实战（run-cdad5e24）：
    C06 沈玉「三年前失踪女子、真正掌握内情的人」，ep2 查她的卷宗、ep7 找到她的
    笔录、ep10 她本人「走进市局」登场（crowdPlan 还写着「沈玉做笔录」），但 LLM
    忘了把她排进任何一集 characterIds → refs 门挂「角色 C06 从未在任何一集出现」。
    删掉她等于删掉全剧悬念人物，正确修法是加回真正登场的集。

    规则（确定性，按角色逐个判断）：
    1. 有显式 `firstEp` 且该集存在 → 加进该集。
    2. 否则扫 `episodes[].synopsis`，加进**最后一次提及角色名**的那一集——悬念人物
       通常在揭示集登场；刻意只加一集，不把「只是提到她卷宗/笔录」的过渡集也拉进
       cast，避免下游为不在场的角色白出图。
    3. 全部梗概都搜不到名字 → 非主角（tier≠lead）才删掉（真·空转，与场景/道具
       对称）；主角一律保留不删——主角色失业说明生成有大问题，留给校验门 warn
       暴露，绝不静默吞掉。**【L4】隐藏反派同样保留**：它按设计就不被点名。

    边界（刻意收敛，避免误伤）：
    - 计数口径与校验门一致（`episodes[].characterIds`）。
    - 名字不足 2 字不参与梗概扫描（防单字名误伤正文）。
    - 无 id / 无 name 的角色条目原样保留。
    - 只作用于 LLM 生成路径（`_generate_outline_agnes` 落盘前）；用户上传的大纲
      不过这个函数，绝不替用户改创作内容。

    返回 (added, dropped)：added = {角色id: 集号}，dropped = 被删角色 id 列表。
    """
    characters = outline.get("characters")
    eps = outline.get("episodes")
    if not isinstance(characters, list) or not characters:
        return {}, []
    if not isinstance(eps, list) or not eps:
        return {}, []
    used = set()
    for ep in eps:
        for cid in ((ep or {}).get("characterIds") or []):
            if isinstance(cid, str):
                used.add(cid.strip())
    added, keep, dropped = {}, [], []
    for c in characters:
        cid = str((c or {}).get("id") or "").strip() if isinstance(c, dict) else ""
        name = str((c or {}).get("name") or "").strip() if isinstance(c, dict) else ""
        if not cid or cid in used:
            keep.append(c)
            continue
        target = None
        # 1) 显式 firstEp 优先
        first_ep = (c or {}).get("firstEp")
        if isinstance(first_ep, int) and first_ep > 0:
            for ep in eps:
                if isinstance(ep, dict) and ep.get("ep") == first_ep:
                    target = ep
                    break
        # 2) 名字最后出现的集（只加这一集）
        if target is None and len(name) >= 2:
            for ep in eps:
                if isinstance(ep, dict) and name in str((ep or {}).get("synopsis") or ""):
                    target = ep
        if target is not None:
            ids = target.get("characterIds")
            if not isinstance(ids, list):
                ids = []
                target["characterIds"] = ids
            if cid not in ids:
                ids.append(cid)
            added[cid] = target.get("ep")
            used.add(cid)
            keep.append(c)
            continue
        # 3) 任何梗概都搜不到：非主角才删，主角保留留给 warn
        # 【L4】隐藏反派必须例外：它的定义就是「真身后段才揭开、全程只留痕迹」，
        # 梗概里不点名是设计不是缺陷。实测（.tmp/real-outline，真实 1.1 万字）：
        # LLM 按新提示词生成了 C07=L4，charcaterIds 与 synopsis 里都没有它，
        # 被这里当空转角色删掉 → 连续两轮报「缺 L4」，其实是自己删的。
        tier = str((c or {}).get("tier") or "").strip().lower()
        role = str((c or {}).get("role") or "")
        if tier in ("lead", "main", "主角") or re.match(r"^\s*(?:【|\[)\s*L\s*4\s*(?:】|\])", role):
            keep.append(c)
        else:
            dropped.append(cid)
    if dropped:
        outline["characters"] = keep
    return added, dropped


def _outline_gen_shape_error(outline, expected_n):
    """LLM 生成的大纲落盘前的确定性形态校验；返回 None=合格，否则返回不合格原因。

    只查「缺了会让下游崩或静默降级」的硬结构，不碰创作内容：
    - params.episodes 必须等于本次要求的集数（下游按它算时长/分集）
    - episodes 必须是长度=expected_n 的数组
    - 每集必须带 ep/synopsis/hook/suspense/sceneIds/characterIds
      （report renderer 直接 e.sceneIds.map / e.characterIds.map，缺了就崩）

    实战（run-1795507923-17ec6f00）：AGNES 只返回骨架（characters/scenes/beats，
    没有 episodes），旧逻辑「JSON 能解析就算成功」把它标成 ✓①大纲，①校验 5 项未过
    仅告警不阻断，一路带到 ⑧报告才崩在 episodes.map。校验前移后，这种返回直接
    计入 3 次重试；仍不合格则报错而非静默成功。

    必须放在 _drop_orphan_scenes 等修门函数**之前**：那些函数靠 episodes 统计引用，
    episodes 缺失时会把 scenes/characters 几乎删空，先修门等于先毁数据。
    """
    if not isinstance(outline, dict):
        return "顶层不是对象"
    params = outline.get("params")
    got_n = params.get("episodes") if isinstance(params, dict) else None
    if got_n != expected_n:
        return f"params.episodes={got_n!r} 与要求的 {expected_n} 不符"
    # characters/scenes/beats 必须非空。实战（.tmp/real-outline，真实 1.1 万字原文）：
    # free-llm-gateway 90s 超时截断，_rescue_truncated_json 只救回 episodes，
    # characters 丢了却照样返回 True 写盘 -> ② 拿到 0 角色剧本。只查 episodes
    # 等于只防了「缺尾巴」，没防「缺前半身」。
    for key in ("characters", "scenes", "beats"):
        arr = outline.get(key)
        if not isinstance(arr, list) or not arr:
            return f"缺 {key} 数组（或为空）"
    for i, c in enumerate(outline.get("characters") or [], 1):
        if not isinstance(c, dict) or not c.get("id") or not c.get("name"):
            return f"characters 第 {i} 项缺 id/name"
    eps = outline.get("episodes")
    if not isinstance(eps, list):
        return "缺 episodes 数组"
    if len(eps) != expected_n:
        return f"episodes 长度 {len(eps)} != {expected_n}"
    for i, ep in enumerate(eps, 1):
        if not isinstance(ep, dict):
            return f"第 {i} 集不是对象"
        if not isinstance(ep.get("ep"), int):
            return f"第 {i} 集缺合法 ep"
        for k in ("synopsis", "hook", "suspense"):
            if not isinstance(ep.get(k), str):
                return f"第 {i} 集缺 {k}"
        for k in ("sceneIds", "characterIds"):
            if not isinstance(ep.get(k), list):
                return f"第 {i} 集缺 {k}"
    return None


def _outline_token_budget(episodes_n):
    """大纲生成的输出 token 预算：按集数放大，封顶 16384。

    5 集及以下固定 8192（与旧行为逐字一致，零副作用）；每多一集 +1600，
    10 集 = 16192，够把 adaptation + characters + scenes + beats + props
    + 10 集 episodes 一次写完。封顶 16384 与 `_call_agnes_text` 默认一致，
    避免上游 maxOutputTokens 上限拒绝。

    实战（run-1795759960-e4fe72ca，10 集）：旧版写死 8192，三次 attempt
    分别断在 adaptation.keep / beats 中段，episodes 排在 JSON 末位从没轮到，
    形态校验稳定报「缺 episodes 数组」。抽成纯函数便于直测。
    """
    try:
        n = int(episodes_n or 0)
    except (TypeError, ValueError):
        n = 0
    n = max(0, n)
    return min(16384, max(8192, 8192 + (n - 5) * 1600))


# ── 超长原文：逐章抽提（2026-12-19）─────────────────────────────────
# 旧行为是 novel_text[:60000] 硬截断：后半本的人物弧光、伏笔回收、结局全被静默丢掉，
# 而且不告警，用户只会觉得「大纲怎么跟后半本没关系」。现在只要有章节结构，
# 就先按章压成「每章一行功能摘要」，让整本都能进入大纲 prompt。
CHAPTER_RE = re.compile(r"^\s*(第[0-9零〇一二三四五六七八九十百千两]{1,8}[章回节][^\n]{0,40})$", re.M)
DIGEST_BATCH_CHARS = 6000
DIGEST_MAX_BATCHES = 40


def _split_chapters(text):
    """按「第N章/回/节」标题切章；少于 3 章视为没有章节结构，返回 []（回落旧行为）。"""
    text = text or ""
    marks = list(CHAPTER_RE.finditer(text))
    if len(marks) < 3:
        return []
    out = []
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        body = text[m.start():end].strip()
        if body:
            out.append({"title": m.group(1).strip(), "body": body})
    return out


def _batch_chapters(chapters, limit=DIGEST_BATCH_CHARS):
    """按字数切批：单批不超过 limit 字，避免一次 prompt 太长被上游截断。"""
    batches, cur, cur_len = [], [], 0
    for ch in chapters:
        n = len(ch["body"])
        if cur and cur_len + n > limit:
            batches.append(cur)
            cur, cur_len = [], 0
        cur.append(ch)
        cur_len += n
    if cur:
        batches.append(cur)
    return batches


def _digest_chapters(chapters, cfg, spec):
    """把章节批量压成「每章一行功能摘要」。任一批失败返回 None，由调用方回落截断原文。"""
    batches = _batch_chapters(chapters)
    if len(batches) > DIGEST_MAX_BATCHES:
        step = len(batches) / float(DIGEST_MAX_BATCHES)
        batches = [batches[int(i * step)] for i in range(DIGEST_MAX_BATCHES)]
        sys.stderr.write("[outline] 章节批次 %d 超过上限 %d，已按等距抽样\n"
                         % (len(chapters), DIGEST_MAX_BATCHES))
    lines = []
    for bi, batch in enumerate(batches, 1):
        payload = "\n\n".join("### %s\n%s" % (c["title"], c["body"]) for c in batch)
        prompt = f"""下面是长篇小说原文的第 {bi}/{len(batches)} 批章节。请逐章做「短剧改编用」的功能摘要，不要文学化复述。

要求：
1. 每章一行，严格按这个格式：章标题 | 60~120字梗概（谁做了什么、结果如何）| 关键转折 | 出场角色
2. 只写对改编有用的：事件因果、人物关系变化、伏笔与回收、冲突升级
3. 不评价文笔、不引用原句、不写「作者」之类
4. 输出纯文本，一章一行，不要序号、不要 Markdown 标题

原文：
{payload}

摘要（一章一行）："""
        try:
            out = llm._call_agnes_text(prompt, cfg, spec, max_tokens=4096) or ""
        except Exception as e:
            sys.stderr.write("[outline] 第 %d/%d 批章节抽提失败：%s\n" % (bi, len(batches), e))
            return None
        out = out.strip()
        if not out:
            sys.stderr.write("[outline] 第 %d/%d 批章节抽提返回空\n" % (bi, len(batches)))
            return None
        lines.append(out)
    return "\n".join(lines)


def _novel_digest(novel_text, cfg, spec=None):
    """超长原文 → 逐章摘要。返回 (digest|None, meta)，meta 供排障与报告用。"""
    text = novel_text or ""
    chapters = _split_chapters(text)
    if len(chapters) < 3:
        return None, {"mode": "raw", "chars": len(text), "chapters": 0}
    digest = _digest_chapters(chapters, cfg, spec or llm._llm_spec())
    if not digest:
        return None, {"mode": "raw-fallback", "chars": len(text), "chapters": len(chapters)}
    return digest, {"mode": "chapter-digest", "chars": len(text),
                    "chapters": len(chapters), "digestChars": len(digest)}


_STAGED_BATCH = 3


def _staged_episodes_prompt(base, novel_text, start, end, ep_sec):
    """分阶段补 episodes 用的提示词：结构已定，只要第 start~end 集。"""
    ch = base.get("characters") or []
    sc = base.get("scenes") or []
    bt = base.get("beats") or []
    pr = base.get("props") or []
    ch_line = "；".join("%s=%s（%s）" % (c.get("id"), c.get("name"),
                                        str(c.get("role") or "")[:50]) for c in ch if isinstance(c, dict))
    sc_line = "；".join("%s=%s" % (s.get("id"), s.get("name")) for s in sc if isinstance(s, dict))
    bt_line = "；".join("%s/第%s集/%s" % (b.get("id"), b.get("episode"), str(b.get("type") or "")[:16])
                       for b in bt if isinstance(b, dict))
    pr_line = "；".join("%s=%s" % (p.get("id"), p.get("name")) for p in pr if isinstance(p, dict))
    body = (novel_text or "")[:60000]
    return """这是一部短剧已定稿的人物 / 场景 / 节拍 / 道具表。现在只需要你写第 %d 集到第 %d 集的梗概。

人物：%s
场景：%s
节拍：%s
道具：%s

要求：
- 只输出一个 JSON 数组，第一个字符是 [，最后一个字符是 ]，不要任何解释或前后缀
- 数组长度必须是 %d，ep 依次为 %s
- 每项格式：{"ep": 集号, "synopsis": "本集梗概（叙述体，只写画面里发生的动作和结果，人物说的话转成间接转述，不用引号对白）", "hook": "开场钩子", "suspense": "结尾悬念", "sceneIds": ["S01"], "characterIds": ["C01"], "propIds": ["P01"], "crowdPlan": "三人以上同框时的机位拆解，否则写「无同框」", "warnings": []}
- 每集 %d 秒，梗概要写得下：先给钩子，再给推进，最后留悬念；只用上面表里已有的 id，不要新建
- 反派四层压力要贯穿：L1 当集被打脸、L2 至少要有一集真让主角吃亏、L3 持续施压、L4 用同一件信物或同一句口头禅留下可回溯的痕迹（至少 3 集各留一笔，不许跳集）
- synopsis / hook / suspense 里禁止出现「」『』这类引号对白

小说原文：
%s""" % (start, end, ch_line, sc_line, bt_line, pr_line,
           end - start + 1, "、".join(str(i) for i in range(start, end + 1)),
           int(ep_sec or 90), body)


_VILLAIN_BRIEF = """四层反派规则（role 字段开头必须标【L1】~【L4】，正派角色一律不标）：
- 【L1】每集级小反派：当集登场、当集被解决，负责给爽点
- 【L2】中反派：全剧至少赢主角一次，主角要有实质损失（信物被夺、能力被封、同伴重伤）
- 【L3】大反派：明面上的最大威胁，贯穿多集，终局被打败
- 【L4】隐藏反派：真身后段才揭开；允许是始终不露真身的更高存在（幕后操盘手/界主），全程只以痕迹、代言人出现
- L4 不能与 L3 是同一人
- 原文角色不够时，把原文里只被提一句的势力或关系（暗桩/旧敌/传功人/幕后话事人）晋升成 L2 或 L4；实在没有才新增，且必须与原文某个人或某件事有明确勾连"""


def _struct_villain_errors(outline, l2_retry=True):
    """只取结构类问题：V0 一个层级都没标、V1 缺层、V4 L3=L4。

    V0 必须算结构不合格——实测 8 集那次四个角色一个【Lx】都没有（其中 C04 明写
    「隐藏反派，失衡渊底操盘手」就是 L4，只是没标），只拦 V1 会整条漏过去。

    l2_retry 控制「缺 L2」算不算该重写一次：
      True（默认 / 首次检查）→ 缺 L2 也报。原文本来有中反派、模型第一次漏掉的书，
                               靠这一轮把它补回来；不报就直接漏一个层级。
      False（重写之后）→ 缺 L2 不再拦。已经给过一次补层机会，仍缺说明原文里
                         这个中间层结构性不存在（实测两次重写都拒绝凭空造人），
                         再试只是白烧一次调用。缺 L2 仍由 check_villains 照常报出。

    V2（中反派没赢过）/ V3（隐藏反派没留痕）是「有没有落进剧情」的内容问题，
    属于 ⑩ 质检范畴，不在这里拦——拦了会把结构阶段变成内容阶段。
    """
    if not isinstance(outline, dict):
        return []
    try:
        import check_villains as _cv
    except Exception:
        import os as _os
        _p = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "..", "scripts")
        if _p not in sys.path:
            sys.path.insert(0, _p)
        try:
            import check_villains as _cv
        except Exception:
            return []
    try:
        iss = _cv.check_villains(outline)
    except Exception:
        return []
    out = []
    for i in iss:
        code = i.get("code")
        if code in ("V0", "V4"):
            out.append(i)
            continue
        if code == "V1" and (l2_retry or "缺 L2" not in str(i.get("msg") or "")):
            out.append(i)
    # V5 主角被标成反派：实测为凑满四层，模型把 C01 平安、C02 如意都标成【L1】。
    # 这是指标驱动的造假，比缺层更糟——主角同时是当集小反派，② 会写出主角自己打自己。
    _lead_bad = [c for c in (outline.get("characters") or [])
                 if isinstance(c, dict)
                 and str(c.get("tier") or "").strip().lower() in ("lead", "main", "主角")
                 and re.match(r"^\s*(?:【|\[)\s*L\s*[1-4]\s*(?:】|\])", str(c.get("role") or ""))]
    if _lead_bad:
        out.append({"code": "V5", "level": "error",
                    "msg": "主角/正派被标成了反派层级（%s）——要靠新增反派补层，不能把主角改标成小反派"
                           % "、".join(str(c.get("name")) for c in _lead_bad)})
    return out


def _rewrite_characters(outline, novel_text, cfg, spec, issues=None):
    """四层硬门不过时，只重写 characters 数组。

    主大纲 8 集的输出要几十分钟且经常整份作废，而角色表只有 1~2k token；
    结构不合格时重写这一项，代价小一个数量级。
    """
    cur = outline.get("characters") or []
    cur_line = "；".join("%s=%s（%s）" % (c.get("id"), c.get("name"),
                                        str(c.get("role") or "")[:40])
                         for c in cur if isinstance(c, dict))
    sc_line = "；".join("%s=%s" % (s.get("id"), s.get("name"))
                        for s in (outline.get("scenes") or []) if isinstance(s, dict))
    prompt = """这部剧的角色表没通过四层反派检查。**本次检查结果如下，必须逐条改掉**：
%s

%s

现有角色（主角必须保留、名字和 id 尽量不变；已经合规的层级也保留——只补缺的那层）：
%s
现有场景（不要改，id 要能对上）：%s

要求：
- 只输出一个 JSON 数组，第一个字符是 [，最后一个字符是 ]，不要任何解释或前后缀
- 数组长度 4~10，每项格式：{"id": "C01", "name": "2~4 字可当面称呼的名字", "role": "【L1】定位描述", "tier": "lead|support|functional", "arc": "人物弧", "from": ["原著对应内容"]}
- 正派角色 role 不加层级前缀；反派必须标，L1~L4 各至少一个
- **主角（tier=lead）和所有正派一律不许带【Lx】前缀**。凑不齐层就去新增反派角色，绝不许把平安、如意这类主角改标成【L1】小反派——那样分镜会变成主角自己打自己
- **字数上限，必须遵守**：role 不超过 20 字、arc 不超过 30 字、from 每条不超过 15 字且最多 2 条。实测不限制时模型把 arc 写成 100 多字，整份响应在 JSON 字符串中间被截断，这次重写就白费了

小说原文：
%s

直接开始输出 JSON 数组，不要复述上面的要求、不要分析、不要写「用户要求」。第一个字符是 [ ：[""" % ("；".join(i.get("msg", "") for i in (issues or [])) or "（未指明具体缺哪层，请按四层规则自查）",
           _VILLAIN_BRIEF, cur_line or "（无）", sc_line or "（无）", (novel_text or "")[:60000])
    content = llm._llm_chat(prompt, cfg, spec, max_tokens=8192, temperature=0.5)
    # 末尾的 [ 是输出引导。实测模型有一次把整段要求复述了一遍（首字符是「用户要求我…」），
    # 这里若响应没以数组开头，就把它自己那句引导接回去，让解析器至少拿到完整数组。
    _s = str(content or "").lstrip()
    if _s and not _s.startswith(("[", "{")):
        _i = _s.find("[")
        content = _s[_i:] if _i >= 0 else "[" + _s
    arr = _parse_episodes_array(content)  # 通用对象数组解析（先配对再包装）
    if not arr:
        return None, "角色数组解析失败（原始前120字符: %s）" % str(content or "")[:120]
    out = [c for c in arr if isinstance(c, dict) and c.get("id") and c.get("name")]
    if not out:
        return None, "角色数组为空，或每项缺 id/name"
    return out, None


def _parse_episodes_array(content):
    """从响应里取出 episodes 数组。

    不能直接交给 _repair_json：它按 text.find('{') 定位起点，遇到**顶层数组**
    会截到数组里第一个对象的 `{`，把整批当成一个单集对象。这里先按括号配对
    截出数组本体，再包一层 {"episodes": ...} 走修复器——让它按熟悉的对象路径处理。
    """
    s = str(content or "").strip()
    if not s:
        return None
    # 模型有时直接吐对象、漏掉外层数组（实测 7~8 集那批：563 字节，只有 "warnings": []}）。
    # 这种情况下 find("[") 会误命中字段值里的数组（如 "sceneIds": ["S01"]），
    # 先补上外层方括号，括号配对才有正确起点。
    if s.startswith("{"):
        s = "[" + s + "]"
    i = s.find("[")
    if i < 0:
        return None
    depth, instr, esc = 0, False, False
    j = i
    while j < len(s):
        ch = s[j]
        if instr:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                instr = False
        else:
            if ch == '"':
                instr = True
            elif ch == "[":
                depth += 1
            elif ch == "]":
                depth -= 1
                if depth == 0:
                    break
        j += 1
    # 顶层数组没闭合时不放弃：实测模型会写成 [{...}（结尾少一个 ]），
    # 交给 _repair_json 的截断救援还能补回来。
    frag = s[i:] if j >= len(s) else s[i:j + 1]
    r = _repair_json('{"episodes": ' + frag + "}")
    if isinstance(r, dict) and isinstance(r.get("episodes"), list):
        return r["episodes"]
    return None


def _fill_episodes_staged(base, novel_text, cfg, spec, episodes_n, ep_sec):
    """结构已定、只缺 episodes 时，分批把分集梗概补出来。

    单次生成多集不稳（实测 8 集：模型写完 characters/scenes/beats/props 就收尾，
    episodes 整段不写；把它挪到最后也一样）。分批后每批只写 3 集，输出小、成功率高。
    返回 (outline, None) 或 (None, 错误原因)。
    """
    eps = []
    start = 1
    while start <= episodes_n:
        end = min(episodes_n, start + _STAGED_BATCH - 1)
        prompt = _staged_episodes_prompt(base, novel_text, start, end, ep_sec)
        # 每批自带重试：单批偶发失败（只吐一个对象、漏数组、漏逗号）不能拖垮整条链，
        # 前面几批已经花掉的调用不该白费。
        picked = {}
        last = ""
        for _try in range(2):
            content = llm._llm_chat(prompt, cfg, spec, max_tokens=8192, temperature=0.6)
            last = str(content or "")
            got = _parse_episodes_array(content)
            if got:
                # 只收本批范围内的集，防止模型重写前面几集导致重复
                for e in got:
                    if isinstance(e, dict) and isinstance(e.get("ep"), int) \
                            and start <= e["ep"] <= end:
                        picked[e["ep"]] = e
            if len(picked) == end - start + 1:
                break
        missing = [i for i in range(start, end + 1) if i not in picked]
        if missing:
            _dbg = "-"
            try:
                import tempfile
                from pathlib import Path as _P
                _p = _P(tempfile.gettempdir()) / ("shuohao-staged-fail-%d-%d.txt" % (start, end))
                _p.write_text(last, encoding="utf-8")
                _dbg = str(_p)
            except Exception:
                pass
            return None, "第 %d~%d 集缺 %s（长度=%d 已存 %s）" % (
                start, end, ",".join(str(m) for m in missing), len(last), _dbg)
        eps.extend(picked[i] for i in range(start, end + 1))
        start = end + 1
    out = dict(base)
    out["episodes"] = eps
    return out, None


def _generate_outline_agnes(novel_text, cfg, outline_file, spec=None):
    """用 LLM（模型配置里的「对话模型」）从小说原文生成 outline.json。"""
    episodes_n = int(cfg.get("default_episodes", 5) or 5)
    genre = cfg.get("default_genre", "仙侠古风")
    look = cfg.get("default_look", "xianxia-cinematic")
    ep_sec = _episode_seconds(cfg)

    spec = spec or llm._llm_spec()
    if not spec:
        return False, ("未配置可用的对话模型（LLM）。请在「配置 → 模型选择 → 对话模型」选择一个 profile，"
                       "并在 API Key 管理中给它配置至少一个可用 Key。")

    # 超长原文：不再静默硬截断。有章节结构时先逐章抽提，整本进 prompt；
    # 没有章节结构（或抽提失败）才回落 6 万字截断，并明确告警。
    raw = novel_text or ""
    text = raw[:60000]
    _dig_meta = None
    if len(raw) > 60000 and str(cfg.get("outline_digest", "auto")).strip().lower() != "off":
        _dig, _dig_meta = _novel_digest(raw, cfg, spec=spec)
        if _dig:
            text = _dig
            sys.stderr.write("[outline] 原文 %d 字 / %d 章 → 逐章抽提 %d 字\n"
                             % (len(raw), _dig_meta.get("chapters", 0), len(_dig)))
        else:
            sys.stderr.write("[outline] 原文 %d 字，逐章抽提未成功（%s），回落 6 万字截断；"
                             "后半本内容不会进入大纲\n"
                             % (len(raw), (_dig_meta or {}).get("mode", "-")))
    _src_note = ""
    if _dig_meta and _dig_meta.get("mode") == "chapter-digest":
        _src_note = ("\n注意：下面的输入不是原文，是整本小说按章压缩后的功能摘要（每章一行），"
                     "覆盖全书直到结局。请按摘要的时间顺序完整改编，不要把结尾当成没写完，"
                     "也不要因为摘要短就压缩集数或跳过后期人物弧光。\n")

    prompt = f"""你是一个短剧改编大纲师。请把下面的小说原文改编成 {episodes_n} 集、每集 {ep_sec} 秒（约 {ep_sec / 60:.1f} 分钟）的短剧大纲。

题材：{genre}
画风：{look}

输出严格 JSON，不要任何 Markdown 围栏、不要解释文字。JSON 结构如下：
{{
  "source": "小说名（从原文推断）",
  "lang": "zh",
  "params": {{
    "episodes": {episodes_n},
    "secondsPerEpisode": {ep_sec},
    "minutesPerEpisode": {round(ep_sec / 60, 6)},
    "genre": "{genre}",
    "adaptMode": "抽核",
    "preferences": []
  }},
  "adaptation": {{
    "core": "一句话核心剧情",
    "keep": [{{"what": "保留的内容", "why": "原因"}}],
    "cut": [{{"what": "砍掉的内容", "why": "原因"}}],
    "merge": [{{"what": "合并的角色/线", "why": "原因"}}],
    "risks": [{{"what": "风险点", "plan": "应对方案"}}]
  }},
  "characters": [
    {{"id": "C01", "name": "角色名", "role": "定位描述", "tier": "lead|support|functional", "arc": "人物弧（lead/support必填）", "from": ["原著对应"]}}
  ],
  "scenes": [
    {{"id": "S01", "name": "场景名", "primary": true, "reusePlan": "复用计划"}}
  ],
  "beats": [
    {{"id": "B01", "type": "爽点类型", "weight": "major|minor", "episode": 1, "setup": "铺垫", "payoff": "收获"}}
  ],
  "props": [
    {{"id": "P01", "name": "道具名", "function": "这件道具承载的剧情功能（必填，一句话）", "beatIds": ["B01"], "firstEp": 1}}
  ],
  "episodes": [
    {{"ep": 1, "synopsis": "本集梗概", "hook": "钩子", "suspense": "悬念", "sceneIds": ["S01"], "characterIds": ["C01"], "propIds": ["P01"], "crowdPlan": "人群安排", "warnings": []}}
  ]
}}

要求：
- **characters / scenes / beats / props 必须全部写出来，一个都不能省**。它们排在 episodes 之前，是为了让你先定人物和场景、再分集；写 episodes 时忘了这几项，整份大纲会被判废重来
- characters 的 tier 只能是 lead/support/functional 三档，lead ≤5人，support ≤10人
- **反派必须分四层，并在 role 字段开头用【L1】~【L4】标注；正派角色一律不标。四层缺一层就算没写完：**
  · **原文角色密度不够时，允许做有依据的补层**：先看原文里有没有「只被提一句、没展开」的势力或关系（暗桩、旧敌、传功人、幕后话事人、被灭门的苦主），把它晋升成 L2 或 L4；实在没有，才新增一个，并且必须与原文某个人或某件事有明确勾连。不许凭空多出一条与原文无关的线，也不许因为原文没写就少一层——短剧要的是四层压力，不是原文角色表
  · 【L1】每集级小反派：当集登场、当集被解决，负责给爽点（同一角色可横跨多集反复被打脸）
  · 【L2】中反派：全剧**至少赢主角一次**——主角要有实质损失（信物被夺、能力被封、同伴重伤），并且这次失利必须**落成一条 beat**：setup 写它怎么出手，payoff 写主角具体损失了什么。只在 role 里自称「曾赢过主角」不算，beats 里查不到就是台词吹的
  · 【L3】大反派：明面上的最大威胁，贯穿多集，终局被打败
  · 【L4】隐藏反派：真身到后段才揭开。**L4 允许是一个始终不露真身的更高存在**（幕后界主、真正的操盘手、L3 背后的人），全程只以痕迹、代言人、传令者出现，不必有独立出场和人物弧光——原文只有一个大反派时，这是唯一不硬造人的做法。伏笔必须**写进至少 3 集的 synopsis**（同一件信物、同一句口头禅、同一个不在场证明的破绽），并且**从第 1 集就要出现**——第一集像闲笔带过一次，中段再提一次，揭开前还有一次。**要逐集分布、不许跳集**：中间那集看着跟它无关，也要借影子/旧物/别人的一句闲话带一笔。只在 characters 里声明身份、synopsis 里一次没提，等于没埋
  · 角色的 name 用 2~4 字、能被人当面称呼的姓名或称号（如「裴照」「灰袍老者」「无姓老者」）；name 是后面分镜和台词反复调用的标识，请直接写全称
  · L4 不能与 L3 是同一人：合并了就只剩三层，反转也就没了
- episodes 数组长度必须等于 {episodes_n}
- 每集必须有 hook 和 suspense
- **episodes 的 synopsis / hook / suspense 必须是叙述体：只描述画面里发生的动作和结果，人物说的话一律转成间接转述（如「平安开口喝止」，不要写「平安说『够了』」）。这三栏里禁止出现「」『』""中文引号——引号对白是剧本台词，写进梗概属越界，①大纲校验 G11 门会拦下。**
- beats 的 episode 字段必须在 1-{episodes_n} 范围内
- 所有 id 必须唯一且符合格式（C01/S01/B01/P01 等）
- **scenes 里定义的每个场景，必须至少被一集的 sceneIds 引用一次；不要列出没有任何一集会用到的场景。** 场景若只以视频/照片/回忆等非实拍方式出现，就不要把它列进 scenes（那不是需要出图的实景）
- **scenes 的 primary 表示「跨集反复使用的主场景」，只出现 1 次的一次性场景必须填 primary=false 并给 reusePlan（复用哪个现有环境改时段/天气得出）；主场景总数上限随集数走，以 validate 报的数为准。** 别把一次性场景也标成 primary=true，那会让主场景数超标、并使该场景被当成独立环境资产出图
- **characterIds ≥ 3 的集必须写 crowdPlan（同框拆解方案：机位怎么分、谁用背影/过肩带过），不能空着。** 校验按人数判是代理指标；若这一集三人实际不同框（分处不同场次），把事实写成方案即可（如「三人分处两场，无同框，分场拍」），不要空、也不要为凑人数编剧情
- **crowdPlan 里写到的每个地点，必须同时出现在这一集的 sceneIds 里（每处地点用各自的 sceneId）；一集里写了几处地点，sceneIds 就至少列几个。** 写戏时「在某处被带走」「在走廊交接」这类分场，如果那个地点没进 sceneIds，剧本就只能把它硬塞进别的场景，人物会被画到不属于他的置景里（实测事故：在大纲里该在「嘉誉办公室」被带走的角色，被写进了「档案科」那一场）。若某地点还没在 scenes 里定义，先补一条 scene 定义再引用。
- props 列出本剧关键叙事道具（≤8 件），每件含 id(P01)、name、function（戏剧功能，必填）、beatIds（关联节拍）、firstEp（首现集）；episodes 里的 propIds 必须引用这里定义的 id
- episodes 每集的 warnings 必须按该集梗概/钩子/悬念里实际写到的生成难点填写：雨或雨夜标「雨戏」，人群/围观/众人/满堂/集市标「人群」，手部/指尖/十指标「手部特写」，吻/拥抱/牵手/扭打标「肢体接触」；没有就给空数组。宁可多报不可漏报，漏报会让质量门不通过
- 直接输出一个 JSON 对象：第一个字符是 {{，最后一个字符是 }}。不要写任何分析、推导、自检、说明或前后缀文字

{_src_note}小说原文（无章节结构时）或逐章功能摘要：
{text}"""

    last_err = "未知错误"
    _staged_tried = False
    # 重试：LLM 偶尔会返回截断或格式异常的响应，重试通常能拿到完整 JSON
    for attempt in range(3):
        try:
            # 10 集大纲固定 8192 必断在 beats（episodes 在 JSON 末位，轮不到）→ 按集数放大。
            # 重试时加倍：实测真实 1.1 万字原文（.tmp/real-outline），网关上的模型会先写
            # 「我需要仔细检查所有约束条件…」的推理前言，8192 被推理吃掉一半，三次都截断在
            # JSON 中段。首轮保持旧预算（零副作用），失败后翻倍给推理留空间，封顶 16384
            # 与 _call_agnes_text 默认一致，避免上游 maxOutputTokens 拒绝。
            _budget = _outline_token_budget(episodes_n)
            if attempt:
                _budget = min(16384, _budget * 2)
            content = llm._llm_chat(prompt, cfg, spec, max_tokens=_budget)
            if not isinstance(content, str):
                content = str(content or "")
            outline = _repair_json(content)
            # 形态校验必须在修门函数之前：episodes 缺失时 _drop_orphan_scenes 会把
            # 所有场景当空转删掉（对称：角色/道具同理），先修门等于先毁数据。
            _shape_err = _outline_gen_shape_error(outline, episodes_n) if outline is not None else None
            # 分阶段补救：单次生成撑不住多集时，模型会先写完 characters/scenes/beats/props
            # 然后收尾，episodes 整段没写。实测（.tmp/real-outline，真实 1.1 万字原文）：
            # 8 集连续三次都卡在「缺 episodes 数组」。此时结构已经是对的，缺的只是主体，
            # 不值得整份重来——拿现有结构 + 原文，分批把 episodes 补出来。
            if (not _staged_tried and isinstance(outline, dict) and _shape_err
                    and "缺 episodes" in _shape_err and outline.get("characters")):
                _staged_tried = True
                sys.stderr.write("[outline-gen] 结构齐但缺 episodes，转分阶段补齐（每批 %d 集）\n"
                                 % _STAGED_BATCH)
                _filled, _fill_err = _fill_episodes_staged(
                    outline, text, cfg, spec, episodes_n, ep_sec)
                if _filled is not None:
                    outline = _filled
                    _shape_err = _outline_gen_shape_error(outline, episodes_n)
                else:
                    sys.stderr.write("[outline-gen] 分阶段补齐失败：%s\n" % _fill_err)
            if outline is None or _shape_err:
                # 保留完整原始响应供排查（只写模型输出，不含任何 key/凭据）
                # ——报错里只有前 120 字符，过去多次无法判断是截断还是标点写歪。
                _hint = ""
                try:
                    _dbg = outline_file.parent / ("outline-gen-fail-attempt%d.txt" % (attempt + 1))
                    _dbg.write_text(content, encoding="utf-8")
                    _hint = "；完整响应见 outline/%s" % _dbg.name
                except Exception:
                    pass
                last_err = (f"LLM 返回的大纲形态不合格：{_shape_err}" if outline is not None
                            else f"LLM 返回的 JSON 无法解析（原始内容前120字符: {content[:120]}）") + _hint
            else:
                # 确定性修门：删掉 LLM 多列却没排进任何一集的空转场景，
                # 免得 ①大纲校验 refs 门挂「场景 Sxx 从未被用到」、③ 又为它白出图。
                _orphans = _drop_orphan_scenes(outline)
                if _orphans:
                    sys.stderr.write(f"[outline-gen] 已移除 {len(_orphans)} 个空转场景（无剧集引用）：{', '.join(_orphans)}\n")
                # 对称修门：删掉没排进任何一集的空转道具，免得 refs-props 门
                # 挂「道具 Pxx 从未在任何一集出现」（实战：run-cbdf1bf2 的 P05 录音笔）。
                _orphan_props = _drop_orphan_props(outline)
                if _orphan_props:
                    sys.stderr.write(f"[outline-gen] 已移除 {len(_orphan_props)} 个空转道具（无剧集引用）：{', '.join(_orphan_props)}\n")
                # 修门：把「梗概里登场、cast 里漏排」的失业角色加回真正登场的集；
                # 完全无名提及且非主角的才删。实战：run-cdad5e24 的 C06 沈玉在
                # ep10「走进市局」登场，LLM 却忘了排 cast → refs 门挂失业角色。
                _added_ch, _dropped_ch = _fix_orphan_characters(outline)
                if _added_ch:
                    sys.stderr.write("[outline-gen] 已把失业角色加回登场集：" +
                                     ", ".join(f"{k}→第{v}集" for k, v in _added_ch.items()) + "\n")
                if _dropped_ch:
                    sys.stderr.write(f"[outline-gen] 已移除 {len(_dropped_ch)} 个空转角色（无任何提及且非主角）：{', '.join(_dropped_ch)}\n")
                # 四层反派硬门：放在修门之后、写盘之前。结构不合格只重写 characters
                # 一项（几十秒），不让 8 集正文陪着推倒重来。实测真实 8 集那次：
                # 同一套提示词 3 集时四层齐全、8 集时一个标都没留，纯看模型当次状态。
                for _vtry in range(2):
                    # 首次检查：缺 L2 也当不合格，给原文本有中反派的书一次补层机会；
                    # 重写之后：缺 L2 不再拦，原文结构性没有的层不该烧第二次调用。
                    _viss = _struct_villain_errors(outline, l2_retry=(_vtry == 0))
                    if not _viss:
                        break
                    sys.stderr.write("[outline-gen] 四层反派不合格（%s），第 %d 次重写角色表\n"
                                     % ("; ".join(i["code"] for i in _viss), _vtry + 1))
                    _new_ch, _ch_err = _rewrite_characters(outline, text, cfg, spec, _viss)
                    if not _new_ch:
                        sys.stderr.write("[outline-gen] 角色表重写失败：%s\n" % _ch_err)
                        break
                    outline["characters"] = _new_ch
                    # 重写后角色 id 会变，episodes 里的 characterIds 必须跟着对；
                    # 交给已有的失业角色修门把新角色补回登场集，旧 id 由 shape 校验兜。
                    _fix_orphan_characters(outline)
                _vleft = _struct_villain_errors(outline)
                if _vleft:
                    sys.stderr.write("[outline-gen] 四层反派仍不合格，带缺陷落盘：%s\n"
                                     % "; ".join(i["msg"] for i in _vleft))
                outline_file.parent.mkdir(parents=True, exist_ok=True)
                # 把「本次大纲吃的是原文还是逐章摘要」写进产物，事后排障不用猜
                if _dig_meta:
                    outline["digest"] = _dig_meta
                outline_file.write_text(json.dumps(outline, ensure_ascii=False, indent=2), encoding="utf-8")
                return True, None
        except Exception as e:
            last_err = str(e)
        sys.stderr.write(f"[outline-gen] 第 {attempt + 1} 次尝试失败: {last_err}\n")
    return False, last_err[:200]
