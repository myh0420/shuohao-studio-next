# -*- coding: utf-8 -*-
"""P111 单测：留档附表·每镜最后一算·探活耗时历史·缺账轮再对账·插画上限进表单。

跑法（项目根目录为 cwd）：
    python tests/lanes/selftest_p111_batch.py
"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
from _src import src_path  # noqa: E402  P191：读碎片拼接
os.environ.setdefault("LANES_ROOT", str(ROOT))

import codev_md  # noqa: E402
import job_runtime as jr  # noqa: E402

MDS = (ROOT / "scripts" / "codev_md.py").read_text(encoding="utf-8")
JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
HL = src_path("handlers_lanes.py").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
RT = (ROOT / "webapp" / "job_runtime.py").read_text(encoding="utf-8")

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


def render(at, start, total):
    return {"at": at, "ev": "render", "start_frames": start, "total_frames": total}


# 60 帧一镜 × 3 镜 = 180 帧（2 秒 × 30fps）
EDIT3 = {"fps": 30, "shots": [
    {"t0": 0.0, "t1": 2.0, "dur": 2.0, "type": "title"},
    {"t0": 2.0, "t1": 4.0, "dur": 2.0, "type": "bars"},
    {"t0": 4.0, "t1": 6.0, "dur": 2.0, "type": "line"},
]}
FMETA3 = {"frames": 180}


# ── 1. 帧级时刻表 ─────────────────────────────────────────────────────
print("\n── 1. 帧级时刻表（从 _cover_when 里拆出来的那一层）──")
_last = codev_md._frame_last([], 10)
eq("没事件时每一帧都是空串", _last, [""] * 10)
eq("帧数 0 时是空表", codev_md._frame_last([render("2026-12-25 10:00:00", 0, 5)], 0), [])

two = [render("2026-12-25 17:00:00", 0, 60),
       render("2026-12-26 08:00:00", 60, 180)]
last = codev_md._frame_last(two, 180)
eq("表长等于总帧数", len(last), 180)
eq("前缀留在旧时刻", last[0], "2026-12-25 17:00:00")
eq("前缀末帧也是旧时刻", last[59], "2026-12-25 17:00:00")
eq("之后的是新时刻", last[60], "2026-12-26 08:00:00")
eq("末帧是新时刻", last[179], "2026-12-26 08:00:00")
ok("非 render 事件不参与", codev_md._frame_last(
    [{"at": "2026-12-26 09:00:00", "ev": "patch"}], 5) == [""] * 5)
ok("缺 at 的事件被跳过", codev_md._frame_last(
    [{"ev": "render", "start_frames": 0, "total_frames": 3}], 3) == [""] * 3)
ok("total_frames 缺省时按总帧数算", codev_md._frame_last(
    [{"at": "2026-12-26 10:00:00", "ev": "render"}], 4) == ["2026-12-26 10:00:00"] * 4)
ok("start_frames 缺省从 0 起", codev_md._frame_last(
    [{"at": "2026-12-26 10:00:00", "ev": "render", "total_frames": 2}], 4)[2] == "")

# ── 2. 拆出来之后 _cover_when 的口径没变 ───────────────────────────────
print("\n── 2. 拆函数不能改口径 ──")
w = codev_md._cover_when(two, 180)
eq("总帧数不变", w["frames"], 180)
eq("真算过的帧数不变", w["done"], 180)
eq("没真算过的帧数不变", w["never"], 0)
eq("最久没重算的那一批还是 60 帧", w["oldest_n"], 60)
eq("最后一趟覆盖 120 帧（60–179）", w["newest_n"], 120)
eq("最旧时刻对得上", w["oldest"], "2026-12-25 17:00:00")
eq("最新时刻对得上", w["newest"], "2026-12-26 08:00:00")
eq("空事件仍是空字典", codev_md._cover_when([], 180), {})
eq("没真算过时仍是空字典",
   codev_md._cover_when([{"at": "x", "ev": "patch"}], 180), {})

# ── 3. 按镜切 ─────────────────────────────────────────────────────────
print("\n── 3. 每镜最后一次真算 ──")
b = codev_md._cover_by_shot(two, EDIT3, FMETA3)
eq("三镜三行", len(b["rows"]), 3)
eq("镜数", b["shots"], 3)
eq("每镜 60 帧", [r["frames"] for r in b["rows"]], [60, 60, 60])
eq("覆盖帧数加起来等于总帧数", sum(r["covered"] for r in b["rows"]), 180)
eq("三镜都算过", b["covered_shots"], 3)
eq("最旧的是第 1 镜", b["worst"]["shot"], 1)
eq("第 1 镜的时刻是旧的", b["rows"][0]["last_at"], "2026-12-25 17:00:00")
eq("第 2 镜的时刻是新的", b["rows"][1]["last_at"], "2026-12-26 08:00:00")
eq("没真算过的帧数为 0", [r["never"] for r in b["rows"]], [0, 0, 0])
eq("每镜也带自己的最旧时刻", b["rows"][1]["oldest_at"], "2026-12-26 08:00:00")

tail = codev_md._cover_by_shot([render("2026-12-26 09:00:00", 120, 180)], EDIT3, FMETA3)
eq("只重算最后一镜时，前两镜 60 帧没算过", [r["never"] for r in tail["rows"]], [60, 60, 0])
eq("最旧的就是被算过的那一镜", tail["worst"]["shot"], 3)
eq("只算过一镜就只写一遍", tail["covered_shots"], 1)

eq("没事件时是空字典", codev_md._cover_by_shot([], EDIT3, FMETA3), {})
eq("剪辑表为空时是空字典", codev_md._cover_by_shot(two, {"fps": 30, "shots": []}, FMETA3), {})
eq("帧数为 0 时是空字典", codev_md._cover_by_shot(two, EDIT3, {"frames": 0}), {})

# ── 4. 那一句人话 ─────────────────────────────────────────────────────
print("\n── 4. 每镜那一句话 ──")
t = codev_md._cover_by_shot_text(b)
ok("点名最旧的是第 1 镜", ("第 1 镜最旧" in t) and ("第 %d 镜最旧" % 1 in t), t)
ok("带上「最后一次真算在」", "最后一次真算在" in t, t)
ok("最近的一镜单独说", "最近的一镜算到" in t, t)
ok("没有漏算的帧就不提漏算", "一次没真算过" not in t, t)
t2 = codev_md._cover_by_shot_text(tail)
ok("有漏算的帧就照实数出来", "120 帧一次没真算过" in t2, t2)
eq("空输入给空串", codev_md._cover_by_shot_text({}), "")
eq("全没算过给空串", codev_md._cover_by_shot_text({"rows": [{"shot": 1, "last_at": ""}]}), "")

# ── 5. 留档附表 ───────────────────────────────────────────────────────
print("\n── 5. 历史判不了的点拼成一张表 ──")
from PIL import Image  # noqa: E402

tmp = Path(tempfile.mkdtemp(prefix="p111_sheet_"))
try:
    out = tmp / "run"
    (out / "frames" / "sample_prev").mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (90, 160), (30, 60, 90)).save(out / "frames" / "00090.jpg")
    Image.new("RGB", (90, 160), (120, 30, 40)).save(
        out / "frames" / "sample_prev" / "00090_p00090_v00.jpg")

    sheet = codev_md._archive_sheet(out, {"rows": [{"idx": 90, "has_old": True, "ver": 0}]})
    ok("有旧档就出一张图", (out / "archive_sheet.png").is_file())
    eq("画了一格", sheet["drawn"], 1)
    eq("总数一", sheet["total"], 1)
    ok("尺寸是正数", sheet["w"] > 0 and sheet["h"] > 0)
    eq("这一行认得出有旧档", [r["has_old"] for r in sheet["rows"]], [True])
    eq("版本号跟着旧快照走", sheet["rows"][0]["ver"], 0)

    # 没有旧档：灰格照画，不拿现在的冒充当时候
    out2 = tmp / "run2"
    (out2 / "frames").mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (90, 160), (30, 60, 90)).save(out2 / "frames" / "00012.jpg")
    sheet2 = codev_md._archive_sheet(out2, {"rows": [{"idx": 12}]})
    ok("没旧档也出图（灰格）", (out2 / "archive_sheet.png").is_file())
    eq("这一行照实写没旧档", [r["has_old"] for r in sheet2["rows"]], [False])
    eq("没旧档就没有版本号", sheet2["rows"][0]["ver"], None)

    # 行数多于上限：只画 6 行，但总数照实
    for i in range(8):
        Image.new("RGB", (90, 160), (20 + i, 50, 70)).save(
            out2 / "frames" / ("%05d.jpg" % i))
    many = {"rows": [{"idx": i, "has_old": False} for i in range(8)]}
    sheet3 = codev_md._archive_sheet(out2, many)
    eq("只画前 6 行", len(sheet3["rows"]), 6)
    eq("总数照实报 8", sheet3["total"], 8)

    eq("没有行就空字典", codev_md._archive_sheet(out2, {}), {})
    eq("盘上一帧都没有就空字典",
       codev_md._archive_sheet(tmp / "nope", {"rows": [{"idx": 1}]}), {})
finally:
    shutil.rmtree(tmp, ignore_errors=True)

# ── 6. 探活耗时历史 ───────────────────────────────────────────────────
print("\n── 6. 探活耗时留历史 ──")
jid = "p111_selftest_%d" % os.getpid()
alive = ROOT / "webapp" / ".jobs" / ("%s.alive" % jid)
if alive.is_file():
    alive.unlink()
try:
    d1 = jr.frames_alive_mark(jid, True, picks=[0, 30, 60], hits=3, dead=[],
                              by="auto", ms=[{"idx": 0, "ms": 10},
                                             {"idx": 30, "ms": 200},
                                             {"idx": 60, "ms": 30}])
    ok("当次账里就有 hist", isinstance(d1.get("hist"), list) and len(d1["hist"]) == 1)
    h0 = d1["hist"][0]
    eq("总耗时求和", h0["total_ms"], 240.0)
    eq("最慢一点是 200 毫秒", h0["worst_ms"], 200.0)
    eq("最慢的是第 30 帧", h0["worst_idx"], 30)
    eq("点数记下来了", h0["n"], 3)
    eq("来源记下来了", h0["by"], "auto")
    ok("历史带时刻", bool(h0.get("at")))

    d2 = jr.frames_alive_mark(jid, True, picks=[0], hits=1, dead=[], by="ui",
                              ms=[{"idx": 0, "ms": 9}])
    eq("第二次追加在前一条后面", len(d2["hist"]), 2)
    eq("第一条还在", d2["hist"][0]["by"], "auto")
    eq("新的在后", d2["hist"][1]["by"], "ui")

    for i in range(14):
        jr.frames_alive_mark(jid, True, picks=[i], hits=1, dead=[], by="api",
                             ms=[{"idx": i, "ms": 5 + i}])
    d3 = jr._alive_doc(jid)
    eq("最多留 12 条", len(d3["hist"]), 12)
    eq("留下的是最近的那批", d3["hist"][-1]["worst_idx"], 13)

    a = jr.job_frames_alive(jid)
    eq("详情拿到的也是 12 条", len(a["hist"]), 12)
    ok("摘要里还留着逐点耗时", isinstance(a.get("ms"), list) and len(a["ms"]) >= 0)
    ok("摘要里还留着谁探的", "by" in a)
finally:
    if alive.is_file():
        alive.unlink()

# ── 7. 后端接口与字段 ─────────────────────────────────────────────────
print("\n── 7. 后端把两样东西端到页面 ──")
ok("详情 gate 段给 cover_by_shot", '"cover_by_shot": _cbs' in HL)
ok("详情 gate 段给 archive_sheet", '"archive_sheet": _sheet' in HL)
ok("附表只认落盘的那份 json", "archive_sheet.json" in HL)
ok("每镜表只认落盘的那份 json", "cover_by_shot.json" in HL)
ok("每镜那句人话在详情里补算", "_cover_by_shot_text" in HL)
ok("口播摘要给出想画几张", '"art_want": art_want' in HL)
ok("口播摘要给出砍掉几张", '"art_cut": art_cut' in HL)
ok("上限兜底也读 max_n", 'n_want' in HL and 'n_cut' in HL)
ok("再对账接口存在", "def _h_post_job_codev_recheck" in HL)
ok("再对账不写产物", "不写产物" in HL)
ok("再对账只收 codev 支路", '!= "codev"' in HL)
ok("路由登记了 codev/recheck", "codev/recheck" in SRV)
ok("插画上限在配置白名单里", '"talk_art_max"' in SRV)
ok("插画上限有取值区间", '"talk_art_max": (0.0, 40.0)' in SRV)

# ── 8. 页面上的五处改法 ───────────────────────────────────────────────
print("\n── 8. 页面看得见 ──")
ok("缺账轮那块有「再对一次账」", "gap-recheck" in JS)
ok("对账行带轮号可定位", "data-gap-round" in JS)
ok("点击按轮号就地替换", "recheckGaps" in JS)
ok("请求的是 recheck 接口", "codev/recheck" in JS)
ok("有一句对账结果提示", "gap-recheck-msg" in JS)
ok("轴块有每镜那张表", "每镜最后一次真算是什么时候" in JS)
ok("最旧那一镜单独标出来", "· 最旧" in JS)
ok("附表用图片显示", "archive_sheet" in JS)
ok("附表说明灰格是什么", "灰格" in JS)
ok("探活那句带最近几次", "最近" in JS and "最慢一点：" in JS)
ok("一路变慢会点名", "一路在变慢" in JS)
ok("列表行写想画几张/压掉几张", "想画" in JS and "压掉" in JS)
ok("新建口播表单有插画上限", 'id="fArtMax"' in HTML)
ok("表单给了默认 6", 'value="6"' in HTML)
ok("提交时带上上限", "payload.talk_art_max" in JS)
ok("上限越界当场拒", "插画上限要填" in JS)
ok("表单记忆包含这一项", JS.count("'fArtMax'") >= 2)
ok("服务端默认值回填到表单", "S.cfg.talk_art_max" in JS)
ok("里外两处都提到了这个键", "talk_art_max" in JS and "talk_art_max" in SRV)

print("\nP111 单测：%d 通过 / %d 失败" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
