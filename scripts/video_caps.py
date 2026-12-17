# -*- coding: utf-8 -*-
"""video_caps.py — 视频（与图片）模型的「媒体能力目录」。

为什么单独一张表（2026-12-17）：
    「agnes 视频最多 5 张参考图」「关键帧与参考图不能同请求」「H3 吃多图但字段名不同」
    这些事实原先散在 board_video 的元组、provider_gen 的常量、注释和测试里，
    换模型时总要翻三处代码。现在只有这里写一遍，其它地方读表。

使用约定：
    - `video_caps(family, profile_video)` 永远返回**补齐过的完整字典**，调用方不用
      写 `.get(..., 默认值)`；family 不认识时给最保守的一档（不支持多图、1 张）。
    - profile 里显式配了 `ref_images_field` / `max_ref_images` 时以 profile 为准：
      网关转发的上游可能是任何一家，表猜不出来的就让配置说。
    - 本模块零依赖、零网络、不读文件，纯查表，可直测。
"""
import copy

# 每个引擎族的媒体能力。字段含义：
#   multi_ref        能否一次吃多张参考图（False = 只吃首帧单图，硬塞会被静默丢弃）
#   max_ref_images   单次请求参考图上限（含首帧；超了整段 400，不是「少喂也能画」）
#   keyframe         exclusive（首帧与参考图互斥）/ compatible（可同请求）/ first_frame_only
#   ref_field        上游请求体里放参考图的字段名（网关按它判断是否支持多图）
#   split_prompt     是否消费「首帧/运动」双段提示词（关键帧作参考图时只发运动段）
FAMILY_CAPS = {
    "agnes": {
        "video": {"multi_ref": True, "max_ref_images": 5, "keyframe": "exclusive",
                  "ref_field": "images", "split_prompt": True},
        "image": {"max_ref_images": 6},
    },
    "minimax_h3": {
        "video": {"multi_ref": True, "max_ref_images": 5, "keyframe": "compatible",
                  "ref_field": "ref_field", "split_prompt": True},
    },
    # fal.ai 的 seedance 只吃单图；多图会被静默丢掉、退化成纯文生视频。
    "seedance": {
        "video": {"multi_ref": False, "max_ref_images": 1, "keyframe": "first_frame_only",
                  "ref_field": "image", "split_prompt": False},
    },
    "ark": {
        "video": {"multi_ref": False, "max_ref_images": 1, "keyframe": "first_frame_only",
                  "ref_field": "image", "split_prompt": False},
    },
    "comfyui_local": {
        "video": {"multi_ref": False, "max_ref_images": 1, "keyframe": "first_frame_only",
                  "ref_field": "", "split_prompt": False},
    },
    # 8799 网关：默认不吃多图，profile 配了 ref_images_field 才算支持（上游厂商不定）。
    "media-gateway": {
        "video": {"multi_ref": False, "max_ref_images": 5, "keyframe": "unknown",
                  "ref_field": "", "split_prompt": True},
    },
}

DEFAULT_VIDEO_CAPS = {"multi_ref": False, "max_ref_images": 1, "keyframe": "unknown",
                      "ref_field": "", "split_prompt": False}

# 与 provider_gen.MAX_AGNES_VIDEO_IMAGES 同源（那边直接引用本常量）。
MAX_VIDEO_REF_IMAGES = FAMILY_CAPS["agnes"]["video"]["max_ref_images"]


def _family(family):
    return str(family or "").strip().lower()


def video_caps(family, profile_video=None):
    """返回该引擎族的视频媒体能力（已合并 profile 覆盖项）。"""
    fam = _family(family)
    caps = copy.deepcopy((FAMILY_CAPS.get(fam) or {}).get("video") or DEFAULT_VIDEO_CAPS)
    prof = profile_video if isinstance(profile_video, dict) else {}
    field = str(prof.get("ref_images_field") or prof.get("ref_field") or "").strip()
    if field:
        caps["ref_field"] = field
        caps["multi_ref"] = True
        if caps.get("keyframe") == "unknown":
            caps["keyframe"] = "compatible"
    for key in ("max_ref_images", "multi_ref", "split_prompt", "keyframe"):
        if key in prof and prof.get(key) not in (None, ""):
            caps[key] = prof[key]
    try:
        caps["max_ref_images"] = max(1, int(caps.get("max_ref_images") or 1))
    except (TypeError, ValueError):
        caps["max_ref_images"] = 1
    caps["family"] = fam or "(unknown)"
    return caps


def max_ref_images(family, profile_video=None):
    return video_caps(family, profile_video)["max_ref_images"]


def supports_multi_ref(family, profile_video=None):
    return bool(video_caps(family, profile_video)["multi_ref"])


def keyframe_exclusive(family, profile_video=None):
    """首帧与参考图不能同请求的引擎（agnes）：true 时调用方必须先做取舍。"""
    return video_caps(family, profile_video).get("keyframe") == "exclusive"


def image_caps(family):
    """图片链路的参考图上限（当前只有 agnes 有明确数字，其它走调用方默认）。"""
    fam = _family(family)
    return copy.deepcopy((FAMILY_CAPS.get(fam) or {}).get("image") or {})


def describe(family, profile_video=None):
    """一行中文说明，用于步骤行/报错文案。"""
    c = video_caps(family, profile_video)
    parts = ["%s：参考图最多 %d 张" % (c["family"], c["max_ref_images"])]
    if not c["multi_ref"]:
        parts.append("不支持多图参考（只吃首帧单图）")
    if c["keyframe"] == "exclusive":
        parts.append("首帧与参考图不能同请求")
    elif c["keyframe"] == "first_frame_only":
        parts.append("只支持首帧")
    if c["split_prompt"]:
        parts.append("支持首帧/运动双段提示词")
    return "，".join(parts)
