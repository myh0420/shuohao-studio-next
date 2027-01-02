#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P188 从 provider_gen.py 拆出的命令行入口：image / video 两个子命令

拆出原因：provider_gen.py 到 2678 行、94 个顶层符号、69 个函数，最大函数 main 313 行；
出图/出视频八种 provider、异步回调、key 池、错误分类、ComfyUI 工作流全挤在一个文件里，
加一个 provider 就要在 2600 行里找落点。按函数级依赖图切成 11 块（组级 DAG 无环，
ORDER：state → asyncflow → errors → keypool → httpc → imageprov → comfy → videoprov
→ factory → artgen → cli），本文件是 cli 块。函数体与原文件逐字一致，只是搬了位置。

依赖 `state`、`errors`、`asyncflow`、`keypool`、`imageprov`、`factory`、`artgen`。对外统一由 provider_gen/__init__.py 门面 re-export，`import provider_gen` 一行不用改。

打桩纪律（P188，同 P187）：本包的可变全局（_DEADLINE / _ASYNC_CFG / _ASYNC_ASSET / _P10_BASES）
与 time 只在 state.py 里有一份，子模块一律 `from . import state as _st` 后写 `_st._DEADLINE`；
`_http` 只在 httpc.py 里有一份，子模块一律 `from . import httpc as _httpm` 后写 `_httpm._http(...)`。
不要在子模块里各自 import 它们 —— 否则拆包后同一个名字会有好几份副本，测试打一处只改到一份。
"""

import sys
import os
import json
import copy
import re
import base64
import hashlib
import random
import threading
import argparse
import urllib.request
import urllib.error
import urllib.parse
from pathlib import Path
from keypool_ledger import (FailureLedger, classify_http, key_from_headers,
                            is_placeholder)
from model_manifest import (auth_header as _mf_auth_header, manifest_for as _mf_manifest_for,
                            cap_refs as _mf_cap_refs, put_refs as _mf_put_refs,
                            resolve_engine_family as _mf_resolve_engine)


from . import state as _st  # noqa: F401  P188 全局面：可变全局与 time 只此一份
from .state import (  # noqa: F401  P188 拆分后按依赖图引用
    MODELS_FILE,
)
from .errors import (  # noqa: F401  P188 拆分后按依赖图引用
    QuotaExhausted,
    _remaining,
)
from .asyncflow import (  # noqa: F401  P188 拆分后按依赖图引用
    AsyncSubmitted,
    _async_record_submitted,
    async_asset,
    configure_async,
)
from .keypool import (  # noqa: F401  P188 拆分后按依赖图引用
    KEYLESS_PLACEHOLDER,
    KEYLESS_PROVIDERS,
    KeyPool,
)
from .imageprov import (  # noqa: F401  P188 拆分后按依赖图引用
    _cap_video_refs,
)
from .factory import (  # noqa: F401  P188 拆分后按依赖图引用
    build_provider,
    load_pool_for_profile,
)
from .artgen import (  # noqa: F401  P188 拆分后按依赖图引用
    gen_images_from_art,
)

# ── CLI ──────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description="统一图片/视频生成层（多 profile + 多 key 随机）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    pi = sub.add_parser("image", help="图片生成（读 art.json）")
    pi.add_argument("--profile", help="models.json 中的 profile 名")
    pi.add_argument("--art", required=True, help="art seed JSON")
    pi.add_argument("--outdir", required=True)
    pi.add_argument("--scene-size", default="1280x720")
    pi.add_argument("--prop-size", default="1024x1024")
    pi.add_argument("--only", default="",
                    help="只出指定 id（逗号分隔，如 S01 或 S01,P02）；补图用，避免整批重出")
    # 显式覆盖
    pi.add_argument("--api-base")
    pi.add_argument("--endpoint")
    pi.add_argument("--model")
    pi.add_argument("--api-key", help="单 key（绕过 credentials 池）")
    pi.add_argument("--fallback-profiles", default="",
                    help="故障转移：逗号分隔的备用 profile 名；主模型超时/503/排队时按序自动切换")
    pi.add_argument("--max-wait", type=int, default=0,
                    help="总时限秒数（0=不限）；图片是一次进程批量出多张，默认不设预算")
    # 异步兜底（可选，不传则行为与旧版 100% 一致）
    pi.add_argument("--callback-base", default="",
                    help="启用异步兜底：给出我方回调地址（如 http://127.0.0.1:8765/api/image-callback）；"
                         "不传则纯同步，payload 不变")
    pi.add_argument("--callback-key", default="",
                    help="回调签名密钥（HMAC-SHA256）；也可用环境变量 SHUOHAO_IMG_CB_KEY")
    pi.add_argument("--run-id", default="", help="本任务 run id（拼 task_id 用，如 run-1795507923-17ec6f00）")
    pi.add_argument("--async-dir", default="", help="异步记录落盘目录（默认 <outdir 上级>/.img-async）")
    pi.add_argument("--async-mode", default="auto", choices=["auto", "sync", "async"],
                    help="auto=能同步就同步、超预算则 202（默认）；sync=强制同步；async=直接排队")
    pi.add_argument("--max-sync-seconds", type=int, default=0,
                    help="覆盖网关的同步等待预算（秒）；0=不传，用网关默认")

    pv = sub.add_parser("video", help="视频生成（给定提示词）")
    pv.add_argument("--profile", help="models.json 中的 profile 名")
    pv.add_argument("--prompt", required=True)
    pv.add_argument("--out", required=True)
    pv.add_argument("--duration", type=int, default=6)
    pv.add_argument("--resolution", default="720P")
    pv.add_argument("--aspect", default="16:9")
    pv.add_argument("--api-base")
    pv.add_argument("--endpoint")
    pv.add_argument("--model")
    pv.add_argument("--api-key", help="单 key（绕过 credentials 池）")
    pv.add_argument("--fallback-profiles", default="",
                    help="故障转移：逗号分隔的备用 profile 名；主模型超时/503/排队时按序自动切换")
    pv.add_argument("--max-wait", type=int, default=0,
                    help="单段视频总时限秒数（0=不限）：网关重试/429 退避/轮询/备用模型共享")
    pv.add_argument("--ref-image", default=None,
                    help="首帧参考图路径（④b 场景图或 ⑧ 关键帧 PNG）；⑩ QC 通过的帧由 board.py 传入。模型不支持时自动回落文生视频")
    pv.add_argument("--ref-images", default=None,
                    help="多图对齐参考（逗号分隔路径），用于 H3 h3Prompt 的 <Picture k> 对齐；需 profile.video.ref_field 已配置")
    pv.add_argument("--ref-field", default=None,
                    help="覆盖 profile.video.ref_field：参考图在请求体里的字段名（如 first_frame_image / reference_images）")
    # 视频异步回调（与图片同一套 P10 契约；不传则纯同步，行为与旧版逐字一致）
    pv.add_argument("--callback-base", default="",
                    help="启用异步回调：我方回调地址（http://127.0.0.1:8765/api/image-callback）；"
                         "不传则提交后原地轮询，payload 不变")
    pv.add_argument("--callback-key", default="",
                    help="回调签名密钥（HMAC-SHA256）；也可用环境变量 SHUOHAO_VID_CB_KEY")
    pv.add_argument("--run-id", default="", help="本任务 run id（拼 task_id 用）")
    pv.add_argument("--async-dir", default="", help="异步记录落盘目录（默认 <out 上级>/.img-async，与图片共用）")
    pv.add_argument("--async-mode", default="async", choices=["auto", "sync", "async"],
                    help="视频默认 async=提交即释放；sync=老行为（原地轮询到出片）")
    pv.add_argument("--max-sync-seconds", type=int, default=0,
                    help="覆盖网关同步等待预算（秒）；0=不传，用网关默认")

    args = ap.parse_args()

    # 异步兜底：仅在显式给了回调地址 + 有 run id + 有 key 时启用。
    # 三者缺一律不启用 → _ASYNC_CFG 保持 None → payload/行为与旧版逐字一致。
    # 2026-11-26 起 image / video 共用同一套契约（视频走「提交即释放 + 回调落盘」），
    # 投递模式按网关 P11 用 `delivery`（图片仍走 `mode`，图片没有自己的生成模式）。
    _ask_async = args.cmd in ("image", "video") and \
        bool((getattr(args, "callback_base", "") or "").strip())
    # 视频 `--async-mode sync` = 要老行为（原地轮询到出片）→ 干脆不启用异步：
    # 否则照样注入回调字段，202 一来自进程就退 3，调用方反而拿不到成品。
    if _ask_async and args.cmd == "video" and \
            (getattr(args, "async_mode", "") or "async") == "sync":
        sys.stderr.write("  按 --async-mode sync 走纯同步（原样轮询到出片）\n")
        _ask_async = False
    if _ask_async:
        _out_dir = getattr(args, "outdir", "") or os.path.dirname(os.path.abspath(args.out))
        _adir = (getattr(args, "async_dir", "") or "").strip() or \
            os.path.join(os.path.dirname(os.path.abspath(_out_dir)), ".img-async")
        # 视频默认 async（提交就释放）；图片保持 auto（能同步就同步）
        _amode = getattr(args, "async_mode", None) or ("auto" if args.cmd == "image" else "async")
        # 视频的回调密钥允许走独立环境变量，避免和图片那套混用
        _ckey = (getattr(args, "callback_key", "") or "").strip()
        if not _ckey and args.cmd == "video":
            _ckey = (os.environ.get("SHUOHAO_VID_CB_KEY") or "").strip()
        if configure_async(args.callback_base, _ckey,
                           getattr(args, "run_id", ""), _adir, _amode,
                           getattr(args, "max_sync_seconds", 0)):
            sys.stderr.write("  异步兜底已启用：mode=%s callback=%s run=%s dir=%s\n"
                             % (_st._ASYNC_CFG["mode"], _st._ASYNC_CFG["callback_base"],
                                _st._ASYNC_CFG["run_id"], _adir))
            if args.cmd == "video":
                # 视频必须登记「这一段的成品该落到哪个 mp4」，回调据此直写
                async_asset(Path(args.out).stem, "视频", os.path.abspath(args.out))
        else:
            sys.stderr.write("  [warn] 异步兜底参数不全（需 callback-base + run-id + key），"
                             "本次走纯同步\n")

    # 总预算：server.py 每段只给 timeout 秒（默认 300s），这里主动留 60s 余量，
    # 让进程能在硬 kill 之前自行收尾、并把机会让给后面的备用模型。
    # 0 表示不设预算（图片是单进程批量出多张，不能按「单张」给预算）。
    _mw = int(getattr(args, "max_wait", 0) or 0)
    if _mw > 0:
        _max_wait = max(30, _mw)
        _st._DEADLINE = _st.time.time() + _max_wait
        sys.stderr.write("  生成预算 %ds（含全部重试与备用模型）\n" % _max_wait)
    else:
        _st._DEADLINE = None

    # 显式 key 池
    if getattr(args, "api_key", None):
        pool = KeyPool([args.api_key])
        explicit = None
        if args.api_base and args.endpoint and args.model:
            explicit = {"api_base": args.api_base, "endpoint": args.endpoint, "model_id": args.model, "provider": args.profile or "agnes"}
        else:
            if not args.profile:
                sys.stderr.write("错误：需 --profile 或 --api-base/--endpoint/--model\n")
                sys.exit(2)
    else:
        if not args.profile:
            sys.stderr.write("错误：需 --profile 或 --api-key\n")
            sys.exit(2)
        explicit = None

    models_cfg = {}
    if MODELS_FILE.exists():
        try:
            models_cfg = json.loads(MODELS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass

    if not getattr(args, "api_key", None):
        pool = load_pool_for_profile(args.profile, models_cfg,
                                     "video" if args.cmd == "video" else "image")

    # 免 key 引擎（本地网关/ComfyUI 等）无需外部 key：用占位池通过空池校验，
    # 适配器内部不发 Authorization 头，直接调用本地/内网服务。
    if not args.api_key:
        _pcfg = models_cfg.get("profiles", {}).get(args.profile or "", {})
        _prov = _pcfg.get("provider") or (args.profile or "")
        if (not pool) and _prov in KEYLESS_PROVIDERS:
            pool = KeyPool([KEYLESS_PLACEHOLDER])

    if not pool:
        sys.stderr.write("错误：profile %s 无可用 key（请在 credentials.json 配置或传 --api-key）\n" % args.profile)
        sys.exit(2)

    mtype = "image" if args.cmd == "image" else "video"
    # 故障转移链：主 profile（或显式覆盖）在前，--fallback-profiles 里的备用在后。
    fb_list = [p.strip() for p in (args.fallback_profiles or "").split(",") if p.strip()]
    # 构造 provider 列表：第一个用显式覆盖或主 profile，其余用 fallback 名
    providers = []
    if explicit:
        providers.append(build_provider(None, mtype, models_cfg, pool, explicit))
    else:
        try:
            providers.append(build_provider(args.profile, mtype, models_cfg, pool, None))
        except Exception as e:
            sys.stderr.write("主 profile %s 不可用：%s\n" % (args.profile, e))
    for fp in fb_list:
        if fp == (args.profile if not explicit else explicit.get("provider")):
            continue
        try:
            _fp_cfg = models_cfg.get("profiles", {}).get(fp, {})
            _fp_prov = _fp_cfg.get("provider") or fp
            if not explicit and _fp_prov in KEYLESS_PROVIDERS:
                fb_pool = KeyPool([KEYLESS_PLACEHOLDER])  # 免 key 引擎（本地网关/ComfyUI）直接可用
            else:
                fb_pool = load_pool_for_profile(fp) if not explicit else pool
            if not fb_pool:
                sys.stderr.write("  [fallback] 跳过 %s（无可用 key）\n" % fp)
                continue
            providers.append(build_provider(fp, mtype, models_cfg, fb_pool, None))
        except Exception as e:
            sys.stderr.write("  [fallback] 跳过 %s（%s）\n" % (fp, e))

    if not providers:
        sys.stderr.write("错误：没有任何可用模型（主模型或备用模型均不可用）\n")
        sys.exit(2)

    # CLI --ref-field 覆盖所有 provider 的字段名（便于 H3 首次接通时试字段，
    # 不必改 config/models.json）。只覆盖显式传了的，避免扰动既有链路。
    _cli_ref_field = str(getattr(args, "ref_field", "") or "").strip()
    if _cli_ref_field:
        for _p in providers:
            _p.ref_field = _cli_ref_field
            if not _p.supports_ref_image:
                _p.supports_ref_image = True
                _p.ref_mode = "single"

    def _gen_with_fallback(gen_fn, *gen_args):
        """对 providers 逐个尝试；主模型失败（超时/503/队列）自动切下一个，不干等。

        所有模型共享 _DEADLINE：第一个模型若把预算吃满，后面就不再空转，
        直接抛出带预算信息的错误，让上层能区分「模型全挂」和「上游配额耗尽」。
        全部失败时抛「汇总错误」（列出每个模型的失败原因），而不是只抛最后一个 —
        否则 ④b 日志只剩 HTTP 400，前面的 429 配额耗尽 / 401 凭据失效全被吞掉，
        用户根本不知道要去配哪个 key。
        """
        last = None
        failures = []
        for idx, prov in enumerate(providers):
            rem = _remaining()
            if rem <= 5:
                raise RuntimeError("生成预算耗尽（剩 %.0fs），未再尝试余下 %d 个备用模型"
                                   % (max(0, rem), len(providers) - idx))
            label = prov.model_id or ("<无model_id:%s>" % type(prov).__name__)
            try:
                sys.stderr.write("  使用模型[%d/%d]: %s (%s)\n"
                                 % (idx + 1, len(providers), label, type(prov).__name__))
                return gen_fn(prov, *gen_args)
            except AsyncSubmitted:
                # 202 是「已受理」不是「这个模型挂了」：必须原样上抛，
                # 绝不能落到下面的 except Exception 里去切下一个模型。
                raise
            except Exception as e:
                last = e
                why = "上游配额耗尽" if isinstance(e, QuotaExhausted) else "失败"
                msg = str(e)[:160]
                failures.append("%s %s：%s" % (label, why, msg))
                sys.stderr.write("  [fallback] 模型 %s %s：%s；尝试下一个\n" % (label, why, msg))
        if failures:
            raise RuntimeError("所有出图模型均失败（%d/%d）｜ " % (len(failures), len(providers))
                               + " ｜ ".join(failures)) from last
        raise RuntimeError("没有可用出图模型")

    try:
        if args.cmd == "image":
            def _img_gen(prompt, neg, size):
                return _gen_with_fallback(lambda p: p.generate(prompt, neg, size))
            _only_ids = [x.strip() for x in (getattr(args, "only", "") or "").split(",") if x.strip()]
            gen_images_from_art(_img_gen, args.art, args.outdir, args.scene_size, args.prop_size,
                                only_ids=_only_ids)
        else:
            # 视频：首帧参考图 / 多图对齐。provider 内部按 capability() 决定接受或告警，
            # 不再无条件 set_ref_image 然后静默吞（2026-11-25）。
            ref = getattr(args, "ref_image", None)
            refs_multi = [x.strip() for x in (getattr(args, "ref_images", "") or "").split(",") if x.strip()]

            def _vid_gen(prompt, duration, resolution, aspect):
                def _call(p):
                    if ref:
                        try:
                            p.set_ref_image(ref)
                        except Exception:
                            pass
                    if refs_multi and getattr(p, "ref_field", None):
                        # H3 多图对齐：字段由 profile.video.ref_field / --ref-field 指定。
                        # 用实例属性存 data URL 列表，各 provider 的 _generate_with_key
                        # 在 ref_field 存在时读取（minimax 已支持，其余按需扩展）。
                        try:
                            import base64 as _b64
                            # 先按「该模型的上限」裁剪再读盘编码：agnes 视频只收 5 张，
                            # 第 6 张会让整段 400（2026-12-17），也白读一次盘。
                            _refs_for_p = _cap_video_refs(refs_multi, getattr(p, "model_id", ""))
                            _arr = []
                            for _rp in _refs_for_p:
                                _fp = Path(_rp)
                                if not _fp.exists():
                                    continue
                                _ext = (_fp.suffix.lower().lstrip(".") or "png")
                                if _ext == "jpg":
                                    _ext = "jpeg"
                                _arr.append("data:image/%s;base64,%s"
                                            % (_ext, _b64.b64encode(_fp.read_bytes()).decode("ascii")))
                            if _arr:
                                p.ref_images_data = _arr
                                p.supports_ref_image = True
                        except Exception as _e:
                            sys.stderr.write("  [warn] 多图参考载入选 skipped：%s\n" % str(_e)[:160])
                    return p.generate(prompt, duration, resolution, aspect)
                return _gen_with_fallback(_call)
            try:
                data = _vid_gen(args.prompt, args.duration, args.resolution, args.aspect)
            except AsyncSubmitted as _a:
                # 已提交 = 不是失败。落一条记录（含 dest），由网关终态回调把 mp4 写进来。
                # 退出码 3 是与调用方的约定：board 见到 3 就知道「本段在排队」，
                # 既不算失败（不触发熔断），也不当成功（不急着做质感/合集）。
                _async_record_submitted(_a)
                print("⏳ 视频已提交异步生成：task_id=%s%s" % (
                    _a.task_id, ("，eta≈%ss" % _a.eta) if _a.eta else ""))
                print("   网关出片后回调直写：%s" % args.out)
                print("   退出码 3＝已提交（不是失败），调用方请继续提交下一段")
                sys.exit(3)
            with open(args.out, "wb") as f:
                f.write(data)
            print("✓ 视频已保存: %s (%d bytes)" % (args.out, len(data)))
    except Exception as e:
        sys.stderr.write("生成失败: %s\n" % e)
        # 按错误类型给出可操作提示：以前只有一句 HTTP 400/429，用户不知道该配哪个 key、
        # 还是该起哪个服务。这里把「该做什么」直接写进日志（④b 告警会透传这段）。
        _msg = str(e)
        _hints = []
        if "401" in _msg or "Unauthorized" in _msg:
            _hints.append("凭据失效(401) → 在 webapp/credentials.json 更新 agnes / 对应 profile 的 API key")
        if "429" in _msg or "配额" in _msg or "QuotaExhausted" in _msg or "上游" in _msg:
            _hints.append("网关上游配额耗尽(429) → 8798 网关当前无可用图片上游，需配上游 key 或启动 local-comfyui")
        if "400" in _msg or "checkpoint" in _msg or "Bad Request" in _msg:
            _hints.append("工作流被拒(400) → 确认 ComfyUI 已加载 checkpoint 且 /object_info 可读")
        if "comfyui" in _msg.lower() or "ComfyUI" in _msg:
            _hints.append("ComfyUI 兜底 → 需本机 8188 已启动并在界面加载过模型")
        for _h in _hints:
            sys.stderr.write("  → 排查提示: %s\n" % _h)
        sys.exit(1)
