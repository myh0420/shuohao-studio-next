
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


def _safe_name(s):
    """与 character-refs skill 的 safeName 完全等价（角色目录名归一化）。

    见 pipeline_steps._safe_name：⑥ 角色目录由 `new` 用 safeName(name) 建（把 · 等换成 -），
    磁盘路径须用归一化名，否则含特殊字符的角色会 ENOENT。群体角色 mob 子目录同理。
    """
    s = str(s).strip()
    s = re.sub(r'[\s/\\:*?"<>|·]+', '-', s)
    s = re.sub(r'^-+|-+$', '', s)
    return s or 'character'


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
       暴露，绝不静默吞掉。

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
        tier = str((c or {}).get("tier") or "").strip().lower()
        if tier in ("lead", "main", "主角"):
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

    # 截断过长原文
    text = novel_text[:60000]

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
  "episodes": [
    {{"ep": 1, "synopsis": "本集梗概", "hook": "钩子", "suspense": "悬念", "sceneIds": ["S01"], "characterIds": ["C01"], "propIds": ["P01"], "crowdPlan": "人群安排", "warnings": []}}
  ],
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
  ]
}}

要求：
- characters 的 tier 只能是 lead/support/functional 三档，lead ≤5人，support ≤10人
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
- 严格输出 JSON，不要任何前缀后缀

小说原文：
{text}"""

    last_err = "未知错误"
    # 重试：LLM 偶尔会返回截断或格式异常的响应，重试通常能拿到完整 JSON
    for attempt in range(3):
        try:
            # 10 集大纲固定 8192 必断在 beats（episodes 在 JSON 末位，轮不到）→ 按集数放大。
            content = _llm_chat(prompt, cfg, spec,
                                max_tokens=_outline_token_budget(episodes_n))
            if not isinstance(content, str):
                content = str(content or "")
            outline = _repair_json(content)
            # 形态校验必须在修门函数之前：episodes 缺失时 _drop_orphan_scenes 会把
            # 所有场景当空转删掉（对称：角色/道具同理），先修门等于先毁数据。
            _shape_err = _outline_gen_shape_error(outline, episodes_n) if outline is not None else None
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
                outline_file.parent.mkdir(parents=True, exist_ok=True)
                outline_file.write_text(json.dumps(outline, ensure_ascii=False, indent=2), encoding="utf-8")
                return True, None
        except Exception as e:
            last_err = str(e)
        sys.stderr.write(f"[outline-gen] 第 {attempt + 1} 次尝试失败: {last_err}\n")
    return False, last_err[:200]


# ── 纯对白场补动作拍（has-action 门的确定性修复端，2026-11-17 夜）────────
# 抢救器从坏 JSON 抠场次时可能抠出「全是台词零动作」的场（实测第 8 集 S05
# 咖啡杯对话 5 句台词无动作）→ validate 报「纯对白场是广播剧」。
# 只在该场门会红时触发（flow 非空且无任何动作拍），正常场一个字不动。
_VISUAL_DELIVERY_WORDS = ("盯着", "凝视", "望向", "后仰", "前倾", "逼近",
                          "皱眉", "抬头", "低头", "转身", "抬手", "侧身",
                          "看向", "看了一眼", "目光", "眼神")
# 注意：不能收裸「看」——「看不出波澜」「看情况」里的「看」不是视觉动作。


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


# ── 剧本节拍卫生：去重 / 拆场 ────────────────────────────────────────────
# 这两件事都是「模型不听话但可确定性收拾」的典型：提示词写了不许复述、单场别堆
# 20 拍以上，模型照样整段抄。放在代码里做，零 LLM、零副作用。

# 短台词不参与去重：同一场里「……」「嗯。」重复出现是沉默/应答的节奏，去掉会改戏。
_BEAT_DEDUP_MIN_LINE = 8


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


def _generate_script_agnes(outline_file, script_file, cfg, spec, should_stop=None):
    """用 LLM（模型配置里的「对话模型」）从 outline.json 生成完整剧本（填充 scenes/beats）。

    逐集生成（每集一次调用）。之前是一次性让模型吐全部集的 JSON，
    集数一多必然撞 max_tokens 被截断（实测 10 集时输出停在 `"ep`），整份剧本作废。
    现在按集循环：单集失败重试 3 次，仍失败只把那一集换成骨架，其余集照常产出。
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
    # 校验器估时方式：动作节拍约 2.5s/拍、台词约 4.5 字/秒；按 0.9 折算动作节拍下限，
    # 实测 0.75 算出来的下限偏小会欠时长（落在 ±15% 门之外），0.9 能进 102~138s 的通过区间。
    _min_beats = max(4, int(_target / 2.5 * 0.9))
    _max_beats = max(_min_beats + 2, int(_target / 2.5 * 1.1))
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
    total = len(ep_numbers)

    def _build_prompt(ep_no, eo):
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

