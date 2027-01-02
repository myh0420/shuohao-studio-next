"""P109 单测：轨迹时刻 · 缺账推断 · 并排图来源 · 探活来源 · 门前代价 · 列表覆盖。

跑法（必须带环境变量，否则 scripts/ 与 webapp/ 里的模块互相找不到）：

  set PYTHONNOUSERSITE=1
  set PYTHONPATH=<root>\\scripts;<root>\\webapp
  set LANES_ROOT=<root>
  python tests\\lanes\\selftest_p109_batch.py

约定：这里只断言**行为**（输入 → 输出），不钉源码相邻行、不钉数量、不钉常量名——
那类断言在 P99 到 P108 之间反复误报，最后只能删掉。
"""

import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(os.environ.get("LANES_ROOT") or
            Path(__file__).resolve().parents[2]).resolve()
for _p in (ROOT / "scripts", ROOT / "webapp"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
from _src import src_of  # noqa: E402  P192：lanes.js 已切成 12 片，读碎片拼接

import codev_md            # noqa: E402
import job_runtime         # noqa: E402

OK = 0
FAIL = 0
CUR = ""


def sec(name):
    global CUR
    CUR = name
    print("\n=== %s ===" % name)


def ck(cond, what, extra=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("  ok   %s" % what)
    else:
        FAIL += 1
        print("  FAIL %s %s" % (what, extra))


def eq(a, b, what):
    ck(a == b, what, "got=%r want=%r" % (a, b))


# ── 一、_span_text：跨度说人话 ──────────────────────────────────────────
sec("一、_span_text 把人话跨度算对")
st = codev_md._span_text
ck(st("2026-12-26 08:16:00", "2026-12-26 08:25:00") == "9 分钟",
   "9 分钟", st("2026-12-26 08:16:00", "2026-12-26 08:25:00"))
ck(st("2026-12-26 02:18:00", "2026-12-26 08:25:00") == "6 小时 7 分",
   "6 小时 7 分", st("2026-12-26 02:18:00", "2026-12-26 08:25:00"))
ck("小时" in st("2026-12-25 10:00:00", "2026-12-26 08:00:00"),
   "跨天仍用小时/天说，不出现「22 小时 0 分」以外的怪格式")
ck(st("2026-12-26 08:25:00", "2026-12-26 08:25:00") in ("", "0 秒"),
   "零跨度不编造", st("2026-12-26 08:25:00", "2026-12-26 08:25:00"))
ck(st("", "2026-12-26 08:25:00") == "", "缺一端就返回空，不写「—」冒充")

# ── 二、_track_span：轨迹首末跨度 ────────────────────────────────────────
sec("二、_track_span 只按首末算，少于两点不给")
ts = codev_md._track_span
ck(ts([]) == "", "空轨迹 → 空")
ck(ts([{"from": 0.44, "to": 0.47, "at": "2026-12-26 02:18:10"}]) == "",
   "只有一次改动 → 没有跨度可言")
tr = [{"from": 0.44, "to": 0.47, "at": "2026-12-26 02:18:10"},
      {"from": 0.51, "to": 0.53, "at": "2026-12-26 08:25:10"}]
ck(ts(tr) == "6 小时 7 分", "两次改动之间按首末算跨度", ts(tr))
# 中间夹一条没有 at 的：不许因此把跨度算成 0
tr2 = [tr[0], {"from": 0.47, "to": 0.49, "at": ""}, tr[1]]
ck(ts(tr2) == "6 小时 7 分", "中间缺时刻不影响首末", ts(tr2))

# ── 三、_gap_guess：四种卡法各自给方向，且都标明是推断 ─────────────────
sec("三、_gap_guess 按事件形态给方向")
gg = codev_md._gap_guess
a = gg({"confirm": 1, "render": 0, "patch": 1, "open": 1})
ck("确认" in a and "渲" in a, "确认了却没有渲染 → 指向「确认了没开始渲」", a)
b = gg({"confirm": 0, "render": 0, "patch": 2, "open": 1})
ck("没确认" in b, "改完没确认 → 指向「门等到超时」", b)
c = gg({"confirm": 0, "render": 0, "patch": 0, "open": 3})
ck("门开着" in c, "只开过门 → 指向「既没改也没确认」", c)
d = gg({})
ck("归档账" in d, "一条事件都没有 → 照实说账里没有", d)
ck(gg({"confirm": 1, "render": 1}) == "",
   "有渲染事件就不猜——已经渲了，就不是「没渲」")

# ── 四、_gap_detail：render 单列，推断挂到每一条 ─────────────────────────
sec("四、_gap_detail 把 render 单列，并给每条挂推断")
events = [
    {"_round": 1, "ev": "open", "at": "2026-12-25 11:30:00"},
    {"_round": 1, "ev": "patch", "at": "2026-12-25 11:30:35"},
    {"_round": 1, "ev": "confirm", "at": "2026-12-25 11:31:00"},
    {"_round": 2, "ev": "open", "at": "2026-12-25 11:33:00"},
    {"_round": 3, "ev": "open", "at": "2026-12-25 11:40:00"},
    {"_round": 3, "ev": "confirm", "at": "2026-12-25 11:41:00"},
    {"_round": 3, "ev": "render", "at": "2026-12-25 11:42:00"},
]
det = codev_md._gap_detail(events, [1, 2])
ck(len(det) == 2, "只回缺账那几轮", len(det))
by = {int(x["round"]): x for x in det}
ck(by[1].get("guess", "").startswith("确认"), "第 1 轮：确认过没渲 → 推断确认了没渲",
   by[1].get("guess"))
ck(by[2].get("guess", "").startswith("门开着"), "第 2 轮：只开门 → 推断超时自退",
   by[2].get("guess"))
ck(int(by[1].get("render") or 0) == 0, "render 计数单列（第 1 轮为 0）")
ck(int(by[2].get("render") or 0) == 0, "render 计数单列（第 2 轮为 0）")
# 第 3 轮有 render：不该出现在缺账清单里，即便调用方误传
det2 = codev_md._gap_detail(events, [3])
ck(det2 and int(det2[0].get("render") or 0) == 1,
   "有 render 的轮能被识别出来（数量为 1）")
ck(det2[0].get("guess") == "", "有 render 的轮不硬给推断", det2[0].get("guess"))

# ── 五、_gap_text：行为不回退 ───────────────────────────────────────────
sec("五、_gap_text 仍然说得出「改表/续期/确认」")
txt = codev_md._gap_text(by[1])
ck("改表" in txt and "确认" in txt, "第 1 轮那句话含改表与确认", txt)
txt2 = codev_md._gap_text({"patch": 0, "renew": 0, "confirm": 0, "open": 1, "other": 0})
ck("开过门" in txt2, "只开门的那轮说「开过门」", txt2)

# ── 六、_cover_src：左图是「第一次」还是「第 N 版」 ─────────────────────
sec("六、_cover_src 分清 v00 与 vNN")
cs = codev_md._cover_src
v0 = cs("00001_p00090_v00.jpg")
ck(v0["first"] is True, "v00 标记为第一次")
ck("第一次" in v0["text"], "v00 的文案说「第一次」", v0["text"])
v3 = cs("00001_p00090_v03.jpg")
ck(v3["first"] is False, "v03 不是第一次")
ck("第 3" in v3["text"], "v03 的文案点名第 3 版", v3["text"])
ck(cs("")["text"] == "", "没有文件名 → 不给描述")
ck(cs("00001_p00090.jpg")["ver"] is None, "没有 _vNN 的老图 → 版本未知，不冒充")

# ── 七、_cover_src_of_frame + _cover_compare：真画一张并带来源行 ─────────
sec("七、并排图：生成 + 左图来源 + 高度容得下多出来的一行")
tmp = Path(tempfile.mkdtemp(prefix="p109_"))
try:
    fr = tmp / "frames"
    (fr / "sample_prev").mkdir(parents=True)
    from PIL import Image
    Image.new("RGB", (270, 480), (20, 24, 30)).save(fr / "00090.jpg")
    Image.new("RGB", (270, 480), (40, 44, 52)).save(
        fr / "sample_prev" / "00001_p00090_v00.jpg")
    src = codev_md._cover_src_of_frame(tmp, 90)
    ck(src["first"] is True, "从盘上找到的旧档是 v00")
    name = codev_md._cover_compare(tmp, 90, "jpg", cur_grad=6.1, old_grad=0.0)
    ck(bool(name), "并排图生成成功", name)
    out_png = tmp / (name or "-")
    ck(out_png.is_file(), "落盘的 png 存在")
    if out_png.is_file():
        im = Image.open(out_png)
        # 两格被缩到 360 高；标题三行 +「这一份是…」+ 标签行 + 底边 ≈ 122，
        # 合计 482。低于 470 就说明「来源那一行」没占位置（被压进标签里了）。
        ck(im.height >= 470, "画布够高（多出来的来源行没把图挤掉）", im.height)
        ck(im.width > 270, "两格并排，比单格宽")
    # 没有旧档时不硬凑一张
    ck(codev_md._cover_compare(tmp, 91, "jpg") == "",
       "找不到旧档就返回空，不拿现在的图冒充当时")
finally:
    shutil.rmtree(tmp, ignore_errors=True)

# ── 八、探活账：by 落盘并回读 ───────────────────────────────────────────
sec("八、探活账记「谁探的」，重启后还读得到")
JID = "p109selftest"
try:
    doc = job_runtime.frames_alive_mark(JID, True, picks=[30, 90, 120, 179],
                                       hits=4, dead=[], by="ui")
    ck(doc.get("by") == "ui", "写进去的 by 就是传入的来源", doc.get("by"))
    back = job_runtime.job_frames_alive(JID)
    ck(back.get("by") == "ui", "回读得到 by（换一屏也知道谁探的）", back.get("by"))
    ck(len(back.get("picks") or []) == 4, "点数也一并回来")
    doc2 = job_runtime.frames_alive_mark(JID, True, picks=[90], hits=1, by="auto")
    ck(doc2.get("by") == "auto", "再探一次能改来源（人手点 vs 自动）")
    ck(job_runtime.job_frames_alive(JID).get("by") == "auto", "回读跟着变")
    # 老的账没有 by：不许因此判成「探过」以外的状态
    ck(job_runtime.job_frames_dead(JID) is False, "全通时 frames_dead 为 False")
finally:
    p = Path(job_runtime._alive_path(JID) or "")
    try:
        if p and p.is_file():
            dst = ROOT / ".tmp"
            dst.mkdir(exist_ok=True)
            shutil.move(str(p), str(dst / (JID + ".alive.done")))
    except Exception as e:
        print("  清理失败（不影响结论）：%s" % e)

# ── 九、前端那几句话真的在文件里（松断言，只查人话） ─────────────────────
sec("九、页面那四句话在 lanes.js 里")
js = src_of("static/lanes.js")
for s, what in [("还能再放", "门前报「上限 40 点、还能再放 16 点」"),
                ("已压到每镜", "压到下限仍超上限时的说法"),
                ("左图这一份是", "并排图说清左图是哪一版"),
                ("人手点的", "探活那句话带来源"),
                ("全覆盖 ", "列表行压成六个字"),
                ("跨 ${", "轨迹后面跟跨度")]:
    ck(s in js, what)

# ── 十、_cum_stats 的 span/rendered_span 仍能给列表用 ────────────────────
sec("十、累计账的 span/rendered_span 形状没变")
cum = codev_md._cum_stats(
    [{"_round": 1, "ev": "open", "at": "2026-12-26 08:00:00"},
     {"_round": 1, "ev": "confirm", "at": "2026-12-26 08:01:00"},
     {"_round": 1, "ev": "render", "at": "2026-12-26 08:02:00",
      "start_frames": 180, "total_frames": 465, "saved_pct": 38.7, "why": "patch"}],
    465, 1)
ck(int(cum.get("span") or 0) == 465, "span = 整段帧数", cum.get("span"))
ck(int(cum.get("rendered_span") or 0) > 0, "rendered_span 有值（列表靠它算覆盖）",
   cum.get("rendered_span"))
ck(isinstance(cum.get("no_render"), list), "no_render 仍是 list")

print("\n%d 通过 / %d 失败" % (OK, FAIL))
sys.exit(1 if FAIL else 0)
