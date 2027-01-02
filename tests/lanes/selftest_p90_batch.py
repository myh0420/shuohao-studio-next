# -*- coding: utf-8 -*-
"""P90 单测：codev 第二批 —— C3 接触表 + C5 配乐 + 逐镜转场。

三块各自对着一类"不测就一定翻车"的地方：

1. **接触表**：它是唯一能在 20 秒内看出"整片画的是同一件事"的东西。
   要测的不是"生成了一张 jpg"，而是：**每格取的是这一镜自己的帧**（取错帧等于
   给人看一张骗人的索引）、**相邻镜太像要说出来**（dHash 距离）、**缺帧要写真因**
   （不能贴黑图冒充"这镜就长这样"）。
2. **配乐**：同种子必须同波形（否则"这次成片只差画面"这句话就不成立）；
   镜数 = 卡点数（少一次卡点，那一镜的切换就没人提示）；RMS 要落在口径区间，
   而不是"归一化完就算完"。
3. **转场**：`trans` 写了不认识的名字必须**拒表**。P89 只有一条交叉溶解，
   两个同构镜头（连着两个 kpi）会叠成"两个数都看得见"的错帧——硬切就是为这个存在的。

跑法：python tests/lanes/selftest_p90_batch.py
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
import codev_contact as cc
from PIL import Image, ImageDraw

TMP = Path(tempfile.mkdtemp(prefix="p90_"))

SHEET = {
    "title": "P90 探针表",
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


def _sheet(mut=None):
    d = json.loads(json.dumps(SHEET))
    if mut:
        mut(d)
    return d


try:
    # ── 1. 转场字段 ─────────────────────────────────────────────────────
    ed = cp.build(json.dumps(_sheet()), ar="9:16", fps=30, style="signal")
    trs = [s["trans"] for s in ed["shots"]]
    eq("省略 trans → dissolve", trs[:2], ["dissolve", "dissolve"])
    eq("trans=cut 保留", trs[2], "cut")
    eq("trans=wipe 保留", trs[3], "wipe")
    eq("trans=hard 归到 cut", trs[5], "cut")
    eq("trans_of 认 cross", cp.trans_of("cross"), "dissolve")
    eq("trans_of 认 slide", cp.trans_of("slide"), "wipe")
    eq("trans_of 认 none", cp.trans_of("none"), "cut")
    eq("trans_of 大写也认", cp.trans_of("WIPE"), "wipe")
    eq("trans_of 不认识返回 None", cp.trans_of("spin"), None)

    def _bad(d):
        d["shots"][1]["trans"] = "spin"
    try:
        cp.build(json.dumps(_sheet(_bad)), ar="9:16", fps=30)
        ok("不认识的 trans 必须拒表", False, "居然建成功了")
    except cp.EditError as e:
        ok("不认识的 trans 必须拒表", True)
        ok("拒表要说清是第几镜的 trans",
           any("trans" in p and "第 2 镜" in p for p in e.problems), e.problems)
        ok("拒表要列出可选值", any("wipe" in p for p in e.problems), e.problems)

    # ── 2. 配乐：卡点 / 响度 / 种子 ────────────────────────────────────
    m1 = cm.build(ed, style="signal", seed=7)
    m2 = cm.build(ed, style="signal", seed=7)
    m3 = cm.build(ed, style="signal", seed=8)
    eq("卡点数 = 镜数（每镜一次）", m1["hits"], len(ed["shots"]))
    eq("时长跟表走", m1["sec"], ed["total_sec"])
    near("RMS 对齐 −18 dBFS", m1["rms_db"], -18.0, 0.6)
    ok("峰值留了余量（≤ −1dBFS）", m1["peak_db"] <= -1.0, m1["peak_db"])
    ok("同种子同波形", (m1["mono"] == m2["mono"]).all())
    ok("换种子换波形", not (m1["mono"] == m3["mono"]).all())
    eq("账里记了种子", m1["seed"], 7)
    b1 = cm.build(ed, style="archive", seed=7)
    c1 = cm.build(ed, style="cold", seed=7)
    ok("三套风格根音不同",
       len({m1["root_hz"], b1["root_hz"], c1["root_hz"]}) == 3,
       (m1["root_hz"], b1["root_hz"], c1["root_hz"]))
    ok("不认识风格退回默认", cm.build(ed, style="neon", seed=7)["root_hz"] == cm.STYLE_MUSIC["signal"]["root"])
    try:
        cm.build({"total_sec": 0, "shots": []})
        ok("总时长 0 必须抛错", False, "居然生成出来了")
    except ValueError:
        ok("总时长 0 必须抛错", True)

    wav = TMP / "m.wav"
    info = cm.render(ed, wav, style="signal", seed=7)
    ok("wav 落盘", wav.is_file() and wav.stat().st_size > 100000, wav.stat().st_size if wav.is_file() else 0)
    eq("wav 字节数与账一致", info["bytes"], wav.stat().st_size)
    with open(wav, "rb") as f:
        head = f.read(44)
    eq("是 RIFF/WAVE 头", (head[:4], head[8:12]), (b"RIFF", b"WAVE"))
    frames_expected = int(round(ed["total_sec"] * 44100))
    eq("采样数 = 时长×44100", (wav.stat().st_size - 44) // 4, frames_expected)
    ok("账里写明是 RMS 口径（不是 LUFS）", "rms" in (info.get("meter") or ""), info.get("meter"))
    ok("不冒充 LUFS 实测", "BS.1770" in (info.get("meter") or ""), info.get("meter"))

    # ── 3. 接触表：每格自己的帧 / 相邻差 / 缺帧写真因 ──────────────────
    fdir = TMP / "frames"
    fdir.mkdir(parents=True, exist_ok=True)
    fps = int(ed["fps"])
    # 造 6 张互不相同的帧（纯色会被 dHash 判成 0 距离，P85 已经踩过这个坑）
    for k in range(int(ed["frames"])):
        p = fdir / ("%05d.jpg" % k)
        im = Image.new("RGB", (270, 480), (12, 16, 21))
        d = ImageDraw.Draw(im)
        d.rectangle([20, 40 + (k % 300), 240, 120 + (k % 300)], fill=(95, 211, 154))
        d.text((20, 300), "f%d" % k, fill=(240, 240, 240))
        im.save(p, quality=80)
    (fdir / "frames.json").write_text(json.dumps(
        {"frames": ed["frames"], "expect": ed["frames"], "ext": "jpg",
         "fps": fps, "size": [ed["w"], ed["h"]], "total_sec": ed["total_sec"]}), encoding="utf-8")

    ci = cc.build(ed, fdir, TMP / "contact.jpg")
    eq("一格一镜", len(ci["cells"]), len(ed["shots"]))
    eq("没有缺帧", len(ci["missing"]), 0)
    eq("竖屏默认 6 列", ci["cols"], 6)
    ok("接触表落盘", (TMP / "contact.jpg").is_file())
    ok("每格都记了取的第几帧", all("idx" in c for c in ci["cells"]))
    # 取"动画走完"那一帧：P94 起由 codev_plan.pick_index 按镜头类型算，
    # 这里钉的是"接触表用的是同一处实现"，不是某个写死的帧号。
    eq("第 2 镜取的是 pick_index 给的那一帧",
       ci["cells"][1]["idx"], cp.pick_index(ed["shots"][1], fps))
    ok("相邻镜最小差有值", ci["min_dist"] is not None, ci)
    ok("同图 dHash 距离为 0",
       cc.hamming(cc.dhash(Image.open(fdir / "00010.jpg")),
                  cc.dhash(Image.open(fdir / "00010.jpg"))) == 0)
    ok("不同图 dHash 距离 > 0",
       cc.hamming(cc.dhash(Image.open(fdir / "00010.jpg")),
                  cc.dhash(Image.open(fdir / "00400.jpg"))) > 0)

    # 缺帧：把第 3 镜窗口内的帧全删掉，必须落进 missing，且不许贴黑图冒充
    s2 = ed["shots"][2]
    for k in range(int(round(s2["t0"] * fps)), int(round(s2["t1"] * fps)) + 1):
        p = fdir / ("%05d.jpg" % k)
        if p.is_file():
            p.unlink()
    ci2 = cc.build(ed, fdir, TMP / "contact2.jpg")
    eq("缺帧记进 missing", len(ci2["missing"]), 1)
    eq("缺的是第 3 格", ci2["missing"][0]["i"], 3)
    ok("缺帧写真因（不是空字符串）", "帧不存在" in (ci2["missing"][0]["err"] or ""),
       ci2["missing"])
    ok("缺帧格不参与最小差统计",
       all(c.get("dhash") for c in ci2["cells"] if c["i"] != 3))

    # ── 4. 管线八步（P92 加门，P93 门挪到采样帧上、排在逐帧之前）─────
    import lanes.codev as lc
    from lanes.codev import render as _cv_render  # P184：_probe_dur 真身在 render.py
    names = [s.name for s in lc.CODEV_PIPELINE]
    eq("管线八步", names, ["C1 剪辑表", "C2 场景", "C3s 采样表", "C3b 确认门",
                          "C4 逐帧", "C3 接触表", "C5 配乐", "C6 合成质检"])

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
            # 假的 ffmpeg：真编码不做，但**产物必须落盘**——C6 的判据是"探时长"，
            # 不落盘它就会走"半成品"分支，报告根本不写，后面全测不到。
            last = str(args[-1])
            if last.endswith(".mp4"):
                Path(last).parent.mkdir(parents=True, exist_ok=True)
                Path(last).write_bytes(b"\0" * 2048)

    run = TMP / "run"
    (run / "final").mkdir(parents=True, exist_ok=True)
    (run / "edit.json").write_text(json.dumps(ed), encoding="utf-8")
    shutil.copytree(fdir, run / "frames", dirs_exist_ok=True)

    ctx = FakeCtx(run, cfg={"codev_music": "0", "codev_contact": "0"})
    lc._c5_music(ctx)
    ok("codev_music=0 → 不生成 wav", not (run / "audio" / "music.wav").is_file())
    ok("codev_music=0 → 步骤里写明跳过", "跳过" in (ctx.steps[-1].get("stdout") or ""),
       ctx.steps[-1])
    lc._c3_contact(ctx)
    ok("codev_contact=0 → 不拼接触表", not (run / "contact.jpg").is_file())
    ok("codev_contact=0 → 步骤里写明跳过", "跳过" in (ctx.steps[-1].get("stdout") or ""),
       ctx.steps[-1])

    ctx = FakeCtx(run, cfg={"codev_music": "1", "codev_contact": "1", "codev_music_seed": "11"})
    lc._c5_music(ctx)
    ok("默认开 → 生成 wav", (run / "audio" / "music.wav").is_file())
    ok("默认开 → 写 music.json", (run / "audio" / "music.json").is_file())
    mj = json.loads((run / "audio" / "music.json").read_text(encoding="utf-8"))
    eq("种子从配置进来", mj["seed"], 11)
    lc._c3_contact(ctx)
    ok("默认开 → 拼接触表", (run / "contact.jpg").is_file())
    ok("接触表有 json 账", (run / "contact.json").is_file())
    ok("步骤里报了列×行", "6×1" in (ctx.steps[-1].get("stdout") or ""), ctx.steps[-1])

    # C6 的入参：有配乐就该 -stream_loop + 192k aac，没配乐才 anullsrc
    (run / "frames" / "frames.json").write_text(json.dumps(
        {"frames": ed["frames"], "expect": ed["frames"], "ext": "jpg", "fps": fps,
         "size": [ed["w"], ed["h"]], "total_sec": ed["total_sec"], "hud_bar": True}), encoding="utf-8")
    # P119 起 C6 默认会合成人声，P123 起还会先叠一层音效。这一段测的是"只有配乐"
    # 那条路（map 1:a、anullsrc 回落），所以显式关掉旁白**和音效**；有人声、有音效
    # 的两条路由 P119 / P123 自己的单测钉。
    c6 = FakeCtx(run, cfg={"codev_voice": "0", "codev_sfx": "0"})
    # 探时长是外部 ffprobe：假 ffmpeg 造出来的 2KB 文件探不出真时长，
    # 这里把它换成"表的时长"，只测 C6 自己的判断逻辑（真 ffprobe 由真机任务证）。
    # P184：桩打在 render 真身上——打到门面 `lc._probe_dur` 只是改门面自己的副本，
    # C6（在 steps.py 里）走的是 `_render._probe_dur`，打不中。
    _cv_render._probe_dur = lambda path: float(ed["total_sec"])
    lc._c6_final(c6)
    argv = " ".join(c6.ran[-1]) if c6.ran else ""
    ok("C6 用配乐当音轨", "-stream_loop" in argv and "music.wav" in argv, argv[:160])
    ok("C6 不再挂 anullsrc", "anullsrc" not in argv, argv[:160])
    ok("C6 音频码率 160k", "-b:a 160k" in argv, argv[:200])
    ok("C6 显式 map 了 0:v 与 1:a", "-map 0:v:0 -map 1:a:0" in argv, argv[:200])
    rep = json.loads((run / "codev_report.json").read_text(encoding="utf-8"))
    ok("报告写明有配乐", rep["info"]["audio"].startswith("music"), rep["info"]["audio"])
    ok("报告带 contact 账", (rep["info"].get("contact") or {}).get("shots") == len(ed["shots"]),
       rep["info"].get("contact"))

    # 续跑/关掉配乐后重编：盘上 wav 还在也不能再用（账说 silence 就得 silence）
    os.remove(run / "audio" / "music.wav")
    c6b = FakeCtx(run, cfg={"codev_voice": "0", "codev_sfx": "0"})
    lc._c6_final(c6b)
    argv2 = " ".join(c6b.ran[-1]) if c6b.ran else ""
    ok("wav 不在时回落静音", "anullsrc" in argv2, argv2[:160])

    # ── 5. 交付自检：账上有盘上没有 ──────────────────────────────────
    (run / "contact.jpg").unlink()
    steps = []
    lc.checks_codev(steps, run)
    eq("接触表丢了报 warn", steps[-1]["status"], "warn")
    ok("说清丢的是哪份", "contact.jpg" in steps[-1]["stderr"], steps[-1])

    # ── 6. 注册 / 白名单 / 前端接线 ──────────────────────────────────
    import lanes.registry as reg
    cv = reg.LANES["codev"]
    ok("registry 默认配乐开", cv["default_cfg"].get("codev_music") == 1, cv["default_cfg"])
    ok("registry 默认接触表开", cv["default_cfg"].get("codev_contact") == 1, cv["default_cfg"])
    ok("registry dirs 含 audio", "audio" in cv["dirs"], cv["dirs"])

    import server
    keys = set(getattr(server, "_PIPELINE_CFG_KEYS", []) or [])
    ok("三个新键进白名单",
       {"codev_music", "codev_music_seed", "codev_contact"} <= keys, sorted(keys))
    # P92：白名单 132 键（P91 的 130 + codev_gate / codev_gate_wait）
    ok("白名单至少 135 键且含 P105/P110 新键", len(keys) >= 135 and "codev_probe_floor" in keys and "talk_art_max" in keys, "got=%d" % len(keys))
    num = getattr(server, "_LANE_NUM_CFG", {}) or {}
    ok("配乐种子有区间", "codev_music_seed" in num, sorted(num)[:4])

    hl = src_path("handlers_lanes.py").read_text(encoding="utf-8")
    ok("摘要读 contact.json 与 music.json",
       'contact.json' in hl and '"audio" / "music.json"' in hl)
    ok("摘要出 music 与 contact 两个短语",
       '"music": ("%d 卡点"' in hl and '"contact": ("%dx%d"' in hl)
    ok("详情出 contact 块", '"contact": (lambda c:' in hl)
    ok("详情出 audio 块", '"audio": (lambda au:' in hl)
    # 别在 lambda 参数里用 m：handlers 里 `m` 是正则 match 的约定名，
    # 现有静态守卫看到 `m.get(` 就判"用了 m 却没绑 ctx.m"。这次真的踩到了。
    ok("详情 lambda 不借用 m 这个名字", "(lambda m:" not in hl)

    lj = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
    ok("前端提交带 codev_music", "codev_music: Number" in lj)
    ok("详情有接触表行", "接触表</span>" in lj)
    ok("详情有配乐行", "配乐</span>" in lj)
    ok("详情嵌接触表图", "ct.jpg_url" in lj)
    ok("列表行有 ♪", "'♪ '" in lj)
    ok("样例表演示 cut 与 wipe", "trans: 'cut'" in lj and "trans: 'wipe'" in lj)
    lh = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
    ok("建卡有配乐开关", 'id="codevMusic"' in lh)
    ok("建卡说明提到 trans", "trans" in lh)

    sj = (ROOT / "scenes" / "codev.js").read_text(encoding="utf-8")
    ok("渲染器认 trans", "sh.trans" in sj)
    ok("渲染器有硬切分支", "'cut'" in sj)
    ok("渲染器有擦除分支", "'wipe'" in sj and "rect(0, 0, W * e, H)" in sj)
    ok("擦除边界画了竖线", "W * e - 2" in sj)
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("=" * 60)
print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
for f in FAIL:
    print("  FAIL " + f)
print("all good" if not FAIL else "有失败项")
sys.exit(1 if FAIL else 0)