可用 id 清单（只能用这些 id，不得自造）：
{catalog}

硬规则：
1. targetSeconds 必须是 {_target}（= 单集时长 {_target} 秒，来自大纲 secondsPerEpisode），不许写成别的值
2. 必须有 hook（开场钩子效果说明）和 cliff（结尾悬念说明）
3. 至少 1 个 scene，每个 scene 至少 1 个动作节拍
3b. 【本集时长预算 {_lo}~{_hi} 秒（目标 {_target} 秒 ±15%），必须落在这个区间】
    估时口径：动作拍 2.5 秒/拍；台词 4.5 字/秒（1 秒 ≈ 4.5 字）。
    动作拍与台词要**互相让路**，不许两样都写满。配比示例（都落在 90 秒上下）：
      · 动作 24 拍（60 秒） + 台词 135 字（30 秒）
      · 动作 18 拍（45 秒） + 台词 200 字（45 秒）   ← 对话/对峙戏按这个配
      · 动作 30 拍（75 秒） + 台词 60 字（13 秒）
    动作拍写满 20 多个、台词又写成一大段 → 必然超上限（实测 30 句台词 + 6 个动作拍就 105 秒，
    过不了时长门）。动作拍总数上限 {_max_beats} 拍；台词总字数上限 =（{_hi} − 动作拍数 × 2.5）× 4.5。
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
3e. 输出前自检（必须按口径算一遍）：动作拍数 × 2.5 + 台词总字数 ÷ 4.5 = 本集秒数。
    若 > {_hi}，先压台词（爽点、钩子、悬念不许删），再砍动作拍；若 < {_lo}，补动作拍。
    必须落在 {_lo}~{_hi} 之间，同时全集节拍（动作 + 台词）不少于 {_min_beats} 拍。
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
                #（动作拍 2.5s 与台词字数÷4.5 混在一拍里）。这里确定性拆成两拍：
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
        return ep_obj, last_err

    _log(f"[script-gen] 并发路数={_conc}，共 {total} 集")
    _res = parallel_map(ep_numbers, _gen_one, _conc, should_stop=should_stop)
    # 用户点「停止」：批间已停止提交新集，这里统一抛取消。已发出的 HTTP 请求
    # 无法中断，最多多跑当前这一批，不会像旧版那样继续把剩余集全部生成完。
    if should_stop and should_stop():
        raise _PipelineCancelled("用户取消（⑤剧本 LLM 填充中断）")

    episodes_out = []
    failed = []
    last_err = ""
    fail_reasons = []          # 每集失败的真实原因（原来只有一句「生成失败」，查不到为什么）
    _results = {}
    for ep_no, r in zip(ep_numbers, _res):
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
    _still_bad = [e for e in ep_numbers if not (_results.get(e) or (None, ""))[0]]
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

    for ep_no in ep_numbers:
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
        "params": skeleton.get("params") or {
            "charsPerSecond": 4.5, "actionSeconds": 2.5,
            "tolerance": 0.15, "maxLineChars": 35,
        },
        "episodes": episodes_out,
    }
    sf = Path(script_file) if not hasattr(script_file, 'write_text') else script_file
    sf.parent.mkdir(parents=True, exist_ok=True)
    sf.write_text(json.dumps(script, ensure_ascii=False, indent=2), encoding="utf-8")

    if failed and len(failed) == total:
        return False, f"全部 {total} 集 LLM 生成失败：{last_err}"
    if failed:
        # 带上每集的真实失败原因：原来只说「生成失败，已用骨架顶替」，
        # 事后完全查不到是超时、截断还是 JSON 不可用。
        return True, (f"第 {'、'.join(map(str, failed))} 集生成失败，已用骨架顶替"
                      f"（{'; '.join(fail_reasons)}）")
    return True, None


