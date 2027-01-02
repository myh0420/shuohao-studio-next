#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P188 从 provider_gen.py 拆出的视频 provider：基类与 agnes / seedance / minimax / media-gateway / comfyui / ark 六个实现

拆出原因：provider_gen.py 到 2678 行、94 个顶层符号、69 个函数，最大函数 main 313 行；
出图/出视频八种 provider、异步回调、key 池、错误分类、ComfyUI 工作流全挤在一个文件里，
加一个 provider 就要在 2600 行里找落点。按函数级依赖图切成 11 块（组级 DAG 无环，
ORDER：state → asyncflow → errors → keypool → httpc → imageprov → comfy → videoprov
→ factory → artgen → cli），本文件是 videoprov 块。函数体与原文件逐字一致，只是搬了位置。

依赖 `errors`、`asyncflow`、`httpc`、`imageprov`、`comfy`。对外统一由 provider_gen/__init__.py 门面 re-export，`import provider_gen` 一行不用改。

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
from . import httpc as _httpm  # noqa: F401  P188 出海面：_http 只此一份
from .errors import (  # noqa: F401  P188 拆分后按依赖图引用
    QuotaExhausted,
    _begin_poll_phase,
    _remaining,
    is_ref_unsupported_error,
    with_key_rotation,
)
from .asyncflow import (  # noqa: F401  P188 拆分后按依赖图引用
    AsyncSubmitted,
    async_allowed_for_url,
    async_task_id,
    video_post_timeout,
    video_task_wait,
)
from .imageprov import (  # noqa: F401  P188 拆分后按依赖图引用
    _cap_video_refs,
)
from .comfy import (  # noqa: F401  P188 拆分后按依赖图引用
    _comfy_ckpt,
)
from . import errors as _errm  # noqa: F401  P188 打桩入口（_budget_sleep 的唯一一份）

