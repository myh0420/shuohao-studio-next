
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

from creative_flow import ensure_scene_action, dedupe_scene_flow, merge_new_beats, split_oversize_scenes, remap_hook_beat  # noqa: F401




_DUR_EPS = 0.05

# ── 剧本估时口径（全文件唯一来源，2026-12-19 按实测校准）──────────────────────
# 旧值 4.5 字/秒比这批成片的实测快 40%（实测全剧 885 字 / 817 秒 = 0.98 字/秒，
# 单集最快段 3.38），导致「允许写的台词念不完」+「写少了又判欠时长去加动作」两个连锁错误。
# 3.2 落在「实测最快 3.38」与「printfilm 口径 3.0」之间。
# 任何地方要算「台词几秒」都必须引用这三个常量，不要再写字面量——曾经因为
# script.json 继承旧 run 的 params、提示词另写一套 4.5，两套口径同时生效互相拆台。
SCRIPT_CPS = 3.2
SCRIPT_ACTION_SEC = 2.5
SCRIPT_TOL = 0.15


_SHORTFALL_RE = re.compile(
    r'第\s*(\d+)\s*集欠\s*([\d.]+)\s*秒\s*[（(]\s*估\s*([\d.]+)s\s*/\s*目标\s*(\d+)s', re.I)


_OVERRUN_RE = re.compile(
    r'第\s*(\d+)\s*集超\s*([\d.]+)\s*秒\s*[（(]\s*估\s*([\d.]+)s\s*/\s*目标\s*(\d+)s', re.I)

# 台词密度门的诊断文案（skills/novel-script 的 dialogue-density 门）：
#   「第 1 集台词只有 116 字，下限 171 字」
_DIALOGUE_SHORT_RE = re.compile(
    r'第\s*(\d+)\s*集台词只有\s*(\d+)\s*字，下限\s*(\d+)\s*字')


_ACTION_EMBEDDED_SPEECH_RE = re.compile(
    r'(低声|高声|大声|小声|沉声|冷声|厉声|哑声|颤声|怒声|失声|'
    r'淡淡|冷冷|平淡|沙哑|缓缓|慢慢|忽然|突然|冷笑|苦笑|大笑|笑着|'
    r'惊呼|质问|回应|喃喃|嘟囔|嘀咕|怒吼|低吼|尖叫|惨叫|自言自语|'
    r'说|道|喊|叫|问|答|念|哼|骂|斥|吼|劝|嚷|叹|开口|出言|接话|'
    r'发声|张口|张嘴|吐出|抛出|声音|嗓音|语气)'
    r'[^：:。！？]{0,6}[：:]\s*\S{2,}'
)


