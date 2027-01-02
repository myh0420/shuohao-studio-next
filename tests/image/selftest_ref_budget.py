# -*- coding: utf-8 -*-
"""参考图预算守卫（2026-11-25）。

背景：E05 群戏镜头（审判殿全景）分镜声明了 7 个角色，加上 1 张场景图 = 8 张参考图，
而 agnes-image-2.5-flash 的 /v1/images/generations 单次最多接受 **6 张**输入图，
超了整请求直接 400：

    too many input images: 8 provided, at most 6 allowed

且拿不到任何降级图 —— 不是「画差一点」，是整帧必失败，白等 2 分钟再换个 key 重试一遍。
更糟的是备用 provider 兜底也走同一个上游，四跳全 400。

修复分两层：
  1. ⑧ 关键帧出图前按预算选图（`_select_ref_chars`）：场景图占 1 张额度，
     角色按分镜声明顺序取前 N 个（主角通常排第一），超出的只写进提示词；
  2. provider 侧兜底（`_cap_refs_for_model`）：任何调用路径把超过 6 张塞给 agnes，
     都在发请求前截尾并告警，绝不发一个注定 400 的请求。

本测试锁住这两层的判据，防止以后被「顺手简化」掉：
  1. 预算默认 6，可用 SHUOHAO_KEYFRAME_MAX_REFS 放开（换 gpt-image 等上游时）；
  2. 7 角色 + 场景图 → 只注入前 5 个，被截的是尾部两个（不是随机/不是头部）；
  3. 无场景图时 7 角色 → 注入 6 个；
  4. 不超预算时原样返回、不丢人；
  5. provider 兜底只对 agnes 生效（gpt-image 的 16 张不能被误截）；
  6. 关键帧代码里仍调用 `_select_ref_chars`（防止有人改回 `for m in chars`）。

用法：python scripts/selftest_ref_budget.py
"""
import importlib.util
import os
import sys
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
from _src import src_of  # noqa: E402  P188 拆包后按碎片清单拼源码
KF = ROOT / "skills" / "character-refs" / "scripts" / "agnes_keyframes.py"
TV = ROOT / "skills" / "character-refs" / "scripts" / "studio_tenview.py"

passed = 0
failures = []


def check(cond, label, detail=""):
    global passed
    if cond:
        passed += 1
        print("  ✓ " + label)
    else:
        failures.append(label)
        print("  ✗ " + label + (("  ← " + detail) if detail else ""))


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# provider_gen 在 scripts/ 下，已由 agnes_keyframes 加进 sys.path；这里显式补一次
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

kf = load(KF, "_kf_ref_budget_test")
pg = __import__("provider_gen")


def mk(names):
    return [{"name": n} for n in names]


CAST7 = mk(["平安", "如意", "玄衡叟", "执法长老", "高阶修士甲", "弟子乙", "弟子丙"])

print("[1] 预算默认 6，可被环境变量放开")
old = os.environ.pop("SHUOHAO_KEYFRAME_MAX_REFS", None)
try:
    check(kf._max_input_refs() == 6, "默认预算 = 6（agnes-image-2.5-flash 的上限）",
          detail=str(kf._max_input_refs()))
    os.environ["SHUOHAO_KEYFRAME_MAX_REFS"] = "16"
    check(kf._max_input_refs() == 16, "环境变量可放开到 16（换支持更多图的上游）")
    os.environ["SHUOHAO_KEYFRAME_MAX_REFS"] = "0"
    check(kf._max_input_refs() == 6, "非法值 0 回落到 6，不会变成「不限」")
    os.environ["SHUOHAO_KEYFRAME_MAX_REFS"] = "abc"
    check(kf._max_input_refs() == 6, "非数字值回落到 6")
finally:
    os.environ.pop("SHUOHAO_KEYFRAME_MAX_REFS", None)
    if old is not None:
        os.environ["SHUOHAO_KEYFRAME_MAX_REFS"] = old

print("\n[2] 群戏镜头：7 角色 + 场景图 = 8 张 → 只注入 5 个角色")
kept, dropped = kf._select_ref_chars(CAST7, has_scene=True, max_refs=6)
check(len(kept) + 1 == 6, "场景 1 张 + 角色 %d 张 = 6 张（不超上限）" % len(kept),
      detail="kept=%d" % len(kept))
check([m["name"] for m in kept] == ["平安", "如意", "玄衡叟", "执法长老", "高阶修士甲"],
      "按声明顺序保住头部（主角在第一位）",
      detail=str([m["name"] for m in kept]))
check(dropped == ["弟子乙", "弟子丙"], "被截的是尾部群演，不是主角", detail=str(dropped))

print("\n[3] 无场景图（特写/空镜）：7 角色 → 注入 6 个")
kept2, dropped2 = kf._select_ref_chars(CAST7, has_scene=False, max_refs=6)
check(len(kept2) == 6, "6 张额度全部给角色", detail="kept=%d" % len(kept2))
check(dropped2 == ["弟子丙"], "只截最后 1 个", detail=str(dropped2))

print("\n[4] 不超预算时零改动")
kept3, dropped3 = kf._select_ref_chars(mk(["平安", "如意"]), has_scene=True, max_refs=6)
check([m["name"] for m in kept3] == ["平安", "如意"] and dropped3 == [],
      "3 张以内的镜头原样返回，不丢任何参考图")
kept4, dropped4 = kf._select_ref_chars([], has_scene=False, max_refs=6)
check(kept4 == [] and dropped4 == [], "空镜/空角色清单不炸")

print("\n[5] provider 兜底：只截 agnes，不误伤别的模型")
refs8 = ["r%d" % i for i in range(8)]
capped = pg._cap_refs_for_model(refs8, "agnes-image-2.5-flash")
check(len(capped) == 6, "agnes 8 张 → 截到 6 张", detail=str(len(capped)))
check(capped == refs8[:6], "截尾部、保顺序（前 6 张原样）", detail=str(capped))
check(len(pg._cap_refs_for_model(refs8, "gpt-image-1")) == 8,
      "gpt-image 的 8 张原样放行（它支持 16 张，不能被误截）")
check(pg._cap_refs_for_model(refs8[:4], "agnes-image-2.5-flash") == refs8[:4],
      "不超上限时原样返回")
check(pg._cap_refs_for_model([], "agnes-image-2.5-flash") == [], "空列表不炸")
check(pg._cap_refs_for_model(refs8, "") == refs8, "model 为空时不猜上限")

print("\n[6] 代码结构锁：三处兜底都还在")
kf_src = KF.read_text(encoding="utf-8")
check("_select_ref_chars(chars, has_scene)" in kf_src,
      "关键帧主循环仍按预算选图（没被改回 for m in chars）")
check("trimmed_char_refs" in kf_src and "参考图预算告警" in kf_src,
      "有独立的「参考图被截断」告警，不与「缺资产」混为一谈")
pg_src = src_of("scripts/provider_gen.py")
check("_cap_refs_for_model" in pg_src and pg_src.count("_cap_refs_for_model(") >= 2,
      "provider 两处（agnes 直连 / media-gateway）都接了兜底")
tv_src = TV.read_text(encoding="utf-8")
check("上限 {_cap}" in tv_src or "_cap = 6 if 'agnes'" in tv_src,
      "studio_tenview 的十视图链路也加了同一道兜底")

print("\n通过 %d 项，失败 %d 项" % (passed, len(failures)))
if failures:
    for f in failures:
        print("  ✗ " + f)
    sys.exit(1)