class VideoProvider:
    kind = "video"

    # ── 参考图能力声明（2026-11-25）─────────────────────────────
    # 历史上 CLI 对每个 provider 都调 set_ref_image()，注释声称「不支持时自动回落」，
    # 但回落只在 _generate_with_key 抛异常时触发；minimax_h3 / fal seedance /
    # comfyui_local 的适配器压根不读 self.ref_image → 静默吞掉，日志与报告都显示
    # 「首帧已用」，实际是纯文生视频。这里把能力显式化：不支持的 provider 直接
    # 拒绝并打印告警，让 ⑨ 步骤 stderr 与报告能看见，不再假装生效。
    #   supports_ref_image: 该引擎是否接受首帧参考图
    #   ref_image_field:    仅供诊断/文档，真正拼 payload 的逻辑在各子类里
    #   ref_mode:           "single"（一张首帧）/ "multi"（多图对齐，暂未落地）
    supports_ref_image = False
    ref_image_field = None
    ref_mode = "none"

    def __init__(self, api_base, model_id, endpoint, pool, opts=None, manifest=None):
        self.api_base = api_base.rstrip("/")
        self.model_id = model_id
        self.endpoint = endpoint
        self.pool = pool
        self.manifest = manifest or {}
        # profile.video.ref_field 可覆盖默认参考图字段名（H3 各聚合网关字段名不一，
        # 留配置项让实际部署按上游契约填，不臆造）。未配置时退回类默认值。
        _opts = opts or {}
        self.opts = _opts
        self.ref_field = _opts.get("ref_field") or self.ref_image_field
        # profile.video.ref_mode 可显式切到 reference（多图参考，不锁首帧）；
        # ref_images_field 覆写 images 数组字段名（默认 images），便于网关适配。
        if str(_opts.get("ref_mode") or "").lower() in ("reference", "multi", "refs"):
            self.ref_mode = "reference"
        # 类级默认不支持、但 profile 显式配了 ref_field 时按「部署方已确证契约」放行。
        # 这样 H3 不用改代码就能在确认字段后启用，未配置时仍保持告警。
        if not self.supports_ref_image and self.ref_field:
            self.supports_ref_image = True
            if self.ref_mode == "none":
                self.ref_mode = "single"
        # 首帧参考图（data URL）。None = 纯文生视频。
        # 用途：把 ④b 出的场景图作为首帧，锁住同一场景在不同分镜里的空间与光比，
        # 否则「同一座演武台」在十段视频里会长出十种样子。
        self.ref_image = None
        # 本次是否因能力不足拒绝过参考图（CLI 汇总告警用）
        self.ref_rejected_reason = None
        # H3 多图对齐数据（CLI --ref-images 填入），单图链路不用
        self.ref_images_data = None

    def _auth_headers(self, key):
        """与 ImageProvider 同契约：manifest.auth 决定 bearer/key/none。"""
        h = {"Content-Type": "application/json"}
        h.update(_mf_auth_header(self.manifest, key))
        return h

    def capability(self):
        """给 ⑨ / 报告用的能力快照，避免调用方硬编码引擎名。
        必须是实例方法：profile.video.ref_field 会在实例级开启原本不支持的引擎，
        类方法读不到该覆盖（2026-11-25 踩过）。"""
        return {"supports_ref_image": bool(self.supports_ref_image),
                "ref_image_field": self.ref_field or self.ref_image_field,
                "ref_mode": self.ref_mode}

    def set_ref_image(self, path):
        """载入首帧参考图。不支持的引擎明确告警并返回 False（不再静默吞）。"""
        if not path:
            return False
        if not self.supports_ref_image:
            self.ref_rejected_reason = (
                "%s 不支持首帧/参考图（ref_mode=%s），已按纯文生视频生成；"
                "若要锁构图请改用 agnes/media-gateway-video 或方舟 seedance"
                % (type(self).__name__, self.ref_mode))
            print("[warn] " + self.ref_rejected_reason, file=sys.stderr)
            return False
        try:
            fp = Path(path)
            if not fp.exists() or not fp.is_file():
                return False
            ext = (fp.suffix.lower().lstrip(".") or "png")
            if ext == "jpg":
                ext = "jpeg"
            b64 = base64.b64encode(fp.read_bytes()).decode("ascii")
            self.ref_image = "data:image/%s;base64,%s" % (ext, b64)
            return True
        except Exception:
            self.ref_image = None
            return False

    def generate(self, prompt, duration, resolution, aspect):
        def _attempt(key):
            if self.ref_image:
                try:
                    return self._generate_with_key(key, prompt, duration, resolution, aspect)
                except QuotaExhausted:
                    # 配额耗尽是终态，换一种入参再打一次只会白烧预算
                    raise
                except Exception as e:
                    # 【不能无差别回落】2026-11-28 实测：上游 503「视频队列已满」被当成
                    # 「模型不支持首帧」→ 悄悄丢掉关键帧改文生视频 → 83 段里出片的 8 段
                    # 全部人物/场景对不上。只有「上游明确拒绝首帧这个入参」才允许回落；
                    # 队列满 / 限流 / 超时这类临时故障必须原样抛给上层重试，首帧必须保留。
                    if not is_ref_unsupported_error(e):
                        raise
                    print("[warn] 首帧入参被上游拒绝，回落文生视频：%s" % str(e)[:200],
                          file=sys.stderr)
                    self.ref_image = None
            return self._generate_with_key(key, prompt, duration, resolution, aspect)

        return with_key_rotation(self.pool, _attempt, tag="出视频")

    def _generate_with_key(self, key, prompt, duration, resolution, aspect):
        raise NotImplementedError