def _episode_seconds(cfg=None, outline=None):
    """单集时长（秒）—— 全链路唯一口径；任何调用点都不许再自己 ×60。

    优先级（秒优先、旧分钟字段兜底）：
      1. cfg["default_episode_seconds"]   新建任务页填的秒数（唯一真相源）
      2. outline.params.secondsPerEpisode 上传/沿用大纲自带的秒数
      3. outline.params.minutesPerEpisode skills 传统字段，秒化
      4. outline["minutesPerEpisode"]     极老格式（根级）
      5. cfg["default_duration"]          旧任务 / 旧 config.json 的分钟数
      6. 120                              默认 2 分钟
    ⚠ 大纲时长字段在 `params` 里，不在根级。旧代码只读根级导致这一路恒回退到 cfg。
    """
    cfg = cfg or {}
    outline = outline or {}
    p = outline.get("params") or {}
    candidates = (
        (cfg.get("default_episode_seconds"), 1),
        (p.get("secondsPerEpisode"), 1),
        (p.get("minutesPerEpisode"), 60),
        (outline.get("minutesPerEpisode"), 60),
        (cfg.get("default_duration"), 60),
    )
    for v, mul in candidates:
        if v in (None, "", 0):
            continue
        try:
            n = int(round(float(v) * mul))
        except (TypeError, ValueError):
            continue
        if n > 0:
            return n
    return 120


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
            out = _call_agnes_text(prompt, cfg, spec, max_tokens=4096) or ""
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
    digest = _digest_chapters(chapters, cfg, spec or _llm_spec())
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
    content = _llm_chat(prompt, cfg, spec, max_tokens=8192, temperature=0.5)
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
            content = _llm_chat(prompt, cfg, spec, max_tokens=8192, temperature=0.6)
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

    spec = spec or _llm_spec()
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
            content = _llm_chat(prompt, cfg, spec, max_tokens=_budget)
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
    _conc = llm_concurrency(cfg)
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
                content = _llm_chat(_attempt_prompt, cfg, spec, max_tokens=max_tokens)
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
    _res = parallel_map(_target_numbers, _gen_one, _conc, should_stop=should_stop)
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
        _rescue = parallel_map(_still_bad,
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


def _r1(n):
    """复刻 novel-script.mjs 的 r1()：四舍五入到 0.1（JS 的 Math.round 远离 0 取整，
    Python 内置 round 是银行家舍入，这里用 floor(x*10+0.5) 对齐 JS 行为）。"""
    try:
        x = float(n)
    except (TypeError, ValueError):
        return 0.0
    return math.floor(x * 10 + 0.5) / 10.0


def _dur_params(script):
    """复刻 novel-script.mjs 的 paramsOf()：剧本里显式给的 params 优先，否则用代码默认。
    返回 (charsPerSecond, actionSeconds, tolerance)。"""
    p = (script or {}).get("params") or {}

    def _num(key, dflt):
        v = p.get(key)
        try:
            return float(v)
        except (TypeError, ValueError):
            return dflt

    return _num("charsPerSecond", SCRIPT_CPS), _num("actionSeconds", SCRIPT_ACTION_SEC), \
        _num("tolerance", SCRIPT_TOL)


def _episode_est(ep, cps=SCRIPT_CPS, asec=SCRIPT_ACTION_SEC):
    """复刻 novel-script.mjs 的 computeStats() 集估时——逐场 r1 后汇总再 r1，
    与「每集时长」质量门的判定口径逐位对齐。

    口径（照抄 JS）：
      · 台词拍：非空白字符数 ÷ charsPerSecond（标点算停顿，也在字符数里）
      · 动作拍：固定 actionSeconds
      · 一个拍若同时有 line 和 action，只计台词（JS 的 if/else if）
    护栏（裁剪下限 / 补拍上限）必须用同一口径算，否则会在门上翻车。
    """
    dlg = act = 0.0
    for sc in (ep or {}).get("scenes") or []:
        s_d = s_a = 0.0
        for b in sc.get("flow") or []:
            if not isinstance(b, dict):
                continue
            if isinstance(b.get("line"), str):
                s_d += len(re.sub(r"\s+", "", b["line"])) / (cps or SCRIPT_CPS)
            elif isinstance(b.get("action"), str):
                s_a += asec
        dlg += _r1(s_d)
        act += _r1(s_a)
    return _r1(dlg + act)


def _over_by(est, hi):
    """实际超出的秒数（未超返回 0.0）。"""
    if hi is None:
        return 0.0
    d = est - hi
    return d if d > _DUR_EPS else 0.0


def _episode_band(ep, script=None, tol=None):
    """返回 (est, lo, hi)：本集估时与目标时长 ±容差 区间。targetSeconds 缺失时 lo/hi 为 None。"""
    cps, asec, t = _dur_params(script)
    if tol is not None:
        t = float(tol)
    est = _episode_est(ep, cps, asec)
    target = (ep or {}).get("targetSeconds")
    try:
        target = float(target)
    except (TypeError, ValueError):
        target = 0
    if target <= 0:
        return est, None, None
    return est, target * (1 - t), target * (1 + t)


def _script_validate(script_file, skills_dir, outline_file=None, art_file=None):
    """跑 novel-script validate，返回 (ok, 合并后的输出文本)。不走 run()，避免污染 steps。
    outline_file / art_file 存在时追加 --outline / --art，启用角色引用、爽点认领、场景光照道具对账。"""
    import subprocess
    cmd = ["node", str(skills_dir / "novel-script" / "scripts" / "novel-script.mjs"), "validate", str(script_file)]
    if outline_file and Path(outline_file).exists():
        cmd += ["--outline", str(outline_file)]
    if art_file and Path(art_file).exists():
        cmd += ["--art", str(art_file)]
    try:
        r = run_checked(_current_job_id(), cmd, timeout=120, cwd=str(PROJECT_ROOT))
        return r.returncode == 0, ((r.stdout or "") + "\n" + (r.stderr or ""))
    except Exception as e:
        return False, str(e)


def _parse_dialogue_short(text):
    """从 validate 输出里解析「第 N 集台词只有 X 字，下限 Y 字」——台词密度门的缺口。"""
    out = []
    for m in _DIALOGUE_SHORT_RE.finditer(text or ""):
        try:
            out.append({"ep": int(m.group(1)), "chars": int(m.group(2)), "min": int(m.group(3))})
        except (TypeError, ValueError):
            continue
    return out


def _parse_shortfall(text):
    """从 validate 输出里解析「第 N 集欠 X 秒（估 Es / 目标 Ts）」。"""
    out = []
    for m in _SHORTFALL_RE.finditer(text or ""):
        try:
            out.append({"ep": int(m.group(1)), "short": float(m.group(2)),
                        "est": float(m.group(3)), "target": int(m.group(4))})
        except (TypeError, ValueError):
            continue
    return out


def _parse_overrun(text):
    """从 validate 输出里解析「第 N 集超 X 秒（估 Es / 目标 Ts）」。"""
    out = []
    for m in _OVERRUN_RE.finditer(text or ""):
        try:
            out.append({"ep": int(m.group(1)), "over": float(m.group(2)),
                        "est": float(m.group(3)), "target": int(m.group(4))})
        except (TypeError, ValueError):
            continue
    return out


def _match_scene_by_idx(scenes, sid, sidx=None):
    """在单集 scenes 列表里定位目标 scene，支持同集重复 sceneId 时按场次序号精确命中。

    sid: sceneId（必填）；sidx: 场次序号(sceneIndex，1-based，可选)。
    - 提供且能匹配 sceneIndex → 精确命中该场次（修复「只命中首场景」隐患）；
    - 否则回退到第一个匹配 sceneId 的场景（旧行为），保证下游不整乱。
    脚本 scenes 本身可能没持久化 sceneIndex，按列表位置 1-based 派生。
    """
    sid = str(sid or "").strip()
    if not sid:
        return None
    best = None
    for i, s in enumerate(scenes, 1):
        if str(s.get("sceneId", "")).strip() != sid:
            continue
        if sidx is not None and int(s.get("sceneIndex", i)) == int(sidx):
            return s
        if best is None:
            best = s
    return best


def _with_scene_index(script):
    """返回给 LLM 看的副本：给每个 scene 补上 1-based sceneIndex，便于模型在重复 sceneId 时
    用 sceneIndex 精确指向某一场次（原始 script.json 不持久化 sceneIndex，这里只用于 prompt）。"""
    import copy
    sc = copy.deepcopy(script)
    for ep in sc.get("episodes") or []:
        for i, s in enumerate(ep.get("scenes") or [], 1):
            s["sceneIndex"] = i
    return sc


def _trim_script_agnes(script_file, problems, cfg, spec):
    """⑤剧本超时长时，让 LLM 挑出可以删掉的动作节拍（按节拍下标删，保留结尾悬念与钩子）。"""
    if not spec:
        return False, "未配置可用的对话模型（LLM）"
    try:
        script = json.loads(Path(script_file).read_text(encoding="utf-8"))
    except Exception as e:
        return False, f"读取 script.json 失败: {e}"

    # 逐集算配额（旧 bug：用 max(over) 对多集一刀切 → 模型按最大那集的数全局乱删，
    # 实测 86 拍全砸在别的集、没命中最省事的超标集）。现在每集自己算、只列超标集。
    # 模型一般只删掉要求的 6~7 成，故按 1.5 倍向上取整多要一点，少删下一轮再删。
    #
    # ⚠️ 下限护栏（2026-11-17 修）：原来「多要 1.5 倍」没有下限约束，模型照单删满就会
    # 把本集直接删到目标区间之下。实测第 1 集 est=211.8s / 超上限 73.8s → 配额
    # round(73.8/2.5*1.5)+1 = 45 拍 = 112.5s → 删满即 99.3s，跌破下限 102s，
    # 反而从「超 73.8 秒」变成「欠 2.7 秒」，而 fix-gates 只删不补 → 死锁卡在门上。
    # 现在配额上限再压一道：最多删 floor((est - lo) / actionSeconds) 拍，删完必在区间内。
    quota = {}
    need_lines = []
    for p in problems:
        ep_no = int(p['ep'])
        # 至少删 1 拍：只超 0.8 秒时 round(0.8/2.5*1.5)+1 会算出 0 拍，
        # 结果这一集整轮都不进裁剪 → 报「没有可删的节拍」（实测第 4 轮第 9 集）。
        # 一拍动作 ≈ 2.5 秒，删 1 拍就能把这点超标抹平（合并后复检会兜住删过头的情形）。
        ask = max(1, int(round(float(p['over']) / 2.5 * 1.5)) + 1)
        tgt_ep = next((e for e in (script.get("episodes") or []) if int(e.get("ep", -1)) == ep_no), None)
        k = ask
        if tgt_ep is not None:
            est_now, lo_now, _hi_now = _episode_band(tgt_ep, script)
            if lo_now is not None:
                max_by_lo = int((est_now - lo_now) / 2.5)  # floor：删到这个数仍不低于下限
                if max_by_lo <= 0:
                    # 删 1 拍就会跌破下限 → 这一集本轮不让模型碰（配额 0 = 不列给它），
                    # 留给下面的 fix-gates（它删到 ≤上限就停，且每删一拍全门复检，天然安全）。
                    # 宁可留着「超」也别删成「欠」——超了还能再删，欠了 fix-gates 按红线不修。
                    continue
                k = min(ask, max_by_lo)
        quota[ep_no] = k
        need_lines.append(
            f"- 第 {p['ep']} 集：现估 {p['est']} 秒 / 目标 {p['target']} 秒，超上限 {p['over']} 秒 → **本集最多删 {k} 拍**（只删这一集，别动其它集）")
    need = "\n".join(need_lines)
    total_cap = sum(quota.values())

    # 只给超标集的场次清单——达标集/欠时集一律不列，从源头杜绝删错集。
    index_lines = []
    for ep in script.get("episodes") or []:
        ep_no = int(ep.get("ep", -1))
        if ep_no not in quota:
            continue
        for si, sc in enumerate(ep.get("scenes") or []):
            flow = sc.get("flow") or []
            sidx = si + 1
            index_lines.append(
                f"第 {ep_no} 集 场次序号{sidx}({sc.get('sceneId')})：共 {len(flow)} 拍，下标 0~{max(0, len(flow) - 1)} —— "
                + " / ".join((b.get("action") or b.get("line") or "")[:14] for b in flow)[:400])
    index_txt = "\n".join(index_lines)

    prompt = f"""你写的短剧剧本有 {len(quota)} 集写太长了，需要各删一小部分动作节拍。

超出情况（**逐集独立，删够本集就停**）：
{need}

估时口径：动作节拍约 {SCRIPT_ACTION_SEC} 秒/拍，台词约 {SCRIPT_CPS} 字/秒（每字约 {1 / SCRIPT_CPS:.2f} 秒）。
全剧合计最多删 {total_cap} 拍；每集上限见上，宁可少删也不要删过头——少删下一轮再补，多删会掉进「欠时长」要另行补拍。

下面是**仅超标集**的「场次 → 节拍下标」清单（没列出来的集达标或偏短，一个字都不许删）：
{index_txt}

只输出要**删除**的节拍，严格 JSON，不要 Markdown 围栏、不要解释。结构：
```json
{{
    "remove": [
    {{"ep": 1, "sceneIndex": 1, "sceneId": "S01", "beatIndex": [3, 5]}}
  ]
}}
```

硬规则：
1. **只处理上面列出的超标集；每集删除拍数 ≤ 该集「最多删 N 拍」；不删没列出的集**
2. beatIndex 用 **0 开始的数组下标**（第一拍是 0）
3. ep、sceneId、sceneIndex 照抄上面的清单（sceneIndex 是该场在集内的 1-based 序号，同集重复 sceneId 时用来区分不同场次），不要新造
4. 只删**动作**节拍（action），不要删台词节拍——台词是信息，动作重复才是冗余
5. 绝对不要删每一集的第一拍（钩子具象）、最后一集的最后一拍（悬念收尾），以及每场只删得剩下的那一个动作（每场至少一个动作）
6. 优先删同义反复的环境描写、重复的位置移动这一类没有信息增量的动作；带情绪反应（抬头/眼神/眼眶/皱眉）与关键道具动作的拍尽量留"""

    try:
        # 删拍 trim：只回「改动过的拍」（diff），实际 ~几百 token，不必用默认 16384 满档——
        # 满档会把网关候选池里 out_max<16384 的可用免费模型整批筛掉（P14/P6 预筛），降到 8192。
        content = _call_agnes_text(prompt, cfg, spec, max_tokens=8192)
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}: {e.read().decode('utf-8', errors='replace')[:300]}"
    except Exception as e:
        return False, str(e)[:300]

    rm = _loads_llm(content)
    items = rm.get("remove") if isinstance(rm, dict) else None
    if not isinstance(items, list) or not items:
        # 解析失败 / 返回格式不对 → **不直接放弃**，走下面的确定性回退：
        # 本地自己按「离钩子最远、离末拍最远」倒序挑可删的动作拍。
        # 以前这里直接 return False → 裁剪端整轮空转 → 报「没有可删的节拍」，
        # 超时长永远修不掉（实测第 2 轮裁剪 JSON 解析失败就卡死在那）。
        # 只记一条提示，最终成败由回退的结果决定。
        items = []
        _parse_note = ("裁剪 JSON 解析失败，已改用本地确定性回退挑选可删节拍"
                       if not isinstance(rm, dict)
                       else "裁剪返回为空或格式不对，已改用本地确定性回退")
    else:
        _parse_note = ""

    removed = 0
    removed_by_ep = {}
    # 删除前给每集留 flow 快照：合并后复检若发现本集被删到下限之下，要能原样回滚。
    snap = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            ep_no = int(item.get("ep"))
        except (TypeError, ValueError):
            continue
        # 只认超标集；没列出的集（达标/欠时）一律拒删——这是从源头防「删错集」的硬闸。
        if ep_no not in quota:
            continue
        if removed_by_ep.get(ep_no, 0) >= quota[ep_no]:
            continue  # 该集已删够本集上限，宁少勿多
        idxs = item.get("beatIndex")
        if not isinstance(idxs, list) or not idxs:
            continue
        tgt_ep = next((e for e in (script.get("episodes") or []) if int(e.get("ep", -1)) == ep_no), None)
        if tgt_ep is None:
            continue
        if ep_no not in snap:
            snap[ep_no] = [[json.loads(json.dumps(b)) for b in (sc.get("flow") or [])]
                           for sc in (tgt_ep.get("scenes") or [])]
        scenes = tgt_ep.get("scenes") or []
        sid = str(item.get("sceneId", "")).strip()
        sidx = item.get("sceneIndex")
        try:
            sidx = int(sidx)
        except (TypeError, ValueError):
            sidx = None
        tgt_scene = _match_scene_by_idx(scenes, sid, sidx)
        if tgt_scene is None:
            continue
        flow = tgt_scene.get("flow")
        if not isinstance(flow, list) or len(flow) <= 2:
            continue  # 太短，删了会伤结构
        is_last_scene = tgt_scene is scenes[-1]
        # hookBeat [场(1-based), 拍(1-based)]：钩子认领拍不删，免得钩子漂移/索引错位。
        hb = tgt_ep.get("hookBeat") if isinstance(tgt_ep.get("hookBeat"), list) else None
        hook_scene_1based = hb[0] if hb and len(hb) >= 2 else None
        hook_beat_0based = (hb[1] - 1) if hb and len(hb) >= 2 else None
        scene_1based = scenes.index(tgt_scene) + 1
        # 每场至少保留 1 个动作拍 + 总拍数 > 1（has-action 门）
        action_n = sum(1 for b in flow if isinstance(b.get("action"), str) and not isinstance(b.get("line"), str))
        room = max(0, quota[ep_no] - removed_by_ep.get(ep_no, 0))
        drop = set()
        for i in idxs:
            try:
                i = int(i)
            except (TypeError, ValueError):
                continue
            if len(drop) >= room:
                break  # 该集本轮配额已满
            if i < 0 or i >= len(flow):
                continue
            if i == 0:
                continue                      # 第一拍是钩子具象，不删
            if is_last_scene and i == len(flow) - 1:
                continue                      # 最后一拍是悬念收尾，不删
            if scene_1based == hook_scene_1based and i == hook_beat_0based:
                continue                      # 钩子认领拍，不删
            # 只删动作拍，且删后该场仍留 ≥1 个动作
            b = flow[i]
            if not (isinstance(b.get("action"), str) and not isinstance(b.get("line"), str)):
                continue
            if action_n - len(drop) < 1:
                continue
            drop.add(i)
        if not drop:
            # ── 确定性回退（2026-11-17 新增）────────────────────────
            # 模型给的下标可能全落在保护位（首拍/末拍/钩子拍/台词拍），
            # 或模型压根没给这一集 → 直接放弃的话，超时长就永远修不掉
            #（实测第 4 轮：第 9 集只超 0.8 秒，模型给的下标全被保护位过滤，
            #   裁剪端报「没有可删的节拍」，最后靠 fix-gates 硬删才收尾）。
            # 这里本地自己挑：按「离钩子最远、离末拍最远」倒序找可删的动作拍，
            # 只删动作拍、跳过所有保护位，且删后该场仍留 ≥1 个动作拍。
            # ⚠️ 只在本集模型一拍拍都没删掉时才补，且数量受本集配额约束——
            #    否则模型只给了 3 拍、我们又补删 5 拍，会把本集删过头。
            if ep_no in removed_by_ep:
                continue                  # 模型已对本集动过手 → 不补删
            for j in range(len(flow) - 1, 0, -1):
                if len(drop) >= room:
                    break
                if j == len(flow) - 1 and is_last_scene:
                    continue          # 末拍是悬念收尾
                if scene_1based == hook_scene_1based and j == hook_beat_0based:
                    continue          # 钩子认领拍
                bb = flow[j]
                if not (isinstance(bb.get("action"), str) and not isinstance(bb.get("line"), str)):
                    continue          # 只删纯动作拍
                if action_n - len(drop) < 1:
                    continue
                drop.add(j)
            if not drop:
                continue
        tgt_scene["flow"] = [b for i, b in enumerate(flow) if i not in drop]
        removed += len(drop)
        removed_by_ep[ep_no] = removed_by_ep.get(ep_no, 0) + len(drop)

    # ── 集级回退（2026-11-17 新增）────────────────────────────────
    # 模型可能压根没提某个超标集（只列了别的集、或返回的 ep 不在配额里）。
    # 那些集本地自己找可删拍：跨所有场按「离末拍最远、离钩子最远」倒序挑，
    # 跳过全部保护位（首拍/末拍/钩子拍/台词拍），只删纯动作拍。
    # ⚠️ 只在模型对该集「一拍拍都没删」时才补（removed_by_ep 里没有它）。
    #    模型已经删过的集不再补删——否则模型给 3 拍、我们又补 5 拍，会删过头。
    for ep_no, quota_k in quota.items():
        if ep_no in removed_by_ep:
            continue                      # 模型已对本集动过手 → 不补删
        if removed_by_ep.get(ep_no, 0) >= quota_k:
            continue
        tgt_ep = next((e for e in (script.get("episodes") or []) if int(e.get("ep", -1)) == ep_no), None)
        if tgt_ep is None:
            continue
        scenes = tgt_ep.get("scenes") or []
        hb = tgt_ep.get("hookBeat") if isinstance(tgt_ep.get("hookBeat"), list) else None
        hook_scene_1based = hb[0] if hb and len(hb) >= 2 else None
        hook_beat_0based = (hb[1] - 1) if hb and len(hb) >= 2 else None
        room = max(0, quota_k - removed_by_ep.get(ep_no, 0))
        if room <= 0:
            continue
        if ep_no not in snap:
            snap[ep_no] = [[json.loads(json.dumps(b)) for b in (sc.get("flow") or [])]
                           for sc in scenes]
        for si in range(len(scenes) - 1, -1, -1):
            if removed_by_ep.get(ep_no, 0) >= quota_k:
                break
            sc = scenes[si]
            flow = sc.get("flow")
            if not isinstance(flow, list) or len(flow) <= 2:
                continue
            is_last_scene = sc is scenes[-1]
            scene_1based = si + 1
            action_n = sum(1 for b in flow if isinstance(b.get("action"), str) and not isinstance(b.get("line"), str))
            drop = set()
            for j in range(len(flow) - 1, 0, -1):
                if len(drop) >= room:
                    break
                if j == len(flow) - 1 and is_last_scene:
                    continue
                if scene_1based == hook_scene_1based and j == hook_beat_0based:
                    continue
                bb = flow[j]
                if not (isinstance(bb.get("action"), str) and not isinstance(bb.get("line"), str)):
                    continue
                if action_n - len(drop) < 1:
                    continue
                drop.add(j)
            if not drop:
                continue
            sc["flow"] = [b for i, b in enumerate(flow) if i not in drop]
            removed += len(drop)
            removed_by_ep[ep_no] = removed_by_ep.get(ep_no, 0) + len(drop)

    if not removed:
        return False, ("没有可删的节拍（下标对不上／不在超标集／都在保护位或超本集上限）"
                       + ("；" + _parse_note if _parse_note else ""))

    # ── 合并后复检（2026-11-17 新增护栏）────────────────────────────
    # 配额只是「请求模型删多少」，模型实际删多少、删哪些场，全不可控。
    # 这里用与时长门同一口径的估时逐集复检：若某集被删到目标区间之下（est < lo），
    # 说明这集删过头了 → 原样回滚该集的删除（别的集保留成果），
    # 宁可让它继续「超」也不能变成「欠」——超了下一轮还能再删，欠了 fix-gates 救不回来。
    rolled_back = []
    for ep_no, snap_flows in snap.items():
        tgt_ep = next((e for e in (script.get("episodes") or []) if int(e.get("ep", -1)) == ep_no), None)
        if tgt_ep is None:
            continue
        est_after, lo_after, _hi_after = _episode_band(tgt_ep, script)
        if lo_after is None or est_after >= lo_after - _DUR_EPS:
            continue
        # 回滚：把该集各场 flow 还原成删除前的快照
        for sc, flow_snap in zip(tgt_ep.get("scenes") or [], snap_flows):
            sc["flow"] = flow_snap
        est_back, _lo, _hi = _episode_band(tgt_ep, script)
        rolled_back.append(f"第 {ep_no} 集（删后仅 {est_after}s，跌破下限 {round(lo_after, 1)}s → 回滚，估时回到 {est_back}s）")

    _sync_scene_characters(script)
    Path(script_file).write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    _note = ("；" + _parse_note) if _parse_note else ""
    if rolled_back:
        return True, f"删除 {removed} 个节拍；{'；'.join(rolled_back)}{_note}"
    return True, f"删除 {removed} 个节拍{_note}"


