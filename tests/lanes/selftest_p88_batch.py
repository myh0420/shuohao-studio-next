# -*- coding: utf-8 -*-
"""P88 单测：程序化氛围层（纯色底的光斑/颗粒/扫描线）。

这一批的自证分五块，每块都对着一个"不测就一定会翻车"的地方：

1. **同 t 两次渲必须一致**：随机不带种子 → 每帧都不一样，P52 的静帧复用直接失效，
   P86 的 dHash 查重会把"同一张图"判成"全都不同"。种子进 payload、进账。
2. **跳格（quant）必须真的跳**：同格里逐像素相同、跨格必须不同。这一条是成本闸门——
   格太小等于逐帧真渲，格太大就变成"卡顿的幻灯片"。
3. **不能把字压灰**：中区亮度扰动有上限（暗底 12 级、亮底 5%），并且量三道真实版式
   在开/关两种状态下的对比度比值，退化不许超过 5%。
4. **两条通道一份配方**：payload 只有一个出口（talk_scene.payload），
   两边的 CLI 参数同名同义，`--no-scene` 一关两边都关。
5. **账要能查到**：frames.json / timing.json / 列表摘要都要有 scene 这一笔，
   否则"这张底色为什么和上次不一样"永远只能猜。

跑法：python tests/lanes/selftest_p88_batch.py
"""
import json
import os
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


from PIL import Image
import talk_art
import talk_render
import talk_render_html
import talk_scene
import cfg_audit

STYLES = talk_render.BUILTIN_STYLES
DARK = STYLES["mystery-dossier"]
BRIGHT = STYLES["editorial-halftone"]
TMP = Path(tempfile.mkdtemp(prefix="p88_"))


def _frame(style, size=(480, 270), t=3.0, **kw):
    return talk_scene.background(style, size, t=t, **kw)