class AgnesVideoProvider(VideoProvider):
    supports_ref_image = True
    # Agnes 官方契约（agnes-video-2.5(-flash) §模式专用参数）：单图/首尾帧 = keyframe，
    # 首帧字段 first_frame（string，dataURI 或 URL 均可，网关实测 base64 首帧 200 出片）；
    # reference 是多图参考（images 数组），不是单张首帧。旧版写成 mode=reference + image
    # 会被上游归一成 keyframe，再撞「keyframe mode cannot set aspect_ratio」400。
    ref_image_field = "first_frame"
    ref_mode = "single"

    def _reference_payload(self, payload):
        """多图参考模式：文字提示词 + 人物/场景参考图数组，不锁第一帧。

        首帧模式让输出「续拍」输入图，人物一动就崩；reference 模式把图当风格/身份
        参考，画面按提示词重新生成，人物造型与场景一致性更好。契约取自 Agnes
        §模式专用参数：mode=reference + images（dataURI 数组）。
        images 字段名可用 profile.video.ref_images_field 覆盖，便于网关差异适配。
        """
        arr = list(getattr(self, "ref_images_data", None) or [])
        if not arr:
            return False
        # 兜底：/v1/videos 的 images 只收 5 张，6 张整段 400（2026-12-17 实测）。
        # 调用方（⑨）已按 video_ref_max 组图，这里防任何旁路（CLI/单段重跑）绕过。
        arr = _cap_video_refs(arr, self.model_id)
        field = str((self.opts.get("ref_images_field") if isinstance(getattr(self, "opts", None), dict) else None)
                    or "images")
        payload["mode"] = "reference"
        payload[field] = arr
        # reference 模式画幅由 aspect_ratio 决定（不像 keyframe 跟随输入图）。
        return True

    def _generate_with_key(self, key, prompt, duration, resolution, aspect):
        url = self.api_base + "/v1/videos"
        payload = {"model": self.model_id, "prompt": prompt, "mode": "text",
                   "seconds": str(max(4, min(12, duration))), "size": resolution}
        # 显式 reference 模式（profile.video.ref_mode=reference + --ref-images）优先于首帧：
        # 多图当身份/场景参考，不锁首帧。没有多图时回落下面的首帧/纯文逻辑。
        if getattr(self, "ref_mode", "") == "reference" and self._reference_payload(payload):
            pass
        elif getattr(self, "ref_image", None):
            # 首帧模式：输出画幅跟随输入图，**禁止传 aspect_ratio**（上游硬校验 400）。
            # 字段名允许 profile.video.ref_field 覆盖；默认 first_frame。
            payload["mode"] = "keyframe"
            payload[getattr(self, "ref_field", None) or "first_frame"] = self.ref_image
        else:
            # 纯文生视频才由 aspect_ratio 决定画幅。
            payload["aspect_ratio"] = aspect
        headers = self._auth_headers(key)
        resp = self._submit_video(url, payload, headers)
        vid = (resp.get("video_id") or resp.get("id") or (resp.get("data") or [{}])[0].get("id"))
        direct = (resp.get("url") or (resp.get("data") or [{}])[0].get("url"))
        if direct:
            return _httpm._download(direct, headers)
        if not vid:
            raise RuntimeError("agnes 视频无 video_id: %s" % json.dumps(resp)[:300])
        poll = self.api_base + "/agnesapi"
        _begin_poll_phase()
        for _ in range(60):
            q = urllib.parse.urlencode({"video_id": vid, "model_name": self.model_id})
            r2 = _httpm._http("GET", poll + "?" + q, None, headers, timeout=60)
            vurl = (r2.get("video_url") or r2.get("output_url") or r2.get("url"))
            if vurl:
                return _httpm._download(vurl, headers)
            if r2.get("status") == "failed":
                raise RuntimeError("agnes 视频失败: %s" % r2.get("error", ""))
            _errm._budget_sleep(10)
        raise RuntimeError("agnes 视频轮询超时")

    @staticmethod
    def _submit_video(url, payload, headers, timeout=300):
        """提交视频；上游「队列满(503 video_queue_full)」在专属预算内反复重提。

        2026-12-16 实测：agnes 直连视频是免费队列，高峰期几乎一直满。旧版把 503
        当普通限流，_http 内部 4 次退避（约 150s）后就抛「重试耗尽」，整段作废；
        实际等 3~8 分钟队列就会腾出空位。这里把「等队列」与「等出片」分开预算：
        提交阶段最多等 SHUOHAO_VIDEO_QUEUE_WAIT 秒（默认 1200），期间按 15s 递增
        到 90s 的节奏重提，日志逐次可见；超出预算才真正失败。
        """
        budget = float(os.environ.get("SHUOHAO_VIDEO_QUEUE_WAIT", "1200") or 1200)
        end = _st.time.time() + max(60.0, budget)
        attempt = 0
        while True:
            try:
                return _httpm._http("POST", url, payload, headers, timeout=timeout,
                             queue_fail_fast=True)
            except Exception as e:  # noqa: BLE001
                msg = str(e or "")
                full = ("video_queue_full" in msg or "queue is full" in msg
                        or "队列已满" in msg)
                if not full:
                    raise
                attempt += 1
                wait = min(15 * attempt, 90)
                # 2026-12-18：队满最多等 2 轮（15+30=45s）。旧版靠 `_remaining()` 夹，
                # 会在队满上先耗掉 150s 再放弃，把同段 fallback 通道的提交预算饿死
                # （竖屏试跑 E01-02：模型1 队满耗 150s → 本地网关只剩 <8s → 整段 warn）。
                # 队列满说明这条路当下不可用，快速交给下一条通道才有意义。
                if attempt > 2 or _st.time.time() + wait >= end or wait >= _remaining():
                    sys.stderr.write("  [warn] 视频队列持续满（已等 %d 轮），放弃本次提交\n"
                                     % attempt)
                    raise
                sys.stderr.write("  视频队列满，%ds 后重提（第 %d 轮）\n" % (wait, attempt))
                _st.time.sleep(wait)