def _slim_script_agnes(script_file, problems, cfg, spec):
    """④ 台词型超时长的修复端：请 LLM 把超标集的台词**写短**（不删拍、不换说话人）。

    由来（2026-11-25）：时长门 ±15% 的修复链原先只有两只手——裁剪端删动作拍、fix-gates
    也只删动作拍（红线：不确定性删台词）。于是「话太多」的集必然卡死：实测第 2 集 30 句
    台词、动作拍被删到每场只剩 1 拍，仍超 1.8 秒（105.3s / 上限 103.5s），fix-gates 只能报
    「确定性不删台词、不放宽目标，交回 LLM 精简台词或重切」——而那一环从来没实现过。
    这里补上：**语义压缩交给 LLM，数值判定与回滚留在本地**。

    本地只认五条，任何一条不满足就整集回滚或跳过该句（宁可继续「超」也不许弄坏剧本）：
      · 拍数不变（不删台词拍）、说话人不变（不许换人来说）
      · 新台词必须是原台词的**删字版**（字符子序列）——只能删字，不许换词、改序、另写一句
        （实测模型会把「你翻旧账做什么？」改成「衡念根非自然枯死…」，内容直接漂移）
      · 必须真的变短，且不得砍到原长的 40% 以下（防止把一句台词掏空）
      · 每句 ≤ maxLineChars（默认 35 字）
      · 改完复算 est 必须 ≥ 下限 lo（压过头变「欠」比「超」更难救）
    返回 (是否改动, 说明)。
    """
    if not spec:
        return False, "未配置可用的对话模型（LLM）"
    try:
        script = json.loads(Path(script_file).read_text(encoding="utf-8"))
    except Exception as e:
        return False, f"读取 script.json 失败: {e}"

    cps, _asec, _tol = _dur_params(script)
    cps = cps or SCRIPT_CPS
    try:
        max_line = int((script.get("params") or {}).get("maxLineChars") or 35)
    except (TypeError, ValueError):
        max_line = 35

    # 逐集算「至少要压掉多少字」：need = 超出秒数 × SCRIPT_CPS 字/秒，再留 20% 余量
    #（模型一般只压到要求的七成，实测裁剪端也是这个规律）。
    plan = []
    for p in problems or []:
        try:
            ep_no = int(p.get("ep"))
        except (TypeError, ValueError):
            continue
        tgt_ep = next((e for e in (script.get("episodes") or [])
                       if int(e.get("ep", -1)) == ep_no), None)
        if tgt_ep is None:
            continue
        est_now, _lo_now, hi_now = _episode_band(tgt_ep, script)
        if not _over_by(est_now, hi_now):
            continue                    # 前面几步可能已经压回带内（含「超 0 秒」的浮点噪声）
        need = int(math.ceil(_over_by(est_now, hi_now) * cps * 1.2))
        rows, chars = [], 0
        for si, sc in enumerate(tgt_ep.get("scenes") or [], 1):
            for bi, b in enumerate(sc.get("flow") or []):
                ln = b.get("line")
                if not (isinstance(ln, str) and ln.strip()):
                    continue
                n = len(re.sub(r"\s+", "", ln))
                if n <= 0:
                    continue
                chars += n
                rows.append(f"  场{si}({sc.get('sceneId')}) 拍{bi} [{b.get('speaker')}] {n}字：{ln}")
        if not rows or chars <= need:
            continue                    # 无台词可压 / 压光也回不到带内 → 交回 fix-gates 与告警
        plan.append({"ep": ep_no, "est": est_now, "hi": hi_now,
                     "need": need, "chars": chars, "rows": rows})
    if not plan:
        return False, "没有可精简的台词（已达标或无台词可压）"

    need_txt = "\n".join(
        f"- 第 {x['ep']} 集：现估 {x['est']} 秒 / 上限 {x['hi']} 秒 → "
        f"**本集台词至少压掉 {x['need']} 字**（现有 {x['chars']} 字，压到 {x['chars'] - x['need']} 字以内）"
        for x in plan)
    lines_txt = "\n\n".join(f"第 {x['ep']} 集台词清单：\n" + "\n".join(x["rows"]) for x in plan)

    prompt = f"""你写的短剧剧本有 {len(plan)} 集总时长超上限，而这些集的动作节拍已经删到不能再删了
（每场只剩 1 个动作拍）。超时的原因是**台词本身太长**，需要你把台词改短。

{need_txt}

估时口径：台词约 {SCRIPT_CPS} 字/秒（每 1 秒 ≈ {SCRIPT_CPS} 字）；动作拍 {SCRIPT_ACTION_SEC} 秒/拍。

下面是**仅超标集**的台词清单（"拍 N" 是该场 flow 的 0 起下标，照抄别改）：
{lines_txt}

只输出**改短后的台词**，严格 JSON，不要 Markdown 围栏、不要解释。结构：
```json
{{
  "slim": [
    {{"ep": 2, "sceneIndex": 1, "beat": 3, "line": "改短后的那句话"}}
  ]
}}
```

硬规则：
1. **只改台词文字，不许删台词拍、不许合并两拍、不许新加拍**——拍数与顺序必须原样保持
2. speaker 不变：新台词必须还是原来那个角色说的话，别改成别人说
3. 每句 ≤ {max_line} 字
4. **只能删字**：新台词必须是原台词的「删字版」——按原顺序保留下来的字，不许换同义词、
   不许改语序、不许重新组织句子、不许另写一句意思相近的话（本地会逐字校验，对不上就丢弃该句）
5. 只压字数不删信息：钩子、悬念、威胁、关键设定、爽点、反转的台词必须留
   （压法是削掉语气词、重复修饰、客套铺垫，不是把关键句删掉）
6. 删完还得是通顺完整的一句话：不许删掉主语／谓语的核心词。反面例子：
   「念力外泄，坏我宗大统」删成「外泄，坏我宗大统」是断头句，一律不收；
   该删的是「你可想清楚了」里的「可」「了」这类可有可无的字
7. 一句最多删到原来的四成——别把台词掏空成半句话
8. 只处理上面列出的集；没列出的集一个字都不许动
9. 只返回**改动过**的拍，没改的不必列"""

    try:
        # 台词精修 slim：只回「改动过的台词」（diff），实际 ~几百 token，不必用默认 16384 满档——
        # 满档会把网关候选池里 out_max<16384 的可用免费模型整批筛掉（P14/P6 预筛），降到 8192。
        content = _call_agnes_text(prompt, cfg, spec, max_tokens=8192)
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}: {e.read().decode('utf-8', errors='replace')[:300]}"
    except Exception as e:
        return False, str(e)[:300]

    obj = _loads_llm(content)
    items = obj.get("slim") if isinstance(obj, dict) else None
    if not isinstance(items, list) or not items:
        return False, "精简台词返回为空或格式不对（未改动）"

    plan_eps = {x["ep"] for x in plan}

    def _pick_scene(scenes, sid, sidx):
        """优先按场次序号命中（prompt 里给的就是「场N」），再退回 sceneId 匹配。"""
        try:
            si = int(sidx)
            if 1 <= si <= len(scenes):
                return scenes[si - 1]
        except (TypeError, ValueError):
            pass
        return _match_scene_by_idx(scenes, sid, sidx)

    def _is_del_only(new, old):
        """new 是否只是 old 的「删字版」：new 必须是 old 的字符子序列（顺序不变、不换字）。"""
        i = 0
        for ch in old:
            if i < len(new) and ch == new[i]:
                i += 1
        return i == len(new)

    snap = {}          # ep → [(scene, beat_idx, 原 line)]，回滚用
    changed = {}       # ep → 改了几句
    skipped = []
    for it in items:
        if not isinstance(it, dict):
            continue
        try:
            ep_no = int(it.get("ep"))
            beat_i = int(it.get("beat"))
        except (TypeError, ValueError):
            continue
        if ep_no not in plan_eps:
            continue                    # 只认被列出的集
        new_line = it.get("line")
        if not (isinstance(new_line, str) and new_line.strip()):
            continue
        new_line = new_line.strip()
        if len(re.sub(r"\s+", "", new_line)) > max_line:
            skipped.append(f"第{ep_no}集拍{beat_i}超{max_line}字")
            continue
        tgt_ep = next((e for e in (script.get("episodes") or [])
                       if int(e.get("ep", -1)) == ep_no), None)
        if tgt_ep is None:
            continue
        scenes = tgt_ep.get("scenes") or []
        tgt_scene = _pick_scene(scenes, it.get("sceneId"), it.get("sceneIndex"))
        if tgt_scene is None:
            continue
        flow = tgt_scene.get("flow") or []
        if beat_i < 0 or beat_i >= len(flow) or not isinstance(flow[beat_i], dict):
            continue
        beat = flow[beat_i]
        old = beat.get("line")
        if not (isinstance(old, str) and old.strip()):
            skipped.append(f"第{ep_no}集拍{beat_i}不是台词拍")
            continue
        if not isinstance(beat.get("speaker"), str) or not beat.get("speaker"):
            skipped.append(f"第{ep_no}集拍{beat_i}缺 speaker")
            continue
        if new_line == old.strip():
            continue
        # ── 内容保真三连（这一步是本修复端的安全底线）────────────────
        # 模型只说「压短」时经常顺手改写：实测把「你翻旧账做什么？」换成
        # 「衡念根非自然枯死，是人抽干了核心灵脉。」——字数还变多了，内容全变。
        # 所以只接受「原台词的删字版」：字符顺序不变、只少不多，且不许掏空。
        _old_c = re.sub(r"\s+", "", old)
        _new_c = re.sub(r"\s+", "", new_line)
        if len(_new_c) >= len(_old_c):
            skipped.append(f"第{ep_no}集拍{beat_i}没变短")
            continue
        if len(_new_c) < max(2, int(math.ceil(len(_old_c) * 0.4))):
            skipped.append(f"第{ep_no}集拍{beat_i}砍太狠（{len(_old_c)}→{len(_new_c)}字）")
            continue
        if not _is_del_only(_new_c, _old_c):
            skipped.append(f"第{ep_no}集拍{beat_i}不是删字版（内容被改写）")
            continue
        # 断头句防护：原句句首 3 字至少留 1 个在新句前 6 字里。
        # 反面实例（实测）：「念力外泄，坏我宗大统」被压成「外泄，坏我宗大统」——
        # 主语被啃掉，读起来是残句；而「你可以理解为」→「可以理解为」应放行。
        if not any(ch in _new_c[:6] for ch in _old_c[:3]):
            skipped.append(f"第{ep_no}集拍{beat_i}删掉了句首（断头句）")
            continue
        # 句末语气不许改：原句以 。！？… 收尾的，新句必须用同一个标点收尾。
        # 实测模型会把「就这样？宗主就这么轻易放了我？」压成陈述句，问句语气全丢。
        if _old_c and _old_c[-1] in "。！？…" and (not _new_c or _new_c[-1] != _old_c[-1]):
            skipped.append(f"第{ep_no}集拍{beat_i}丢了句末标点（语气被改）")
            continue
        snap.setdefault(ep_no, []).append((tgt_scene, beat_i, old))
        beat["line"] = new_line
        changed[ep_no] = changed.get(ep_no, 0) + 1

    if not any(changed.values()):
        extra = f"（{'；'.join(skipped[:3])}）" if skipped else ""
        return False, "精简台词未产生有效改动" + extra

    # ── 合并后复检（与裁剪端同构的护栏）──────────────────────────────
    # 模型可能压得比要求狠得多，把本集直接压到下限之下 → 整集回滚该集的改动。
    # 「欠时长」比「超时长」更难救：fix-gates 按红线只删不补。
    rb_eps = set()
    rolled_back = []
    for ep_no, edits in snap.items():
        tgt_ep = next((e for e in (script.get("episodes") or [])
                       if int(e.get("ep", -1)) == ep_no), None)
        if tgt_ep is None:
            continue
        est_after, lo_after, _hi2 = _episode_band(tgt_ep, script)
        if lo_after is not None and est_after < lo_after - _DUR_EPS:
            for scene, bi, old in edits:
                scene["flow"][bi]["line"] = old
            est_back = _episode_band(tgt_ep, script)[0]
            rb_eps.add(ep_no)
            rolled_back.append(f"第 {ep_no} 集（压后仅 {est_after}s，跌破下限 "
                               f"{round(lo_after, 1)}s → 回滚，估时回到 {est_back}s）")

    kept = {e: n for e, n in changed.items() if e not in rb_eps}
    if not kept:
        return False, ("精简台词压过头，已整集回滚，未改动"
                       + ("；" + "；".join(rolled_back) if rolled_back else ""))

    try:
        _sync_scene_characters(script)
    except Exception:
        pass
    Path(script_file).write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")

    still = []
    for ep_no in kept:
        tgt_ep = next((e for e in (script.get("episodes") or [])
                       if int(e.get("ep", -1)) == ep_no), None)
        if tgt_ep is None:
            continue
        est2, _lo2, hi2 = _episode_band(tgt_ep, script)
        if _over_by(est2, hi2) > 0:
            still.append(f"第 {ep_no} 集仍超 {round(_over_by(est2, hi2), 1)} 秒（{est2}s）")

    parts = [f"精简 {sum(kept.values())} 句台词（{len(kept)} 集）"]
    if rolled_back:
        parts.append("；".join(rolled_back))
    if still:
        parts.append("未完全修复：" + "；".join(still))
    return True, "；".join(parts)