def _fill_source(f):
    """给 intake 的某个字段补上合法的 source。"""
    if not isinstance(f, dict):
        return
    if f.get("source") not in ("stated", "inferred", "default"):
        f["source"] = "inferred"




# ── outfit.details 的合法性修复（对齐 intakeProblems 的规则）──
_DETAIL_SLOTS = ("hair", "neck", "sleeve", "feet")
_DETAIL_PARTS = ("hair", "neck", "hands", "waist", "body", "feet")
_MAX_DETAILS = 8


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


# 结构化原文线索：大纲 characters[].from 常直接写「女主 / 男主」，这是最高优先级信号，
# 不该交给 LLM 猜（实测同一份 input.txt，旧 run 判 female、新 run 判 male，evidence 里
# 明明还写着「来源标注为女主」→ 性别错误一直传到 asset.json / 十视图 / 关键帧）。
_GENDER_FEMALE_WORDS = ("女主", "少女", "女子", "姑娘", "女性", "女弟子", "师妹", "小姐",
                        "公主", "皇后", "妃子", "母亲", "女儿", "姐姐", "妹妹", "她")
_GENDER_MALE_WORDS = ("男主", "少年", "男子", "男性", "男弟子", "师兄", "公子", "少爷",
                      "父亲", "儿子", "哥哥", "弟弟", "他")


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


VOICE_FIELDS = ("timbre", "pitch", "pace", "accent", "emotion", "prompt", "referenceHint")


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


_CN_DIGITS = {'零': 0, '〇': 0, '一': 1, '二': 2, '两': 2, '三': 3, '四': 4,
              '五': 5, '六': 6, '七': 7, '八': 8, '九': 9}


def _cn_age_to_int(text):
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


# ②角色档案的共享输出 schema + 硬性要求。批量时只写一次，K 个角色各自的
# 「角色/定位/弧/来源/性别锚」作为列表项分别注入，避免整段 schema 重复 K 遍。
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


def _fill_cast_persona(cast_file, outline_file, bible, cfg, spec, steps, notify=None,
                       should_stop=None, novel_text=None):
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


def _merge_lighting(incoming, existing):
    """把 LLM 新吐的 lighting 与已有 lighting 合并，按 state 去重、保留已有项。

    为什么必须合并而非直接覆盖：⑤ 剧本的 `_fix_script_gates` 会把「剧本用到但美术
    没登记」的中文光照 state 补登进 art.json；而 ④b′ 复修补的 refill 会再调一次
    `_fill_art_scenes`。若这里用 `sc['lighting'] = LLM 结果` 整体覆盖，补登的 state
    会被冲掉 → ⑧ 报告 `refs-scenes` 门重新变红（实战事故：run-8c1684cc 的 S01，
    补登 14 种被 refill 一次 LLM 覆盖剩 2 种）。

    规则：
    - 以 `state` 为键去重；字符串项用其自身、对象项用其 `state`。
    - incoming（LLM 新吐）在前、existing（已有/补登）在后，④a 首次填充时
      existing 为空 → 结果与旧逻辑逐字节一致（零扰动）。
    - 键冲突时保留 incoming（LLM 本轮重新表述的优先），但绝丢掉 existing 独有的项。
    """
    def _key(x):
        if isinstance(x, dict):
            return str(x.get("state") or "").strip()
        return str(x).strip()

    out, seen = [], set()
    for x in (incoming or []):
        k = _key(x)
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(x)
    for x in (existing or []):
        k = _key(x)
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(x)
    return out


def _dump_fill_fail(art_file, item_id, attempt, content, why=""):
    """④美术设定填充失败时把 LLM 原始响应落盘（art/fill-fail-<id>-attempt<N>.txt）。

    与大纲的 outline-gen-fail-attemptN 同一动机：报错只写一句 warn，无法判断
    是截断、半截 JSON 还是缺字段（run-f77009e1 的 S04 两次返回「有 summary 无
    image.prompt」的半截 JSON，事后想查字节级真因时原始响应已丢）。
    只写模型输出内容，不含任何 key/凭据。返回给步骤日志的提示文案。
    """
    try:
        _p = Path(art_file).parent / f"fill-fail-{item_id}-attempt{attempt}.txt"
        _p.write_text(str(content), encoding="utf-8")
        return f"；完整响应见 art/{_p.name}" + (f"（{why}）" if why else "")
    except Exception:
        return ""