try:
    # ── 1. 确定性：同 t 同种子逐像素一致 ──────────────────────────────
    a = _frame(DARK, t=7.30)
    b = _frame(DARK, t=7.30)
    eq("同 t 两次渲逐像素一致", a.tobytes(), b.tobytes())
    # 不同种子必须换一张（否则 seed 就是死键）
    c = _frame(DARK, t=7.30, seed=99)
    ok("换种子换画面", a.tobytes() != c.tobytes())

    # ── 2. 跳格：同格一致、跨格不同 ───────────────────────────────────
    q = talk_scene.DEFAULT_QUANT
    d1 = _frame(DARK, t=7.0 + q * 0.1)
    d2 = _frame(DARK, t=7.0 + q * 0.9)
    eq("同一格里逐像素一致（静帧复用才有的赚）", d1.tobytes(), d2.tobytes())
    d3 = _frame(DARK, t=7.0 + q * 1.1)
    ok("跨格必须换画面（不换就是幻灯片）", d1.tobytes() != d3.tobytes())
    # 格子边界就是整 quant 秒：7.4 落在 [7.0,7.5) 这一格 → 与 7.0 同一张；
    # 7.5 之后才是下一张。这条是成本闸门的定义，不是"看起来差不多"。
    e1 = _frame(DARK, t=7.0, quant=0.5)
    e2 = _frame(DARK, t=7.4, quant=0.5)
    e3 = _frame(DARK, t=7.5, quant=0.5)
    eq("同格右边界内仍是同一张", e1.tobytes(), e2.tobytes())
    ok("跨过 0.5s 边界换成下一张", e1.tobytes() != e3.tobytes())

    # ── 3. 脏度门：中区扰动不许超上限 ─────────────────────────────────
    for name, st in STYLES.items():
        for ar, size in (("16:9", (1920, 1080)), ("9:16", (1080, 1920))):
            good, stt, cap = talk_scene.delta_gate(st, size, t=3.0)
            ok("脏度门通过：%s %s（%.2f ≤ %.1f）" % (name, ar, stt["center_mean"], cap),
               good, stt)
    # 把手拧到最大也不许超过"底色本身的 5%"这条线（暗底按 12 级绝对量）
    for name, st in STYLES.items():
        good, stt, cap = talk_scene.delta_gate(st, (1920, 1080), t=3.0, strength=1.0)
        ok("强度拉满仍不脏：%s（%.2f ≤ %.1f）" % (name, stt["center_mean"], cap),
           good, stt)
    # 亮底的配方必须比暗底淡，否则米白纸上全是脏点
    ok("亮底风格的暗角更淡",
       talk_scene.recipe(BRIGHT)["vignette"] < talk_scene.recipe(DARK)["vignette"],
       (talk_scene.recipe(BRIGHT), talk_scene.recipe(DARK)))
    ok("亮底风格的颗粒更少",
       talk_scene.recipe(BRIGHT)["dust"] < talk_scene.recipe(DARK)["dust"])

    # ── 4. 对比度：开/关氛围层，比值退化 ≤5% ───────────────────────────
    plan3 = {"version": 1, "ar": "16:9", "style_set": "mystery-dossier", "total_sec": 12.0,
             "shots": [
                 {"id": "s0001", "from_sentence": 1, "to_sentence": 1, "prop": "hook",
                  "board": "hook-title", "in": 0.0, "out": 4.0, "dur": 4.0},
                 {"id": "s0002", "from_sentence": 2, "to_sentence": 2, "prop": "claim",
                  "board": "claim-board", "in": 4.0, "out": 8.0, "dur": 4.0},
                 {"id": "s0003", "from_sentence": 3, "to_sentence": 3, "prop": "number",
                  "board": "data-card", "in": 8.0, "out": 12.0, "dur": 4.0}]}
    texts = ["二〇一六年冬天，录音棚的灯还亮着。",
             "那盘带子的第二声道，被谁抹掉了四秒。",
             "一共七分钟，缺了四秒。"]
    scene = talk_scene.payload(DARK)
    size = (1920, 1080)
    for k, sh in enumerate(plan3["shots"]):
        hot = talk_render.render_one(sh, texts[k], DARK, size, k + 1, 3, None,
                                     scene=scene, save=False)
        cold = talk_render.render_one(sh, texts[k], DARK, size, k + 1, 3, None, save=False)
        r_on = (talk_art.text_contrast(hot) or {}).get("ratio")
        r_off = (talk_art.text_contrast(cold) or {}).get("ratio")
        if r_on is None or r_off is None:      # 小字板框不到字 → 退回量底色
            r_on = (talk_art.band_contrast(hot) or {}).get("ratio")
            r_off = (talk_art.band_contrast(cold) or {}).get("ratio")
        ok("%s 两条口径都量到了" % sh["id"], r_on is not None and r_off is not None,
           (r_on, r_off))
        ok("%s 开氛围层后对比度不退化（%s vs %s）" % (sh["id"], r_on, r_off),
           r_on >= r_off * 0.95, (r_on, r_off))
        ok("%s 仍过 4.5:1" % sh["id"], r_on >= 4.5, r_on)

    # ── 5. 两个通道一份配方 ───────────────────────────────────────────
    pay = talk_scene.payload(DARK)
    eq("payload 键名对齐 core.js 的 SC",
       sorted(pay.keys()), ["on", "quant", "recipe", "seed", "strength"])
    eq("payload.on 默认真", pay["on"], True)
    eq("payload 四种配方键齐全",
       sorted((pay["recipe"] or {}).keys()), ["dust", "glow", "scan", "vignette"])
    eq("强度默认 0.6", pay["strength"], talk_scene.DEFAULT_STRENGTH)
    eq("跳格默认 0.5", pay["quant"], talk_scene.DEFAULT_QUANT)
    ok("关掉时 on=False（其余参数仍照记）",
       talk_scene.payload(DARK, on=False)["on"] is False)
    ok("越界强度被夹回 0–1", talk_scene.payload(DARK, strength=9)["strength"] == 1.0)
    ok("越界跳格被夹回", talk_scene.payload(DARK, quant=99)["quant"] <= 10.0)

    # 内核里必须真的有这一层，且顺序是"底色 → 氛围 → 网格"
    core = (ROOT / "scenes" / "core.js").read_text(encoding="utf-8")
    ok("core.js 有 atmo()", "function atmo(" in core)
    ok("bg() 在网格之前调氛围层",
       core.index("atmo(SC ? SC.t : 0)") < core.index("const grid = Math.max(60"),
       "顺序错了就会把网格盖掉")
    ok("drawAt 每帧写 SC.t", "SC.t = t;" in core)
    ok("光斑走离屏缓存（不是每帧全屏渐变）", "function glowLayer(" in core)
    ok("暗角值来自配方", "SC.recipe.vignette" in core)
    ok("两个通道都有 --no-scene",
       "--no-scene" in (ROOT / "scripts" / "talk_render.py").read_text(encoding="utf-8")
       and "--no-scene" in (ROOT / "scripts" / "talk_render_html.py").read_text(encoding="utf-8"))
    for f in ("talk_render.py", "talk_render_html.py"):
        src = (ROOT / "scripts" / f).read_text(encoding="utf-8")
        ok("%s 从 talk_scene 这一个出口取参数" % f,
           "import talk_scene as _ts" in src and "_ts.payload(" in src)

    # ── 6. 配置键：三处都要有（白名单 / 区间 / 风格文件） ─────────────
    rep = cfg_audit.audit(ROOT)
    eq("配置键对账仍然干净", rep.get("unreachable"), {})
    wl = cfg_audit.read_whitelist(ROOT)
    for k in ("talk_scene", "talk_scene_strength", "talk_scene_seed", "talk_scene_quant"):
        ok("白名单收下 %s" % k, k in wl)
    srv = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
    for k, rng in (("talk_scene_strength", "(0.0, 1.0)"),
                   ("talk_scene_seed", "(0.0, 99999.0)"),
                   ("talk_scene_quant", "(0.05, 10.0)")):
        ok("%s 有区间收口" % k, '"%s": %s' % (k, rng) in srv)
    stj = json.loads((ROOT / "webapp" / "lanes" / "styles_talk.json").read_text(encoding="utf-8"))
    for name in STYLES:
        ok("%s 的风格文件里有 scene 段" % name,
           isinstance((stj["styles"].get(name) or {}).get("scene"), dict))
        eq("%s：内置色板与风格文件同值" % name,
           talk_scene.recipe(STYLES[name]),
           talk_scene.recipe(stj["styles"][name]))

    # ── 7. 账：frames.json / timing 都要有 scene ──────────────────────
    out = TMP / "run1" / "frames"
    out.mkdir(parents=True)
    (TMP / "plan.json").write_text(json.dumps(plan3, ensure_ascii=False), encoding="utf-8")
    (TMP / "voice.json").write_text(json.dumps(
        {"title": "探针", "sentences": [{"i": i + 1, "text": t} for i, t in enumerate(texts)]},
        ensure_ascii=False), encoding="utf-8")
    rc = talk_render.main(["--plan", str(TMP / "plan.json"),
                           "--voice", str(TMP / "voice.json"),
                           "--out", str(out), "--ar", "16:9"])
    eq("pil 通道渲完", rc, 0)
    fm = json.loads((out / "frames.json").read_text(encoding="utf-8"))
    ok("pil frames.json 有 scene", isinstance(fm.get("scene"), dict), fm.get("scene"))
    eq("pil 记下了开着", bool((fm.get("scene") or {}).get("on")), True)
    tm = json.loads((out / "timing.json").read_text(encoding="utf-8"))
    ok("pil timing.json 有 scene", isinstance(tm.get("scene"), dict), tm.get("scene"))
    eq("两处强度一致",
       (fm.get("scene") or {}).get("strength"), (tm.get("scene") or {}).get("strength"))
    # 关掉再跑一遍：账上要写 on=false，画面要退回死平底色
    out2 = TMP / "run2" / "frames"
    rc = talk_render.main(["--plan", str(TMP / "plan.json"),
                           "--voice", str(TMP / "voice.json"),
                           "--out", str(out2), "--ar", "16:9", "--no-scene", "1"])
    eq("pil 关氛围层也渲得出来", rc, 0)
    fm2 = json.loads((out2 / "frames.json").read_text(encoding="utf-8"))
    eq("关掉时账上写 on=false", bool((fm2.get("scene") or {}).get("on")), False)
    on_img = Image.open(out / "s0001.png").convert("L")
    off_img = Image.open(out2 / "s0001.png").convert("L")
    ok("开着与关掉不是同一张图", on_img.tobytes() != off_img.tobytes())
    # 暗角：pil 以前根本没有暗角，html 一直有 0.55。P88 起 pil 也吃同一份配方 ——
    # 所以"开着的那张四角更暗"是刻意对齐的结果，不是副作用。
    ok("开着的那张四角更暗（pil 也有了暗角）",
       sum(on_img.crop((0, 0, 160, 160)).getdata())
       < sum(off_img.crop((0, 0, 160, 160)).getdata()))

    # ── 8. 列表/详情摘要：scene 一笔要能被读出来 ──────────────────────
    import handlers_lanes as hl
    summ = hl._talk_summary(TMP / "run1")
    ok("列表摘要带着 scene", isinstance(summ.get("scene"), dict), summ.get("scene"))
    eq("摘要里的开关与账一致", bool((summ.get("scene") or {}).get("on")), True)
    summ2 = hl._talk_summary(TMP / "run2")
    eq("关掉的那片摘要写 on=false", bool((summ2.get("scene") or {}).get("on")), False)
    eq("老 run（没有 scene 字段）摘要给 None", hl._talk_summary(TMP / "nope"), {})
    js = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
    ok("列表行会写氛围底", "氛围底" in js)
    ok("详情页有氛围底一行", "<span class=\"k\">氛围底</span>" in js)
    tl = src_of("lanes/talk.py")
    ok("T4 两条通道都传氛围参数", tl.count("_scene_args(ctx)") >= 2)
    ok("T4 账里带 scene", "\"scene\")" in tl or '"scene")' in tl)
    # 详情页的 job 是白名单式合并，漏一个键那行 HTML 就永远拼不出来——
    # P86 的插图、P88 的氛围底都在这里栽过，所以直接盯住那个元组。
    hl_src = src_path("handlers_lanes.py").read_text(encoding="utf-8")
    ok("详情 job 合并键里带着 scene",
       '("art_n", "art_scrim", "art_auto", "art_fb", "scene")' in hl_src)
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("=" * 60)
print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
for f in FAIL:
    print("  FAIL " + f)
print("all good" if not FAIL else "有失败项")
sys.exit(1 if FAIL else 0)