def _split_mixed_beats(script):
    """把「动作 + 台词」同拍拆成两拍（schema：action 与 line 二选一）。

    模型偶尔把画面动作和人物台词塞进同一拍（{"action": ..., "speaker": ..., "line": ...}）。
    下游只认「动作拍」或「台词拍」两种节拍，同拍会同时触发：
      · validate 报「有节拍既不是动作也不是台词」；
      · 估时算不准（动作拍按 2.5s 定额，台词按字数 ÷ SCRIPT_CPS，混在一拍里无法拆算）。
    确定性修法：动作拍在前、台词拍紧随其后（台词紧贴触发它的动作，语义不变）。
    返回拆开的拍数。"""
    split = 0
    for ep in script.get("episodes") or []:
        hb = ep.get("hookBeat")
        hb_scene = hb[0] if isinstance(hb, list) and len(hb) == 2 and isinstance(hb[0], int) else None
        hb_beat = hb[1] if isinstance(hb, list) and len(hb) == 2 and isinstance(hb[1], int) else None
        for sc_idx, sc in enumerate(ep.get("scenes") or []):
            flow = sc.get("flow")
            if not isinstance(flow, list):
                continue
            new_flow = []
            scene_split_before = 0   # 本场在钩子拍之前新增了几拍（钩子拍号要顺延）
            for beat in flow:
                if not isinstance(beat, dict):
                    new_flow.append(beat)
                    continue
                act = beat.get("action")
                ln = beat.get("line")
                if isinstance(act, str) and act.strip() and isinstance(ln, str) and ln.strip():
                    ab = {k: v for k, v in beat.items() if k not in ("line", "speaker")}
                    lb = {"speaker": beat.get("speaker"), "line": ln}
                    if beat.get("delivery"):
                        lb["delivery"] = beat.get("delivery")
                    new_flow.append(ab)
                    new_flow.append(lb)
                    split += 1
                    if hb_scene == sc_idx + 1 and hb_beat is not None \
                            and len(new_flow) - 2 < hb_beat <= len(new_flow) - 1:
                        # 钩子认领的正是这一拍 → 它现在占两拍，钩子拍号 +1
                        scene_split_before += 1
                    continue
                new_flow.append(beat)
            if len(new_flow) != len(flow):
                sc["flow"] = new_flow
                if hb_scene == sc_idx + 1 and hb_beat is not None and scene_split_before:
                    ep["hookBeat"] = [hb_scene, hb_beat + scene_split_before]
                    hb_beat += scene_split_before
    return split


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