# ── ④美术填充：题材分流的风格约束 + 占位资产识别 ──────────────────────────
# 2026-11-28 run-1795759960-e4fe72ca：都市悬疑的 S03 街边咖啡馆 / S05 嘉誉会客会议室
# 美术填充两次都失败（art/fill-fail-S03/S05-attempt*.txt 里模型直接写「要求自相矛盾：
# 都市现实题材却禁止现代建筑、必须用飞檐斗拱」），④a′ fix-gates 于是塞进
# 「Anchor 1/2/3」占位锚点 + 通用英文提示词；⑥站位按 anchors 认图只认出 3 件，
# items-read 门（4–20 件）必挂。两处都要治：提示词按题材分流，占位资产可重试。
_ART_SUMMARY_PLACEHOLDER = "（自动补登，待美术细化）"
_ART_PLACEHOLDER_ANCHOR_RE = re.compile(r"^Anchor\s*\d+$", re.I)
# novel-art.mjs fix-gates 的通用英文兜底提示词（不是模型写的场景设定）
_ART_FALLBACK_PROMPT_RE = re.compile(
    r"Chinese period drama environment design, architecture, interior set dressing "
    r"and materials consistent across views")
_PERIOD_GENRE_RE = re.compile(r"仙侠|古装|古风|武侠|修真|玄幻|古代|古言")


def _is_period_art(bible):
    """是否古装/仙侠题材。bible 自带 is_ancient_cn；老数据没有就从题材名兜底。"""
    if not isinstance(bible, dict):
        return False
    if "is_ancient_cn" in bible:
        return bool(bible.get("is_ancient_cn"))
    text = " ".join(str(bible.get(k) or "") for k in ("genre", "era", "noun_hint"))
    return bool(_PERIOD_GENRE_RE.search(text))


def _art_scene_is_placeholder(sc):
    """美术 fix-gates 塞的占位/半截资产：summary 占位、Anchor 1/2/3、通用兜底提示词。

    第三种形态是 LLM 先写出 summary/anchors 但 prompt 被 max_tokens 截断（S05 实测），
    只靠前两种会把它当「已填好」，下一轮 refill 直接跳过，永久留下通用提示词。
    """
    if not isinstance(sc, dict):
        return False
    if str(sc.get("summary") or "").strip() == _ART_SUMMARY_PLACEHOLDER:
        return True
    if _ART_FALLBACK_PROMPT_RE.search(str((sc.get("image") or {}).get("prompt") or "")):
        return True
    anchors = sc.get("anchors") or []
    if not isinstance(anchors, list) or not anchors:
        return False
    names = []
    for a in anchors:
        names.append(str((a.get("name") if isinstance(a, dict) else a) or "").strip())
    return all(_ART_PLACEHOLDER_ANCHOR_RE.match(n) for n in names)


def _art_style_rules(bible):
    """返回 (negativePrompt 模板, 硬性风格要求)。古装沿用旧口径，都市现实反着来。"""
    if _is_period_art(bible):
        return ("modern buildings, power lines, cars, glass curtain wall, plastic, neon sign, "
                "air conditioner, signage, text, watermark, people, human, human figure, crowd, character",
                "- prompt 绝不能出现现代/西式建筑元素（玻璃幕墙、电线杆、空调外机、路灯、汽车、\n"
                "  霓虹灯、塑料、现代家具）；建筑形制用中式古建语汇（飞檐、斗拱、青瓦、木构、石阶、丹陛、回廊）")
    return ("text, watermark, logo, signage, people, human, human figure, crowd, person, character",
            "- prompt 必须是当代现实语汇：按场景写现代室内陈设、办公家具、城市街景、玻璃隔断等；\n"
            "  绝不能写飞檐、斗拱、青瓦、丹陛、回廊等古建语汇（那是仙侠题材专用，与本题材冲突）；\n"
            "  negativePrompt 里不要禁 modern buildings / power lines / cars 等现代元素")


