# -*- coding: utf-8 -*-
"""P112 单测：确定性双跑·响度判据·安全区·比点同源·改过没重算·附表上限。

跑法（项目根目录为 cwd，需要 node + Chrome，双跑那一项会真渲 2 帧 ×2 次）：
    python tests/lanes/selftest_p112_batch.py
"""
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
from _src import src_of, src_path  # noqa: E402  P191：读碎片拼接

from _fixtures import need  # noqa: E402  P192：缺历史产物夹具就 SKIP，不当失败
need("output/_tests/p96/gate3_9x16", why='p112 拿 edit.json 校验剪辑单')
os.environ.setdefault("LANES_ROOT", str(ROOT))

import codev_md  # noqa: E402
import codev_render as cr  # noqa: E402
import check_talk  # noqa: E402

JS_EDIT = src_of("static/lanes.js")
SCENE = (ROOT / "scenes" / "codev.js").read_text(encoding="utf-8")
CT = (ROOT / "scripts" / "check_talk.py").read_text(encoding="utf-8")
MDS = (ROOT / "scripts" / "codev_md.py").read_text(encoding="utf-8")
HL = src_path("handlers_lanes.py").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
CRD = (ROOT / "scripts" / "codev_render.py").read_text(encoding="utf-8")

OK = [0, 0]


def ok(name, cond, detail=""):
    if cond:
        OK[0] += 1
        print("  ok    %s" % name)
    else:
        OK[1] += 1
        print("  FAIL  %s  %s" % (name, detail))


def eq(name, got, want):
    ok(name, got == want, "got=%r want=%r" % (got, want))


EDIT = json.loads((ROOT / "output" / "_tests" / "p96" / "gate3_9x16" / "edit.json")
                  .read_text(encoding="utf-8"))

# ── 1. 确定性：同一份表两次渲出同一批像素 ─────────────────────────────
print("\n── 1. 确定性双跑（真渲，第 0 镜两帧 ×2 次）──")
tmp = Path(tempfile.mkdtemp(prefix="p112_det_"))
try:
    a, b = tmp / "a", tmp / "b"
    cr.sample(EDIT, a, only=[0])
    cr.sample(EDIT, b, only=[0])
    fa = sorted(x.name for x in a.glob("*.jpg"))
    fb = sorted(x.name for x in b.glob("*.jpg"))
    eq("两次渲出来的文件名一样", fa, fb)
    ok("两次至少渲出一帧", len(fa) >= 1, fa)
    same = 0
    from PIL import Image  # noqa: E402
    for n in fa:
        if Image.open(a / n).tobytes() == Image.open(b / n).tobytes():
            same += 1
    eq("逐像素完全一致", same, len(fa))
finally:
    shutil.rmtree(tmp, ignore_errors=True)

print("\n── 1b. 源码里不许有裸随机 ──")
# 允许的随机只有一种：种子派生的伪随机（mulberry32 / hash 噪声）。
# 直接调 Math.random() 会让"同一份表渲出同一批像素"这条底线当场失效。
_js_rand = re.findall(r"Math\.random\s*\(", SCENE)
eq("场景里没有裸 Math.random()", _js_rand, [])
ok("场景用的是种子派生伪随机", "mulberry32(" in SCENE and "const SEED" in SCENE)
_py_rand = re.findall(r"\brandom\.(random|randint|choice|shuffle|uniform)\s*\(",
                      "\n".join((ROOT / "scripts" / n).read_text(encoding="utf-8")
                                for n in ("codev_render.py", "codev_plan.py", "codev_md.py",
                                          "codev_music.py", "codev_contact.py")))
eq("绘制/合成侧没有裸 random", _py_rand, [])

# ── 2. 响度判据 ───────────────────────────────────────────────────────
print("\n── 2. 响度落区间外要说偏哪边 ──")
fake = {"input_i": "-18.40", "input_tp": "-1.20", "input_lra": "5.0"}


def _fake_loud(val, tp="-1.2"):
    fake["input_i"] = str(val)
    fake["input_tp"] = tp
    orig = check_talk._run
    check_talk._run = lambda *a, **k: (0, json.dumps(fake))
    try:
        return check_talk.probe_loudness("x.mp4")
    finally:
        check_talk._run = orig