def _sync_scene_characters(script, outline_file=None, cast_file=None):
    """把 speaker + 动作文本里出现的角色 ID 一并补进所在场次的 characters 名单。

    模型（尤其是补拍时）常给某场写了台词却没把角色加进 characters，
    会触发「说话人在本场人物里」这条质量门。这个是确定性问题，本地对齐即可。

    扩展点（2026-11-25）：原来只扫 speaker 字段，但 LLM 写动作时会自然提到
    角色名（如「玄衡叟居高临下」），这类名字没进 scene.characters 会触发
    flow-cast 门（动作文里的角色名必须属于本场人物）。用 outline/cast 的
    name→id 映射扫 action/line/delivery，把漏掉的 ID 补进场记，源头根治。

    ⚠️ 名字扫描**只在显式传 outline_file/cast_file 时启用**，生产链路一律不传
    （2026-11-28 实测）：它是裸子串匹配，没有句位判定、没有媒体语境豁免，还会扫
    line/delivery（台词里提到的人不代表在场）。在 run-1795759960-e4fe72ca 上跑会
    多补 13 个不在场角色（「报出林玥公寓地址」「你们问周成」「沈玉的口述笔录」…），
    生图就会把这些人画进本不该出现的镜头。flow-cast 的权威判定与修复端是
    `skills/novel-script/scripts/novel-script.mjs` 的 flow-cast / fix-flow-cast
    （句位 + 媒体语境 + 粘连 + 本集 characterIds 四重判定），不要在这里双写。
    返回补齐的数量。"""
    # 构建 name→id 映射（outline 优先、cast 兜底）
    name_to_id = {}
    try:
        if outline_file and Path(outline_file).exists():
            for c in json.loads(Path(outline_file).read_text(encoding="utf-8")).get("characters") or []:
                cid, nm = str(c.get("id","")), (c.get("name") or "").strip()
                if cid and nm:
                    name_to_id[nm] = cid
                for alias in (c.get("aliases") or []) or []:
                    alias_s = str(alias).strip()
                    if alias_s and alias_s not in name_to_id:
                        name_to_id[alias_s] = cid
    except Exception:
        pass
    try:
        if cast_file and Path(cast_file).exists():
            for c in json.loads(Path(cast_file).read_text(encoding="utf-8")).get("characters") or []:
                cid, nm = str(c.get("id","")), (c.get("name") or "").strip()
                if cid and nm and nm not in name_to_id:
                    name_to_id[nm] = cid
                for alias in (c.get("aliases") or []) or []:
                    alias_s = str(alias).strip()
                    if alias_s and alias_s not in name_to_id:
                        name_to_id[alias_s] = cid
    except Exception:
        pass
    # 按名称长度降序排，避免短名前缀截断长名（如"平安"不能误匹配"王平安"）
    sorted_names = sorted(name_to_id.keys(), key=len, reverse=True)
    fixed = 0
    for ep in script.get("episodes") or []:
        for sc in ep.get("scenes") or []:
            flow = sc.get("flow")
            if not isinstance(flow, list):
                continue
            chars = sc.get("characters")
            if not isinstance(chars, list):
                chars = []
            have = {str(c).strip() for c in chars}
            missing = []
            for beat in flow:
                if not isinstance(beat, dict):
                    continue
                sp = str(beat.get("speaker", "")).strip()
                if sp and sp not in have:
                    have.add(sp)
                    missing.append(sp)
                # 新增：扫正文字段，用 name→id 映射把漏掉的 ID 也补进场记
                if sorted_names:
                    for field in ("action", "line", "delivery"):
                        t = str(beat.get(field) or "")
                        for nm in sorted_names:
                            if nm in t:
                                cid = name_to_id[nm]
                                if cid and cid not in have:
                                    have.add(cid)
                                    missing.append(cid)
            if missing:
                sc["characters"] = chars + missing
                fixed += len(missing)
    return fixed