class SeedanceVideoProvider(VideoProvider):
    """fal.ai Seedance。auth: Key <key>；异步队列：POST 返回 status_url 后轮询。

    2026-11-25 补参考图：fal 的 seedance 入站接受 image_url（单图 URL/data URI）。
    字段名可用 profile.video.ref_field 覆盖；默认 image_url。
    """
    supports_ref_image = True
    ref_image_field = "image_url"
    ref_mode = "single"

    def _generate_with_key(self, key, prompt, duration, resolution, aspect):
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        payload = {"prompt": prompt, "duration": max(4, min(12, duration)), "resolution": resolution}
        if getattr(self, "ref_image", None):
            payload[self.ref_field or "image_url"] = self.ref_image
        headers = self._auth_headers(key)
        resp = _httpm._http("POST", url, payload, headers, timeout=300)
        # fal：可能直接给 video.url，或给 status_url 轮询
        if isinstance(resp, dict):
            if resp.get("video") and resp["video"].get("url"):
                return _httpm._download(resp["video"]["url"], headers)
            if resp.get("url"):
                return _httpm._download(resp["url"], headers)
            status_url = resp.get("status_url") or (resp.get("request_id") and (self.api_base + "/requests/" + resp["request_id"] + "/status"))
            if status_url:
                _begin_poll_phase()
                for _ in range(60):
                    r2 = _httpm._http("GET", status_url, None, headers, timeout=60)
                    out = (r2.get("output") or r2)
                    if isinstance(out, dict) and out.get("video") and out["video"].get("url"):
                        return _httpm._download(out["video"]["url"], headers)
                    if r2.get("status") in ("COMPLETED",) and r2.get("output", {}).get("video", {}).get("url"):
                        return _httpm._download(r2["output"]["video"]["url"], headers)
                    if r2.get("status") == "FAILED":
                        raise RuntimeError("seedance 失败: %s" % json.dumps(r2)[:300])
                    _errm._budget_sleep(10)
                raise RuntimeError("seedance 轮询超时")
        raise RuntimeError("seedance 返回无法解析: %s" % json.dumps(resp, ensure_ascii=False)[:300])


class MinimaxVideoProvider(VideoProvider):
    """MiniMax H3。auth: Bearer <key>；POST 拿 task_id 后 retrieve 轮询。

    参考图字段各家聚合网关不一致（image_urls / reference_images / refers[] /
    content[].role / first_frame_image 都见过），本项目直连 api.minimaxi.com
    没有可确证的契约，因此默认 ref_field=None = 声明不支持并告警。
    部署方若确认了自家端点字段，在 config/models.json 的 profile.video 里写
    `"ref_field": "first_frame_image"`（或实际字段名）即可启用单图首帧。
    多图对齐（h3Prompt 的 <Picture k>）暂时没有可靠字段，不做臆造实现。
    """
    supports_ref_image = False
    ref_image_field = None
    ref_mode = "none"

    def _generate_with_key(self, key, prompt, duration, resolution, aspect):
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        payload = {"model": self.model_id, "prompt": prompt, "duration": max(4, min(12, duration))}
        # 仅在部署方显式配置了 ref_field 时才带参考图；字段值形态按 H3 常见的
        # 「字符串数组」传（image_urls / reference_images 都接受数组）。
        # h3Prompt 的 <Picture k> 对应 ref_images_data[0..]，同段 cut 顺序由 board.py 给。
        if getattr(self, "ref_field", None):
            _multi = getattr(self, "ref_images_data", None)
            if _multi:
                payload[self.ref_field] = _multi
            elif getattr(self, "ref_image", None):
                payload[self.ref_field] = [self.ref_image]
        headers = self._auth_headers(key)
        resp = _httpm._http("POST", url, payload, headers, timeout=300)
        task_id = (resp.get("task_id") or resp.get("id") or (resp.get("data") or {}).get("task_id"))
        if not task_id:
            # 某些实现直接返回 url
            if resp.get("video_url") or resp.get("url"):
                return _httpm._download(resp.get("video_url") or resp.get("url"), headers)
            raise RuntimeError("minimax 无 task_id: %s" % json.dumps(resp)[:300])
        # 轮询
        _begin_poll_phase()
        for _ in range(60):
            q = urllib.parse.urlencode({"task_id": task_id})
            r2 = _httpm._http("GET", self.api_base.rstrip("/") + "/v1/video/generation/retrieve?" + q, None, headers, timeout=60)
            status = (r2.get("status") or (r2.get("data") or {}).get("status"))
            if status == "SUCCEEDED" or status == "completed":
                vurl = ((r2.get("video_url") or r2.get("url")) or (r2.get("data") or {}).get("video_url"))
                if vurl:
                    return _httpm._download(vurl, headers)
            if status == "FAILED":
                raise RuntimeError("minimax 失败: %s" % json.dumps(r2)[:300])
            _errm._budget_sleep(10)
        raise RuntimeError("minimax 轮询超时")