q = _fake_loud(-18.4)
eq("偏低判 quiet", q.get("verdict"), "quiet")
ok("偏低要说低了多少 LU", "偏轻" in (q.get("hint") or "") and "2.4" in q["hint"], q.get("hint"))
eq("区间是 −16…−12", q.get("range"), [-16.0, -12.0])
l = _fake_loud(-9.5)
eq("偏高判 loud", l.get("verdict"), "loud")
ok("偏高要说高压过头", "偏响" in (l.get("hint") or ""), l.get("hint"))
m = _fake_loud(-13.0)
eq("区间内判 ok", m.get("verdict"), "ok")
eq("区间内不给提示", m.get("hint"), "")
inf = _fake_loud(float("-inf"))
eq("全静默时不给判据", inf.get("verdict"), None)
ok("写着偏哪边的文案在质检里", "响度" in CT and "区间" in CT)

# ── 3. 安全区表 ───────────────────────────────────────────────────────
print("\n── 3. 安全区表立起来 ──")
ok("场景里有 SAFE 表", "const SAFE" in SCENE)
ok("横竖分两档", "'portrait'" in SCENE and "'landscape'" in SCENE)
ok("四边都从表里取（值不变）", "side: M, top: M, bottom: M" in SCENE)
ok("竖屏底边建议写清楚了", "220" in SCENE and "短边" in SCENE)
ok("进度条比例进了账", "hud_bar_ratio" in CRD)
ok("比例按短边算", "min(int(edit[\"w\"]), int(edit[\"h\"]))" in CRD)

# ── 4. 比点同源 ───────────────────────────────────────────────────────
print("\n── 4. 门里看的点 = 出片后说的点 ──")
pk = cr.probe_picks(EDIT)
ok("清单非空", pk["n"] > 0, pk["n"])
eq("清单帧号有序去重", pk["picks"], sorted(set(pk["picks"])))
eq("每镜都有一段", len(pk["rows"]), len(EDIT["shots"]))
_all = []
for r in pk["rows"]:
    _all.extend(r["idx"])
eq("行内帧号并起来等于总清单", sorted(set(_all)), pk["picks"])
# 门里人看的那一帧（pick_index）必须在清单里——这就是"看过的和查过的是同一批"。
import codev_plan  # noqa: E402
for i, sh in enumerate(EDIT["shots"]):
    sp = int(codev_plan.pick_index(sh, EDIT["fps"]))
    ok("第 %d 镜门里那一帧（%d）进了比点清单" % (i + 1, sp), sp in pk["picks"], pk["picks"][:12])

tmp2 = Path(tempfile.mkdtemp(prefix="p112_picks_"))
try:
    doc = cr.write_probe_picks(EDIT, tmp2)
    ok("清单落盘了", (tmp2 / "probe_picks.json").is_file())
    eq("落盘的份数一致", doc.get("n"), pk["n"])
    ok("落盘带时刻", bool(doc.get("at")))
    back = cr._picks_doc(tmp2)
    ok("读得回来", isinstance(back, dict) and back.get("n") == pk["n"])
    eq("空目录读不到清单", cr._picks_doc(tmp2 / "nope"), None)
    (tmp2 / "probe_picks.json").write_text('{"picks": "坏"}', encoding="utf-8")
    eq("格式不对当成没清单", cr._picks_doc(tmp2), None)
finally:
    shutil.rmtree(tmp2, ignore_errors=True)

eq("显式 step 时不掺门里那一帧", cr.probe_picks(EDIT, step=30)["picks"][:1], [0])
ok("probe_sigs 支持 picks 参数", "picks=None" in CRD)
ok("三种来源都记在账里", 'item["src"] = src' in CRD)
ok("上限变了就不认旧清单", "旧清单不再代表这一趟" in CRD)
ok("账里带清单摘要", '"probe_picks"' in CRD)

