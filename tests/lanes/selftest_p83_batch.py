# -*- coding: utf-8 -*-
"""P83 单测：插画背景层（PIL 通道）+ 文字区对比度。

要点：
1. 不给 `--art-dir` 时，产物必须和以前一模一样（逐字节），不能因为加了背景层把老片子改了；
2. 给了插画但缺某几镜，缺的镜照旧出图板（单镜回落，不是整批失败）；
3. 背景层只压下半部，上半部保持原样（文字在下、主体在上）；
4. 文字区对比度要能"量出差异"：亮底图不加压暗只有 2.8:1，默认 0.55 提到 4.5:1 以上。

跑法：python tests/lanes/selftest_p83_batch.py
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

RUN = ROOT / "output" / "run-1797739046-aad1668f"
_sha = lambda p: hashlib.sha1(Path(p).read_bytes()).hexdigest()

TMP = Path(tempfile.mkdtemp(prefix="p83_"))
try:
    # ── 1. 缩放：铺满 + 居中裁切，不拉伸 ─────────────────────────────
    src = TMP / "quad.png"
    im = Image.new("RGB", (400, 200), (0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, 199, 199], fill=(255, 0, 0))      # 左半红
    d.rectangle([200, 0, 399, 199], fill=(0, 0, 255))    # 右半蓝
    im.save(src)
    out = talk_art.cover_resize(Image.open(src), (200, 200))
    eq("裁切后尺寸精确", out.size, (200, 200))
    ok("左边缘仍是红（裁的是中间，不是拉伸）", out.getpixel((2, 100))[0] > 200,
       out.getpixel((2, 100)))
    ok("右边缘偏蓝", out.getpixel((197, 100))[2] > 150, out.getpixel((197, 100)))

    # ── 2. 背景层合成 ───────────────────────────────────────────────
    eq("缺图返回 None（调用方回退纯色）", talk_art.compose_base(TMP / "nope.png", (320, 180)), None)
    base = talk_art.compose_base(src, (320, 180), "#0d1117", scrim=0.55)
    ok("合成结果是 RGB", base.mode == "RGB")
    eq("合成尺寸", base.size, (320, 180))

    def mean_lum(img, y0, y1):
        px = img.crop((0, y0, img.size[0], y1)).convert("L")
        h = px.histogram()
        total = sum(h) or 1
        return sum(i * n for i, n in enumerate(h)) / total

    top = mean_lum(base, 0, int(180 * 0.2))
    bottom = mean_lum(base, int(180 * 0.9), 180)
    ok("下半部比上半部更暗（压暗渐变只压下面）", bottom < top, (round(top, 1), round(bottom, 1)))
    flat = talk_art.compose_base(src, (320, 180), "#0d1117", scrim=0.0)
    ok("scrim=0 时不额外压暗（底部仅受亮度系数影响）",
       mean_lum(flat, int(180 * 0.9), 180) > bottom, (mean_lum(flat, 162, 180), bottom))
    dark = talk_art.compose_base(src, (320, 180), "#0d1117", scrim=0.9)
    ok("scrim 越大底部越暗",
       mean_lum(dark, int(180 * 0.9), 180) < bottom)

    # ── 3. 对比度度量 ───────────────────────────────────────────────
    eq("对比度公式对称", round(talk_art.contrast_ratio(0.2, 0.8), 4),
       round(talk_art.contrast_ratio(0.8, 0.2), 4))
    ok("黑白对比度 ≈ 21", abs(talk_art.contrast_ratio(0.0, 1.0) - 21.0) < 0.01)
    no_text = Image.new("RGB", (400, 300), (20, 20, 20))
    eq("没有字的画面返回 None（不把空白当达标）", talk_art.text_contrast(no_text), None)
    with_text = Image.new("RGB", (400, 300), (18, 18, 18))
    wd = ImageDraw.Draw(with_text)
    wd.rectangle([40, 160, 360, 240], fill=(242, 239, 230))
    c = talk_art.text_contrast(with_text)
    ok("黑底白字对比度很高", c and c["ratio"] > 10, c)
    ok("对比度结果带像素计数", c and c["fg_px"] > 200 and c["bg_px"] > 2000, c)

    # ── 4. 单镜渲染：有图 / 无图 ─────────────────────────────────────
    style = dict(talk_render.BUILTIN_STYLES["mystery-dossier"])
    shot = {"id": "s0001", "board": "hook-title", "prop": "hook",
            "from_sentence": 1, "to_sentence": 1}
    text = "二〇一六年冬天，城西那间录音棚里只留了一台老式卡座。"
    p_plain = TMP / "plain.png"
    talk_render.render_one(shot, text, style, (640, 360), 1, 8, p_plain)
    p_art = TMP / "art.png"
    talk_render.render_one(shot, text, style, (640, 360), 1, 8, p_art, art=src)
    ok("有图/无图产物不同", _sha(p_plain) != _sha(p_art))
    ok("无图版下半部是纯色底（均值很暗）",
       mean_lum(Image.open(p_plain), 320, 359) < 40)
    ok("有图版下半部有画面（均值不再是一块死黑或纯白）",
       20 < mean_lum(Image.open(p_art), 200, 280), mean_lum(Image.open(p_art), 200, 280))
    # 背景层坏掉时不能拖垮这一镜
    p_bad = TMP / "bad.png"
    talk_render.render_one(shot, text, style, (640, 360), 1, 8, p_bad, art=TMP / "broken.png")
    eq("坏图自动回落纯色底（与无图版一致）", _sha(p_bad), _sha(p_plain))

    # ── 5. art_map：只读查找，三种来源 ──────────────────────────────
    fake_run = TMP / "run"
    (fake_run / ".art-cache" / "mystery-dossier").mkdir(parents=True)
    (fake_run / "art").mkdir(parents=True)
    (fake_run / "visual_plan.json").write_text(json.dumps({
        "style": "mystery-dossier",
        "shots": [{"id": "s0001", "cache_key": "abc123def456"},
                  {"id": "s0002", "cache_key": "fff000fff000"},
                  {"id": "s0003", "cache_key": "zzz999"}],
    }, ensure_ascii=False), encoding="utf-8")
    (fake_run / ".art-cache" / "mystery-dossier" / "abc123def456.png").write_bytes(b"x")
    (fake_run / "art" / "s0003.png").write_bytes(b"y")
    m = talk_art.art_map(fake_run)
    eq("缓存键命中一镜", set(m), {"s0001", "s0003"})
    ok("缓存路径优先于 art/ 目录", str(m["s0001"]).endswith("abc123def456.png"))
    ext = TMP / "ext"
    ext.mkdir()
    (ext / "s0002.png").write_bytes(b"z")
    m2 = talk_art.art_map(fake_run, art_dir=ext)
    ok("显式 art-dir 优先", str(m2["s0002"]).endswith("s0002.png"))
    eq("没有 plan 的空目录返回空表", talk_art.art_map(TMP / "empty"), {})

    # ── 6. CLI：不给目录 / 给空目录都不改产物 ───────────────────────
    if RUN.exists():
        o1, o2 = TMP / "cli_plain", TMP / "cli_empty_art"
        empty = TMP / "noart"
        empty.mkdir()
        code1 = talk_render.main(["--plan", str(RUN / "shot_plan.json"),
                                  "--voice", str(RUN / "narration.json"),
                                  "--out", str(o1), "--style-file",
                                  str(ROOT / "webapp" / "styles_talk.json")])
        code2 = talk_render.main(["--plan", str(RUN / "shot_plan.json"),
                                  "--voice", str(RUN / "narration.json"),
                                  "--out", str(o2), "--art-dir", str(empty)])
        eq("两次都退出码 0", (code1, code2), (0, 0))
        same = all(_sha(o1 / ("s%04d.png" % i)) == _sha(o2 / ("s%04d.png" % i))
                   for i in range(1, 9))
        ok("空插画目录 = 与不传参数逐字节一致", same)
        fr = json.loads((o2 / "frames.json").read_text(encoding="utf-8"))
        eq("frames.json 记了 art 计数", [f["art"] for f in fr["frames"]], [False] * 8)

        # 自食防护：插画目录 == 产出目录时，必须忽略（否则八镜全被自己覆盖）
        o3 = TMP / "cli_self_feed"
        code3 = talk_render.main(["--plan", str(RUN / "shot_plan.json"),
                                  "--voice", str(RUN / "narration.json"),
                                  "--out", str(o3), "--art-dir", str(o3),
                                  "--style-file", str(ROOT / "webapp" / "styles_talk.json")])
        eq("自食目录仍退出码 0", code3, 0)
        fr3 = json.loads((o3 / "frames.json").read_text(encoding="utf-8"))
        eq("自食目录被忽略（一镜都不贴）", [f["art"] for f in fr3["frames"]], [False] * 8)
        ok("自食时产物与无图版一致",
           all(_sha(o1 / ("s%04d.png" % i)) == _sha(o3 / ("s%04d.png" % i)) for i in range(1, 9)))
    else:
        ok("真实 run 存在", False)

    # ── 7. 亮底图：默认压暗必须把对比度拉到 4.5 以上 ─────────────────
    bright = TMP / "bright.png"
    Image.new("RGB", (960, 540), (225, 222, 210)).save(bright)
    ratios = {}
    for sc in (0.0, 0.35, 0.55, 0.75):
        p = TMP / ("b%02d.png" % int(sc * 100))
        talk_render.render_one(shot, text, style, (960, 540), 1, 8, p, art=bright, art_scrim=sc)
        ratios[sc] = (talk_art.text_contrast(Image.open(p)) or {}).get("ratio")
    ok("亮底图不压暗时对比度不足（<3）", ratios[0.0] is not None and ratios[0.0] < 3, ratios)
    ok("压暗越大对比度越高（单调）",
       ratios[0.0] < ratios[0.35] < ratios[0.55] < ratios[0.75], ratios)
    ok("默认 0.55 达到 4.5:1（AA 正文线）", ratios[0.55] >= 4.5, ratios)
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("=" * 60)
print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
if FAIL:
    for f in FAIL:
        print("  ✗", f)
    sys.exit(1)
print("all good")
