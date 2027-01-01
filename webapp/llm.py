#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LLM 调用链路（P3b 从 server.py 抽出）。

包含：spec 解析 / vision_spec / 故障转移链 / _llm_chat / 图片失败诊断。
依赖方向：app_state + creds + text_utils → 本模块 → server。
"""
import json
import os
import sys
import time

from app_state import KeyPool, PLACEHOLDER_KEYS, PROJECT_ROOT
from creds import (
    load_models, resolve_profile_keys, get_fallback_chain, _proxy_alive,
)
from text_utils import _extract_llm_content
from job_runtime import (
    _current_job_id, _current_run_dir, _set_current_job, _set_current_run_dir,
)

# ── usage 记账（P0-3）───────────────────────────────
    # 与 provider_gen 共用 usage_ledger；run 目录从线程本地上下文取（不写进程级 env，
    # 避免多任务并发串 run），落同一个 <run>/.usage.jsonl（kind=llm）。
    # import 失败一律 no-op，绝不让记账拖垮 LLM 主流程。
try:
    import sys as _sys
    _SCRIPTS_FOR_USAGE = str(PROJECT_ROOT / "scripts")
    if _SCRIPTS_FOR_USAGE not in _sys.path:
        _sys.path.insert(0, _SCRIPTS_FOR_USAGE)
    from usage_ledger import note_usage as _note_usage
except Exception:                       # pragma: no cover - 极端环境兜底
    _note_usage = None


def effective_proxy(cfg):
    """从任务配置里取可用代理：配置了但探不通 → 返回空串（直连）。"""
    p = (cfg or {}).get("https_proxy", "") if isinstance(cfg, dict) else ""
    if not p:
        return ""
    return p if _proxy_alive(p) else ""


def _llm_spec():
    """取当前「对话/工具调用」用的 LLM 模型配置（config/models.json 的 llm_profile）。

    与 image / video 完全同一套 profile + 多 key 池机制，只是类型换成 llm。
    返回 None 表示没有可用的 LLM（没有配 profile 或没有可用 key）。
    """
    cfg = load_models()
    defaults = cfg.get("defaults", {}) or {}
    profiles = cfg.get("profiles", {}) or {}
    name = defaults.get("llm_profile") or defaults.get("llm_model") or "agnes"
    profile = profiles.get(name)
    if not profile or not profile.get("llm"):
        # 配置里的 llm_profile 不可用（改过 profile / 不支持 llm）时，找任意带 llm 且配好了的
        for pn, p in profiles.items():
            if isinstance(p, dict) and p.get("llm") and resolve_profile_keys(pn):
                name, profile = pn, p
                break
        else:
            profile = None
    if not profile or not profile.get("llm"):
        return None
    m = profile.get("llm") or {}
    pool = resolve_profile_keys(name)
    if not pool:
        env_name = m.get("env_key") or ""
        env_val = os.environ.get(env_name, "") if env_name else ""
        if env_val and env_val not in PLACEHOLDER_KEYS:
            pool = KeyPool([env_val])
    if not pool:
        # 本地免 Key 网关（127.0.0.1 / localhost）且未声明 env_key 时用占位 key 建池：
        # 否则配置页新选的本地 profile 会因「无 key」被 spec / 故障转移链整条跳过。
        # 与 creds.profile_usable 对 media-gateway / comfyui_local 的免 Key 特判同理。
        _base = (profile.get("api_base") or "").lower()
        if (_base.startswith("http://127.0.0.1") or _base.startswith("http://localhost")) \
                and not (m.get("env_key") or ""):
            pool = KeyPool(["local"])
    if not pool:
        return None
    return {
        "name": name,
        "label": profile.get("label", name),
        "api_base": (profile.get("api_base") or "").rstrip("/"),
        "endpoint": "/" + (m.get("endpoint") or "chat/completions").lstrip("/"),
        "model_id": m.get("model_id") or "",
        "pool": pool,
    }


def _llm_spec_for(profile_name):
    """取指定 profile 的 LLM spec（带多 key 池）。配不上返回 None。"""
    cfg = load_models()
    profiles = cfg.get("profiles", {}) or {}
    profile = profiles.get(profile_name)
    if not profile or not profile.get("llm"):
        return None
    m = profile.get("llm") or {}
    pool = resolve_profile_keys(profile_name)
    if not pool:
        env_name = m.get("env_key") or ""
        env_val = os.environ.get(env_name, "") if env_name else ""
        if env_val and env_val not in PLACEHOLDER_KEYS:
            pool = KeyPool([env_val])
    if not pool:
        # 本地免 Key 网关（127.0.0.1 / localhost）且未声明 env_key 时，
        # 用占位 key 建池：否则配置页新选的本地视觉 profile 会因「无 key」被
        # _vision_specs() 整条跳过（历史上靠 credentials.json 里的 "local" 占位串侥幸生效）。
        # 与 creds.profile_usable 对 media-gateway / comfyui_local 的免 Key 特判同理。
        _base = (profile.get("api_base") or "").lower()
        if (_base.startswith("http://127.0.0.1") or _base.startswith("http://localhost")) \
                and not (m.get("env_key") or ""):
            pool = KeyPool(["local"])
    if not pool:
        return None
    return {
        "name": profile_name,
        "label": profile.get("label", profile_name),
        "api_base": (profile.get("api_base") or "").rstrip("/"),
        "endpoint": "/" + (m.get("endpoint") or "chat/completions").lstrip("/"),
        "model_id": m.get("model_id") or "",
        "pool": pool,
    }


def _vision_spec():
    """取⑩漂移检测用的视觉大模型配置（config/models.json 的 vision_profile）。

    漂移检测 = OpenAI 兼容的 vision chat completions，复用「带 llm 能力、模型支持看图」的 profile。
    默认回退链：vision_profile → llm_profile → agnes（旧配置只有 agnes 时仍可用，向后兼容）。
    返回 None 表示该后端不可用（无 profile 或无可用 key）。
    """
    cfg = load_models()
    defaults = cfg.get("defaults", {}) or {}
    profiles = cfg.get("profiles", {}) or {}
    name = defaults.get("vision_profile") or defaults.get("llm_profile") or "agnes"
    profile = profiles.get(name)
    if not profile or not profile.get("llm"):
        # 配置里的 vision/llm_profile 不可用（改过 profile / 不支持 llm）时，找任意带 llm 且配好 key 的
        for pn, p in profiles.items():
            if isinstance(p, dict) and p.get("llm") and resolve_profile_keys(pn):
                name, profile = pn, p
                break
        else:
            profile = None
    if not profile or not profile.get("llm"):
        return None
    m = profile.get("llm") or {}
    pool = resolve_profile_keys(name)
    if not pool:
        env_name = m.get("env_key") or ""
        env_val = os.environ.get(env_name, "") if env_name else ""
        if env_val and env_val not in PLACEHOLDER_KEYS:
            pool = KeyPool([env_val])
    if not pool:
        # 本地免 Key 网关（127.0.0.1 / localhost）且未声明 env_key 时用占位 key 建池：
        # 否则配置页新选的本地 profile 会因「无 key」被 spec / 故障转移链整条跳过。
        # 与 creds.profile_usable 对 media-gateway / comfyui_local 的免 Key 特判同理。
        _base = (profile.get("api_base") or "").lower()
        if (_base.startswith("http://127.0.0.1") or _base.startswith("http://localhost")) \
                and not (m.get("env_key") or ""):
            pool = KeyPool(["local"])
    if not pool:
        return None
    return {
        "name": name,
        "label": profile.get("label", name),
        "api_base": (profile.get("api_base") or "").rstrip("/"),
        "endpoint": "/" + (m.get("endpoint") or "chat/completions").lstrip("/"),
        "model_id": m.get("model_id") or "",
        "pool": pool,
    }


def _vision_chat_base(spec):
    """把 profile 的 api_base + llm.endpoint 拼成 backends.mjs 期望的 OpenAI 兼容 base。

    backends.mjs 会自己追加 '/chat/completions'，所以这里要把 endpoint 末尾的
    '/chat/completions' 剥掉（agnes: …/v1；openai: …/v1；本地网关: …/v1）。
    """
    if not spec:
        return ""
    ep = (spec.get("endpoint") or "/chat/completions")
    if ep.endswith("/chat/completions"):
        ep = ep[: -len("/chat/completions")]
    return (spec.get("api_base", "").rstrip("/") + ep).rstrip("/")


def _vision_specs(cfg=None):
    """⑩ 漂移检测的视觉后端链：按 config/models.json 的 failover.vision_order。

    与 _llm_specs() 同构：始终以 load_models() 为准，不受任务配置污染
    （任务 config.json 里没有 profiles，误传会让链退化成只剩默认模型）。
    vision chat 复用 profile 的 `llm` 段，因此每个 spec 与 _vision_spec()
    结构完全一致，可直接交给 _vision_chat_base()。链为空时回退单个 spec。
    """
    models_cfg = (cfg if isinstance(cfg, dict) and cfg.get("profiles") else None) or load_models()
    specs = []
    for n in get_fallback_chain("vision", models_cfg):
        try:
            sp = _llm_spec_for(n)
            if sp:
                specs.append(sp)
        except Exception:
            pass
    if not specs:
        fallback = _vision_spec()
        if fallback:
            specs.append(fallback)
    return specs


def _diagnose_img_failure(err_text):
    """把 ④b 子进程的原始错误翻译成「该做什么」的可操作提示。

    通用根因（不针对某本小说）：出图链是「本地网关 → 云端 agnes → 本地 ComfyUI」
    三层故障转移，任何一层挂了都表现为「0 张图」。以前告警只说「接口失败或提示词为空」，
    用户无法区分是 key 过期、网关上游空了、还是 ComfyUI 没加载模型。
    """
    t = err_text or ""
    low = t.lower()
    hints = []
    if "401" in t or "unauthorized" in low:
        hints.append("云端凭据 401：在 webapp/credentials.json（或配置中心）更新 agnes 的 API key；"
                     "本机 8797/8798 网关的免 Key 链路不受影响")
    if "429" in t or "配额" in t or "配额耗尽" in t or "insufficient_quota" in low or "所有图片上游均不可用" in t:
        hints.append("本地媒体网关 429 上游配额耗尽：8798 当前没有可用图片上游（常见是只剩一个已挂的 "
                     "local-comfyui 成员），需配上游 key 或修复 local-comfyui 后重启网关；"
                     "注意网关 /v1/models 列出的模型名只是路由表，不代表真有可用上游")
    if "400" in t or "bad request" in low or "checkpoint" in low:
        hints.append("ComfyUI 400：确认 8188 已启动且在界面加载过 checkpoint；"
                     "provider_gen 现在会运行时探测真实 ckpt 名，不再用占位符")
    if "comfyui 未启动" in low or "connection refused" in low or "无法读取 checkpoint" in t:
        hints.append("本地 ComfyUI 不可达：启动 8188 并在界面加载模型，可作为前两层全挂时的兜底")
    if "无提示词" in t or "跳过" in t and "prompt" in low:
        hints.append("存在空提示词：重跑 ④美术设定补 image.prompt（大纲→③→④b 链路）")
    if not hints:
        hints.append("检查 ④b 步骤的完整 stderr；若三层出图模型全挂，优先修 agnes key 与 8798 网关上游")
    hints.append("修好后可用「单步重跑 ④b」补图，无需整本重跑（沿用同一 run 目录）")
    return "；".join(hints)


def _llm_spec_chain(cfg=None):
    """LLM 故障转移用：按优先级排序的 LLM spec 列表（默认在前，其余有 key 的在后）。

    注意：cfg 参数是**任务配置**（webapp/config.json 快照，含 https_proxy 等），
    不是模型配置。故障转移链必须基于 config/models.json 的 profiles/defaults 计算，
    历史上误传任务配置 → get_fallback_chain 读到空 profiles → 链退化成只剩默认模型，
    「模型挂了自动切下一个」形同虚设（实测报错「已尝试 1 个模型」）。
    因此这里**始终**以 load_models() 为准；传入的 cfg 若含 'profiles' 才予采纳。
    """
    models_cfg = (cfg if isinstance(cfg, dict) and cfg.get("profiles") else None) or load_models()
    names = get_fallback_chain("llm", models_cfg)
    specs = []
    for n in names:
        try:
            sp = _llm_spec_for(n)
            if sp:
                specs.append(sp)
        except Exception:
            pass
    if not specs:
        d = _llm_spec()
        if d:
            specs.append(d)
    return specs


def _warn_reroute(sp, headers):
    """网关把请求静默换给了别的模型时留一条痕。

    8797 在「指定模型失败后 fallback」时会给响应头
    X-Enhanced-Route-Changed: true / -Resolved-Model / -Reason。
    响应是 200 且通常可用，但格式契约未必一致（实例：agnes 30s 超时被换到
    modelscope 的判分模型，拿回一篇小说续写当大纲）。不记这条，排查时只会看到
    「JSON 无法解析」，完全不知道换了模型。
    """
    try:
        if headers is None:
            return
        changed = str(headers.get("X-Enhanced-Route-Changed") or "").strip().lower()
        if changed not in ("true", "1"):
            return
        resolved = headers.get("X-Enhanced-Route-Resolved-Model") or "?"
        reason = headers.get("X-Enhanced-Route-Reason") or "?"
        sys.stderr.write("[llm:%s] 注意: 请求的 %s 被网关改路由 -> %s（原因 %s）\n"
                         % (sp.get("name"), sp.get("model_id"), resolved, reason))
    except Exception:
        pass


def _p15_should_retry(http_status, http_body, finish_reason):
    """P15 智能兜底的触发判定（纯函数，无副作用）。

    只对两类「P14 一次出失败」的信号返回 True，其余一律 False：
      1. HTTP 413 + error.code == output_budget_deadlock
         —— 网关能力路由发现所有候选模型 out_max 都装不下 need；
      2. finish_reason == length —— 上游按预算截断，正文是半截 JSON。
    注意：正常 200 + finish_reason=stop 时不触发；网络错/401/429/500 也不触发
    （那些是故障转移链的职责，不是长输出能救的）。
    """
    if http_status == 413:
        try:
            _e = (json.loads(http_body or "{}") or {}).get("error") or {}
            if str(_e.get("code") or "") == "output_budget_deadlock":
                return True
        except Exception:
            pass
    # 截断只认成功响应；错误响应带 length 没有意义（那是故障转移链的职责）
    if http_status == 200:
        return str(finish_reason or "").strip().lower() == "length"
    return False


def _p15_finish_reason(body_text):
    """从 chat completions 响应体里取 finish_reason；解析失败返回空串。"""
    try:
        data = json.loads(body_text or "{}") or {}
        return str(((data.get("choices") or [{}])[0] or {}).get("finish_reason") or "")
    except Exception:
        return ""


def _p15_retry_headers(cfg, prompt_hint=True):
    """构造 P15 兜底重投的契约头：开启标记 + 可选轮数/时限。"""
    _t = cfg if isinstance(cfg, dict) else {}
    hdrs = {"X-EG-Long-Output": "1"}
    for _hk, _ck in (("X-EG-Long-Max-Rounds", "llm_long_max_rounds"),
                     ("X-EG-Long-Max-Seconds", "llm_long_max_seconds")):
        if _t.get(_ck) is not None:
            hdrs[_hk] = str(_t[_ck])
    return hdrs


def _p15_retry_once(url, payload, cfg, base_hdrs, timeout, spec):
    """P15 兜底：带契约头原样重投一次。成功返回正文，任何失败返回 None。

    调用方拿到 None 时沿用原来的失败/截断结果，不让兜底把错误放大或吞掉。
    """
    import urllib.request
    hdrs = dict(base_hdrs or {})
    hdrs.update(_p15_retry_headers(cfg))
    hdrs["X-EG-NoCache"] = "1"       # 中间截断绝不入缓存
    req = urllib.request.Request(url, data=payload, headers=hdrs, method="POST")
    try:
        proxy = effective_proxy(cfg)
        if proxy:
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
            with opener.open(req, timeout=timeout) as resp:
                _warn_reroute(spec, getattr(resp, "headers", None))
                body = resp.read().decode("utf-8")
        else:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                _warn_reroute(spec, getattr(resp, "headers", None))
                body = resp.read().decode("utf-8")
        return _extract_llm_content(body)
    except Exception as e:
        sys.stderr.write("[llm:P15] 兜底重投失败：%s\n" % str(e)[:160])
        return None


# 复述检测（2026-12-19）：网关偶尔把 user 提示词原样复述回来。
# 实测 ② 生成两集：正文 4987 字，首句「用户要求我作为短剧剧本师…」，结构、约束、
# JSON 模板全被抄了一遍，真正的 JSON 一个字符都没有。同一个模型连试 3 次拿到的
# 是同一份复述（缓存已用 X-EG-NoCache 绕过，是真的在复述），所以必须当「该模型
# 失败」直接换下一个，原地重试只是把同一份废话拿三次。
_ECHO_MARKS = ("用户要求我", "关键约束", "输出严格 JSON", "输出严格JSON",
               "不要 Markdown 围栏", "你是一个短剧剧本师",
               # 英文版复述（实测第 7 集第一次：「Let me analyze the requirements
               # carefully. I need to write Episode 7 of a short drama series.」12738 字）
               "Let me analyze the requirements", "I need to write Episode",
               "Key constraints")


def _looks_like_echo(text):
    """响应是不是把提示词复述了一遍（而不是给正文）。"""
    head = str(text or "")[:400].lstrip()
    if not head:
        return False
    # 正常输出以 JSON 起始符或代码围栏开头；不以它们开头的整段中文，
    # 只要带上提示词自己的措辞（哪怕一句），就是复述。阈值取 1 而不是 2：
    # 实测有一份复述只抄了开篇「你是一个短剧剧本师。这次只写第 1 集」就继续往下抄，
    # 命中 1 条同样得拦住；而「以下是第 1 集的剧本：{...}」这类正常前缀一条都不命中。
    return any(m in head for m in _ECHO_MARKS)


def _llm_chat(prompt, cfg, spec, max_tokens=8192, temperature=0.7, tries=3):
    """统一的 LLM 对话调用：大纲 / 剧本 / 角色设定 / 补拍裁剪全部走这里。

    支持故障转移：若传入的 spec（或默认 LLM）失败，会按 config/models.json 的
    failover 顺序自动切换到下一个「支持 LLM 且有可用 key」的模型继续，不干等死模型。

    超时/预算可配置（webapp/config.json）：
      llm_timeout        单次请求超时秒数（默认 180）
      llm_tries          每个模型的重试次数（默认 3）
      llm_total_budget   整条故障转移链的总预算秒数（默认 900）。
                         预算耗尽即放弃剩余模型并报错，避免「N 个模型 × 3 次 × 180s」
                         把一个步骤拖成几十分钟的假死（实测上游超时会触发这条）。

    P15 智能兜底（网关 8797 专用，默认关闭）：
      默认路径是 P14 能力路由「一次出」——正常请求不带任何 P15 头，行为逐字不变。
      仅当一次出失败且满足以下任一条件时，才带 X-EG-Long-Output:1 重投一次：
        · HTTP 413 output_budget_deadlock（所有候选模型 out_max 都装不下）
        · 响应 finish_reason == length（输出被预算截断成半截 JSON）
      重投只做一次、不进故障转移链、失败沿用原错误；非 8797 上游忽略这些头。

      llm_long_output        true = 允许上述兜底（默认 false = 完全不触发）
      llm_long_timeout       兜底重投的单次超时（默认 600s，多轮拼接慢）
      llm_long_max_rounds    可选，透传网关最多续写轮数
      llm_long_max_seconds   可选，透传网关总时限
    """
    import urllib.request
    import urllib.error

    _t = (cfg or {}) if isinstance(cfg, dict) else {}
    try:
        timeout = max(10, int(_t.get("llm_timeout") or 180))
    except Exception:
        timeout = 180
    try:
        tries = max(1, min(10, int(_t.get("llm_tries") or tries)))
    except Exception:
        tries = tries or 3
    # P15 智能兜底：开关只表示「允许在失败时重投一次」，不改变正常请求的超时/预算。
    # 这样 P14 一次出的路径与不开时逐字一致；只有真正触发兜底的那次才用长超时。
    _long_on = _t.get("llm_long_output") is True
    try:
        _long_timeout = max(timeout, int(_t.get("llm_long_timeout") or 600))
    except Exception:
        _long_timeout = max(timeout, 600)
    try:
        total_budget = max(timeout, int(_t.get("llm_total_budget") or 900))
    except Exception:
        total_budget = 900
    deadline = time.time() + total_budget

    # 构造故障转移链：优先用调用方指定的 spec，再追加其余可用 LLM
    if spec:
        chain = [spec]
        for s in _llm_spec_chain(cfg):
            if s.get("name") != spec.get("name"):
                chain.append(s)
    else:
        chain = _llm_spec_chain(cfg)
    if not chain:
        raise RuntimeError("未配置可用的 LLM 模型（模型配置页的「对话模型」）")

    # 熔断开关在开链前配好：三个键缺省即"开 / 3 次 / 900 秒"
    _bs = _llm_breakers()
    if _bs is not None:
        try:
            _on = _t.get("llm_circuit", "on")
            _bs.configure(
                enabled=(_on not in (False, 0, "off", "false", "0", "no")),
                n=int(_t.get("llm_circuit_n") or 3),
                window=float(_t.get("llm_circuit_window") or 900),
            )
        except Exception:
            pass
    return _llm_chat_chain(prompt, cfg, chain, max_tokens, temperature, tries,
                           timeout, total_budget, deadline,
                           long_on=_long_on, long_timeout=_long_timeout)


# ── P70：LLM 侧的同因熔断 ────────────────────────────────────────────────
# 出图那侧（P68）证明了一件事：同一台主机反复撞墙，靠"每次多重试几次"是救不回来的。
# 对话这侧更贵——故障转移链是「模型数 × 重试数 × 单次超时」，而 ④剧本/⑦分镜是
# **逐集**各调一次、还并发。账号被限（403 unusual activity）或本地网关没起（10061）
# 时，一集 3 模型 × 3 次 × 180 秒，10 集就是几小时。
#
# 与出图那侧的两点不同，值得写在这里：
#   1. 这里是**分桶**熔断（BreakerSet）：A 主机超时、B 主机 403 会交替出现，
#      单个熔断器会被"指纹变了"反复清零，谁都开不了。
#   2. 链级短路：一条链上的主机全关了闸，就立刻抛错，不再发起任何请求——
#      这样"第二集"是毫秒级失败，而不是把同样的墙再撞一遍。
_LLM_BREAKERS = None


def _llm_breakers():
    """进程级 LLM 熔断器（懒建，失败即降级为无熔断）。

    懒建的原因：llm.py 在服务启动最早期就被 server.py 导入，而 lanes 包会连带
    context/registry。熔断是加固手段，不该有资格让整条对话链路起不来。
    """
    global _LLM_BREAKERS
    if _LLM_BREAKERS is None:
        try:
            from lanes.circuit import BreakerSet, register_scope
            _LLM_BREAKERS = BreakerSet(n=3, window=900.0, enabled=True)
            # 登记进 run 级「上游健康表」：报告与详情页要能一眼看见"这次哪些上游被关过闸"
            register_scope("LLM 对话", _LLM_BREAKERS)
        except Exception as _e:
            sys.stderr.write("[llm] 同因熔断不可用（%s），本次按无熔断运行\n" % str(_e)[:120])
            _LLM_BREAKERS = False
    return _LLM_BREAKERS or None


def _spec_host(sp):
    """spec 的主机标识（熔断按主机分桶）：host 或 host:port，小写。

    ★ 必须带端口：本机 8797 与 8798 是两台不同的网关，其中一台没起不该把另一台
      也关掉。指纹默认会去掉 127.x 的端口，所以这里把 host 显式传给 BreakerSet。
    """
    try:
        from urllib.parse import urlparse
        u = urlparse(str((sp or {}).get("api_base") or ""))
        host = (u.hostname or "").lower()
        if not host:
            return ""
        return "%s:%d" % (host, u.port) if u.port else host
    except Exception:
        return ""


def _llm_circuit_reset():
    """清空熔断状态（单测与"修好 key 了，重来"用）。"""
    _bs = _llm_breakers()
    if _bs is not None:
        _bs.reset()
    return None


def _llm_chat_chain(prompt, cfg, chain, max_tokens, temperature, tries,
                    timeout, total_budget, deadline, long_on=False, long_timeout=600):
    """在一条给定链上跑完故障转移（从 _llm_chat 抽出，便于用假 chain 真测网络行为）。

    P70 熔断的三处：
      · 开链前摘掉已关闸的主机；一个不剩就**立刻抛错**（毫秒级，不再发请求）；
      · 模型所在主机开着闸就跳过它那 tries 次重试（记账后换下一个模型）；
      · 每次失败喂指纹、成功即复位该主机。
    413（output_budget_deadlock）不算熔断原因：那是"这个 prompt 没人接得下"，
    换模型是正当的，不该因此关掉一台好好的主机。
    """
    import urllib.request
    import urllib.error

    _bs = _llm_breakers()
    live = list(chain)
    if _bs is not None:
        live = [sp for sp in chain if not _bs.is_host_open(_spec_host(sp))]
        _dropped = len(chain) - len(live)
        if _dropped:
            _bs.block(None, _dropped * tries)
            sys.stderr.write("[llm] 跳过 %d 个已熔断的模型（%s）\n"
                             % (_dropped, _bs.summary()))
        if not live:
            raise RuntimeError(
                "LLM 全部熔断中，本次不再发起任何请求：%s（llm_circuit=off 或等 "
                "llm_circuit_window 秒后自动放探针）" % _bs.summary())

    overall_err = "未知错误"
    for sp in live:
        # 预算耗尽：不再试后续模型（避免整链把步骤拖死）
        if time.time() > deadline:
            overall_err += " | 总预算 %ds 已耗尽，跳过后续模型" % total_budget
            sys.stderr.write("[llm] %s\n" % overall_err)
            break
        # 链内动态闸门：上一个模型可能刚刚把同一台主机的闸撞开（它们常常共用
        # api_base），那这个模型的 tries 次就一次都别发了。
        if _bs is not None and _bs.is_host_open(_spec_host(sp)):
            _bs.block(None, tries)
            sys.stderr.write("[llm] 模型 %s 的主机已熔断，跳过（不发请求）\n" % sp.get("name"))
            overall_err = "模型 %s: 主机已熔断，未发请求" % sp.get("name")
            continue
        try:
            _url = sp["api_base"] + sp["endpoint"]
            _payload = json.dumps({
                "model": sp["model_id"],
                "messages": [{"role": "user", "content": prompt}],
                "max_tokens": max_tokens,
                "temperature": temperature,
            }).encode("utf-8")
            last_err = "未知错误"
            for attempt in range(tries):
                if time.time() > deadline:
                    last_err = "总预算 %ds 已耗尽" % total_budget
                    break
                # 同一模型的重试也要让熔断说话：第 1 次就把闸门撞开了，
                # 剩下 2 次（各带退避）纯属又撞两遍同一堵墙。
                if _bs is not None and attempt > 0 and _bs.is_host_open(_spec_host(sp)):
                    last_err += "（主机已熔断，放弃剩余 %d 次重试）" % (tries - attempt)
                    break
                api_key = sp["pool"].pick()
                _hdrs = {"Authorization": "Bearer " + api_key,
                         "Content-Type": "application/json"}
                # 重试必须绕过网关缓存：命中缓存时 3 次重试拿到的是字节级相同的同一份
                # 响应，看起来像"模型稳定地给错"，实际一次都没重新请求。
                # 本地 8797 识别 X-EG-NoCache 后跳过读/写缓存；其它上游忽略该头。
                if attempt > 0:
                    _hdrs["X-EG-NoCache"] = "1"
                # P14 一次出：正常请求不带任何 P15 头。P15 契约头只在失败兜底重投时附加。
                req = urllib.request.Request(
                    _url, data=_payload, headers=_hdrs, method="POST",
                )
                try:
                    proxy = effective_proxy(cfg)
                    if proxy:
                        opener = urllib.request.build_opener(
                            urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
                        with opener.open(req, timeout=timeout) as resp:
                            _warn_reroute(sp, getattr(resp, "headers", None))
                            body = resp.read().decode("utf-8")
                    else:
                        with urllib.request.urlopen(req, timeout=timeout) as resp:
                            _warn_reroute(sp, getattr(resp, "headers", None))
                            body = resp.read().decode("utf-8")
                    # P1：成功即清零该 key 的失败计数 / 冷却（网络抖动不误伤）
                    # hasattr 防御：外部塞进来的旧 spec 可能用无 note_* 的 pool。
                    if hasattr(sp["pool"], "note_success"):
                        sp["pool"].note_success(api_key)
                    # P0-3 usage 记账：解析响应里的 token 数落账本，失败静默。
                    if _note_usage is not None:
                        try:
                            _rd = _current_run_dir()
                            if _rd:
                                _ustate = os.path.join(_rd, ".usage.jsonl")
                                _uresp = json.loads(body)
                                _note_usage(_uresp, model=str(sp.get("model_id") or ""),
                                            kind="llm", state_path=_ustate)
                        except Exception:
                            pass
                    # P15 智能兜底：P14 一次出成功但被预算截断（半截 JSON）时，重投一次。
                    if long_on and _p15_should_retry(200, body, _p15_finish_reason(body)):
                        sys.stderr.write("[llm:%s] 输出被截断(length)，启用 P15 兜底重投一次\n"
                                         % sp.get("name"))
                        _fb = _p15_retry_once(_url, _payload, cfg, _hdrs, long_timeout, sp)
                        if _fb is not None:
                            return _fb
                        sys.stderr.write("[llm:%s] P15 兜底未成功，沿用本次截断结果\n"
                                         % sp.get("name"))
                    _out = _extract_llm_content(body)
                    if _looks_like_echo(_out):
                        last_err = "模型复述提示词、未输出正文（%d 字）" % len(str(_out))
                        sys.stderr.write("[llm:%s] %s，换下一个模型\n"
                                         % (sp.get("name"), last_err))
                        break
                    # 成功即复位该主机：这台能通，之前攒的失败不该再关着它的闸
                    if _bs is not None:
                        _bs.feed(True, host=_spec_host(sp))
                    return _out
                except urllib.error.HTTPError as e:
                    # P1：按状态记账（401/403/quota 立即冷却），不改重试/deadline 逻辑
                    _eb_full = e.read().decode("utf-8", "replace")
                    _etype, _retry = "", 0
                    try:
                        _ej = json.loads(_eb_full).get("error") or {}
                        _etype = str(_ej.get("type") or "")
                        _retry = int(_ej.get("retry_after_sec") or 0)
                    except Exception:
                        pass
                    if hasattr(sp["pool"], "note_fail"):
                        sp["pool"].note_fail(api_key, e.code, _etype, _retry)
                    # P15 智能兜底：仅 413 output_budget_deadlock（P14 无人能一次承接）时重投一次。
                    # 其它 HTTP 错误（401/429/500…）是故障转移链的职责，不在这里兜。
                    if long_on and _p15_should_retry(e.code, _eb_full, ""):
                        sys.stderr.write("[llm:%s] P14 输出预算死局(413)，启用 P15 兜底重投一次\n"
                                         % sp.get("name"))
                        _fb = _p15_retry_once(_url, _payload, cfg, _hdrs, long_timeout, sp)
                        if _fb is not None:
                            return _fb
                    last_err = "HTTP %s: %s" % (e.code, _eb_full[:200])
                except Exception as e:
                    # P1：网络层异常也记账，走连败阈值
                    if hasattr(sp["pool"], "note_fail"):
                        sp["pool"].note_fail(api_key, None)
                    last_err = str(e)[:200]
                # 每次失败都喂一次指纹。413（output_budget_deadlock）不算：
                # 那是「这个 prompt 没人接得下」，换模型是正当的，不该关掉好主机。
                # ★ 必须把 api_base 拼进去：urllib 的 "HTTP Error 403: Forbidden"
                #   和 "urlopen error [WinError 10060] ..." 都**不带 URL**，只喂原文
                #   抽不出主机 —— 指纹退化成 "HTTP 403"，所有主机共用一个桶，
                #   分桶就白做了（这是本批实测抓出来的第一个坑）。
                if _bs is not None and "HTTP 413" not in last_err:
                    _just = _bs.feed(False, "%s %s" % (last_err, sp.get("api_base") or ""),
                                     host=_spec_host(sp))
                    if _just:
                        sys.stderr.write(
                            "[llm] 同因熔断开闸：%s —— 后续同类请求不再发出"
                            "（llm_circuit=off / llm_circuit_n 可调）\n" % _just)
                if attempt < tries - 1:
                    sys.stderr.write("[llm:%s] 第 %d 次调用失败（%s），重试中\n" % (sp.get("name"), attempt + 1, last_err))
                    _sleep = 5 * (attempt + 1)
                    if time.time() + _sleep > deadline:
                        # 退避也会超出总预算 → 不再等，直接进入下一个模型
                        last_err += "（预算不足，未再重试）"
                        break
                    time.sleep(_sleep)
            overall_err = "模型 %s: %s" % (sp.get("name"), last_err)
            sys.stderr.write("[llm] 模型 %s 连续失败，尝试故障转移下一个模型\n" % sp.get("name"))
        except Exception as e:
            overall_err = "模型 %s: %s" % (sp.get("name"), str(e)[:200])
    raise RuntimeError("LLM 调用失败（已尝试 %d 个模型）: %s"
                       % (len(live), overall_err))


def _call_agnes_text(prompt, cfg, spec, max_tokens=16384):
    """调对话模型的 chat completions，返回正文文本（统一走模型配置里的 llm_profile）。"""
    return _llm_chat(prompt, cfg, spec, max_tokens=max_tokens)


# ── 逐集 LLM 的并发调度 ────────────────────────────────────────────────
# ④ 剧本填充 / ⑦ 分镜切镜都是「每集一次 LLM 调用，最后统一写文件」，
# 且单集 prompt 只吃该集自身的大纲/剧本资料 + 静态 id 字典，彼此没有上下文依赖
# （没有「承接上一集」这种引用），因此可以在不改变输出语义的前提下并发。
# 注意：并发收益还取决于上游 —— 8797 free-llm-gateway 对未配置
# max_concurrency 的组用 threading.Lock() 包住整个上游请求，会自行串行化。

def llm_concurrency(cfg=None, default=3, cap=6):
    """逐集 LLM 并发路数：cfg.llm_concurrency > 环境变量 > default。

    设为 1 即完全退回旧的串行行为；cap 防止把上游网关/账号打挂。
    """
    v = None
    if isinstance(cfg, dict):
        v = cfg.get("llm_concurrency")
    if v in (None, ""):
        v = os.environ.get("SHUOHAO_LLM_CONCURRENCY")
    try:
        n = int(v)
    except (TypeError, ValueError):
        n = default
    return max(1, min(cap, n))


def parallel_map(items, worker, concurrency=1, should_stop=None):
    """对「逐项互不依赖」的任务做受限并发，返回与 items 顺序一致的结果列表。

    - concurrency<=1 或只有一项：直接在当前线程串行执行，不建线程池，100% 兼容旧行为。
    - 滑动窗口：完成一个补一个，不让批内最慢的一项拖住整批。
    - should_stop() 为真时不再提交新任务；已在途的 HTTP 请求无法中断，会等它跑完，
      未提交的位置留 None，由调用方按「取消」处理。
    - worker 应自行吞异常并返回结果；这里再兜一层，异常记为该位置 None 并打日志，
      避免某一集把整批结果带崩。
    """
    from concurrent.futures import ThreadPoolExecutor, FIRST_COMPLETED, wait
    items = list(items)
    n = len(items)
    out = [None] * n
    if n == 0:
        return out
    if concurrency <= 1 or n == 1:
        for i, item in enumerate(items):
            if should_stop and should_stop():
                break
            try:
                out[i] = worker(item)
            except Exception as e:
                sys.stderr.write("[llm-parallel] 任务异常: %s\n" % str(e)[:200])
        return out
    # 线程池 worker 不会自动继承主线程的 thread-local：run_dir 空了 usage 不记账，
    # job_id 空了 run.log 写不进去。提交前快照，initializer 在每条 worker 线程启动时恢复。
    _ctx_run_dir = _current_run_dir()
    _ctx_job_id = _current_job_id()

    def _inherit_context():
        if _ctx_run_dir:
            _set_current_run_dir(_ctx_run_dir)
        if _ctx_job_id:
            _set_current_job(_ctx_job_id)

    with ThreadPoolExecutor(max_workers=min(concurrency, n),
                            initializer=_inherit_context) as ex:
        it = iter(enumerate(items))
        pending = {}

        def _submit_next():
            if should_stop and should_stop():
                return False
            try:
                i, item = next(it)
            except StopIteration:
                return False
            pending[ex.submit(worker, item)] = i
            return True

        for _ in range(min(concurrency, n)):
            if not _submit_next():
                break
        while pending:
            done, _ = wait(list(pending), return_when=FIRST_COMPLETED)
            for fut in done:
                i = pending.pop(fut)
                try:
                    out[i] = fut.result()
                except Exception as e:
                    sys.stderr.write("[llm-parallel] 任务异常: %s\n" % str(e)[:200])
                _submit_next()
    return out
