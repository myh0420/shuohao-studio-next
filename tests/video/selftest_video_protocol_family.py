#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑨ 视频：模型族 → 提示词协议 / 参考图能力  回归自测（2026-11-25）

覆盖：
  A. VideoProvider 能力声明（agnes/gateway/ark/fal seedance 支持首帧；
     minimax_h3/comfyui 默认不支持；配置 ref_field 后实例级开启）
  B. 不支持的 provider 调 set_ref_image 时明确告警，不再静默吞
  C. board 侧 profile → provider 族 → prompt_kind 映射
  D. agnes / media-gateway 的提示词路径零扰动（仍优先 agnesPrompt）
  E. H3 缺 h3Prompt 时回落 agnesPrompt 并告警的分支存在

只读源码 + 纯函数，不发起任何网络调用、不改任何产物。
"""
import io
import json
import sys
from contextlib import redirect_stderr
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/（P187：让 _src 可 import）
from _src import src_of  # noqa: E402  P187：拆包后按碎片拼回原文件文本

import provider_gen as pg          # noqa: E402
import board                        # noqa: E402

PASS = 0
FAIL = 0


def check(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", label)


class Pool:
    def pick(self):
        return "test-key"


# ── A. 能力声明 ────────────────────────────────────────────
def cap(cls, opts=None):
    return cls("http://x", "m", "/e", Pool(), opts=opts).capability()


check(cap(pg.AgnesVideoProvider)["supports_ref_image"] is True, "agnes 支持首帧")
check(cap(pg.AgnesVideoProvider)["ref_image_field"] == "first_frame", "agnes 首帧字段 first_frame（官方 keyframe 契约）")
check(cap(pg.MediaGatewayVideoProvider)["supports_ref_image"] is True, "8799 网关支持首帧")
check(cap(pg.ArkVideoProvider)["supports_ref_image"] is True, "方舟支持首帧")
check(cap(pg.ArkVideoProvider)["ref_image_field"] == "image_url", "方舟字段 image_url")
check(cap(pg.SeedanceVideoProvider)["supports_ref_image"] is True, "fal seedance 支持首帧")
check(cap(pg.SeedanceVideoProvider)["ref_image_field"] == "image_url", "fal seedance 字段 image_url")
check(cap(pg.MinimaxVideoProvider)["supports_ref_image"] is False, "H3 默认不支持首帧")
check(cap(pg.MinimaxVideoProvider)["ref_mode"] == "none", "H3 默认 ref_mode=none")
check(cap(pg.ComfyUIVideoProvider)["supports_ref_image"] is False, "ComfyUI 不支持首帧")
_h3_on = cap(pg.MinimaxVideoProvider, {"ref_field": "first_frame_image"})
check(_h3_on["supports_ref_image"] is True, "H3 配 ref_field 后开启")
check(_h3_on["ref_image_field"] == "first_frame_image", "H3 自定义字段生效")

# 能力必须是实例方法（配了 ref_field 后类方法读不到实例覆盖）
check(isinstance(pg.VideoProvider.__dict__["capability"], type(lambda: 0)),
      "capability 是实例方法而非 classmethod")

# ── B. 不支持时明确告警 ────────────────────────────────────
_h3 = pg.MinimaxVideoProvider("http://x", "m", "/e", Pool())
buf = io.StringIO()
with redirect_stderr(buf):
    ok = _h3.set_ref_image("/nonexistent/something.png")
warn = buf.getvalue()
check(ok is False, "H3 set_ref_image 返回 False")
check("[warn]" in warn, "H3 拒绝参考图时打印 [warn]")
check("不支持首帧" in warn, "告警含明确原因")
check(_h3.ref_rejected_reason and "ref_mode=none" in _h3.ref_rejected_reason,
      "拒绝原因写在实例属性上")

# 支持的 provider 对不存在的文件安静返回 False（保留旧行为）
_agn = pg.AgnesVideoProvider("http://x", "m", "/e", Pool())
buf2 = io.StringIO()
with redirect_stderr(buf2):
    ok2 = _agn.set_ref_image("/nonexistent/something.png")
check(ok2 is False, "agnes 缺文件返回 False")
check("[warn]" not in buf2.getvalue(), "agnes 缺文件不报能力告警")

# ── C. profile → provider 族 → prompt_kind ────────────────
_fam = lambda p: board._video_profile_family(p)
check(_fam("media-gateway-video") == "media-gateway", "gateway profile 族识别")
check(_fam("agnes") == "agnes", "agnes profile 族识别")
check(_fam("minimax_h3") == "minimax_h3", "H3 profile 族识别")
check(_fam("seedance") == "seedance", "fal seedance profile 族识别")
# 方舟（volc）语义上就是 Ark，共享判定已把 volc 归一成 ark；协议仍走 seedance.md。
check(_fam("volc") == "ark", "方舟 profile 族识别（volc 归一为 ark）")

_kind = lambda f: board._video_prompt_kind(f)
check(_kind("agnes") == "agnes", "agnes 用 agnesPrompt")
check(_kind("media-gateway") == "agnes", "8799 网关用 agnesPrompt（零扰动）")
check(_kind("minimax_h3") == "h3", "H3 用 h3Prompt")
check(_kind("seedance") == "seedance", "fal seedance 用 seedance.md")
check(_kind("volc") == "seedance", "方舟用 seedance.md")
check(_kind("unknown_family") == "agnes", "未知族回落 agnes（保守零扰动）")

# ── D. 参考图能力对账 ─────────────────────────────────────
_ok, _why = board._video_ref_capable("agnes", "agnes")
check(_ok is True and _why == "", "agnes 首帧可用")
_ok2, _why2 = board._video_ref_capable("minimax_h3", "minimax_h3")
check(_ok2 is False and "ref_field" in _why2, "H3 首帧不可用且提示配 ref_field")

# H3 配了 ref_field 后 board 侧也放行（用注入的 models_cfg，避免改真实配置）
_cfg = {"profiles": {"minimax_h3": {"video": {"ref_field": "first_frame_image"}}}}
_ok3, _ = board._video_ref_capable("minimax_h3", "minimax_h3", models_cfg=_cfg)
check(_ok3 is True, "H3 配 ref_field 后 board 侧放行")

# ── E. 源码级守门：⑨ 的分支齐全 ──────────────────────────
_src = src_of("board_video.py")
check("_prompt_kind == \"agnes\"" in _src, "⑨ 保留 agnes 零扰动分支")
check("_prompt_kind == \"h3\"" in _src, "⑨ 有 H3 分支")
check("缺 h3Prompt" in _src, "⑨ H3 回落时告警")
check("⑨首帧参考图(不可用)" in _src, "⑨ 有首帧能力不匹配告警")
check("--ref-images" in _src, "⑨ H3 传多图关键帧")

_psrc = src_of("scripts/provider_gen.py")
check("supports_ref_image = False" in _psrc, "provider 基类默认不支持参考图")
check("ref_rejected_reason" in _psrc, "拒绝原因可追溯")
check("payload[self.ref_field] = [self.ref_image]" in _psrc
      or "payload[self.ref_field] = _multi" in _psrc, "ref_field 实际写入 payload")

# ── F. Agnes 直连首帧 payload 形态（2026-11-27 上游 400 回归锁） ──
# 上游实测：单图被归为 keyframe 模式，传 aspect_ratio 必回 400
# 「keyframe mode cannot set aspect_ratio; output follows the input image」。
def _agnes_payload(with_ref, opts=None):
    prov = pg.AgnesVideoProvider("http://x", "agnes-video-2.5-flash", "/tmp", Pool(), opts=opts)
    if with_ref:
        prov.ref_image = "data:image/png;base64,AAAA"
    captured = {}
    orig_http, orig_dl = pg.httpc._http, pg.httpc._download

    def fake_http(method, url, payload=None, headers=None, timeout=None, tries=None, **kw):
        if method == "POST":
            captured["payload"] = dict(payload or {})
            return {"video_id": "vid-test"}
        return {"video_url": "https://example.invalid/v.mp4"}

    def fake_dl(url, headers=None):
        return b"mp4"

    pg.httpc._http, pg.httpc._download = fake_http, fake_dl
    try:
        prov._generate_with_key("k", "prompt", 6, "720P", "16:9")
    finally:
        pg.httpc._http, pg.httpc._download = orig_http, orig_dl
    return captured["payload"]


_pl_text = _agnes_payload(False)
check(_pl_text["mode"] == "text" and _pl_text.get("aspect_ratio") == "16:9",
      "agnes 文生视频保留 aspect_ratio")
check("first_frame" not in _pl_text, "agnes 文生视频不带 first_frame")

_pl_ref = _agnes_payload(True)
check(_pl_ref["mode"] == "keyframe", "agnes 首帧走 keyframe 模式（不是 reference）")
check("aspect_ratio" not in _pl_ref, "agnes keyframe 不带 aspect_ratio（上游 400 硬校验）")
check(str(_pl_ref.get("first_frame") or "").startswith("data:image/"),
      "agnes 首帧写 first_frame（dataURI，网关实测 200 出片）")
check("image" not in _pl_ref and "images" not in _pl_ref, "agnes keyframe 不混单图/多图别名")

_pl_override = _agnes_payload(True, {"ref_field": "image"})
check("image" in _pl_override and "first_frame" not in _pl_override,
      "profile.video.ref_field 覆盖首帧字段名")
check("aspect_ratio" not in _pl_override, "ref_field 覆盖时仍不带 aspect_ratio")

print("\n视频协议族自测：%d 通过 / %d 失败" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
