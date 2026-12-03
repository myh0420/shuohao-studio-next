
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

from creative_cast import _DETAIL_SLOTS, _DETAIL_PARTS, _MAX_DETAILS  # noqa: F401


_ART_SUMMARY_PLACEHOLDER = "（自动补登，待美术细化）"


_ART_PLACEHOLDER_ANCHOR_RE = re.compile(r"^Anchor\s*\d+$", re.I)


_ART_FALLBACK_PROMPT_RE = re.compile(
    r"Chinese period drama environment design, architecture, interior set dressing "
    r"and materials consistent across views")


_PERIOD_GENRE_RE = re.compile(r"仙侠|古装|古风|武侠|修真|玄幻|古代|古言")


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