# ── 4b. 打点确定性：真抽两遍（P118）──────────────────────────────────
# 这一节原来只有上面那四条源码断言，等于只验"函数有入口"，没验"抽出来的东西稳"。
# 打点是查重、防换帧的地基：同一批帧抽两遍，帧号与指纹只要差一位，
# 后面所有"这一镜跟上次一样"的结论都不成立。这里对着盘上真帧抽两遍。
print("\n── 4b. 打点确定性：同一批帧抽两遍（真跑）──")
_FR = ROOT / "output" / "_tests" / "p96" / "gate3_9x16" / "frames"
if _FR.is_dir() and list(_FR.glob("*.jpg")):
    _s1 = cr.probe_sigs(EDIT, _FR, step=30)
    _s2 = cr.probe_sigs(EDIT, _FR, step=30)
    ok("抽得出点", len(_s1) > 0, len(_s1))
    eq("两次点数一样", len(_s1), len(_s2))
    eq("两次帧号一模一样", [x["idx"] for x in _s1], [x["idx"] for x in _s2])
    eq("两次指纹一模一样", [x.get("dhash") for x in _s1], [x.get("dhash") for x in _s2])
    ok("每个点都带来源", all(x.get("src") for x in _s1), _s1[:2])
    # 反证：指纹不能是个常数函数——真帧之间必须抽得出不同的指纹
    ok("不同帧抽出的指纹不全相同", len({x.get("dhash") for x in _s1}) > 1,
       len({x.get("dhash") for x in _s1}))
    # 同一份清单连算两次也要一致（清单是查重的另一条入口）
    eq("比点清单两次一致",
       cr.probe_picks(EDIT)["picks"], cr.probe_picks(EDIT)["picks"])
    # 越界帧号不能凭空造指纹：抽一个不存在的帧，结果里不许出现它
    _s3 = cr.probe_sigs(EDIT, _FR, picks=[0, 999999])
    eq("不存在的帧不产出指纹", [x["idx"] for x in _s3], [0])
else:
    for _n in ("抽得出点", "两次点数一样", "两次帧号一模一样", "两次指纹一模一样",
               "每个点都带来源", "不同帧抽出的指纹不全相同", "比点清单两次一致",
               "不存在的帧不产出指纹"):
        ok(_n + "（缺帧目录）", False, str(_FR))

# ── 5. 改过没重算 ─────────────────────────────────────────────────────
print("\n── 5. 改过表却没重算的镜要单独点名 ──")
FMETA = {"frames": 465}
EV = [
    {"at": "2026-12-26 09:00:00", "ev": "render", "start_frames": 0, "total_frames": 465},
    # 第 2 镜在出片之后又改了一次表 —— 这一镜现在挂的是旧画面
    {"at": "2026-12-26 10:00:00", "ev": "patch", "shot": 2},
    # 第 1 镜改在渲染之前，不算 stale
    {"at": "2026-12-26 08:00:00", "ev": "patch", "shot": 1},
]
b = codev_md._cover_by_shot(EV, EDIT, FMETA)
eq("三镜三行", len(b["rows"]), 3)
eq("第 1 镜不算改过没重算", b["rows"][0]["stale"], False)
eq("第 2 镜改过没重算", b["rows"][1]["stale"], True)
eq("第 2 镜记下了改动次数", b["rows"][1]["patched_n"], 1)
eq("stale 汇总里只有第 2 镜", [x["shot"] for x in b["stale"]], [2])
t = codev_md._cover_by_shot_text(b)
ok("那一句话点名第 2 镜", "第 2 镜改过表但没重算" in t, t)
ok("人话说明了画面还是旧的", "画面还是改之前的" in t, t)
b2 = codev_md._cover_by_shot([{"at": "2026-12-26 09:00:00", "ev": "render",
                               "start_frames": 0, "total_frames": 465}], EDIT, FMETA)
eq("没改过表就没有 stale", b2.get("stale"), [])
ok("页面把 stale 行染红", "r.stale ? ' style=\"color:var(--bad)\"" in JS_EDIT)
ok("页面上写着改过没重算", "改过表但没重算" in JS_EDIT)
ok("详情把 stale 显式搬出来", '"stale": bool(r.get("stale"))' in HL)

# ── 6. 附表行数可配置 + 图片引用校验 ───────────────────────────────────
print("\n── 6. 附表行数 + 引用前先看盘上有没有 ──")
eq("默认 6 行", codev_md.SHEET_ROWS, 6)
eq("设成 10 就用 10", codev_md.set_sheet_rows(10), 10)
eq("低于 2 夹到 2", codev_md.set_sheet_rows(1), 2)
eq("高于 20 夹到 20", codev_md.set_sheet_rows(99), 20)
eq("坏值不改动", codev_md.set_sheet_rows("abc"), 20)
codev_md.set_sheet_rows(6)
eq("恢复默认", codev_md.SHEET_ROWS, 6)
ok("配置键进了白名单", '"codev_sheet_rows"' in SRV)
ok("配置键有区间", '"codev_sheet_rows": (2.0, 20.0)' in SRV)
ok("详情读配置再设行数", "set_sheet_rows" in HL)
ok("报告引用前先看盘上有没有", "_sheet_path.is_file()" in MDS)
ok("图没了就照实说没画出来", "附表没画出来" in MDS)

print("\nP112 单测：%d 通过 / %d 失败" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
