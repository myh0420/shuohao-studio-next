# -*- coding: utf-8 -*-
"""模型媒体能力目录自测（2026-12-17）

锁 5 件事：
  A. 表里每个已知引擎族都补齐了完整字段（调用方不用写默认值）；
  B. 未知族 = 最保守一档（不吃多图、1 张），避免「塞 5 张给单图模型」静默丢图；
  C. profile 覆盖：配了 ref_images_field 就开多图（8799 网关场景）、max_ref_images 生效；
  D. agnes=5/exclusive、h3=兼容、seedance/ark=单图；与 provider_gen 常量同源；
  E. describe 文案含关键约束（上限/互斥），可直接贴进步骤行。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))

import video_caps as vc  # noqa: E402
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


# A：字段齐
for fam in ("agnes", "minimax_h3", "seedance", "ark", "comfyui_local", "media-gateway"):
    c = vc.video_caps(fam)
    ok = all(k in c for k in ("multi_ref", "max_ref_images", "keyframe", "ref_field",
                              "split_prompt", "family"))
    check(ok, "%s 字段齐全" % fam)

# B：未知族保守
u = vc.video_caps("nobody-knows")
check(u["multi_ref"] is False and u["max_ref_images"] == 1, "未知族最保守")
check(vc.video_caps(None)["multi_ref"] is False, "None 族安全")

# C：profile 覆盖
gw = vc.video_caps("media-gateway", {"ref_images_field": "images", "max_ref_images": 4})
check(gw["multi_ref"] is True and gw["ref_field"] == "images", "网关配 ref_images_field 即支持多图")
check(gw["max_ref_images"] == 4, "profile 上限生效")
gw0 = vc.video_caps("media-gateway", {})
check(gw0["multi_ref"] is False, "网关未配字段时不支持多图")

# D：各家关键事实
a = vc.video_caps("agnes")
check(a["max_ref_images"] == 5 and a["keyframe"] == "exclusive", "agnes 5 张且首帧互斥")
check(vc.keyframe_exclusive("agnes") is True, "agnes keyframe_exclusive")
h = vc.video_caps("minimax_h3")
check(h["multi_ref"] is True and h["keyframe"] == "compatible", "H3 多图且可与首帧同请求")
for fam in ("seedance", "ark"):
    c = vc.video_caps(fam)
    check(c["multi_ref"] is False and c["max_ref_images"] == 1, "%s 只吃单图" % fam)
check(pg.state.MAX_AGNES_VIDEO_IMAGES == a["max_ref_images"] == 5, "provider 常量与表同源")
check(vc.MAX_VIDEO_REF_IMAGES == 5, "常量导出 5")

# E：文案
d = vc.describe("agnes")
check("最多 5 张" in d and "不能同请求" in d, "agnes 文案含上限与互斥")
check("不支持多图" in vc.describe("seedance"), "单图族文案点明不支持多图")

print("\n%d 通过 / %d 失败" % (PASS, FAIL))
sys.exit(0 if FAIL == 0 else 1)