def _fill_art_scenes(art_file, outline_file, bible, cfg, spec, steps, notify=None, should_stop=None):
    """④美术 的 LLM 填充步：把 art.json 里空着的场景 summary/lighting/image.prompt 补全。

    为什么必须有：③ seed 只产出场景名（summary=""、image.prompt=""），
    ④b 出图时遇到空提示词会**静默跳过**（只写 stderr，步骤仍显示 ok），
    实测一个 run 5 个场景 0 张图——分镜与关键帧手里没有任何场景参考，全靠模型自由发挥。
    """
    if not spec:
        return 0, "（无 LLM 配置，跳过美术填充）"
    try:
        art = json.loads(Path(art_file).read_text(encoding="utf-8"))
    except Exception as e:
        return 0, f"读取 art.json 失败: {e}"
    try:
        outline = json.loads(Path(outline_file).read_text(encoding="utf-8"))
    except Exception:
        outline = {}
    eps_meta = {e.get("ep"): e for e in (outline.get("episodes") or [])}
    filled = 0
    for sc in art.get("scenes") or []:
        # 用户点「停止」：每个场景一次 LLM 调用，循环之间响应取消
        if should_stop and should_stop():
            raise _PipelineCancelled("用户取消（④美术设定 LLM 填充中断）")
        img = sc.setdefault("image", {})
        # 占位资产也要重填：fix-gates 会在 LLM 失败后塞「Anchor 1/2/3」+通用英文提示词，
        # 旧判断只看 prompt 非空 → ④a′ refill 把它们当已填好跳过，占位永久留在 art.json，
        # ⑥站位按 anchors 认图只认出 3 件、items-read 门必挂。
        if (img.get("prompt") or "").strip() and not _art_scene_is_placeholder(sc):
            continue
        _eps = (sc.get("usage") or {}).get("episodes") or []
        _beats = (sc.get("usage") or {}).get("beats") or []
        _ctx = "；".join(f"第{e}集：{(eps_meta.get(e) or {}).get('synopsis', '')[:40]}"
                        for e in _eps[:4] if eps_meta.get(e))
        _neg_style, _hard_style = _art_style_rules(bible)
        prompt = f"""你是短剧美术指导。请为下面这个场景写美术设定，用于 AI 出图，作为全剧背景基准。

场景：{sc.get('name')}（{sc.get('id')}）
出现集数：{_eps or '（未标注）'}
相关剧情节拍：{'、'.join(_beats) or '（未标注）'}
剧情上下文：{_ctx or '（未提供）'}
大纲备注：{sc.get('seedNote') or '（无）'}
{bible_block(bible)}
输出严格 JSON（不要 Markdown 围栏、不要解释）：
{{
  "summary": "一句话场景描述，中文，40 字内",
  "anchors": ["画面里必须固定出现的元素，4-5 条，中文"],
  "lighting": [{{"state": "光位/时段，中文短标签", "prompt": "纯英文：光位、色温、氛围、阴影，不得含中日韩字符"}}],
  "image": {{
    "prompt": "纯英文出图提示词：建筑形制、材质、陈设、光线、氛围、景别；必须符合上面的世界观设定锚",
    "negativePrompt": "英文反向词：{_neg_style}",
    "sheet": "纯英文设定图版面指令：16:9 主视角大图 + 右侧/底部 L 形细节边框；必须含 THE SPACE MUST BE IDENTICAL ACROSS ALL PANELS 与 Absolutely no people anywhere"
  }}
}}

硬性要求：
- prompt / negativePrompt / sheet / lighting[].prompt 必须是**纯英文，零中日韩字符**（中文只准出现在 summary / anchors / lighting[].state）
- negativePrompt 必须含 people / human / crowd 等禁人词，否则参考图里会出现人，下游关键帧会把人当成固定锚点
{_hard_style}
- anchors 必须是 4-5 条（站位认图门要 4-20 件，3 件会被判没认出来）
- 风格要与「{bible.get('genre')}」一致；只输出 JSON"""
        ok = False
        _hint = ""
        for attempt in range(2):
            try:
                # 1200 实测会把 S05 的英文 prompt+sheet 截在半句（fill-fail-S05-attempt2），
                # JSON 解析失败 → 一步退化成通用兜底。2400 按实际产出收紧，不是一味求大。
                content = _llm_chat(prompt, cfg, spec, max_tokens=2400)
                data = _repair_json(content)
                if not isinstance(data, dict):
                    _hint = _dump_fill_fail(art_file, sc.get('id'), attempt + 1, content, "JSON 无法解析") or _hint
                    continue
                if isinstance(data.get("summary"), str) and data["summary"].strip():
                    sc["summary"] = data["summary"].strip()
                for k in ("anchors", "lighting"):
                    v = data.get(k)
                    if isinstance(v, list) and v:
                        if k == "lighting":
                            # 规范结构是 {state(中文标签), prompt(英文)}；旧模板曾输出中文字符串数组，
                            # 那会让「出图提示词全部英文」门整批挂掉。这里保留对象、字符串交给
                            # ③ 的 fix-gates 确定性转成对象，绝不把对象 stringify 成 "[object Object]"。
                            _new = [x for x in v
                                    if (isinstance(x, dict) and str(x.get("prompt") or "").strip())
                                    or (isinstance(x, str) and x.strip())]
                            # refill（④b′）二次填充时，保留 ④ `_fix_script_gates` 补登的
                            # 剧本光照 state——否则整体覆盖会把它们冲掉，refs-scenes 门复挂。
                            # ④a 首次填充时 sc[k] 为空，合并结果 == _new，零扰动。
                            sc[k] = _merge_lighting(_new, sc.get(k))
                        else:
                            sc[k] = [str(x) for x in v if str(x).strip()]
                im = data.get("image") if isinstance(data.get("image"), dict) else {}
                if im.get("prompt"):
                    img["prompt"] = str(im["prompt"]).strip()
                    if im.get("negativePrompt"):
                        img["negativePrompt"] = str(im["negativePrompt"]).strip()
                    if im.get("sheet"):
                        img["sheet"] = str(im["sheet"]).strip()
                    ok = True
                    filled += 1
                    break
                # 半截 JSON：summary/anchors/lighting 都在、唯独缺 image.prompt ——
                # 正是 run-f77009e1 S04 的失败形态，必须留原始响应才能查真因。
                _hint = _dump_fill_fail(art_file, sc.get('id'), attempt + 1, content, "缺 image.prompt") or _hint
            except Exception as e:
                sys.stderr.write(f"[art-fill] {sc.get('id')} 第 {attempt+1} 次失败: {e}\n")
        if steps is not None:
            _st = {"name": f"④美术设定-{sc.get('name') or sc.get('id')}",
                   "status": "ok" if ok else "warn",
                   "stdout": (sc.get("summary") or "")[:60]}
            if not ok and _hint:
                _st["stderr"] = f"LLM 填充未产出可用的 image.prompt{_hint}"
            steps.append(_st)
            if notify:
                notify()
    # 道具同样需要填充：③ seed 只产出 props 骨架（id/name），image.prompt 由本步补全；
    # 否则 ④b 出图遇到空提示词静默跳过 → 道具 0 张。与场景同逻辑，逐件补 prompt。
    filled_props = 0
    for pr in art.get("props") or []:
        if should_stop and should_stop():
            raise _PipelineCancelled("用户取消（④美术设定 LLM 填充中断）")
        img = pr.setdefault("image", {})
        if (img.get("prompt") or "").strip() and not _art_scene_is_placeholder(pr):
            continue
        _pr_eps = (pr.get("usage") or {}).get("episodes") or []
        # 现代道具（U 盘/手机/录音笔）本来就是现代材质；旧版一律禁 modern material，
        # 与都市题材冲突（实测同一批道具多次填不出来）。
        _pr_neg_extra = "modern material" if _is_period_art(bible) else "blurry, low resolution"
        _pr_ctx = "；".join(f"第{e}集：{(eps_meta.get(e) or {}).get('synopsis', '')[:40]}"
                           for e in _pr_eps[:4] if eps_meta.get(e))
        prompt = f"""你是短剧美术指导。请为下面这件叙事道具写美术设定，用于 AI 出图（道具参考图：纯白背景、无人物、无手持它的手）。

道具：{pr.get('name')}（{pr.get('id')}）
戏剧功能：{pr.get('summary') or '（未标注）'}
出现集数：{_pr_eps or '（未标注）'}
剧情上下文：{_pr_ctx or '（未提供）'}
{ ('关联场景：' + '、'.join(pr.get('relatedScenes') or [])) if pr.get('relatedScenes') else '' }
大纲备注：{pr.get('seedNote') or '（无）'}
{bible_block(bible)}
输出严格 JSON（不要 Markdown 围栏、不要解释）：
{{
  "summary": "一句话道具描述，中文，30 字内",
  "scale": "只能填这三个中文枚举之一：手持级 / 桌面级 / 家具级（按真实尺寸）；不要写英文、不要写多个",
  "anchors": ["画面里必须固定出现的元素，3-5 条，中文"],
  "states": [{{"state": "常态", "prompt": "纯英文出图提示词：材质、形制、尺寸、色泽、光泽，必须含 handheld scale（空格写法）、pure white background、无人无手"}}],
  "image": {{
    "prompt": "纯英文出图提示词：材质、形制、尺寸、色泽、光泽；必须含与 scale 对应的尺度短语（handheld scale / tabletop scale / furniture scale），**空格写法，不要连字符**；pure white background、无人、无手",
    "negativePrompt": "英文反向词：person, human, hand, fingers, people, text, watermark, colored background, {_pr_neg_extra}",
    "sheet": "纯英文设定图版面指令：16:9 主视角 + L 形细节边框；必须含 pure white background、对应的尺度短语（空格写法）、no people、no hands"
  }}
}}

硬性要求：
- prompt / negativePrompt / sheet / states[].prompt 必须是**纯英文，零中日韩字符**（中文只准出现在 summary / anchors / state）
- scale 必须是中文枚举三选一；提示词里的尺度短语用**空格写法**（handheld scale 而不是 handheld-scale），
  否则「道具尺度参照写进提示词」门会挂；尺度短语必须同时出现在 image.prompt 与 image.sheet
- image.sheet 必须写明 pure white background 才能抠图；绝不可出现人或手
- 风格要与「{bible.get('genre')}」一致；只输出 JSON"""
        ok = False
        _hint = ""
        for attempt in range(2):
            try:
                content = _llm_chat(prompt, cfg, spec, max_tokens=1000)
                data = _repair_json(content)
                if not isinstance(data, dict):
                    _hint = _dump_fill_fail(art_file, pr.get('id'), attempt + 1, content, "JSON 无法解析") or _hint
                    continue
                if isinstance(data.get("summary"), str) and data["summary"].strip():
                    pr["summary"] = data["summary"].strip()
                if isinstance(data.get("scale"), str) and data["scale"].strip():
                    pr["scale"] = data["scale"].strip()
                for k in ("anchors", "states"):
                    v = data.get(k)
                    if isinstance(v, list) and v:
                        pr[k] = v if k == "states" else [str(x) for x in v if str(x).strip()]
                im = data.get("image") if isinstance(data.get("image"), dict) else {}
                if im.get("prompt"):
                    img["prompt"] = str(im["prompt"]).strip()
                    if im.get("negativePrompt"):
                        img["negativePrompt"] = str(im["negativePrompt"]).strip()
                    if im.get("sheet"):
                        img["sheet"] = str(im["sheet"]).strip()
                    ok = True
                    filled_props += 1
                    break
                _hint = _dump_fill_fail(art_file, pr.get('id'), attempt + 1, content, "缺 image.prompt") or _hint
            except Exception as e:
                sys.stderr.write(f"[art-fill] {pr.get('id')} 第 {attempt+1} 次失败: {e}\n")
        if steps is not None:
            _st = {"name": f"④美术设定-{pr.get('name') or pr.get('id')}",
                   "status": "ok" if ok else "warn",
                   "stdout": (pr.get("summary") or "")[:40]}
            if not ok and _hint:
                _st["stderr"] = f"LLM 填充未产出可用的 image.prompt{_hint}"
            steps.append(_st)
            if notify:
                notify()
    try:
        Path(art_file).write_text(json.dumps(art, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception as e:
        sys.stderr.write(f"[art-fill] 写回失败: {e}\n")
    return filled, f"补全 {filled} 个场景 + {filled_props} 件道具的美术设定"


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

    return _num("charsPerSecond", 4.5), _num("actionSeconds", 2.5), _num("tolerance", 0.15)


def _episode_est(ep, cps=4.5, asec=2.5):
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
                s_d += len(re.sub(r"\s+", "", b["line"])) / (cps or 4.5)
            elif isinstance(b.get("action"), str):
                s_a += asec
        dlg += _r1(s_d)
        act += _r1(s_a)
    return _r1(dlg + act)


# 时长比较的浮点噪声容差：90 × 1.15 在 IEEE754 里是 103.49999999999999，
# 而估时正好 103.5 → `est > hi` 成立 → 报「第 2 集超 0 秒」这种自相矛盾的违规。
# 展示精度是 0.1 秒，故差值 < 0.05 视为相等。与 novel-script.mjs 的 DUR_EPS 同口径。
_DUR_EPS = 0.05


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


_SHORTFALL_RE = re.compile(
    r'第\s*(\d+)\s*集欠\s*([\d.]+)\s*秒\s*[（(]\s*估\s*([\d.]+)s\s*/\s*目标\s*(\d+)s', re.I)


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


_OVERRUN_RE = re.compile(
    r'第\s*(\d+)\s*集超\s*([\d.]+)\s*秒\s*[（(]\s*估\s*([\d.]+)s\s*/\s*目标\s*(\d+)s', re.I)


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

估时口径：动作节拍约 2.5 秒/拍，台词约 4.5 字/秒（每字约 0.22 秒）。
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
    cps = cps or 4.5
    try:
        max_line = int((script.get("params") or {}).get("maxLineChars") or 35)
    except (TypeError, ValueError):
        max_line = 35

    # 逐集算「至少要压掉多少字」：need = 超出秒数 × 4.5 字/秒，再留 20% 余量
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

估时口径：台词约 4.5 字/秒（每 1 秒 ≈ 4.5 字）；动作拍 2.5 秒/拍。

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
      · 估时算不准（动作拍按 2.5s 定额，台词按字数 ÷ 4.5，混在一拍里无法拆算）。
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


# ── 单集结构体检（根治「台词被写进 action」，2026-11-25）─────────────
# 病根：LLM 偶发把整集写成小说叙述体——人物对白用「冒号 / 引号 / 开口：」
# 夹在 action 字段里，而不是拆成独立的 {speaker,line} 台词拍。下游报告
# 「台词本」只读 line 字段，于是整集看起来没人说话（如 E01 明明满场对白，
# 台词本却全空）。
#
# 为什么不在本地拆：台词归属是语义问题（「面对执法长老淡淡开口」里说话的是
# 平安，不是执法长老），确定性猜说话人必然安错人，制造更隐蔽的错误。唯一
# 安全的根治 = 生成后体检 → 判该集不合格 → 带纠偏提示词让 LLM 重生成整集。
# 检测只认「结构信号」，不含任何小说 / 角色专有内容，跨题材通用、零误伤。

# 说话 / 发声动词（封闭集）。action 是纯画面叙述，出现「说话动词 + ：+ 内容」
# 即说明对白被夹了进来。画内文字用「写着 / 刻着 / 记下」，不在集合内 → 不误伤。
_ACTION_EMBEDDED_SPEECH_RE = re.compile(
    r'(低声|高声|大声|小声|沉声|冷声|厉声|哑声|颤声|怒声|失声|'
    r'淡淡|冷冷|平淡|沙哑|缓缓|慢慢|忽然|突然|冷笑|苦笑|大笑|笑着|'
    r'惊呼|质问|回应|喃喃|嘟囔|嘀咕|怒吼|低吼|尖叫|惨叫|自言自语|'
    r'说|道|喊|叫|问|答|念|哼|骂|斥|吼|劝|嚷|叹|开口|出言|接话|'
    r'发声|张口|张嘴|吐出|抛出|声音|嗓音|语气)'
    r'[^：:。！？]{0,6}[：:]\s*\S{2,}'
)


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

估时口径：动作节拍约 2.5 秒/拍，台词约 4.5 字/秒（即每字约 0.22 秒）。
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
