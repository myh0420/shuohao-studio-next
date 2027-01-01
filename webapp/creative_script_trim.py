#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P183 从 creative.py 拆出的剧本裁剪与校验线：裁剪、瘦身、扩写、加密、时长口径校验

拆出原因：creative.py 到 3200 行、39 个函数，改一处要翻半本书。按函数级依赖图
（0 个强连通分量）切成 core / outline / script / script_trim 四块，本文件是
trim 块。函数体与原文件逐字一致，只是搬了位置。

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
        content = llm._call_agnes_text(prompt, cfg, spec, max_tokens=8192)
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
        content = llm._call_agnes_text(prompt, cfg, spec, max_tokens=8192)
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
        content = llm._llm_chat(prompt, cfg, spec, max_tokens=16384)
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
        content = llm._llm_chat(prompt, cfg, spec, max_tokens=8192)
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