class MediaGatewayVideoProvider(VideoProvider):
    """本地 media-gateway 视频服务（8799）。OpenAI 兼容 /v1/videos：
    异步提交立即拿 id，再 GET /v1/videos/<id> 轮询结果（网关也支持 ?wait= 同步模式兜底）。
    key 不校验，传任意非空串即可。结果含 local_url / url / local_path。"""
    supports_ref_image = True
    ref_image_field = "image"
    ref_mode = "single"

    def _generate_with_key(self, key, prompt, duration, resolution, aspect):
        base = self.api_base.rstrip("/")
        url = base + "/v1/videos"
        payload = {
            "model": self.model_id,
            "prompt": prompt,
            "seconds": str(max(4, min(12, duration))),
            "size": resolution or "720P",
            "aspect_ratio": aspect or "16:9",
        }
        _multi_field = str((self.opts or {}).get("ref_images_field") or "").strip()
        if getattr(self, "ref_images_data", None) and _multi_field:
            # 8799 的多图字段要按「上游厂商」填，且必须显式声明：实测 agnes 上游对
            # reference_images 直接 400「not an allowed request field」，网关又不转发
            # images，所以不给默认值——只有 profile.video.ref_images_field 明确配置
            # 了某个厂商真吃的字段时才发，避免把一段视频变成纯文生视频还不知道。
            payload[_multi_field] = list(self.ref_images_data)
        elif getattr(self, "ref_images_data", None) and not getattr(self, "ref_image", None):
            # 不能静默降级成纯文生视频：用户开 video_ref_mode=reference 就是为了锁人物/场景，
            # 悄悄丢图出片正是 2026-12-16「13 段 refs 全空、人物全换脸」的事故形态。
            # 直接抛错，让故障转移链跳到下一家能吃图的 profile；全链都不行就明确失败。
            raise RuntimeError(
                "8799 网关不支持多图参考（profile.video.ref_images_field 未配置，"
                "上游 agnes 也拒绝 reference_images）；请改用直连 agnes-reference，"
                "或关掉 video_ref_mode 走首帧模式")
        if getattr(self, "ref_image", None):
            # 8799 入站契约：image / image_url 是 **string**（文档「常用参数速查」）。
            # 刻意**不传 mode**：normalize_video_params() 只在未显式指定 mode 时
            # 才走 elif 自动推断 reference 并把 image 一并写进上游 payload；
            # 显式传 mode 会走另一分支、反而把 image 丢掉。
            payload["image"] = self.ref_image
        headers = self._auth_headers(key)
        # 【提交要快，但不用再怕队满】wait=1 现在只表示「提交成功后别替我干等到出片」：
        # 网关拿到上游受理就回 202，真正的等待由我们的轮询/回调承担。队满等待自
        # 2026-12-07 起由网关 queue_full_budget_sec 单独控制，不再受 wait 约束，
        # 所以这里给 1 不会再把队满重试压成一次。
        _async_on = async_allowed_for_url(url)
        if _async_on and "wait" not in payload:
            # 老网关（还不认 delivery）靠这个 1s 预算快速回 202；P11 网关在
            # delivery=async 时**忽略 wait**（§3.1），所以两种网关下都安全。
            payload["wait"] = 1
        if _async_on:
            # 网关侧收片上限，写进任务的 timeout_sec。我们这边轮询约 800s，给 780
            # 让它略早判失败，避免「网关还在出、我们早就不要了」。
            payload.setdefault("max_wait_sec", video_task_wait())
        # P11 §2.4/§7：提交阶段可能被上游排队拖长（queue_full_retry 3×30s、
        # submit_timeout_sec 240s），POST 超时必须给足，否则拿不到 id。
        # 提交失败的重试现在**安全**：网关以 task_id 做 24h 幂等键，同参数重提只会
        # 返回既有任务（§4.3），不会再像以前那样造出重复任务/僵尸任务。
        submit = _httpm._http("POST", url, payload, headers,
                       timeout=(video_post_timeout() if _async_on else 300),
                       tries=(2 if _async_on else 3))
        # 同步快路：网关已经把成品给了（命中缓存 / 上游同步返回），照旧直接拿字节
        if isinstance(submit, dict) and (submit.get("local_url") or submit.get("local_path")
                                         or submit.get("url")):
            return self._to_bytes(submit, headers)
        vid = (submit or {}).get("id") or (submit or {}).get("video_id") \
              or ((submit or {}).get("data") or [{}])[0].get("id")
        if not vid:
            # 退化：同步等待模式（一次调用拿最终结果）。
            # 必须摘掉上面为「快速失败」加的 wait=1，否则这里只会等 1 秒就拿不到成品。
            _sync_payload = {k: v for k, v in payload.items() if k != "wait"}
            sync = _httpm._http("POST", url + "?wait=600", _sync_payload, headers, timeout=600, tries=1)
            return self._to_bytes(sync, headers)
        # 【视频异步】提交已成功，别再用一条连接死等 5~10 分钟。
        # 旧行为：轮询 100×8s，而调用方预算只给 240s → 进程被杀，网关却还在出，
        # 成品永远回不来（2026-11-26「视频已生成、这边超时断开」）。
        # 新行为：登记 dest 后抛 AsyncSubmitted，网关出完 POST 回调直写那个 mp4。
        # 未启用异步 / 未登记 dest 时 async_task_id() 为空 → 原样走轮询，零行为变化。
        if async_allowed_for_url(url):
            _tid = async_task_id()
            if _tid:
                # task_id 用网关回显的（409 自动换 id 后与本地拼的不一致时以网关为准）
                _tid = str((submit or {}).get("task_id") or _tid)
                # 主兜底用原生 poll_url（顶层字段，形态已验）；`task_url`
                # （/v1/tasks/<task_id>，按我方 id 索引、带 push.state）由
                # _async_record_submitted 单独存，网关重启导致 vt_xxx 404 时用它救。
                raise AsyncSubmitted(_tid, "%s/v1/videos/%s" % (base, vid), 0, submit, base)
        # 轮询直到完成
        _begin_poll_phase()
        final = None
        for _ in range(100):
            try:
                r = _httpm._http("GET", "%s/v1/videos/%s" % (base, vid), None, headers, timeout=30, tries=1)
            except Exception:
                r = None
            if r:
                st = str(r.get("status") or "").lower()
                if st in ("completed", "success", "succeeded"):
                    final = r
                    break
                if st in ("failed",):
                    raise RuntimeError("媒体网关视频失败: %s" % r.get("error", ""))
            _errm._budget_sleep(8)
        if not final:
            raise RuntimeError("媒体网关视频轮询超时: %s" % vid)
        return self._to_bytes(final, headers)

    def _to_bytes(self, resp, headers):
        if not resp:
            raise RuntimeError("媒体网关视频无响应")
        vurl = (resp.get("local_url") or resp.get("url") or resp.get("local_path"))
        if not vurl:
            raise RuntimeError("媒体网关视频无结果: %s" % json.dumps(resp, ensure_ascii=False)[:300])
        if str(vurl).startswith("http"):
            return _httpm._download(vurl, headers)
        fp = Path(vurl)
        if fp.exists():
            return fp.read_bytes()
        raise RuntimeError("媒体网关视频结果不可达: %s" % str(vurl)[:200])