def _fix_script_gates(script, outline_file=None, art_file=None):
    """把能通过规则判断、不需要再问 LLM 的质量门问题本地修掉（确定性跨文件对账）。

    覆盖 ⑤剧本校验 的全部可自愈项：
    - 说话人不在本场人物里 → 补齐（_sync_scene_characters）
    - 缺 hookBeat 认领 → 兜底 [1, 1]
    - 钩子开场偏晚（本集内拍序超出 hookWindow）→ 把 hookBeat 认领拨回本集早拍，满足冷开场节奏门
    - 大纲爽点逐集认领 → 剧本每集 beatsClaimed 自动并入大纲要求的爽点类型
    - 角色引用对账大纲 → 场景人物与说话人只保留大纲登记过的角色；未登记者从人物名单移除、
      其台词改标画外音 VO（避免「说话人在本场」与「角色引用对账」互相打架）
    - 场景/光照/道具对账美术 → 剧本用到的光照状态补登进美术设定；未登记道具从场景引用移除
    返回修复说明列表。"""
    msgs = []
    # 只做「说话人 → 本场人物」同步，**不传 outline_file**（2026-11-28 实测结论）：
    # 传了会启用 _sync_scene_characters 里的名字子串扫描，而它没有句位/媒体语境判定，
    # 会在 run-1795759960-e4fe72ca 上多补 13 个「只在台词里被提到、人不在场」的角色
    # （林玥/苏晓/周成/沈玉…），把不存在的角色塞进本场人物 → 生图会把不在场的人画进镜头。
    # 「本集角色漏登记进本场」这件事交给 skills/novel-script 的 fix-flow-cast（⑤剧本
    # 步骤里已单独调用一次，含句位判定 + 媒体语境豁免 + 粘连判定），单一实现不双写。
    n = _sync_scene_characters(script)
    if n:
        msgs.append(f"补齐 {n} 处「说话人不在本场人物里」")
    # action+line 同拍 → 拆成「动作拍 + 台词拍」两拍（schema 要求二选一）
    n = _split_mixed_beats(script)
    if n:
        msgs.append(f"拆开 {n} 处「动作与台词同拍」")
    # 单场超 20 拍 → 拆成多个同 sceneId 的连续场次（2026-11-28）。纯结构归一：
    # 总拍数不变、估时零变化，所以放在任何阶段跑都安全；放在补动作拍之前，让新拆出
    # 的每一段也能被 ensure_scene_action 照顾到。
    _sp = 0
    for _ep in (script.get("episodes") or []):
        try:
            _hs, _hbi = int(_ep["hookBeat"][0]) - 1, int(_ep["hookBeat"][1]) - 1
            _hb_before = _ep["scenes"][_hs]["flow"][_hbi]
        except Exception:
            _hb_before = None
        _n_split = split_oversize_scenes(_ep)
        if _n_split:
            _sp += _n_split
            if _hb_before is not None:
                remap_hook_beat(_ep, _hb_before)
    if _sp:
        msgs.append(f"把单场堆拍过多的 {_sp} 场拆成多机位场次")
    # 注意：「把人物对白用冒号夹进 action」这类**整集结构错误**不在这里修——
    # 说话人归属是语义问题，本地确定性拆分会安错人（见 _episode_structure_problem）。
    # 根治放在生成阶段：④ 每集生成后做结构体检，不合格直接带纠偏提示词重生成。
    # 纯对白场补动作拍（has-action 门修复端）：校验前 / 各中间步骤后都要跑——
    # fix-lines、裁剪、补拍、fix-gates 都可能把某场唯一的动作拍删掉，
    # 只在生成阶段（_clean_episode）补一次不够，最终脚本仍会红。
    _na = 0
    for _ep in (script.get("episodes") or []):
        for _sc in (_ep.get("scenes") or []):
            _fl = _sc.get("flow")
            if isinstance(_fl, list) and _fl:
                _before = len(_fl)
                ensure_scene_action(_fl)
                if len(_fl) > _before:
                    _na += 1
    if _na:
        msgs.append(f"给 {_na} 个纯对白场补了动作拍")
    # 大纲 / 美术设定（用于跨文件对账，缺失则跳过相应项）
    outline = None
    art = None
    try:
        if outline_file and Path(outline_file).exists():
            outline = json.loads(Path(outline_file).read_text(encoding="utf-8"))
    except Exception:
        outline = None
    try:
        if art_file and Path(art_file).exists():
            art = json.loads(Path(art_file).read_text(encoding="utf-8"))
    except Exception:
        art = None

    episodes = script.get("episodes") or []

    # 大纲爽点逐集认领：剧本每集认领大纲要求的爽点类型
    if outline:
        due_by_ep = {}
        for b in (outline.get("beats") or []):
            epn = b.get("episode")
            t = b.get("type")
            if epn is not None and t:
                due_by_ep.setdefault(int(epn), set()).add(t)
        for ep in episodes:
            due = due_by_ep.get(int(ep.get("ep") or 0), set())
            claimed = set(ep.get("beatsClaimed") or [])
            miss = due - claimed
            if miss:
                ep["beatsClaimed"] = sorted(claimed | miss)
                msgs.append(f"第 {ep.get('ep')} 集补爽点认领：{sorted(miss)}")

    # 角色引用对账大纲
    if outline:
        cast_ids = {c.get("id") for c in (outline.get("characters") or []) if c.get("id")}
        # 角色 id → 名字：判断「中间是否换人」要用（动作描述里写的是名字不是 id）
        _names = {}
        for _c in (outline.get("characters") or []):
            if _c.get("id"):
                _names[_c["id"]] = (_c.get("name") or "")
        for ep in episodes:
            for sc in (ep.get("scenes") or []):
                chars = sc.get("characters") or []
                kept = [c for c in chars if c in cast_ids]
                if len(kept) != len(chars):
                    dropped = sorted(set(chars) - cast_ids)
                    sc["characters"] = kept
                    msgs.append(f"第 {ep.get('ep')} 集 {sc.get('sceneId')} 角色对账：移除未登记角色 {dropped}")
                # 说话人对账：
                # ① 非登记角色 → 画外音 VO（原有行为）
                # ② **speaker 缺失 / null**（模型漏填）→ 确定性补，不让台词悬空：
                #    同场上一句有说话人的台词拍（且中间没出现别的角色名）→ 按它推定；
                #    本场只有一个角色 → 该角色；都推不出 → 画外音 VO（不猜具体是谁）。
                #    实测《门没锁》第 3 集（坏 JSON 抢救产物）有 2 拍 `{"speaker": null, "line": …}`
                #    → validate 报「有台词缺 speaker」+「null 不在本场人物里」。
                _flow = sc.get("flow") or []
                _prev_sp = None
                _prev_i = -1
                for _bi, b in enumerate(_flow):
                    if not isinstance(b, dict):
                        continue
                    sp = b.get("speaker")
                    if sp and sp not in cast_ids and sp != "VO":
                        b["speaker"] = "VO"
                        msgs.append(f"第 {ep.get('ep')} 集 {sc.get('sceneId')} 说话人「{sp}」非登记角色→画外音")
                        sp = "VO"
                    _is_line = isinstance(b.get("line"), str) and bool(b.get("line", "").strip())
                    if not sp and _is_line:
                        cand = None
                        how = ""
                        if _prev_sp:
                            blocked = False
                            for _k in range(_prev_i + 1, _bi):
                                _a = str((_flow[_k] or {}).get("action") or "")
                                for _cid, _nm in _names.items():
                                    if _cid == _prev_sp or not _nm or len(_nm) < 2:
                                        continue
                                    if _nm in _a:
                                        blocked = True
                                        break
                                if blocked:
                                    break
                            if not blocked:
                                cand = _prev_sp
                                how = "按上一句台词的说话人推定"
                        if not cand:
                            _sc_chars = [x for x in (sc.get("characters") or []) if x in cast_ids]
                            if len(_sc_chars) == 1:
                                cand = _sc_chars[0]
                                how = "场景唯一角色"
                        if not cand:
                            cand = "VO"
                            how = "认不出说话人→画外音"
                        b["speaker"] = cand
                        sp = cand
                        msgs.append(f"第 {ep.get('ep')} 集 {sc.get('sceneId')} 台词缺说话人→{cand}（{how}）")
                    if sp and _is_line:
                        _prev_sp = sp
                        _prev_i = _bi

    # 场景/光照/道具对账美术
    if art:
        scene_map = {s.get("id"): s for s in (art.get("scenes") or [])}
        prop_ids = {p.get("id") for p in (art.get("props") or []) if p.get("id")}
        art_dirty = False
        for ep in episodes:
            for sc in (ep.get("scenes") or []):
                ref = scene_map.get(sc.get("sceneId"))
                if not ref:
                    continue
                lit = sc.get("lighting")
                if isinstance(lit, str) and lit:
                    existing = {l.get("state") for l in (ref.get("lighting") or [])}
                    if lit not in existing:
                        ref.setdefault("lighting", []).append({
                            "state": lit,
                            "prompt": f"Lighting state '{lit}' auto-registered from script usage; keep the scene's established mood and color grade",
                        })
                        art_dirty = True
                        msgs.append(f"第 {ep.get('ep')} 集 {sc.get('sceneId')} 光照「{lit}」登记进美术设定")
                props = sc.get("props") or []
                for pid in props:
                    if not pid or pid in prop_ids:
                        continue
                    # 剧本引用了但美术设定没登记的道具：自动补登进 art.json（而非移除引用），
                    # 让 ④ 美术填充步能拿到骨架、④b 出图能生成。与光照对账同逻辑（双向对齐）。
                    art.setdefault("props", []).append({
                        "id": pid, "name": pid, "summary": "",
                        "scale": "", "anchors": [], "states": [],
                        "relatedScenes": [sc.get("sceneId")], "carriedBy": [],
                        "image": {"prompt": "", "negativePrompt": "", "sheet": "", "tags": []},
                        "usage": {"episodes": [ep.get("ep")], "beats": []},
                    })
                    prop_ids.add(pid)
                    art_dirty = True
                    msgs.append(f"第 {ep.get('ep')} 集 {sc.get('sceneId')} 道具对账：补登未登记道具 {pid} 到美术设定（待③填充提示词）")
        if art_dirty:
            try:
                Path(art_file).write_text(json.dumps(art, ensure_ascii=False, indent=2), encoding="utf-8")
                msgs.append("美术设定已补登光照状态 / 未登记道具")
            except Exception:
                pass

    # hookBeat：兜底 + 冷开场节奏（本集内拍序超出窗口则拨回早拍）
    for ep in episodes:
        hb = ep.get("hookBeat")
        scenes = ep.get("scenes") or []
        beat_count = len(scenes[0].get("flow") or []) if scenes else 0
        valid = (isinstance(hb, list) and len(hb) == 2
                 and isinstance(hb[0], int) and isinstance(hb[1], int)
                 and 1 <= hb[0] <= len(scenes))
        if valid:
            scene = scenes[hb[0] - 1]
            valid = 1 <= hb[1] <= len(scene.get("flow") or [])
        if not valid and beat_count:
            ep["hookBeat"] = [1, 1]
            msgs.append(f"第 {ep.get('ep')} 集补 hookBeat 认领")
            continue
        # 已认领但落点偏晚（本集内拍序 > hookWindow）：拨回本集早拍以满足冷开场门
        if valid:
            hook_window = int((script.get("params") or {}).get("hookWindow", 3) or 3)
            pos = hb[1]
            for i in range(hb[0] - 1):
                pos += len(scenes[i].get("flow") or [])
            if pos > hook_window:
                ep["hookBeat"] = [1, 1]
                msgs.append(f"第 {ep.get('ep')} 集钩子开场偏晚（第 {pos} 拍），hookBeat 认领拨回本集早拍")
    return msgs


