# -*- coding: utf-8 -*-
"""P86 单测：把压暗阶梯收成一份、html 通道也自适应、隔镜查重、插图字段上列表行。

要点：
1. 阶梯只有一份（`talk_art.ART_SCRIM_LADDER`），`talk_render.ART_SCRIM_LADDER` 是它的别名；
2. html 通道渲前量"底色"（`band_contrast`）也能定档 —— 那一刻画面上一个字都没有，
   拿找字的 `text_contrast` 只会得到 None；
3. 两把尺子必须同向：亮底 + 白字，量帧（找字）与量底（不找字）都要判低；
4. 量不出来就**停在第一档**，不许一路压到 0.85（P85 注释与代码不一致的那处）；
5. 隔镜查重只报 gap≥2 的对，相邻交给 `adjacent_dupes`，别报两遍；
6. 流水线默认不再写死压暗值（写死 = 自适应永不生效，这是 P85 真跑没生效的根因）。

跑法：python tests/lanes/selftest_p86_batch.py
"""
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path    # noqa: E402  P185：talk.py 已拆成 9 个模块；P191 拆包后读碎片拼接
for p in (str(ROOT / "scripts"), str(ROOT / "webapp")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.environ.setdefault("LANES_ROOT", str(ROOT))

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    (PASS if cond else FAIL).append(name + ("" if cond else " | " + str(detail)))


def eq(name, got, want):
    ok(name, got == want, "got=%r want=%r" % (got, want))


from PIL import Image, ImageDraw
import talk_art
import talk_render
import talk_render_html
import check_talk

STYLE_FILE = ROOT / "webapp" / "lanes" / "styles_talk.json"

TMP = Path(tempfile.mkdtemp(prefix="p86_"))
try:
    # ── 0. 阶梯只有一份 ────────────────────────────────────────────────
    eq("阶梯本体在 talk_art", talk_art.ART_SCRIM_LADDER, (0.55, 0.65, 0.75, 0.85))
    eq("talk_render 的阶梯是别名（同对象同值）",
       tuple(talk_render.ART_SCRIM_LADDER), talk_art.ART_SCRIM_LADDER)
    eq("两条通道用同一个门槛", talk_render.ART_RATIO_MIN, talk_art.ART_RATIO_MIN)

    # ── 1. 亮底自动抬、暗底不动、显式值钉死 ─────────────────────────────
    bright = Image.new("RGB", (1280, 720), (225, 222, 210))
    ImageDraw.Draw(bright).rectangle([0, 360, 1280, 720], fill=(215, 211, 199))
    bright.save(TMP / "bright.png")
    dark = Image.new("RGB", (1280, 720), (24, 28, 34))
    dark.save(TMP / "dark.png")

    gb = talk_art.resolve_scrim(TMP / "bright.png", (1280, 720))
    ok("亮底被抬到 0.55 以上", gb["scrim"] > 0.55, gb)
    ok("亮底抬完达到门槛", (gb["ratio"] or 0) >= talk_art.ART_RATIO_MIN, gb)
    ok("亮底至少试了两档", gb["tries"] >= 2, gb["tries"])
    ok("抬完还是 0–1 之间", 0.0 <= float(gb["scrim"]) <= 1.0, gb["scrim"])

    gd = talk_art.resolve_scrim(TMP / "dark.png", (1280, 720))
    eq("暗底不动（还是 0.55）", gd["scrim"], 0.55)
    eq("暗底只试了一档", gd["tries"], 1)

    gf = talk_art.resolve_scrim(TMP / "bright.png", (1280, 720), scrim=0.55)
    eq("显式给 0.55 就钉死（亮底也不抬）", gf["scrim"], 0.55)
    ga = talk_art.resolve_scrim(TMP / "bright.png", (1280, 720), auto=False)
    eq("auto=False 也钉死", ga["scrim"], 0.55)

    # ── 2. 两把尺子同向：亮底白字，量帧与量底都判低 ──────────────────────
    lit = Image.new("RGB", (640, 360), (198, 188, 168))
    _d = ImageDraw.Draw(lit)
    for i in range(3):
        _d.rectangle([60, 200 + i * 40, 260, 226 + i * 40], fill=(242, 239, 230))
    lit.save(TMP / "lit.png")
    r_frame = talk_art.text_contrast_multi(lit, bands=check_talk.ART_BANDS)
    r_base = talk_art.band_contrast(lit, bands=check_talk.ART_BANDS)
    ok("量帧：亮底白字判低", r_frame and r_frame["ratio"] < 4.5, r_frame)
    ok("量底：亮底白字同样判低", r_base and r_base["ratio"] < 4.5, r_base)
    ok("两把尺子方向一致（都不达标）",
       (r_frame["ratio"] < 4.5) == (r_base["ratio"] < 4.5))

    darklit = Image.new("RGB", (640, 360), (16, 20, 28))
    _d2 = ImageDraw.Draw(darklit)
    for i in range(3):
        _d2.rectangle([60, 200 + i * 40, 260, 226 + i * 40], fill=(242, 239, 230))
    darklit.save(TMP / "darklit.png")
    ok("量底：暗底白字达标", talk_art.band_contrast(darklit)["ratio"] >= 4.5)
    ok("没有字也能给出数（不用找字）", talk_art.band_contrast(dark) is not None)

    # ── 3. 量不出来就停手（P85 注释与代码不一致的那处）───────────────────
    calls = {"n": 0}

    def _none_measure(img):
        calls["n"] += 1
        return None

    gn = talk_art.resolve_scrim(TMP / "bright.png", (1280, 720), measure=_none_measure)
    eq("量不出来 → 停在第一档", gn["scrim"], 0.55)
    eq("量不出来 → 只试一次", calls["n"], 1)

    # ── 4. html 通道：按镜定档，账上留每镜的值 ─────────────────────────
    artdir = TMP / "art"
    artdir.mkdir(parents=True)
    Image.open(TMP / "bright.png").save(artdir / "s0001.png")
    Image.open(TMP / "dark.png").save(artdir / "s0002.png")
    plan = {"ar": "16:9", "style_set": "mystery-dossier", "total_sec": 4.0,
            "shots": [{"id": "s0001", "board": "hook-title", "prop": "mic",
                       "from_sentence": 1, "to_sentence": 1, "in": 0.0, "out": 2.0, "dur": 2.0},
                      {"id": "s0002", "board": "claim-board", "prop": "wave",
                       "from_sentence": 2, "to_sentence": 2, "in": 2.0, "out": 4.0, "dur": 2.0}]}
    voice = {"title": "t", "sentences": [{"i": 1, "text": "第一句。"},
                                        {"i": 2, "text": "第二句。"}]}
    style = talk_render.BUILTIN_STYLES["mystery-dossier"]
    art = {"s0001": artdir / "s0001.png", "s0002": artdir / "s0002.png"}

    data = talk_render_html.build_data(plan, voice, style, (1280, 720), 30, art=art)
    s1, s2 = data["shots"][0], data["shots"][1]
    ok("html：亮底那一镜自己抬了", s1["art_scrim"] > 0.55, s1["art_scrim"])
    eq("html：暗底那一镜还是 0.55", s2["art_scrim"], 0.55)
    ok("html：每镜都记了量到的对比度",
       s1["art_ratio"] is not None and s2["art_ratio"] is not None,
       (s1["art_ratio"], s2["art_ratio"]))
    eq("html：顶层记中位数（两镜 → 取大的那个）", data["art_scrim"], s1["art_scrim"])
    eq("html：art_scrims 与镜数一致", len(data["art_scrims"]), 2)
    eq("html：默认是自适应", data["art_auto"], True)
    ok("html：图确实内联了", s1["art"].startswith("data:image/jpeg;base64,"))

    data2 = talk_render_html.build_data(plan, voice, style, (1280, 720), 30, art=art,
                                       art_scrim=0.55, auto_scrim=False)
    eq("html：显式 0.55 + 关自适应 → 亮底那一镜也是 0.55",
       data2["shots"][0]["art_scrim"], 0.55)
    eq("html：art_auto 记成 False", data2["art_auto"], False)

    # ── 5. 隔镜查重 ───────────────────────────────────────────────────
    shots = [{"id": "s0001"}, {"id": "s0002"}, {"id": "s0003"},
             {"id": "s0004"}, {"id": "s0005"}]
    a = TMP / "bright.png"
    b = TMP / "dark.png"
    arts = {"s0001": a, "s0002": b, "s0003": a, "s0004": a}
    near = talk_art.near_dupes(shots, arts, gap=3, min_dist=6)
    pairs = sorted((x["a"], x["b"], x["gap"]) for x in near)
    eq("gap=2 与 gap=3 的同图都被报（相邻不算）", pairs,
       [("s0001", "s0003", 2), ("s0001", "s0004", 3)])
    ok("相邻对不由 near_dupes 报（交给 adjacent_dupes）",
       all(x["gap"] >= 2 for x in near), near)
    ok("超过 gap 上限就不报（s0001 / s0005 隔着 4）",
       not any(x["b"] == "s0005" for x in near), near)
    eq("不同图不报", talk_art.near_dupes([{"id": "s1"}, {"id": "s2"}, {"id": "s3"}],
                                        {"s1": a, "s3": b}), [])
    eq("空输入不炸", talk_art.near_dupes([], {}), [])
    eq("中间缺图不报（位置差还在，但没有可比的对象）",
       talk_art.near_dupes([{"id": "s1"}, {"id": "s2"}, {"id": "s3"}],
                           {"s1": a, "s3": None}), [])

    # ── 6. T6 汇总与报告行 ────────────────────────────────────────────
    run = TMP / "run"
    (run / "frames").mkdir(parents=True)
    (run / "art").mkdir()
    for sid in ("s0001", "s0002", "s0003"):
        shutil.copy(TMP / "bright.png", run / "frames" / ("%s.png" % sid))
        shutil.copy(TMP / "bright.png", run / "art" / ("%s.png" % sid))
    (run / "frames" / "frames.json").write_text(json.dumps({
        "ar": "16:9", "size": [1280, 720], "mode": "pil", "art_n": 3,
        "art": {"has": True, "n": 3, "scrim": 0.65, "scrims": [0.65, 0.65, 0.65],
                "auto": True},
        "frames": [{"id": "s%04d" % i, "file": str(run / "frames" / ("s%04d.png" % i)),
                    "dur": 2.0, "board": "hook-title", "art": True,
                    "scrim": 0.65, "ratio": 4.56} for i in (1, 2, 3)]},
        ensure_ascii=False), encoding="utf-8")

    m = check_talk.check_art(run)
    eq("art：三镜都带图", m["n_art"], 3)
    eq("art：相邻两对被判太像", len(m["dupes"]), 2)
    eq("art：隔镜一对也被判（s0001 / s0003）", len(m["near"]), 1)
    eq("art：记下隔镜门槛", (m["near_dist_need"], m["near_gap"]), (6, 3))
    eq("art：记下每镜压暗清单", m["scrims"], [0.65, 0.65, 0.65])

    rep = check_talk.run_checks(run, pixel=False, hud=False, quiet=True)
    joined = " ".join(rep["warnings"])
    ok("T6 warnings 里提到隔镜太像", "隔" in joined and "太像" in joined, joined[:200])
    ok("隔镜只报不拦", all("太像" not in p for p in rep["problems"]), rep["problems"])
    txt = check_talk.fmt_report(rep)
    ok("报告行写清隔镜对数", "隔镜太像" in txt, txt[:400])
    ok("报告行写清压暗档", "压暗 0.65" in txt, txt[:400])

    # ── 9. 量底色必须换算成"量帧口径"再上报 ─────────────────────────────
    ok("量底色时标了口径", gb.get("ratio_unit") == "base", gb.get("ratio_unit"))
    ok("量底色时留了原始读数", gb.get("ratio_raw") is not None, gb)
    ok("换算后的比值低于原始读数（虚高被抵掉）",
       gb["ratio"] < gb["ratio_raw"], (gb["ratio"], gb.get("ratio_raw")))
    ok("换算比例就是 BASE_RATIO_SCALE",
       abs(gb["ratio_raw"] / gb["ratio"] - talk_art.BASE_RATIO_SCALE) < 0.02,
       (gb["ratio_raw"], gb["ratio"]))
    ok("余量倍数在合理区间（不能拿它当挡箭牌随便压黑）",
       1.0 < talk_art.BASE_RATIO_SCALE <= 1.2, talk_art.BASE_RATIO_SCALE)

    # ── 10. 纯色图盲区：结构距离 0 也不能判成同一张 ─────────────────────
    eq("两张纯色图结构距离确实是 0（dHash 的盲区）",
       talk_art.hamming(talk_art.dhash(TMP / "bright.png"),
                        talk_art.dhash(TMP / "dark.png")), 0)
    sa = talk_art.same_art(TMP / "bright.png", TMP / "dark.png")
    eq("但亮度轴把它拦住了", sa["same"], False)
    ok("记下亮度差", sa["lum_diff"] is not None and sa["lum_diff"] > 100, sa)
    ok("同一张图仍然判同一张",
       talk_art.same_art(TMP / "bright.png", TMP / "bright.png")["same"])
    ok("结构差得远就直接否", talk_art.same_art(TMP / "bright.png",
                                              TMP / "lit.png", min_dist=2)["same"] is False)

    # ── 11. pil 通道：框不到字时退回量底色（不许停手，免得两条通道两个画面）──
    ok("pil 通道有 band_contrast 兜底", "band_contrast(base_img)" in
       (ROOT / "scripts" / "talk_render.py").read_text(encoding="utf-8"))

    # ── 12. 流水线默认不再钉死压暗值 ──────────────────────────────────
    from lanes import talk as lane_talk

    class _Ctx:
        def __init__(self, cfg):
            self.cfg = cfg

    eq("没配 → 一个压暗参数都不传", lane_talk._art_args(_Ctx({})), [])
    eq("配了 → 传 --art-scrim 钉死",
       lane_talk._art_args(_Ctx({"talk_art_scrim": 0.7})), ["--art-scrim", "0.7"])
    eq("talk_art_auto=0 → 关自适应",
       lane_talk._art_args(_Ctx({"talk_art_auto": 0})), ["--no-auto-scrim", "1"])
    eq("配了又关 → 两个都传",
       lane_talk._art_args(_Ctx({"talk_art_scrim": 0.6, "talk_art_auto": 0})),
       ["--art-scrim", "0.6", "--no-auto-scrim", "1"])

    # ── 8. 列表行与详情：插图字段真的下发了 ─────────────────────────────
    import handlers_lanes as hl
    out = TMP / "sum_run"
    (out / "frames").mkdir(parents=True)
    (out / "frames" / "t4.json").write_text(json.dumps({
        "mode": "html", "child": {"art_n": 3, "art": {"scrim": 0.65, "auto": True}}},
        ensure_ascii=False), encoding="utf-8")
    s = hl._talk_summary(out)
    eq("摘要：art_n 从 t4 取", s.get("art_n"), 3)
    eq("摘要：art_scrim 从 t4 取", s.get("art_scrim"), 0.65)
    eq("摘要：art_auto 也下发", s.get("art_auto"), True)

    out2 = TMP / "sum_run2"
    (out2 / "frames").mkdir(parents=True)
    (out2 / "frames" / "frames.json").write_text(json.dumps({
        "mode": "pil", "art_n": 2, "art": {"scrim": 0.75, "auto": True},
        "frames": [{"id": "s0001", "art": True}, {"id": "s0002", "art": True}]},
        ensure_ascii=False), encoding="utf-8")
    s2 = hl._talk_summary(out2)
    eq("摘要：t4 没写 art 时退到 frames.json", s2.get("art_n"), 2)
    eq("摘要：退回时也能拿到压暗值", s2.get("art_scrim"), 0.75)

    js = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
    ok("列表行渲染插画数", "'插画 ' + j.art_n + ' 镜'" in js)
    ok("列表行显示压暗值", "压暗 " in js and "j.art_scrim" in js)
    ok("详情页有插图一行", "镜带背景 · 压暗" in js)
    ok("压暗固定时标注（固定）", "（固定）" in js)
    ok("art_scrim 两位小数", "toFixed(2)" in js)

    # ── 13. 配置白名单：少了这几个键，表单填了也白填 ────────────────────
    # P84 做了功能却漏了白名单，真机提交时 art_n 永远是 0、日志里一句错都没有。
    srv = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
    for k in ("talk_art", "talk_art_dir", "talk_art_scrim", "talk_art_auto"):
        ok("白名单收下 %s" % k, '"%s"' % k in srv.split("_PIPELINE_CFG_KEYS")[1][:12000], k)
    ok("压暗值有区间收口（0–1）", '"talk_art_scrim": (0.0, 1.0)' in srv)
    ok("配置层不再写死 0.55 默认", 'talk_art_scrim", 0.55' not in srv)

    # ── 14. pil 通道也得把插画口径报进 timing.json ─────────────────────
    # 父进程 _finish_t4 是按名从 timing.json 取键的；不报就只有 frames.json 里有，
    # T4 账上四列全 null —— 详情页那三样在对账时看不到，等于白记。
    tr = (ROOT / "scripts" / "talk_render.py").read_text(encoding="utf-8")
    ok("timing 写入支持附加键", "def _write_timing(out_dir, channel, frames=0, t0=None, **extra)" in tr)
    ok("pil 通道上报 art_n", "art_n=n_art" in tr)
    ok("pil 通道上报 art_auto", "art_auto=_auto_on" in tr)
    ok("auto 不再对字符串求反", '"auto": not a.no_auto_scrim' not in tr)
    ok("auto 走统一解析", '_auto_on = str(a.no_auto_scrim) not in' in tr)

    # ── 15. pil 通道要如实报"条没画"，否则 T5 永远不补 ─────────────────
    # T5 的判据是 frames.json 的 hud_bar === False；这个键以前在 pil 的产物里
    # 根本不存在，于是成片底部一直没条，T6 从 P73 起一直在报。
    ok("pil frames.json 报 hud_bar", '"hud_bar": False, "hud_bar_h"' in tr)
    ok("pil 收条高参数", '"--hud-bar-h", type=int' in tr)
    tk = src_of("lanes/talk.py")
    ok("pil 分支把条高传下去", '"--hud-bar-h", str(_bh)' in tk)
    ok("T4 账收 hud_bar_h", '"sec_forces", "hud_bar", "hud_bar_h"' in tk)

    # ── 16. 摘要要能从"每镜清单"折出单值 ─────────────────────────────
    # T4 只写 art_scrims（每镜一份），行上要的是"这一片压到多暗" → 取中位数。
    hl = src_path("handlers_lanes.py").read_text(encoding="utf-8")
    ok("摘要认每镜清单", 't4.get("art_scrims")' in hl)
    ok("摘要对清单取中位", "sorted(_ss)[len(_ss) // 2]" in hl)
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("=" * 60)
print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
for f in FAIL:
    print("  FAIL " + f)
print("all good" if not FAIL else "有失败项")
sys.exit(1 if FAIL else 0)
