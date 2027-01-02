# -*- coding: utf-8 -*-
"""P84 单测：html 通道接背景层（插画 + 就绪门）+ 流水线开关。

要点：
1. 不给插画时页面里一个 data URI 都不许有，产物与以前一致；
2. `<run>/art/<镜号>.png` 存在就自动贴（不再要求显式 --art-dir）——
   P83 的 art_map 只认 visual_plan.json，历史 run 明明有图也找不到，这条钉住它；
3. 插画**从第 0 帧就在**：等解码的门必须在截第一帧之前生效，否则开头会闪纯色底；
4. 只有"这一镜有图"的那些帧会变，其余帧逐字节不变（单镜回落，不是整批重画）。

跑法：python tests/lanes/selftest_p84_batch.py
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of  # noqa: E402  P185：talk.py 已拆成 9 个模块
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

_sha = lambda p: hashlib.sha1(Path(p).read_bytes()).hexdigest()
STYLE_FILE = ROOT / "webapp" / "styles_talk.json"

TMP = Path(tempfile.mkdtemp(prefix="p84_"))
try:
    # ── 0. 造一条 3 镜的小 run（不依赖真实样本，单测可以独立跑） ──────
    run = TMP / "run"
    (run / "art").mkdir(parents=True)
    plan = {"ar": "16:9", "style_set": "mystery-dossier", "total_sec": 3.0, "shots": []}
    voice = {"title": "t", "sentences": []}
    for k in range(3):
        plan["shots"].append({"id": "s%04d" % (k + 1), "board": "hook-title",
                              "prop": "mic", "from_sentence": k + 1, "to_sentence": k + 1,
                              "in": float(k), "out": float(k + 1), "dur": 1.0})
        voice["sentences"].append({"i": k + 1, "text": "第%d句话，这里是一句测试用的话。" % (k + 1)})
    (run / "shot_plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    (run / "narration.json").write_text(json.dumps(voice, ensure_ascii=False), encoding="utf-8")

    art = Image.new("RGB", (1600, 900), (40, 90, 160))          # 明显偏蓝，和纯色底差别大
    art.paste((240, 200, 90), (0, 450, 1600, 900))
    (run / "art" / "s0001.png").parent.mkdir(parents=True, exist_ok=True)
    art.save(run / "art" / "s0001.png")

    # ── 1. art_map：没有 visual_plan.json 也要能找到 art/<镜号>.png ──
    m = talk_art.art_map(run, ids=["s0001", "s0002"])
    eq("无 visual_plan 时靠 ids 找图", sorted(m), ["s0001"])
    eq("没有 visual_plan 也不许空手而归（老 run 的坑）", talk_art.art_map(run) == {}, True)

    # ── 2. build_data：有图 = data URI，没图 = 空串 ───────────────────
    style = talk_render_html._load_style(STYLE_FILE, "mystery-dossier")
    size = (640, 360)
    d0 = talk_render_html.build_data(plan, voice, style, size, 6)
    eq("不给插画时 0 镜带图", [s["art"] for s in d0["shots"]], ["", "", ""])
    eq("不给插画时 art_n=0", d0["art_n"], 0)
    d1 = talk_render_html.build_data(plan, voice, style, size, 6,
                                     art={"s0001": run / "art" / "s0001.png"}, art_scrim=0.55)
    ok("给了插画是 data URI", d1["shots"][0]["art"].startswith("data:image/jpeg;base64,"),
       d1["shots"][0]["art"][:40])
    eq("只贴给到的那一镜", [bool(s["art"]) for s in d1["shots"]], [True, False, False])
    eq("art_n 记账", d1["art_n"], 1)
    eq("art_scrim 记账", d1["art_scrim"], 0.55)
    bad = talk_render_html.build_data(plan, voice, style, size, 6,
                                      art={"s0001": TMP / "missing.png"})
    eq("坏图/缺图 → 这一镜照旧纯色底", bad["shots"][0]["art"], "")
    eq("坏图不拖累 art_n", bad["art_n"], 0)

    # ── 3. 页面里必须有就绪门，且插画内联（不依赖外部文件） ─────────
    html_f = talk_render_html.build_html(TMP / "scene.html", d1)
    html = html_f.read_text(encoding="utf-8")
    ok("页面里有 __artReady 就绪门", "window.__artReady" in html)
    ok("插画内联成 data URI", "data:image/jpeg;base64," in html)
    ok("背景层在 drawAt 里按镜取（先算镜再画底）",
       "const S = i < 0 ? null : D.shots[i];" in html and "bg(S)" in html)
    html0 = talk_render_html.build_html(TMP / "scene0.html", d0).read_text(encoding="utf-8")
    ok("不给插画时页面里一个 data 图都没有", "data:image/jpeg;base64," not in html0)

    # ── 4. 自食防护（html 通道）：插画目录 == 产出目录 → 忽略 ────────
    # 造一条"没有任何插画"的 run，避免 <run>/art 这条合法来源把结论搅混
    run2 = TMP / "run2"
    run2.mkdir()
    shutil.copy(run / "shot_plan.json", run2 / "shot_plan.json")
    shutil.copy(run / "narration.json", run2 / "narration.json")
    sf = TMP / "self_feed"
    sf.mkdir()
    art.save(sf / "s0001.png")                       # 假装这个目录里"有图"（其实是上一版产物）
    rc = talk_render_html.main(["--plan", str(run2 / "shot_plan.json"),
                                "--voice", str(run2 / "narration.json"),
                                "--out", str(sf), "--art-dir", str(sf),
                                "--fps", "6", "--style-file", str(STYLE_FILE)])
    eq("自食目录仍退出码 0", rc, 0)
    eq("自食目录被忽略（art_n=0）",
       json.loads((sf / "frames.json").read_text(encoding="utf-8"))["art_n"], 0)

    # ── 5. 真渲：art 从第 0 帧就在，且只影响有图那一镜 ───────────────
    plain = TMP / "plain"
    artout = TMP / "artout"
    rc0 = talk_render_html.main(["--plan", str(run / "shot_plan.json"),
                                 "--voice", str(run / "narration.json"),
                                 "--out", str(plain), "--fps", "6", "--no-art", "1",
                                 "--style-file", str(STYLE_FILE)])
    eq("无插画跑通", rc0, 0)
    rc1 = talk_render_html.main(["--plan", str(run / "shot_plan.json"),
                                 "--voice", str(run / "narration.json"),
                                 "--out", str(artout), "--fps", "6",
                                 "--art-dir", str(run / "art"),
                                 "--style-file", str(STYLE_FILE)])
    eq("有插画跑通", rc1, 0)
    mp = json.loads((plain / "frames.json").read_text(encoding="utf-8"))
    ma = json.loads((artout / "frames.json").read_text(encoding="utf-8"))
    eq("无插画 art_n=0", mp["art_n"], 0)
    eq("有插画 art_n=1", ma["art_n"], 1)
    eq("就绪门记到 ok=1", (ma.get("art") or {}).get("ok"), 1)
    eq("就绪门没有失败", (ma.get("art") or {}).get("fail"), 0)

    fps = ma["fps"]
    cut = int(ma["frames"][0]["dur"] * fps)          # 第一镜最后一帧的下一个下标
    fs_p = sorted((plain / "html").glob("*.jpg"))
    fs_a = sorted((artout / "html").glob("*.jpg"))
    eq("两次帧数一致", len(fs_p), len(fs_a))
    ok("第一帧就带插画（不许开头闪纯色底）", _sha(fs_p[0]) != _sha(fs_a[0]))
    ok("有图那一镜的每一帧都不同",
       all(_sha(fs_p[i]) != _sha(fs_a[i]) for i in range(cut)), cut)
    ok("其余镜逐字节不变",
       all(_sha(fs_p[i]) == _sha(fs_a[i]) for i in range(cut, len(fs_p))), cut)

    # ── 6. 流水线开关：talk.py 两个通道都必须带上同一套 art 参数 ──────
    # P86 改口径：两处不再各写一行 `--art-scrim`，收成 `_art_args(ctx)` 一份
    # （各写一行时，默认值一给就等于把人显式指定，自适应压暗在真跑里永远不生效）。
    src = src_of("lanes/talk.py")
    ok("定义了两通道共用的 _art_args", "def _art_args(ctx):" in src)
    # 两条通道各一处调用 + 定义里那一次（`def _art_args(ctx):` 也被这个计数抓到）
    eq("两条通道都调用 _art_args", src.count("_art_args(ctx)"), 3)
    ok("--art-scrim 只在共用入口里出现一次", src.count('"--art-scrim"') == 1)
    ok("talk_art=0 时传 --no-art", '"--no-art", "1"' in src)
    ok("T4 账里有 art 段", '"art_n", "art"' in src)
    # 默认值必须是"有就贴"，否则新功能等于没开
    ok("默认 talk_art=1（有图就贴）", '_cfg(ctx, "talk_art", 1)' in src)
    # P86：默认**不**钉压暗值 —— 钉死就等于关掉自适应，这是 P85 真正没生效的原因
    ok("默认不写死压暗值（交给自适应）",
       '_cfg(ctx, "talk_art_scrim", None)' in src)
    ok("没配置时不传 --art-scrim", 'if scrim not in (None, ""):' in src)
    ok("能关掉自适应（--no-auto-scrim）", '"--no-auto-scrim"' in src)
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("=" * 60)
print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
for f in FAIL:
    print("  FAIL " + f)
print("all good" if not FAIL else "有失败项")
sys.exit(1 if FAIL else 0)
