# -*- coding: utf-8 -*-
"""P91 单测：codev 第三批 —— 试片（只渲前几秒）与卡点强度旋钮。

两块各自对着一类"不测就一定会翻车"的地方：

1. **试片**。它省的是渲染时间，赔的必须是"账"。三件事必须成立：
   * 截断发生在**表**上，五步都读同一张被截短的表——不能视频 3 秒、音轨 25 秒；
   * 截出来的半镜不能短于 0.6s（半秒黑场比没有更坏），且至少留一镜；
   * 成片叫 `preview.mp4`，**不许覆盖**整段的 `E01.mp4`；报告里 `preview_sec` 与
     `preview_of` 两个数都要在——只有前者，日后会被当成"这表就值 3 秒"。
2. **卡点强度**。它是一个旋钮，不是一套新配方：只改三处增益（卡点/提示音/侧链深度），
   不改音高与音色。要测的是"单调性"与"归一化之后 RMS 不变、峰值跟着走"，
   以及"越界值不能把音轨顶爆"。

跑法：python tests/lanes/selftest_p91_batch.py
"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in (str(ROOT / "scripts"), str(ROOT / "webapp")):
    if p not in sys.path:
        sys.path.insert(0, p)
from _src import src_path    # noqa: E402  (P191 拆包后读碎片拼接)；P191 拆包后读碎片拼接
os.environ.setdefault("LANES_ROOT", str(ROOT))

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    (PASS if cond else FAIL).append(name + ("" if cond else " | " + str(detail)))


def eq(name, got, want):
    ok(name, got == want, "got=%r want=%r" % (got, want))


def near(name, got, want, tol):
    try:
        good = abs(float(got) - float(want)) <= tol
    except (TypeError, ValueError):
        good = False
    ok(name, good, "got=%r want=%r±%r" % (got, want, tol))


import codev_plan as cp
import codev_music as cm

TMP = Path(tempfile.mkdtemp(prefix="p91_"))

SHEET = {
    "title": "P91 探针表",
    "shots": [
        {"type": "title", "dur": 3.2, "kicker": "题头", "title": "第九层", "sub": "副题"},
        {"type": "kpi", "dur": 4.4, "label": "份数", "num": 417, "unit": "份", "cap": "副题"},
        {"type": "bars", "dur": 4.8, "trans": "cut", "title": "三种",
         "items": [{"k": "原声", "v": 0.98}, {"k": "克隆", "v": 0.12}]},
        {"type": "line", "dur": 5.0, "trans": "wipe", "title": "走势",
         "points": [12, 18, 41, 52], "labels": ["一", "二", "三", "四"]},
        {"type": "steps", "dur": 4.2, "title": "四道手", "items": ["登记", "分离", "比对", "出意见"]},
        {"type": "quote", "dur": 3.6, "trans": "hard", "text": "录音不会撒谎。", "by": "林砚"},
    ],
}
RAW = json.dumps(SHEET, ensure_ascii=False)

try:
    # ── 1. 截断：分母是表，不是渲染器 ────────────────────────────────
    full = cp.build(RAW, ar="9:16", fps=30)
    eq("整段 6 镜", len(full["shots"]), 6)
    near("整段 25.2s", full["total_sec"], 25.2, 0.02)
    eq("整段 756 帧", full["frames"], 756)
    ok("整段没有 preview_sec", "preview_sec" not in full, full.get("preview_sec"))

    pv3 = cp.build(RAW, ar="9:16", fps=30, preview=3.0)
    eq("3 秒试片只留 1 镜", len(pv3["shots"]), 1)
    near("3 秒试片 = 3.00s", pv3["total_sec"], 3.0, 0.001)
    eq("3 秒试片 = 90 帧", pv3["frames"], 90)
    near("记了整段时长", pv3["preview_of"], 25.2, 0.02)
    near("记了试片时长", pv3["preview_sec"], 3.0, 0.001)
    eq("首镜起点仍是 0", pv3["shots"][0]["t0"], 0.0)
    ok("截出来的半镜打了 cut 标", pv3["shots"][0].get("cut") is True, pv3["shots"][0])

    pv6 = cp.build(RAW, ar="9:16", fps=30, preview=6.0)
    eq("6 秒试片跨 2 镜", len(pv6["shots"]), 2)
    near("第 2 镜被截到 2.8s", pv6["shots"][1]["dur"], 2.8, 0.01)
    near("第 2 镜终点 = 6.0", pv6["shots"][1]["t1"], 6.0, 0.001)
    eq("6 秒 = 180 帧", pv6["frames"], 180)

    pv1 = cp.build(RAW, ar="9:16", fps=30, preview=1.2)
    near("1.2 秒也留一镜（不交空片）", pv1["total_sec"], 1.2, 0.001)
    eq("1.2 秒 = 36 帧", pv1["frames"], 36)

    # 半镜不足 0.6s 就整镜丢掉：3.2s 的第一镜 + 5.4s 的截断点 → 第二镜只剩 2.2s（留），
    # 5.9s 的截断点 → 第二镜剩 2.7s（留）；这里挑一个只剩 0.3s 的点验丢镜
    pv4 = cp.build(RAW, ar="9:16", fps=30, preview=3.4)
    eq("3.4 秒：第二镜只剩 0.2s → 整镜丢掉", len(pv4["shots"]), 1)
    near("丢掉后仍补到 3.4s 附近的整帧", pv4["total_sec"], 3.2, 0.02)

    deep = json.loads(json.dumps(full))
    before = json.dumps(deep, ensure_ascii=False, sort_keys=True)
    _ = cp.clip(deep, 3.0)
    eq("clip 不改入参", json.dumps(deep, ensure_ascii=False, sort_keys=True), before)

    cl0 = cp.clip(full, 0.0)
    ok("clip(0) 至少留一镜", len(cl0["shots"]) >= 1, cl0["shots"])
    ok("clip(0) 也打了 preview 标", cl0.get("preview_sec") is not None, cl0.get("preview_sec"))

    # 试片不改画幅/风格/帧率：它只改时间轴
    eq("试片保留画幅", (pv3["w"], pv3["h"]), (1080, 1920))
    eq("试片保留风格", pv3["style"], full["style"])
    eq("试片保留帧率", pv3["fps"], full["fps"])
    eq("18s 表在 16:9 下也是试片", len(cp.build(RAW, ar="16:9", fps=24, preview=2.0)["shots"]), 1)

    # ── 2. C1：配置进表（含越界夹回）────────────────────────────────
    import lanes.codev as lc
    from lanes.codev import render as _cv_render  # P184：_probe_dur 真身在 render.py

    class FakeStep(dict):
        def __init__(self):
            super().__init__({"name": "x", "status": "ok"})

    class FakeCtx:
        def __init__(self, out, cfg=None, text=""):
            self.output_path = Path(out)
            self.cfg = cfg or {}
            self.text = text
            self.errors = []
            self.steps = [FakeStep()]
            self.ran = []
            self.notify = lambda: None

        def run(self, name, args, **kw):
            self.ran.append(list(args))
            self.steps.append(FakeStep())
            last = str(args[-1])
            if last.endswith(".mp4"):
                Path(last).parent.mkdir(parents=True, exist_ok=True)
                Path(last).write_bytes(b"\0" * 2048)

    run = TMP / "run"
    (run / "final").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(TMP / "sheet.json" if (TMP / "sheet.json").is_file() else
                    (TMP / "sheet.json").write_text(RAW, encoding="utf-8") and (TMP / "sheet.json"),
                    run / "edit_src.json")

    def c1(**cfg):
        c = FakeCtx(run, cfg=cfg, text="")
        lc._c1_edit(c)
        ed = json.loads((run / "edit.json").read_text(encoding="utf-8")) if (run / "edit.json").is_file() else {}
        return c, ed

    c, ed = c1(codev_preview="3")
    near("C1 认 codev_preview=3", ed.get("preview_sec"), 3.0, 0.001)
    near("C1 记下整段时长", ed.get("preview_of"), 25.2, 0.02)
    ok("C1 步骤里写明是试片", "试片" in (c.steps[-1].get("stdout") or ""), c.steps[-1])
    eq("C1 试片只 1 镜", len(ed.get("shots") or []), 1)

    c, ed = c1(codev_preview="99")
    near("preview 越界夹到 6s", ed.get("preview_sec"), 6.0, 0.01)
    c, ed = c1(codev_preview="-5")
    ok("preview 负数当整段", "preview_sec" not in ed, ed.get("preview_sec"))
    c, ed = c1(codev_preview="abc")
    ok("preview 非数字当整段", "preview_sec" not in ed, ed.get("preview_sec"))
    c, ed = c1()
    ok("不给 preview 就是整段", "preview_sec" not in ed and len(ed.get("shots") or []) == 6, ed.get("preview_sec"))

    # ── 3. C6：试片出 preview.mp4，不覆盖 E01.mp4 ────────────────────
    c, ed = c1(codev_preview="3")
    (run / "frames").mkdir(parents=True, exist_ok=True)
    (run / "frames" / "frames.json").write_text(json.dumps(
        {"frames": ed["frames"], "expect": ed["frames"], "ext": "jpg", "fps": ed["fps"],
         "size": [ed["w"], ed["h"]], "total_sec": ed["total_sec"], "hud_bar": True}),
        encoding="utf-8")
    # 假 ffprobe：真编码不做，只测 C6 自己的判断（真 ffprobe 由真机证）
    # P184：桩打 render 真身，门面副本改不动 steps.py 里的调用
    _cv_render._probe_dur = lambda path: float(json.loads((run / "edit.json").read_text(encoding="utf-8"))["total_sec"])
    c6 = FakeCtx(run, cfg={})
    lc._c6_final(c6)
    argv = " ".join(c6.ran[-1]) if c6.ran else ""
    ok("C6 输出 preview.mp4", argv.rstrip().endswith("preview.mp4"), argv[-80:])
    ok("C6 不再输出 E01.mp4", "E01.mp4" not in argv, argv[-80:])
    ok("试片成片落盘", (run / "final" / "preview.mp4").is_file())
    ok("没顺手造一个 E01.mp4", not (run / "final" / "E01.mp4").is_file())
    rep = json.loads((run / "codev_report.json").read_text(encoding="utf-8"))
    eq("报告 info.final = preview.mp4", rep["info"].get("final"), "preview.mp4")
    near("报告写了 preview_sec", rep["info"].get("preview_sec"), 3.0, 0.001)
    near("报告写了 preview_of", rep["info"].get("preview_of"), 25.2, 0.02)
    eq("metrics 也记了成片名", (rep.get("metrics") or {}).get("final"), "preview.mp4")
    ok("C6 步骤里写明试片", "试片" in (c6.steps[-1].get("stdout") or ""), c6.steps[-1])

    # 交付自检按报告里的名字找，不能因为"没有 E01.mp4"报缺件
    steps = []
    lc.checks_codev(steps, run)
    ok("试片的自检是 ok", steps[-1]["status"] == "ok", steps[-1])
    ok("自检说明找的是 preview.mp4", "preview.mp4" in (steps[-1].get("stdout") or ""), steps[-1])
    ok("自检把'还没渲整段'说出来", "还没渲" in (steps[-1].get("stdout") or ""), steps[-1])

    # 整段任务：仍然 E01.mp4，报告里没有 preview_sec
    c, ed = c1()
    (run / "frames" / "frames.json").write_text(json.dumps(
        {"frames": ed["frames"], "expect": ed["frames"], "ext": "jpg", "fps": ed["fps"],
         "size": [ed["w"], ed["h"]], "total_sec": ed["total_sec"], "hud_bar": True}),
        encoding="utf-8")
    c6 = FakeCtx(run, cfg={})
    lc._c6_final(c6)
    argv = " ".join(c6.ran[-1]) if c6.ran else ""
    ok("整段仍然输出 E01.mp4", argv.rstrip().endswith("E01.mp4"), argv[-80:])
    rep2 = json.loads((run / "codev_report.json").read_text(encoding="utf-8"))
    eq("整段报告的 final = E01.mp4", rep2["info"].get("final"), "E01.mp4")
    ok("整段报告 preview_sec 为 None", rep2["info"].get("preview_sec") in (None, 0), rep2["info"].get("preview_sec"))
    steps = []
    lc.checks_codev(steps, run)
    ok("整段自检 ok", steps[-1]["status"] == "ok", steps[-1])

    # ── 4. 卡点强度：单调、归一化不改 RMS、越界夹回 ──────────────────
    m0 = cm.build(full, intensity=0.0)
    m6 = cm.build(full, intensity=0.6)
    m9 = cm.build(full, intensity=0.9)
    m1 = cm.build(full, intensity=1.0)
    eq("默认强度 0.6", cm.DEFAULT_INTENSITY, 0.6)
    ok("卡点增益随强度单调上升",
       m0["hit_gain"] < m6["hit_gain"] < m9["hit_gain"] < m1["hit_gain"],
       [m0["hit_gain"], m6["hit_gain"], m9["hit_gain"], m1["hit_gain"]])
    ok("侧链深度随强度单调上升",
       m0["duck_depth"] < m6["duck_depth"] < m9["duck_depth"] < m1["duck_depth"],
       [m0["duck_depth"], m6["duck_depth"], m9["duck_depth"], m1["duck_depth"]])
    near("强度 0 → 卡点只留提示音（×0.35）", m0["hit_gain"], 0.35, 0.01)
    near("强度 1 → 卡点 ×1.55", m1["hit_gain"], 1.55, 0.01)
    near("强度 1 → 侧链压 75%", m1["duck_depth"], 0.75, 0.01)
    for m, tag in ((m0, "0.0"), (m6, "0.6"), (m1, "1.0")):
        near("强度 %s：RMS 仍对齐 −18 dBFS" % tag, m["rms_db"], -18.0, 0.6)
    ok("强度越高峰值越高（RMS 不变、峰值跟着走）",
       m0["peak_db"] < m6["peak_db"] < m9["peak_db"] < m1["peak_db"],
       [m0["peak_db"], m6["peak_db"], m9["peak_db"], m1["peak_db"]])
    ok("最强也留了 1dB 以上余量（AAC 不削顶）", m1["peak_db"] <= -1.0, m1["peak_db"])
    ok("duck_db 是负数（真的压下去了）", m6["duck_db"] < 0, m6["duck_db"])
    eq("强度写进账", m9["intensity"], 0.9)
    bad = cm.build(full, intensity=7.0)
    eq("强度越界夹回默认 0.6", bad["intensity"], 0.6)
    bad2 = cm.build(full, intensity="x")
    eq("强度非数字夹回默认 0.6", bad2["intensity"], 0.6)
    ok("换强度不改音高", {m0["root_hz"], m1["root_hz"]} == {cm.STYLE_MUSIC["signal"]["root"]})
    eq("卡点数不随强度变", m0["hits"], m6["hits"])

    # render 把强度带进 json 账
    wav = TMP / "i.wav"
    info = cm.render(full, wav, intensity=0.9)
    ok("wav 落盘（强度版）", wav.is_file() and wav.stat().st_size > 100000)
    eq("render 账里有强度", info["intensity"], 0.9)
    ok("render 账里有 hit_gain 与 duck_db", "hit_gain" in info and "duck_db" in info)

    # C5 读配置：越界夹回默认，正常值透传
    (run / "edit.json").write_text(json.dumps(full), encoding="utf-8")
    c5 = FakeCtx(run, cfg={"codev_music_intensity": "0.9", "codev_music_seed": "5"})
    lc._c5_music(c5)
    mj = json.loads((run / "audio" / "music.json").read_text(encoding="utf-8"))
    eq("C5 透传强度 0.9", mj["intensity"], 0.9)
    eq("C5 透传种子", mj["seed"], 5)
    ok("C5 步骤里报了强度", "强度 0.90" in (c5.steps[-1].get("stdout") or ""), c5.steps[-1])
    c5 = FakeCtx(run, cfg={"codev_music_intensity": "9"})
    lc._c5_music(c5)
    mj = json.loads((run / "audio" / "music.json").read_text(encoding="utf-8"))
    eq("C5 把越界强度夹回 0.6", mj["intensity"], 0.6)

    # ── 5. 注册 / 白名单 / 前端接线 ──────────────────────────────────
    import lanes.registry as reg
    cv = reg.LANES["codev"]
    eq("registry 默认试片 = 0（默认整段）", cv["default_cfg"].get("codev_preview"), 0)
    eq("registry 默认强度 = 0.6", cv["default_cfg"].get("codev_music_intensity"), 0.6)
    # P92 起是十三个：又加了 codev_gate / codev_gate_wait
    eq("registry 十四个默认键", len(cv["default_cfg"]), 14)

    import server
    keys = set(getattr(server, "_PIPELINE_CFG_KEYS", []) or [])
    ok("两个新键进白名单", {"codev_preview", "codev_music_intensity"} <= keys)
    ok("白名单至少 135 键且含 P105/P110 新键", len(keys) >= 135 and "codev_probe_floor" in keys and "talk_art_max" in keys, "got=%d" % len(keys))
    num = getattr(server, "_LANE_NUM_CFG", {}) or {}
    eq("preview 区间 0–6", num.get("codev_preview"), (0.0, 6.0))
    eq("强度区间 0–1", num.get("codev_music_intensity"), (0.0, 1.0))

    hl = src_path("handlers_lanes.py").read_text(encoding="utf-8")
    ok("摘要出 preview_sec", '"preview_sec": pv if pv else None' in hl)
    ok("摘要出 preview_mp4", '"preview_mp4"' in hl)
    ok("详情按报告里的成片名找文件", 'report.get("info") or {}).get("final")' in hl)
    ok("详情 job 包里有 final_name", '"final_name": mp4.name' in hl)
    ok("详情 edit 包里有 preview_sec", '"preview_sec": edit.get("preview_sec")' in hl)
    # 强度三件必须出到详情包里（P89/P90 两次白名单式漏键都是这个形状）
    ok("详情 audio 包给 intensity", '"intensity": au.get("intensity")' in hl)
    ok("详情 audio 包给 hit_gain", '"hit_gain": au.get("hit_gain")' in hl)
    ok("详情 audio 包给 duck_db", '"duck_db": au.get("duck_db")' in hl)

    lj = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
    ok("前端提交带 codev_preview", "codev_preview: pv" in lj)
    ok("前端提交带 codev_music_intensity", "codev_music_intensity: Number" in lj)
    ok("试片按钮走同一个提交函数", "submitCodev(3)" in lj)
    ok("主按钮传 0（整段）", "submitCodev(0)" in lj)
    # P134 改了形状：这一项加了 `probe:` 前缀（渲染成蓝框胶囊）与 `\u0001` 分隔
    # （前半句上胶囊、后半句进悬停）。两个数——试了多久、整段多长——这一条守的是它俩都还在。
    ok("列表行写试片两个数", "bits.push('probe:' + '试片 ' + _ps" in lj and "'，整段 ' + _po" in lj)
    ok("详情写试片行", "试片 ${pv.toFixed(2)}s" in lj)
    ok("详情按成片名显示", "final/${esc(finName)}" in lj)
    ok("详情配乐行带强度", "强度 ${Number(au.intensity).toFixed(2)}" in lj)

    lh = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
    ok("建卡有试片按钮", 'id="codevPreviewBtn"' in lh)
    ok("建卡有强度选择", 'id="codevIntensity"' in lh)
    ok("建卡说明写了 preview.mp4", "preview.mp4" in lh)
    ok("强度三档都在", all(('value="%s"' % v) in lh for v in ("0.25", "0.6", "0.9")))
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("=" * 60)
print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
for f in FAIL:
    print("  FAIL " + f)
print("all good" if not FAIL else "有失败项")
sys.exit(1 if FAIL else 0)