def _extend_script_agnes(script_file, problems, cfg, spec):
    """⑤剧本时长不够时，把实测欠的秒数喂回 LLM，让它在保留原节拍的前提下追加动作节拍。

    让模型按 (ep, sceneId, sceneIndex) 追加 flow 项，由本函数做本地合并——避免整份剧本重生成导致内容丢失。
    """
    if not spec:
        return False, "未配置可用的对话模型（LLM）"
    try:
        script = json.loads(Path(script_file).read_text(encoding="utf-8"))
    except Exception as e:
        return False, f"读取 script.json 失败: {e}"

    # ── 每集补拍上限（2026-11-17 新增护栏）──────────────────────────
    # 原来只在提示词里给「大概补几拍」的软建议，没有任何上限，也没有合并后复检。
    # 实测第 6 集欠 29.5 秒（该补约 12 拍），模型一口气补了 75 拍 → est 从 72.5s
    # 涨到 258.6s，从「欠 29.5 秒」变成「超 120.6 秒」，把问题越修越大。
    # 现在：①按「补到目标区间上限为止」算出每集硬上限，写进提示词；
    #      ②合并后用同一口径复检，越界的集整集回滚补拍。
    caps = {}
    cap_lines = []
    for p in problems:
        ep_no = int(p['ep'])
        tgt_ep = next((e for e in (script.get("episodes") or []) if int(e.get("ep", -1)) == ep_no), None)
        cap = max(1, int(round(float(p['short']) / 2.5)) + 2)
        if tgt_ep is not None:
            est_now, _lo_now, hi_now = _episode_band(tgt_ep, script)
            if hi_now is not None:
                cap_by_hi = int((hi_now - est_now) / 2.5)  # floor：补到这个数仍不超上限
                if cap_by_hi <= 0:
                    # 补 1 拍就会超上限 → 本轮不让模型碰这一集（宁可留着「欠」，
                    # 下一轮闭环还会再来；补过头变成「超」比欠更难收场）。
                    continue
                cap = min(cap, cap_by_hi)
        caps[ep_no] = cap
        cap_lines.append(f"- 第 {p['ep']} 集最多补 {cap} 拍（补到目标区间上限为止，不许超）")

    need = "\n".join(
        f"- 第 {p['ep']} 集：现在估 {p['est']} 秒 / 目标 {p['target']} 秒，还欠 {p['short']} 秒"
        for p in problems)
    script_json = json.dumps(_with_scene_index(script), ensure_ascii=False, indent=2)

    prompt = f"""你写的短剧剧本有几集时长不够，需要在**不改动已有节拍**的前提下补足。

不足情况：
{need}

**每集补拍上限（硬上限，超了会被系统丢弃整集补拍）**：
{chr(10).join(cap_lines)}

估时口径：动作节拍约 {SCRIPT_ACTION_SEC} 秒/拍，台词约 {SCRIPT_CPS} 字/秒（即每字约 {1 / SCRIPT_CPS:.2f} 秒）。
据此把上面欠的秒数换算成要补的节拍数（一般补 {int(round(max(p['short'] for p in problems) / 2.5)) + 2} 拍左右起步，
但**不得超过上面列出的每集上限**——补超了本集就从「欠时长」变成「超时长」，比现在更糟）。

下面是当前剧本原文（请照里面的 sceneId 追加，保持人物位置与剧情连贯）：
{script_json}

只输出要**追加**的部分，严格 JSON，不要 Markdown 围栏、不要解释。结构：
```json
{{
  "add": [
    {{
      "ep": 1,
      "sceneIndex": 1,
      "sceneId": "S01",
      "flow": [
        {{"action": "叙述体画面描述，一拍一件事，只写画面里发生的事，不写人物说的话"}},
        {{"speaker": "C01", "line": "台词本体，单句≤35字", "delivery": "表演提示（可省略）"}}
      ]
    }}
  ]
}}
```

硬规则：
1. ep、sceneId、sceneIndex 必须与上面剧本里的完全一致（照抄；sceneIndex 是该场在集内的 1-based 序号，同集重复 sceneId 时用于区分不同场次），不要新造 sceneId
2. 追加的节拍接在该 sceneId 原有 flow 的后面，剧情要顺着往下走，不许复述已有内容
3. flow 项只能有两种：动作项 {{"action": "..."}} 或台词项 {{"speaker": "...", "line": "...", "delivery": "..."}}
4. 每集最后一拍若还是原剧本的收尾，就让它继续保留——不要给结局收尾之后再补内容
5. speaker 必须是原文里出现过的角色 id（C01 格式）；line 单句 ≤35 字
6. 连续对白不要超过四句，中间一定要穿插动作节拍
7. **人物说的每一句话都必须单独写成台词拍**；action 里绝不许出现「：/引号/开口/吐出几个字」等任何方式夹带的人物对白（那会让台词在下游整句丢失）。画面里写着的字属于画内文字，可留在 action"""

    try:
        content = _llm_chat(prompt, cfg, spec, max_tokens=16384)
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}: {e.read().decode('utf-8', errors='replace')[:300]}"
    except Exception as e:
        return False, str(e)[:300]

    add = _loads_llm(content)
    if not isinstance(add, dict):
        return False, f"补拍 JSON 解析失败（原文前120字符: {str(content)[:120]}）"

    items = add.get("add") if isinstance(add, dict) else None
    if not isinstance(items, list) or not items:
        return False, "补拍返回为空或格式不对"

    # 本地合并：按 ep + sceneId 追加 flow，找不到场景就挂到该集最后一个场景
    eps = script.get("episodes") or []
    added = 0
    dropped = 0          # 被判定为「复述已有节拍」而丢弃的补拍数（写进步骤日志便于追溯）
    # 补拍前记下每集各场的 flow 长度：合并后若某集补过头（est > 上限）要整集回滚。
    snap_len = {}
    # 每集已追加的拍数：模型给的拍数不受提示词上限约束（实测欠 2.7 秒被补 10 拍），
    # 这里按 caps 的硬上限截断——上限必须是硬的，不能只是提示词里的一句建议。
    added_by_ep = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            ep_no = int(item.get("ep"))
        except (TypeError, ValueError):
            continue
        flow = item.get("flow")
        if not isinstance(flow, list) or not flow:
            continue
        tgt_ep = next((e for e in eps if int(e.get("ep", -1)) == ep_no), None)
        if tgt_ep is None:
            continue
        scenes = tgt_ep.get("scenes") or []
        if not scenes:
            continue
        cap_ep = caps.get(ep_no)
        if cap_ep is not None:
            room = cap_ep - added_by_ep.get(ep_no, 0)
            if room <= 0:
                continue          # 本集补拍额度用尽，超出的部分直接丢弃
            if len(flow) > room:
                flow = flow[:room]
        sid = str(item.get("sceneId", "")).strip()
        sidx = item.get("sceneIndex")
        try:
            sidx = int(sidx)
        except (TypeError, ValueError):
            sidx = None
        tgt_scene = _match_scene_by_idx(scenes, sid, sidx) or scenes[-1]
        tgt_scene.setdefault("flow", [])
        if not isinstance(tgt_scene["flow"], list):
            tgt_scene["flow"] = []
        if ep_no not in snap_len:
            snap_len[ep_no] = {}
        # 补拍端最爱「复述式注水」：把原剧本的动作原文抄回来，再配一句一个词的台词
        # （EP2/EP10 实测「陆沉快步走到档案架前…／位置。」）。这种拍不推进剧情，
        # 却把估时算够了 → 合并前按指纹丢掉与已有节拍重复的、以及本批自己重复的。
        kept, dup_dropped = merge_new_beats(tgt_scene["flow"], flow)
        dropped += dup_dropped
        if not kept:
            continue
        flow = kept
        tgt_scene["flow"].extend(flow)
        # 只记长度即可回滚：extend 只在末尾追加，截断到原长度就是原样。
        snap_len[ep_no][id(tgt_scene)] = len(tgt_scene["flow"]) - len(flow)
        added_by_ep[ep_no] = added_by_ep.get(ep_no, 0) + len(flow)
        added += len(flow)

    if not added:
        return False, "补拍内容没能合并进剧本（ep / sceneId 对不上 / 超出每集补拍上限）"

    # ── 合并后复检（2026-11-17 新增护栏）────────────────────────────
    # 模型补的量完全不可控（实测欠 29.5 秒被补到超 120.6 秒）。这里用与时长门
    # 同一口径逐集复检：补完后若 est > 目标上限 → 本集补拍整集回滚（截回原长度），
    # 宁可留着「欠时长」也不能变成「超时长」——欠了下一轮还能再补，超了要重切。
    rolled_back = []
    for ep_no, scene_map in snap_len.items():
        tgt_ep = next((e for e in eps if int(e.get("ep", -1)) == ep_no), None)
        if tgt_ep is None:
            continue
        est_after, _lo_after, hi_after = _episode_band(tgt_ep, script)
        if hi_after is None or est_after <= hi_after:
            continue
        for sc in tgt_ep.get("scenes") or []:
            keep = scene_map.get(id(sc))
            if keep is not None and isinstance(sc.get("flow"), list):
                sc["flow"] = sc["flow"][:keep]
        est_back, _lo2, _hi2 = _episode_band(tgt_ep, script)
        rolled_back.append(f"第 {ep_no} 集（补后达 {est_after}s，超上限 {round(hi_after, 1)}s → 回滚，估时回到 {est_back}s）")

    # 补拍的台词可能来自本场次 characters 名单里没有的角色，顺手对齐，避免触发「说话人不在本场」质量门
    _sync_scene_characters(script)

    Path(script_file).write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    _dup_note = f"（丢弃 {dropped} 拍复述已有内容）" if dropped else ""
    if rolled_back:
        return True, f"追加 {added} 个节拍{_dup_note}；{'；'.join(rolled_back)}"
    return True, f"追加 {added} 个节拍{_dup_note}"


