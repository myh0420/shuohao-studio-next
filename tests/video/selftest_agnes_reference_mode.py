#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑨ 视频：agnes 三种参考模式 payload 契约 回归自测（2026-12-14）

覆盖：
  A. 纯文模式：mode=text + aspect_ratio，不带首帧/参考图字段
  B. 首帧模式：mode=keyframe + first_frame，且**不带** aspect_ratio（上游硬校验 400）
  C. reference 多图模式：mode=reference + images 数组，不带 first_frame / aspect_ratio
  D. profile 配了 ref_mode=reference 但没有多图时回落纯文（不发空 images）
  E. ref_images_field 可覆盖 images 字段名（网关差异适配）
  F. 编排层 ⑨ 与 profile 的接线存在（源码级守门）

只 mock HTTP，不发起任何网络调用、不改任何产物。
"""
import base64
import sys
import tempfile
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE  # noqa: E402
from _src import src_of  # noqa: E402  P187：拆包后按碎片拼回原文件文本
sys.path.insert(0, str(HERE))

import provider_gen as pg  # noqa: E402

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

    def note_fail(self, *a, **k):
        pass

    def note_success(self, *a, **k):
        pass


def build_payload(opts=None, ref_image=None, ref_images=None):
    """构造 provider 并截获它 POST 出去的 payload，不进轮询。"""
    captured = {}

    def fake_http(method, url, payload, headers, timeout=300, **kw):
        if method == "POST":
            captured.update(payload or {})
        return {"video_id": "fake"}

    def fake_sleep(*a, **k):
        raise RuntimeError("STOP_AFTER_PAYLOAD")

    old_http, old_sleep = pg.httpc._http, pg.errors._budget_sleep
    pg.httpc._http, pg.errors._budget_sleep = fake_http, fake_sleep
    try:
        p = pg.AgnesVideoProvider("https://apihub.agnes-ai.com", "agnes-video-2.5-flash",
                                  "/v1/videos", Pool(), opts=opts)
        if ref_image:
            p.ref_image = ref_image
        if ref_images:
            p.ref_images_data = list(ref_images)
        try:
            p.generate("一段测试提示词", 6, "720P", "16:9")
        except RuntimeError as e:
            if "STOP_AFTER_PAYLOAD" not in str(e):
                raise
    finally:
        pg.httpc._http, pg.errors._budget_sleep = old_http, old_sleep
    return captured


_DATA_URI = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\nx").decode()


def data_uri(i):
    return "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + bytes([i])).decode()


# ── A. 纯文 ────────────────────────────────────────────────
a = build_payload()
check(a.get("mode") == "text", "纯文：mode=text")
check(a.get("aspect_ratio") == "16:9", "纯文：aspect_ratio 生效")
check("first_frame" not in a and "images" not in a, "纯文：不带参考图字段")

# ── B. 首帧（默认，零扰动）────────────────────────────────
b = build_payload(ref_image=_DATA_URI)
check(b.get("mode") == "keyframe", "首帧：mode=keyframe")
check(b.get("first_frame") == _DATA_URI, "首帧：字段 first_frame")
check("aspect_ratio" not in b, "首帧：不带 aspect_ratio（避免上游 400）")

# ── C. reference 多图 ────────────────────────────────────
imgs = [data_uri(1), data_uri(2), data_uri(3)]
c = build_payload(opts={"ref_mode": "reference"}, ref_images=imgs)
check(c.get("mode") == "reference", "多图：mode=reference")
check(isinstance(c.get("images"), list) and len(c["images"]) == 3, "多图：images 数组透传 3 张")
check("first_frame" not in c, "多图：不锁首帧")
check("aspect_ratio" not in c, "多图：画幅靠提示词，不发 aspect_ratio")

# reference 模式优先于首帧：同时存在时不能退回 keyframe
c2 = build_payload(opts={"ref_mode": "reference"}, ref_image=_DATA_URI, ref_images=imgs)
check(c2.get("mode") == "reference", "多图优先于首帧")
check("first_frame" not in c2, "多图优先时首帧字段被丢弃")

# ── D. ref_mode=reference 但没多图 → 回落 ───────────────
d = build_payload(opts={"ref_mode": "reference"})
check(d.get("mode") == "text", "reference 无图：回落纯文")
check("images" not in d, "reference 无图：不发空 images")
d2 = build_payload(opts={"ref_mode": "reference"}, ref_image=_DATA_URI)
check(d2.get("mode") == "keyframe", "reference 无多图但有首帧：回落 keyframe")

# ── E. ref_images_field 覆盖 ─────────────────────────────
e = build_payload(opts={"ref_mode": "reference", "ref_images_field": "reference_images"}, ref_images=imgs)
check(e.get("mode") == "reference" and len(e.get("reference_images") or []) == 3,
      "多图：ref_images_field 可覆盖字段名")
check("images" not in e, "多图：覆盖后不再发默认 images")

# ── F. 8799 网关：多图必须显式声明字段；没声明就明确报错，不许静默降级 ──
def gateway_payload(opts=None, ref_images=None, ref_image=None):
    captured = {}

    def fake_http(method, url, payload, headers, timeout=300, **kw):
        if method == "POST":
            captured.update(payload or {})
        return {"id": "fake"}

    def fake_sleep(*a, **k):
        raise RuntimeError("STOP_AFTER_PAYLOAD")

    old_http, old_sleep = pg.httpc._http, pg.errors._budget_sleep
    pg.httpc._http, pg.errors._budget_sleep = fake_http, fake_sleep
    try:
        p = pg.MediaGatewayVideoProvider("http://127.0.0.1:8799", "m", "/v1/videos",
                                         Pool(), opts=opts)
        if ref_image:
            p.ref_image = ref_image
        if ref_images:
            p.ref_images_data = list(ref_images)
        try:
            p.generate("p", 5, "720P", "16:9")
        except RuntimeError:
            # STOP_AFTER_PAYLOAD（拿到 payload 后主动中断）或「网关不支持多图」的
            # 明确报错，两种都说明已到断言点，继续拿 captured 判断。
            pass
    finally:
        pg.httpc._http, pg.errors._budget_sleep = old_http, old_sleep
    return captured


def gateway_error(opts=None, ref_images=None):
    """网关没声明多图字段时必须抛错（而不是悄悄出纯文生视频）。"""
    p = pg.MediaGatewayVideoProvider("http://127.0.0.1:8799", "m", "/v1/videos",
                                     Pool(), opts=opts)
    p.ref_images_data = list(ref_images or [])
    try:
        p._generate_with_key("k", "p", 5, "720P", "16:9")
    except RuntimeError as e:
        return str(e)
    return ""


g1 = gateway_payload(ref_images=imgs)
check("reference_images" not in g1 and "images" not in g1,
      "网关：未配 ref_images_field 时不发 reference_images/images（上游不认）")
check(g1.get("mode") is None, "网关：不显式传 mode（交给网关推断）")
check("多图参考" in gateway_error(ref_images=imgs),
      "网关：未配字段时抛错，不静默降级为纯文生视频")

g2 = gateway_payload(opts={"ref_images_field": "reference_images"}, ref_images=imgs)
check(len(g2.get("reference_images") or []) == 3, "网关：配了 ref_images_field 才发多图")
check("image" not in g2, "网关：多图时不发单图 image")

g3 = gateway_payload(ref_image=_DATA_URI)
check(g3.get("image") == _DATA_URI and "mode" not in g3, "网关：单图仍走 image 字符串（零扰动）")

# ── G. 接线守门 ──────────────────────────────────────────
_src = src_of("board_video.py")
check("video_ref_mode" in _src, "⑨ 有 video_ref_mode 开关")
check("--ref-images" in _src, "⑨ 用 --ref-images 传人物/场景参考图")
check("video_caps" in _src, "⑨ 对引擎族做多图能力门（读能力表，避免图被静默丢掉）")
_cfg = (ROOT / "config" / "models.json").read_text(encoding="utf-8")
check("\"agnes-reference\"" in _cfg, "models.json 提供 agnes-reference profile")
check("\"key_profile\"" in _cfg, "agnes-reference 复用 agnes 密钥（key_profile）")
_warn = src_of("scripts/provider_gen.py")
check("网关不支持多图参考" in _warn, "网关无多图字段时明确报错，不静默退化")

# ── H. 凭据复用：webapp 侧也要认 key_profile ─────────────
sys.path.insert(0, str(ROOT / "webapp"))
try:
    import creds  # noqa: E402
    check(creds._key_profile_of("agnes-reference") == "agnes",
          "creds 侧 key_profile 指向 agnes")
    check(creds._key_profile_of("agnes") == "", "普通 profile 不误复用别人的 key")
    # 配置里不应重复存密钥：agnes-reference 自己的 creds 条目不存在
    check("agnes-reference" not in (creds.load_creds() or {}),
          "agnes-reference 不重复存密钥")
except Exception as e:  # 无 master_key 等环境下不阻断主断言
    print("[skip] creds 校验：%s" % e)

print("\nagnes reference 模式自测：%d 通过 / %d 失败" % (PASS, FAIL))
sys.exit(1 if FAIL else 0)