class ComfyUIVideoProvider(VideoProvider):
    def _generate_with_key(self, key, prompt, duration, resolution, aspect):
        url = self.api_base.rstrip("/") + "/prompt"
        h, w = 544, 960
        if resolution == "720P":
            h, w = 720, 1280
        ckpt = _comfy_ckpt(self.api_base)  # 同上：占位符必然 400
        workflow = {
            "3": {"class_type": "KSampler", "inputs": {"seed": int(_st.time.time()) % 1_000_000_000, "steps": 20, "cfg": 2.5, "sampler_name": "euler", "scheduler": "normal", "denoise": 1.0, "model": ["5", 0], "positive": ["6", 0], "negative": ["7", 0], "latent_image": ["10", 0]}},
            "5": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt}},
            "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["5", 1]}},
            "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "worst quality, low quality", "clip": ["5", 1]}},
            "10": {"class_type": "EmptySDVideoLatentImage", "inputs": {"batch_size": 1, "height": h, "width": w, "frames": duration * 8}},
            "11": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["5", 2]}},
            "12": {"class_type": "SaveVideo", "inputs": {"frames": ["11", 0], "filename_prefix": "shuohao"}},
        }
        resp = _httpm._http("POST", url, {"prompt": workflow}, {}, timeout=300)
        pid = resp.get("prompt_id")
        if not pid:
            raise RuntimeError("ComfyUI 无 prompt_id")
        _begin_poll_phase()
        for _ in range(60):
            hist = _httpm._http("GET", self.api_base.rstrip("/") + "/history/" + pid, None, {}, timeout=30)
            if pid in hist:
                for node in hist[pid].get("outputs", {}).values():
                    if "videos" in node:
                        v = node["videos"][0]
                        view = "%s/view?filename=%s&subfolder=%s&type=%s" % (
                            self.api_base.rstrip("/"), v.get("filename"), v.get("subfolder", ""), v.get("type", "output"))
                        return _httpm._download(view, {})
            _errm._budget_sleep(5)
        raise RuntimeError("ComfyUI 视频轮询超时")