def _redensify_script_agnes(script_file, problems, cfg, spec):
    """⑤剧本「有画面没信息」时，按实测缺口把台词补进去（只加台词拍，不动动作拍）。

    与 _extend_script_agnes 的区别：那个补的是动作（治「时长欠」），这个补的是台词
    （治「密度低」）。动作已经占掉半集的集，再加动作只会让画面更满、信息更少——
    实测老片就是这么走到「26 拍动作 + 44 字台词」的，最后成片像没有声音的幻灯片。

    problems: [{"ep": "1", "chars": 116, "min": 171}]
    """
    if not spec:
        return False, "未配置可用的对话模型（LLM）"
    try:
        script = json.loads(Path(script_file).read_text(encoding="utf-8"))
    except Exception as e:
        return False, f"读取 script.json 失败: {e}"

    eps = script.get("episodes") or []
    caps = {}
    need_lines = []
    for p in problems:
        try:
            ep_no = int(p["ep"])
            short = int(p["min"]) - int(p["chars"])
        except (KeyError, TypeError, ValueError):
            continue
        if short <= 0:
            continue
        want = int(short * 1.2) + 10     # 缺口 + 20% 余量：模型很少刚好写够
        caps[ep_no] = want
        need_lines.append(
            f"- 第 {ep_no} 集：现在 {p['chars']} 字，至少要 {p['min']} 字，还差 {short} 字（补约 {want} 字）")
    if not need_lines:
        return False, "台词缺口为 0，无需补台词"

    # 只把要补的集喂进去，避免模型顺手改别的集
    slim = {"episodes": [e for e in eps if int(e.get("ep", -1)) in caps]}
    script_json = json.dumps(_with_scene_index(slim), ensure_ascii=False, indent=2)

    prompt = f"""你写的短剧剧本有「画面太多、台词太少」的问题，需要在**不改动已有动作拍**的前提下补台词。

缺口：
{chr(10).join(need_lines)}

这不是「时长不够」，而是**观众听到的信息太少**：这些集动作拍占了一半时长，人物却没说过几句
完整的话，成片看起来像没有声音的幻灯片。

估时口径：台词 {SCRIPT_CPS} 字/秒，动作 {SCRIPT_ACTION_SEC} 秒/拍。补进去的台词若让本集超出
目标时长上限，系统会整段丢弃这一集的所有插入。

下面是相关集的剧本原文（sceneIndex 是该场在集内的 1-based 序号；flow 是节拍序列，**拍位从 1 数起**）：
{script_json}

只输出要**插入的台词**，严格 JSON，不要 Markdown 围栏、不要解释。结构：
{{
  "insert": [
    {{
      "ep": 1,
      "sceneIndex": 1,
      "sceneId": "S01",
      "afterIndex": 3,
      "lines": [
        {{"speaker": "C01", "line": "台词本体，单句≤35字", "delivery": "表演提示（可省略）"}}
      ]
    }}
  ]
}}

硬规则：
1. ep / sceneId / sceneIndex 必须照抄原文；afterIndex 指向该场 flow 里已有的一拍（1 起），
   台词会插在它后面
2. 只写台词，不要写 action；也不要重复原文已有的句子
3. speaker 必须是原文里出现过的角色 id（C01 格式）
4. 单句 ≤35 字；一段连续对白不超过四句，超出了就换一个 afterIndex 接着写
5. 台词要推进冲突、交代信息或翻转情绪；不要写「你来了」「小心」这类没有信息量的寒暄
6. 台词必须**顺着前后画面**说得通：插在 afterIndex 之后，就要接得住那一拍的动作
"""

    try:
        content = _llm_chat(prompt, cfg, spec, max_tokens=8192)
    except urllib.error.HTTPError as e:
        return False, f"HTTP {e.code}: {e.read().decode('utf-8', errors='replace')[:300]}"
    except Exception as e:
        return False, str(e)[:300]

    data = _loads_llm(content)
    items = data.get("insert") if isinstance(data, dict) else None
    if not isinstance(items, list) or not items:
        return False, f"补台词 JSON 解析失败或为空（原文前120字符: {str(content)[:120]}）"

    def _ch(line):
        return len(re.sub(r"\s+", "", str(line)))

    snap_len = {}          # ep_no -> {id(scene): 插入前 flow 长度}，回滚用
    by_scene = {}          # (ep_no, id(scene)) -> [(pos, [beat, ...])]
    scene_idx = {}         # (ep_no, id(scene)) -> scene 对象
    used = {}              # ep_no -> 已插入字数
    dropped_long = 0

    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            ep_no = int(item.get("ep"))
        except (TypeError, ValueError):
            continue
        tgt_ep = next((e for e in eps if int(e.get("ep", -1)) == ep_no), None)
        if tgt_ep is None:
            continue
        scenes = tgt_ep.get("scenes") or []
        if not scenes:
            continue
        sid = str(item.get("sceneId", "")).strip()
        try:
            sidx = int(item.get("sceneIndex"))
        except (TypeError, ValueError):
            sidx = None
        tgt_scene = _match_scene_by_idx(scenes, sid, sidx)
        if tgt_scene is None:
            continue
        flow = tgt_scene.get("flow")
        if not isinstance(flow, list) or not flow:
            continue
        key = (ep_no, id(tgt_scene))
        if ep_no not in snap_len:
            snap_len[ep_no] = {}
        snap_len[ep_no][id(tgt_scene)] = len(flow)
        scene_idx[key] = tgt_scene
        by_scene.setdefault(key, [])

        try:
            pos = int(item.get("afterIndex"))
        except (TypeError, ValueError):
            pos = len(flow)
        pos = max(0, min(pos, len(flow)))     # 越界夹到首尾，不因为一个坏下标丢掉整批

        budget = caps.get(ep_no, 0) - used.get(ep_no, 0)
        beats = []
        for ln in (item.get("lines") or []):
            if not isinstance(ln, dict):
                continue
            text = str(ln.get("line") or "").strip()
            speaker = str(ln.get("speaker") or "").strip()
            if not text or not speaker:
                continue
            n = _ch(text)
            if n > 35:                        # 超长句进不了台词拍，也不截断（截断会改语义）
                dropped_long += 1
                continue
            if budget <= 0:
                break
            if n > budget:
                continue
            beat = {"speaker": speaker, "line": text}
            if ln.get("delivery"):
                beat["delivery"] = str(ln["delivery"])[:40]
            beats.append(beat)
            budget -= n
            used[ep_no] = used.get(ep_no, 0) + n
        if beats:
            by_scene[key].append((pos, beats))

    # 同场多个插入点：从后往前插，前面的 afterIndex 才不会因为长度变化而漂移
    added = 0
    for key, groups in by_scene.items():
        if not groups:
            continue
        scene = scene_idx[key]
        flow = scene["flow"]
        for pos, beats in sorted(groups, key=lambda g: -g[0]):
            flow[pos:pos] = beats
            added += len(beats)

    if not added:
        why = f"（丢弃 {dropped_long} 句超 35 字）" if dropped_long else ""
        return False, f"补台词没能合并进剧本（场景/拍位对不上，或没有合法台词）{why}"

    # ── 合并后复检：补台词不能把本集顶出目标上限 ──
    # 与补拍同一套护栏：宁可留着「台词偏少」，也不能把「密度不够」修成「超时长」。
    rolled_back = []
    for ep_no, scene_map in snap_len.items():
        tgt_ep = next((e for e in eps if int(e.get("ep", -1)) == ep_no), None)
        if tgt_ep is None:
            continue
        est_after, _lo_after, hi_after = _episode_band(tgt_ep, script)
        if hi_after is None or est_after <= hi_after:
            continue
        for sc in tgt_ep.get("scenes") or []:
            keep = scene_map.get(id(sc))
            if keep is not None and isinstance(sc.get("flow"), list):
                sc["flow"] = sc["flow"][:keep]
        est_back, _lo2, _hi2 = _episode_band(tgt_ep, script)
        rolled_back.append(f"第 {ep_no} 集（补后达 {est_after}s，超上限 {round(hi_after, 1)}s → 回滚，估时回到 {est_back}s）")

    # 补进来的台词可能来自本场 characters 名单里没有的角色，顺手对齐，避免触发说话人门
    _sync_scene_characters(script)

    Path(script_file).write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")
    _long_note = f"（丢弃 {dropped_long} 句超 35 字）" if dropped_long else ""
    if rolled_back:
        return True, f"补 {added} 句台词{_long_note}；{'；'.join(rolled_back)}"
    return True, f"补 {added} 句台词{_long_note}"


