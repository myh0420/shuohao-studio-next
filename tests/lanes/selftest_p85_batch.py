# -*- coding: utf-8 -*-
"""P85 单测：插画的两把尺子 —— 文字对比度与相邻镜相似度，都只报不拦。

要点：
1. `dhash` 对同一张图必定 0 位差，对明显不同的两张必然拉得开；
2. **只比相邻且都带图的一对**：中间断一镜就不该报（成片里它俩不相邻）；
3. 对比度/相似度写进 warnings，绝不进 problems —— 这两条都会误判，
   一条片子不该因为"这一镜字小"被判不通过；
4. 两条通道的 frames.json 都要记"实际用的压暗值"，别写 null 让人猜；
5. 条高定论：1080 高 → 4px，1920 高 → 7px（竖屏永远不会得到 4px）。

跑法：python tests/lanes/selftest_p85_batch.py
"""
import hashlib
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
import hud_overlay

STYLE_FILE = ROOT / "webapp" / "lanes" / "styles_talk.json"
_sha = lambda p: hashlib.sha1(Path(p).read_bytes()).hexdigest()

TMP = Path(tempfile.mkdtemp(prefix="p85_"))
try:
    # ── 0. dhash 基本功 ────────────────────────────────────────────────
    a = Image.new("RGB", (320, 180), (30, 40, 55))
    d = ImageDraw.Draw(a)
    for i in range(0, 320, 16):
        d.rectangle([i, 0, i + 8, 180], fill=(200, 190, 170))
    a.save(TMP / "a.png")
    shutil.copy(TMP / "a.png", TMP / "a2.png")
    a.resize((160, 90)).save(TMP / "a_small.png")
    b = Image.new("RGB", (320, 180), (10, 60, 120))
    ImageDraw.Draw(b).ellipse([40, 30, 280, 150], fill=(240, 220, 90))
    b.save(TMP / "b.png")

    eq("同一张图距离 0", talk_art.hamming(talk_art.dhash(TMP / "a.png"),
                                          talk_art.dhash(TMP / "a2.png")), 0)
    eq("缩放不改哈希（尺寸无关）", talk_art.hamming(talk_art.dhash(TMP / "a.png"),
                                                   talk_art.dhash(TMP / "a_small.png")), 0)
    ok("明显不同的两张距离 > 8",
       talk_art.hamming(talk_art.dhash(TMP / "a.png"), talk_art.dhash(TMP / "b.png")) > 8)
    eq("汉明距离对称", talk_art.hamming(0b1011, 0b0010), talk_art.hamming(0b0010, 0b1011))
    eq("同值距离 0", talk_art.hamming(12345, 12345), 0)

    # ── 1. 相邻镜只比"真的相邻且都有图"的一对 ─────────────────────────
    shots = [{"id": "s0001"}, {"id": "s0002"}, {"id": "s0003"}, {"id": "s0004"}]
    arts = {"s0001": TMP / "a.png", "s0002": TMP / "a2.png",      # 相邻同图 → 报
            "s0004": TMP / "a.png"}                                # 隔了 s0003（无图）→ 不报
    dup = talk_art.adjacent_dupes(shots, arts, min_dist=8)
    eq("相邻同图被标出来", [(x["a"], x["b"], x["dist"]) for x in dup], [("s0001", "s0002", 0)])
    arts2 = {"s0001": TMP / "a.png", "s0002": TMP / "b.png"}
    eq("相邻但不同图不报", talk_art.adjacent_dupes(shots[:2], arts2), [])
    eq("只有一镜有图时无事发生", talk_art.adjacent_dupes(shots[:2], {"s0001": TMP / "a.png"}), [])
    eq("空输入不炸", talk_art.adjacent_dupes([], {}), [])

    # ── 2. check_art：亮底 + 白字 → 对比度判低（只报不拦）─────────────
    run = TMP / "run_brut"
    (run / "frames").mkdir(parents=True)
    (run / "art").mkdir()
    bright = Image.new("RGB", (640, 360), (198, 188, 168))
    ImageDraw.Draw(bright).rectangle([40, 180, 600, 320], fill=(198, 188, 168))
    # 白字直接压亮底：这就是"字糊了"的样子
    # 用方块代替真字：默认字体太小，采样后不足判定阈值（单测要的是"够多的字像素"）
    _d = ImageDraw.Draw(bright)
    for _i in range(3):
        _d.rectangle([60, 200 + _i * 40, 260, 226 + _i * 40], fill=(242, 239, 230))
    bright.save(run / "frames" / "s0001.png")
    bright.save(run / "art" / "s0001.png")
    shutil.copy(run / "frames" / "s0001.png", run / "frames" / "s0002.png")
    shutil.copy(run / "art" / "s0001.png", run / "art" / "s0002.png")
    (run / "frames" / "frames.json").write_text(json.dumps({
        "ar": "16:9", "size": [640, 360], "mode": "pil", "art_n": 2,
        "art": {"has": True, "n": 2, "scrim": 0.55},
        "frames": [{"id": "s0001", "file": str(run / "frames" / "s0001.png"),
                    "dur": 3.0, "board": "hook-title", "art": True},
                   {"id": "s0002", "file": str(run / "frames" / "s0002.png"),
                    "dur": 3.0, "board": "claim-board", "art": True}]},
        ensure_ascii=False), encoding="utf-8")

    m = check_talk.check_art(run)
    eq("art：数到 2 镜带图", m["n_art"], 2)
    eq("art：两镜都量到", m["n_measured"], 2)
    ok("art：亮底白字被判低对比度", m["min_ratio"] is not None and m["min_ratio"] < 4.5,
       m.get("min_ratio"))
    eq("art：记下门槛", m["min_ratio_need"], 4.5)
    eq("art：记下实际压暗值", m["scrim"], 0.55)
    ok("art：两镜同图被判太像", len(m["dupes"]) == 1 and m["dupes"][0]["dist"] == 0, m["dupes"])

    rep = check_talk.run_checks(run, pixel=False, hud=False, quiet=True)
    joined_w = " ".join(rep["warnings"])
    ok("T6 把对比度写进 warnings", "对比度" in joined_w)
    ok("T6 把相似度写进 warnings", "太像" in joined_w)
    ok("对比度不进 problems（只报不拦）",
       all("对比度" not in p for p in rep["problems"]), rep["problems"])
    ok("相似度不进 problems（只报不拦）",
       all("太像" not in p for p in rep["problems"]), rep["problems"])
    eq("art 指标落进 report", (rep["metrics"].get("art") or {}).get("n_art"), 2)

    # ── 3. 暗底好片：不该有任何 compare 警告 ──────────────────────────
    ok_run = TMP / "run_ok"
    (ok_run / "frames").mkdir(parents=True)
    (ok_run / "art").mkdir()
    dark = Image.new("RGB", (640, 360), (16, 20, 28))
    ImageDraw.Draw(dark).rectangle([40, 180, 600, 320], fill=(16, 20, 28))
    _d2 = ImageDraw.Draw(dark)
    for _i in range(3):
        _d2.rectangle([60, 200 + _i * 40, 260, 226 + _i * 40], fill=(242, 239, 230))
    dark.save(ok_run / "frames" / "s0001.png")
    other = Image.open(ok_run / "frames" / "s0001.png").rotate(90, expand=False)
    other.save(ok_run / "frames" / "s0002.png")
    dark.save(ok_run / "art" / "s0001.png")
    other.save(ok_run / "art" / "s0002.png")
    (ok_run / "frames" / "frames.json").write_text(json.dumps({
        "ar": "16:9", "size": [640, 360], "mode": "pil", "art_n": 2,
        "art": {"has": True, "n": 2, "scrim": 0.55},
        "frames": [{"id": "s0001", "file": str(ok_run / "frames" / "s0001.png"),
                    "dur": 3.0, "board": "hook-title", "art": True},
                   {"id": "s0002", "file": str(ok_run / "frames" / "s0002.png"),
                    "dur": 3.0, "board": "claim-board", "art": True}]},
        ensure_ascii=False), encoding="utf-8")
    m2 = check_talk.check_art(ok_run)
    ok("暗底白字对比度达标", m2["min_ratio"] is not None and m2["min_ratio"] >= 4.5,
       m2.get("min_ratio"))

    # 没有 frames.json 时返回 None（不许凭空造结论）
    empty = TMP / "run_none"
    empty.mkdir()
    eq("没有 frames.json → None", check_talk.check_art(empty), None)

    # ── 4. 两条通道都记实际压暗值（不给 --art-scrim 时也不许写 null）──
    tiny = TMP / "tiny"
    (tiny / "art").mkdir(parents=True)
    plan = {"ar": "16:9", "style_set": "mystery-dossier", "total_sec": 2.0,
            "shots": [{"id": "s0001", "board": "hook-title", "prop": "mic",
                       "from_sentence": 1, "to_sentence": 1, "in": 0.0, "out": 2.0, "dur": 2.0}]}
    voice = {"title": "t", "sentences": [{"i": 1, "text": "一句话。"}]}
    (tiny / "shot_plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    (tiny / "narration.json").write_text(json.dumps(voice, ensure_ascii=False), encoding="utf-8")
    Image.new("RGB", (640, 360), (90, 60, 40)).save(tiny / "art" / "s0001.png")

    pil_out = TMP / "pil_out"
    rc = talk_render.main(["--plan", str(tiny / "shot_plan.json"),
                           "--voice", str(tiny / "narration.json"),
                           "--out", str(pil_out), "--art-dir", str(tiny / "art"),
                           "--style-file", str(STYLE_FILE)])
    eq("pil 通道跑通", rc, 0)
    fp = json.loads((pil_out / "frames.json").read_text(encoding="utf-8"))
    eq("pil 账上 art_n=1", fp.get("art_n"), 1)
    eq("pil 账上记了实际压暗值 0.55", (fp.get("art") or {}).get("scrim"), 0.55)

    html_out = TMP / "html_out"
    rc2 = talk_render_html.main(["--plan", str(tiny / "shot_plan.json"),
                                 "--voice", str(tiny / "narration.json"),
                                 "--out", str(html_out), "--fps", "4",
                                 "--art-dir", str(tiny / "art"),
                                 "--style-file", str(STYLE_FILE)])
    eq("html 通道跑通", rc2, 0)
    fh = json.loads((html_out / "frames.json").read_text(encoding="utf-8"))
    eq("html 账上 art_n=1", fh.get("art_n"), 1)
    eq("html 账上记了实际压暗值 0.55", (fh.get("art") or {}).get("scrim"), 0.55)

    # ── 5. 自适应压暗：亮素材自己抬，暗素材不动；显式给了就听人的 ─────
    asc = TMP / "asc"
    (asc / "art_bright").mkdir(parents=True)
    (asc / "art_dark").mkdir(parents=True)
    # 用最亮的底（225,222,210）：P85 真机实测这张在 0.55 下只有 4.x:1，必然要抬
    _ba = Image.new("RGB", (1600, 900), (225, 222, 210))
    ImageDraw.Draw(_ba).rectangle([0, 450, 1600, 900], fill=(215, 211, 199))
    _ba.save(asc / "art_bright" / "s0001.png")
    Image.new("RGB", (640, 360), (24, 28, 34)).save(asc / "art_dark" / "s0001.png")

    o_bright = TMP / "asc_bright"
    rc_b = talk_render.main(["--plan", str(tiny / "shot_plan.json"),
                             "--voice", str(tiny / "narration.json"),
                             "--out", str(o_bright),
                             "--art-dir", str(asc / "art_bright"),
                             "--style-file", str(STYLE_FILE)])
    eq("亮素材跑通", rc_b, 0)
    fb = json.loads((o_bright / "frames.json").read_text(encoding="utf-8"))
    sc_b = fb["frames"][0].get("scrim")
    ok("亮素材被自动抬高（>0.55）", sc_b is not None and sc_b > 0.55, sc_b)
    ok("每镜记了实际压暗值与对比度",
       fb["frames"][0].get("scrim") is not None and "ratio" in fb["frames"][0],
       fb["frames"][0])

    o_dark = TMP / "asc_dark"
    rc_d = talk_render.main(["--plan", str(tiny / "shot_plan.json"),
                             "--voice", str(tiny / "narration.json"),
                             "--out", str(o_dark),
                             "--art-dir", str(asc / "art_dark"),
                             "--style-file", str(STYLE_FILE)])
    eq("暗素材跑通", rc_d, 0)
    fd = json.loads((o_dark / "frames.json").read_text(encoding="utf-8"))
    eq("暗素材不动（还是 0.55）", fd["frames"][0].get("scrim"), 0.55)

    o_forced = TMP / "asc_forced"
    talk_render.main(["--plan", str(tiny / "shot_plan.json"),
                      "--voice", str(tiny / "narration.json"),
                      "--out", str(o_forced),
                      "--art-dir", str(asc / "art_bright"), "--art-scrim", "0.55",
                      "--style-file", str(STYLE_FILE)])
    ff2 = json.loads((o_forced / "frames.json").read_text(encoding="utf-8"))
    eq("显式给 0.55 就固定 0.55（不擅自抬）", ff2["frames"][0].get("scrim"), 0.55)

    # ── 6. 文字带必须罩住大标题（P85 真机踩过的坑）────────────────────
    # html 通道的标题从 0.32H 起排；只量 0.45–0.98 会一个字都框不到，
    # 于是"整条片子被静默跳过"。这里造一张"字只在 0.30–0.40"的帧，必须量得到。
    band_run = TMP / "band_run"
    (band_run / "frames").mkdir(parents=True)
    tall = Image.new("RGB", (640, 360), (24, 28, 34))
    _tb = ImageDraw.Draw(tall)
    for _i in range(3):
        _tb.rectangle([60, 110 + _i * 14, 300, 122 + _i * 14], fill=(242, 239, 230))
    # 文件名按"中段帧"算：in=0、dur=2.0、fps=10 → t=1.0 → 第 10 帧
    tall.save(band_run / "frames" / "00010.jpg")
    (band_run / "frames" / "frames.json").write_text(json.dumps({
        "mode": "html", "fps": 10, "ar": "16:9", "size": [640, 360], "ext": "jpg",
        "dir": str((band_run / "frames").relative_to(ROOT)) if False else str(band_run / "frames"),
        "art": {"has": True, "n": 1, "scrim": 0.55},
        "frames": [{"id": "s0001", "board": "hook-title", "in": 0.0, "out": 2.0,
                    "dur": 2.0, "art": True}]}, ensure_ascii=False), encoding="utf-8")
    m_band = check_talk.check_art(band_run / "frames")
    eq("标题区（0.30–0.40）也被量到", m_band["n_measured"], 1)
    eq("T6 分区量（上段/下段）", m_band["bands"], [[0.22, 0.48], [0.48, 0.98]])

    # ── 7. 两种目录布局都要认（run 根 / frames 目录）──────────────────
    m_root = check_talk.check_art(ok_run) if (ok_run / "frames" / "frames.json").is_file() else None
    ok("frames.json 在 frames/ 下也能读", m_root is not None and m_root["n_art"] == 2,
       m_root and m_root.get("n_art"))

    # ── 8. 条高定论 ───────────────────────────────────────────────────
    eq("横屏 1080 高 → 4px", hud_overlay.bar_height(1080), 4)
    eq("竖屏 1920 高 → 7px", hud_overlay.bar_height(1920), 7)
    eq("2K 1440 高 → 5px", hud_overlay.bar_height(1440), 5)
    ok("竖屏拿不到 4px", hud_overlay.bar_height(1920) > 4)
    eq("高度缺失时退回下限", hud_overlay.bar_height(None), 4)
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("=" * 60)
print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
for f in FAIL:
    print("  FAIL " + f)
print("all good" if not FAIL else "有失败项")
sys.exit(1 if FAIL else 0)