class ArkVideoProvider(VideoProvider):
    """火山方舟 豆包 Seedance 视频。走 /content/generation（异步 task 制）：
    POST 建任务拿 task_id，再轮询 /content/tasks/{task_id} 直到 COMPLETED 取 video.url。"""
    supports_ref_image = True
    ref_image_field = "image_url"
    ref_mode = "single"

    def _generate_with_key(self, key, prompt, duration, resolution, aspect):
        base = self.api_base.rstrip("/")
        create_url = base + "/" + (self.endpoint or "content/generation").lstrip("/")
        content = [{"type": "text", "text": prompt}]
        if getattr(self, "ref_image", None):
            content.append({"type": "image_url", "image_url": {"url": self.ref_image}})
        payload = {
            "model": self.model_id,
            "content": content,
            "duration": str(max(4, min(12, duration))),
            "resolution": resolution or "720P",
        }
        headers = self._auth_headers(key)
        resp = _httpm._http("POST", create_url, payload, headers, timeout=300)
        task = (resp.get("task") or resp)
        task_id = task.get("task_id") or task.get("id") or resp.get("task_id") or resp.get("id")
        if not task_id:
            raise RuntimeError("ark 视频无 task_id: %s" % json.dumps(resp, ensure_ascii=False)[:300])
        poll = base + "/content/tasks/" + task_id
        for _ in range(120):
            r2 = _httpm._http("GET", poll, None, headers, timeout=60)
            t2 = (r2.get("task") or r2)
            status = (t2.get("status") or "").upper()
            if status in ("COMPLETED", "SUCCEEDED", "SUCCESS"):
                out = t2.get("content") or t2.get("output") or {}
                vurl = out.get("video_url") or out.get("url") or (out.get("video") or {}).get("url")
                if not vurl:
                    raise RuntimeError("ark 视频完成但无 url: %s" % json.dumps(r2, ensure_ascii=False)[:300])
                return _httpm._download(vurl, headers)
            if status in ("FAILED", "ERROR"):
                raise RuntimeError("ark 视频失败: %s" % json.dumps(r2, ensure_ascii=False)[:300])
            _errm._budget_sleep(10)
        raise RuntimeError("ark 视频轮询超时")
