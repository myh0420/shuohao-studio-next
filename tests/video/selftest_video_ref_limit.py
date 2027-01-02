# -*- coding: utf-8 -*-
"""⑨ 视频参考图不得超过上游 5 张硬上限（2026-12-17 报障回归）。

现场：一段「关键帧 + 3 人物 + 场景」= 6 张，agnes /v1/videos 直接 400
`images cannot contain more than 5 items` / `images 数量不能超过 5`，三个 key ×
两个域名各重放一遍，一段白烧 1~3 分钟，整批 ⑨ 全挂。旧默认 `video_ref_max=6`
是照抄图片链路的预算（图片 6 张上限），视频其实是 5。

判据：
  [1] provider_gen.MAX_AGNES_VIDEO_IMAGES == 5，与图片的 6 分属两套预算
  [2] _cap_video_refs：超限时砍**中间人物图**，首（关键帧）尾（场景）必保
  [3] 非 agnes 引擎原样返回（不替别家猜上限）
  [4] 不超过上限时零改动（顺序、内容都不动）
  [5] 4/5/7 张各种边界都 <= 5
  [6] 结构锁：board_video 默认上限 5 且夹到 5；server 默认 5；配置范围 (2,5)
  [7] ⑨ 组图在 5 张预算下仍保住关键帧与场景

用法：python tests/video/selftest_video_ref_limit.py
"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(WEBAPP))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/（P187：让 _src 可 import）
from _src import src_of  # noqa: E402  P187：拆包后按碎片拼回原文件文本
import provider_gen as pg  # noqa: E402
import board_video as bv  # noqa: E402

passed = 0
failures = []


def check(cond, label, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failures.append("%s %s" % (label, detail))


def test_constants():
    check(pg.MAX_AGNES_VIDEO_IMAGES == 5, "视频上限常量 = 5", str(pg.MAX_AGNES_VIDEO_IMAGES))
    check(pg.MAX_AGNES_INPUT_IMAGES == 6, "图片上限仍为 6（两套预算不混）",
          str(pg.MAX_AGNES_INPUT_IMAGES))
    check(bv.VIDEO_REF_HARD_CAP == 5, "board_video 硬上限 = 5", str(bv.VIDEO_REF_HARD_CAP))


def test_cap_trim_policy():
    """超限丢队首（关键帧），尾部人物+场景必保 —— 2026-12-17 用户拍板的优先级。"""
    refs = ["kf.png", "c1.png", "c2.png", "c3.png", "scene.png"]
    check(pg._cap_video_refs(refs, "agnes-video-2.5-flash") == refs, "5 张原样通过")
    six = refs[:4] + ["c4.png", "scene.png"]          # kf + 4 人物 + 场景
    got = pg._cap_video_refs(six, "agnes-video-2.5-flash")
    check(len(got) == 5, "6 张裁到 5", str(len(got)))
    check("kf.png" not in got, "关键帧先让位（不砍人物）", str(got))
    check(got[-1] == "scene.png", "末张场景必保", got[-1])
    check(got[:4] == ["c1.png", "c2.png", "c3.png", "c4.png"], "人物图全保留", str(got))

    eight = ["kf.png"] + ["c%d.png" % i for i in range(1, 7)] + ["scene.png"]
    got8 = pg._cap_video_refs(eight, "agnes-video-2.5-flash")
    check(len(got8) == 5, "8 张裁到 5", str(len(got8)))
    check(got8[-1] == "scene.png", "8 张时场景仍保", str(got8))
    check("kf.png" not in got8, "8 张时关键帧仍先让位", str(got8))


def test_non_agnes_untouched():
    many = ["a.png"] * 7
    check(pg._cap_video_refs(many, "seedance-1.0-pro") == many, "非 agnes 引擎原样返回")
    check(pg._cap_video_refs([], "agnes-video-2.5-flash") == [], "空列表安全")


def test_assemble_under_cap():
    """组图优先级：人物+场景先占预算，关键帧只在还有空位时加入。"""
    # ① 5 张预算、4 人物 + 场景已吃满 → 关键帧不加
    chars4 = ["c1.png", "c2.png", "c3.png", "c4.png"]
    refs = bv._assemble_ref_list("kf.png", chars4, "scene.png", 5)
    check(refs == ["c1.png", "c2.png", "c3.png", "c4.png", "scene.png"],
          "人物+场景吃满上限时不加关键帧", str(refs))
    check("kf.png" not in refs, "关键帧确实没进参考图", str(refs))

    # ② 还有余量（2 人物 + 场景 = 3）→ 关键帧插到最前
    refs2 = bv._assemble_ref_list("kf.png", ["c1.png", "c2.png"], "scene.png", 5)
    check(refs2 == ["kf.png", "c1.png", "c2.png", "scene.png"],
          "有余量时关键帧排第一", str(refs2))
    check(len(refs2) <= 5, "不超上限", str(len(refs2)))

    # ③ 正好 4 人物 + 场景 = 5，关键帧再加就 6 → 不能加
    check(len(bv._assemble_ref_list("kf.png", chars4, "scene.png", 5)) == 5,
          "边界恰好满额时不加关键帧")
    # ④ 3 人物 + 场景 = 4，加关键帧 = 5 → 可以加
    refs4 = bv._assemble_ref_list("kf.png", chars4[:3], "scene.png", 5)
    check(len(refs4) == 5 and refs4[0] == "kf.png", "余 1 格时加关键帧，正好 5 张", str(refs4))

    # ⑤ 人物自己就超限（7 人 + 场景）：保场景、砍靠后人物，关键帧一律不加
    many = ["c%d.png" % i for i in range(1, 8)]
    refs5 = bv._assemble_ref_list("kf.png", many, "scene.png", 5)
    check(len(refs5) == 5 and refs5[-1] == "scene.png", "人物超限时保场景", str(refs5))
    check("kf.png" not in refs5, "人物超限时关键帧不挤入", str(refs5))

    # ⑥ 关键帧与场景是同一张（空镜）：去重、不多占格子
    refs6 = bv._assemble_ref_list("scene.png", [], "scene.png", 5)
    check(refs6 == ["scene.png"], "关键帧=场景时只传一张", str(refs6))

    # ⑦ 无人物定妆、只有场景 + 关键帧：两张都给
    refs7 = bv._assemble_ref_list("kf.png", [], "scene.png", 5)
    check(refs7 == ["kf.png", "scene.png"], "无人物时关键帧+场景", str(refs7))


def test_config_defaults():
    srv = (WEBAPP / "server.py").read_text(encoding="utf-8")
    m = re.search(r'"video_ref_max":\s*(\d+)', srv)
    check(m and m.group(1) == "5", "server DEFAULTS video_ref_max=5", m.group(0) if m else "missing")
    hc = (WEBAPP / "handlers_config.py").read_text(encoding="utf-8")
    check('"video_ref_max": (2, 5)' in hc, "配置可调范围 (2,5)")
    cfg = (WEBAPP / "config.json").read_text(encoding="utf-8")
    m2 = re.search(r'"video_ref_max":\s*(\d+)', cfg)
    check(m2 and m2.group(1) == "5", "config.json video_ref_max=5", m2.group(0) if m2 else "missing")
    bsrc = src_of("board_video.py")
    check("video_caps" in bsrc and "max_ref_images" in bsrc,
          "board_video 从能力表取上限（不再硬写数字）")
    check("min(_vc_max, max(2, _ref_max))" in bsrc, "board_video 上限夹到能力表上限")
    check("_cap_video_refs(arr, self.model_id)" in
          (ROOT / "scripts" / "provider_gen.py").read_text(encoding="utf-8"),
          "provider 侧 payload 兜底也裁剪")


def test_async_field_misdiagnosis():
    """400 的误诊回归：上游 images 超限不能被当成「网关不认异步字段」。"""
    upstream = ('HTTP 400: {"error": {"message": "images cannot contain more than 5 items"}}')
    check(pg._is_async_field_400(upstream) is False, "images 超限 400 不判为异步字段问题")
    check(pg._is_async_field_400('HTTP 400: {"error":{"message":"extra fields not permitted: task_id"}}')
          is True, "未知字段 task_id → 判为异步字段问题")
    check(pg._is_async_field_400('HTTP 400: {"error":{"message":"sync_callback_url not supported"}}')
          is True, "sync_callback_url 不支持 → 判为异步字段问题")
    check(pg._is_async_field_400("") is False, "空响应体安全")
    src = (ROOT / "scripts" / "provider_gen.py").read_text(encoding="utf-8")
    check("e.code == 400 and _async_on and _is_async_field_400(last)" in src,
          "400 分支必须先判 body 再摘异步字段")


def main():
    test_constants()
    test_cap_trim_policy()
    test_non_agnes_untouched()
    test_assemble_under_cap()
    test_config_defaults()
    test_async_field_misdiagnosis()
    if failures:
        print("✗ %d 项失败：" % len(failures))
        for f in failures:
            print("  -", f)
        return 1
    print("✓ %d 项自测全部通过" % passed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
