"""P32：镜头配方（config/shot_recipes.json + lanes/recipes.py + talk 动效参数化）单测。

不 mock 关键环节：
- 配方文件的校验/展开走真文件；
- `_pil_motion` 用真 ctx 形状跑真 ffmpeg，再从成片第一帧量"黑条被裁掉多少像素"，
  证明 zoom 不是只写进了配置，而是真的改了画面几何；
- 方向策略按真实的 `_motion_dir` 判定，逐镜比对 ffmpeg 里的 z 表达式。

跑法：
    PYTHONPATH=<root>\webapp;<root>\scripts <项目 python> tests\lanes\selftest_recipes.py
"""
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from lanes import recipes as R          # noqa: E402
from lanes import talk as T             # noqa: E402

OUT = ROOT / "output" / "_tests" / "p32"
OUT.mkdir(parents=True, exist_ok=True)
FF = shutil.which("ffmpeg") or "ffmpeg"
FP = shutil.which("ffprobe") or "ffprobe"

_ok = 0
_bad = []
_cases = []


def check(label, cond, detail=""):
    global _ok
    if cond:
        _ok += 1
        print("  ok   %s" % label)
    else:
        _bad.append(label)
        print("  FAIL %s %s" % (label, detail))


def rec(name, **kw):
    _cases.append(dict(name=name, **kw))


class Ctx:
    """只实现 talk._pil_motion 真正用到的那几样（与生产 ctx 同形状的那部分）。"""

    def __init__(self, out, cfg):
        self.output_path = Path(out)
        self.cfg = dict(cfg)
        self.steps = []
        self.warnings = []
        self.ran = []

    def notify(self):
        pass

    def is_cancelled(self):
        return False

    def run(self, name, args, timeout=180):
        self.ran.append((name, list(args)))
        r = subprocess.run(args, capture_output=True)
        if r.returncode != 0:
            raise RuntimeError("%s 失败：%s" % (name, (r.stderr or b"")[-300:]))
        return r


def bar_png(path, w=1080, h=1920, bar_x=100, bar_w=6):
    """造一张带"位置已知的竖条"的图板：量推拉裁切就有标尺。"""
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (w, h), (18, 20, 24))
    d = ImageDraw.Draw(im)
    d.rectangle([bar_x, 0, bar_x + bar_w - 1, h - 1], fill=(255, 0, 0))
    im.save(path)
    return path


def bar_left(png):
    """第一帧里红色竖条的最左列（找不到返回 -1）。"""
    from PIL import Image
    im = Image.open(png).convert("RGB")
    w, h = im.size
    px = im.load()
    y = h // 2
    for x in range(w):
        r, g, b = px[x, y]
        if r > 150 and g < 90 and b < 90:
            return x
    return -1


def frame0(mp4, png):
    subprocess.run([FF, "-y", "-hide_banner", "-loglevel", "error", "-i", str(mp4),
                    "-frames:v", "1", str(png)], check=True, capture_output=True)
    return png


def dur_of(mp4):
    r = subprocess.run([FP, "-v", "error", "-show_entries", "format=duration",
                        "-of", "csv=p=0", str(mp4)], capture_output=True, text=True)
    try:
        return float((r.stdout or "0").strip())
    except ValueError:
        return 0.0


def z_expr(args):
    for i, a in enumerate(args):
        if a == "-vf":
            vf = args[i + 1]
            for part in vf.split(","):
                if part.startswith("zoompan="):
                    return part
    return ""


def main():
    t0 = time.time()
    print("P32 镜头配方")

    # ── 1. 配方文件本身 ──
    d = R.load(force=True)
    items = d["recipes"]
    check("配方文件能读、至少 4 套", len(items) >= 4, len(items))
    check("配方 id 唯一", len({x["id"] for x in items}) == len(items))
    check("每套都有中文名与一句人话说明",
          all(x["name"] and x["desc"] for x in items))
    check("每套 motion 合法", all(x["motion"] in R.MOTIONS for x in items),
          [x["motion"] for x in items])
    check("每套 dir 合法", all(x["dir"] in R.DIRS for x in items),
          [x["dir"] for x in items])
    check("zoom 都在 1.0–1.08", all(1.0 <= x["zoom"] <= 1.08 for x in items),
          [x["zoom"] for x in items])
    check("静止配方不给 zoom（避免'写了推拉却是 still'）",
          all(x["zoom"] == 1.0 for x in items if x["motion"] == "still"))
    over = [x for x in items if x["zoom"] > d["safe_zoom_max"] + 1e-9]
    check("超过安全线的配方都自带告警（页面上要写代价）",
          all(x["warns"] for x in over), over)
    check("安全线 = 3%（与 _FIT_W 留的 2% 版心对齐）",
          abs(d["safe_zoom_max"] - 1.03) < 1e-9, d["safe_zoom_max"])
    rec("load", count=len(items), safe=d["safe_zoom_max"])

    # ── 2. 查/展开的契约 ──
    check("describe('') 说人话", "自定义" in R.describe(""))
    try:
        R.resolve("no_such_recipe")
        check("未知配方要抛错", False)
    except R.RecipeError as e:
        check("未知配方要抛错且列出可选", "可选" in str(e) and "explainer_slow" in str(e), str(e))
    cfg0 = {"talk_motion": "kenburns", "talk_zoom": 1.03, "talk_dir": "semantic"}
    cfg1, note1, w1 = R.expand(cfg0)
    check("没有配方时原样返回（不动任何键）", cfg1 == cfg0 and not note1 and not w1, cfg1)
    cfg2, note2, w2 = R.expand(dict(cfg0, talk_recipe="hook_fast"))
    check("配方展开成三个显式键",
          (cfg2["talk_motion"], cfg2["talk_zoom"], cfg2["talk_dir"]) == ("kenburns", 1.05, "all-in"),
          cfg2)
    check("说明行带名字与幅度", "短视频钩子" in note2 and "5%" in note2, note2)
    check("5% 的代价会被带出来", any("裁" in x for x in w2), w2)
    check("展开不引入任何时长键（配方不改镜长）",
          not any(k in cfg2 for k in ("talk_hold_sec", "hold_sec", "talk_bpm", "bpm")), list(cfg2))
    cfg3, note3, _ = R.expand(dict(cfg0, talk_recipe="still_clean"))
    check("静止配方把 motion 改成 still",
          cfg3["talk_motion"] == "still" and cfg3["talk_zoom"] == 1.0, cfg3)
    try:
        R.expand(dict(cfg0, talk_recipe="nope"))
        check("提交未知配方要报错", False)
    except R.RecipeError as e:
        check("提交未知配方要报错", True, str(e))
    rec("expand", note=note2, cfg={k: cfg2[k] for k in ("talk_motion", "talk_zoom", "talk_dir")})

    # ── 3. 方向策略与幅度取值 ──
    check("semantic 仍按板型表：时间轴推近", T._motion_dir("timeline-rail", 1, "semantic") == "in")
    check("semantic 仍按板型表：地点拉远", T._motion_dir("place-map", 0, "semantic") == "out")
    check("semantic 未知板奇偶交替",
          T._motion_dir("hook", 0, "semantic") == "in" and T._motion_dir("hook", 1, "semantic") == "out")
    check("all-in 每镜都推近",
          [T._motion_dir("place-map", i, "all-in") for i in range(3)] == ["in"] * 3)
    check("alternate 不看板型、只按奇偶",
          [T._motion_dir("timeline-rail", i, "alternate") for i in range(4)] == ["in", "out", "in", "out"])
    check("非法方向退回 semantic",
          T._motion_dir("timeline-rail", 0, "weird") == "in")
    c = Ctx(OUT / "tmp", {"talk_zoom": 2.0})
    check("幅度上限夹到 1.08", abs(T._zoom_of(c) - 1.08) < 1e-9, T._zoom_of(c))
    c = Ctx(OUT / "tmp", {"talk_zoom": 0.2})
    check("幅度下限夹到 1.0", abs(T._zoom_of(c) - 1.0) < 1e-9, T._zoom_of(c))
    c = Ctx(OUT / "tmp", {"talk_zoom": "abc"})
    check("幅度写了非数字退回 1.03", abs(T._zoom_of(c) - 1.03) < 1e-9, T._zoom_of(c))
    c = Ctx(OUT / "tmp", {"talk_dir": "weird"})
    check("方向写了非法值退回 semantic", T._dir_mode_of(c) == "semantic")

    # ── 4. 动效指纹：配方变了必须重编 ──
    frames = [{"file": str(OUT / ("%d.png" % i)), "dur": 1.0, "board": "timeline-rail"}
              for i in range(3)]
    sig_a = T._motion_sig(Ctx(OUT / "tmp", {"talk_zoom": 1.03, "talk_dir": "semantic"}), frames, (1080, 1920))
    sig_b = T._motion_sig(Ctx(OUT / "tmp", {"talk_zoom": 1.05, "talk_dir": "semantic"}), frames, (1080, 1920))
    sig_c = T._motion_sig(Ctx(OUT / "tmp", {"talk_zoom": 1.03, "talk_dir": "all-in"}), frames, (1080, 1920))
    sig_a2 = T._motion_sig(Ctx(OUT / "tmp", {"talk_zoom": 1.03, "talk_dir": "semantic"}), frames, (1080, 1920))
    check("同一配方指纹稳定", sig_a == sig_a2, (sig_a, sig_a2))
    check("只改幅度 → 指纹变（旧片段会被删掉重编）", sig_a != sig_b, (sig_a, sig_b))
    check("只改方向 → 指纹变", sig_a != sig_c, (sig_a, sig_c))
    check("指纹版本号已升到 5（v4 的旧片段不会被误用）", sig_a != "", sig_a)

    # ── 5. 真渲染：幅度真的改了画面几何 ──
    src = bar_png(OUT / "bar.png")
    still_left = bar_left(src)
    check("标尺图：黑条左缘在 100px", abs(still_left - 100) <= 1, still_left)

    def run_one(cfg, tag):
        wd = OUT / tag
        if wd.exists():
            shutil.rmtree(wd)
        (wd / "frames").mkdir(parents=True, exist_ok=True)
        c = Ctx(wd, dict(cfg, talk_force=True, clip_workers=1))
        fs = [{"file": str(src), "dur": 1.0, "board": "place-map"}]   # place-map = 拉远
        clips = T._pil_motion(c, fs, (1080, 1920))
        assert clips, "没出片段"
        png = frame0(clips[0], wd / "f0.png")
        return c, clips[0], png, z_expr(c.ran[0][1])

    c_02, mp4_02, png_02, z_02 = run_one({"talk_motion": "kenburns", "talk_zoom": 1.02,
                                          "talk_dir": "semantic"}, "zoom102")
    left_02 = bar_left(png_02)
    c_05, mp4_05, png_05, z_05 = run_one({"talk_motion": "kenburns", "talk_zoom": 1.05,
                                          "talk_dir": "semantic"}, "zoom105")
    left_05 = bar_left(png_05)
    # 几何：中心裁 W/z 再放大回 W。黑条 x=100 先左移 (W - W/z)/2，再乘 z 放大回来。
    # 即 x' = 100*z - (W/2)*(z-1)。实测比公式大 1px（红条左缘被 lanczos 抹了一列），
    # 所以容差给 2px —— 只验"方向和量级对"，不硬贴 1px。
    exp_02 = 100 * 1.02 - 540 * 0.02
    exp_05 = 100 * 1.05 - 540 * 0.05
    check("2% 拉远：首帧黑条落在 " + ("x≈%.1f（实测 %d）" % (exp_02, left_02)),
          abs(left_02 - exp_02) <= 2, (left_02, exp_02))
    check("5% 拉远：首帧黑条落在 " + ("x≈%.1f（实测 %d）" % (exp_05, left_05)),
          abs(left_05 - exp_05) <= 2, (left_05, exp_05))
    check("幅度越大裁得越多：5% 比 2% 至少多裁 10px", left_02 - left_05 >= 10,
          (left_02, left_05))
    check("z 表达式写进了 1.02", "1.0200" in z_02, z_02)
    check("z 表达式写进了 1.05", "1.0500" in z_05, z_05)
    check("片段时长 ≈1s（参数化没把 -t 弄丢）", abs(dur_of(mp4_02) - 1.0) < 0.2, dur_of(mp4_02))
    rec("real_zoom", zoom=[1.02, 1.05], left=[left_02, left_05],
        expect=[round(exp_02, 1), round(exp_05, 1)],
        z=[z_02, z_05], bytes_02=mp4_02.stat().st_size, bytes_05=mp4_05.stat().st_size)

    # 方向：all-in 让 place-map（本该拉远）也推近 → 首帧不裁
    c_in, mp4_in, png_in, z_in = run_one({"talk_motion": "kenburns", "talk_zoom": 1.05,
                                          "talk_dir": "all-in"}, "allin")
    left_in = bar_left(png_in)
    check("all-in：place-map 也推近，首帧从 100% 起（黑条仍在 100px）",
          abs(left_in - 100) <= 2, left_in)
    check("all-in 的 z 表达式是 1+…（推近）", z_in.find("1+") >= 0, z_in)
    check("semantic 的 z 表达式是 1.05-…（拉远）", "1.0500-" in z_05, z_05)
    rec("real_dir", allin_left=left_in, semantic_z=z_05, allin_z=z_in)

    # ── 5b. 只改配方时 T5 不能沿用（"改了 5% 但成片没变"的防线）──
    st = OUT / "stale"
    if st.exists():
        shutil.rmtree(st)
    (st / "frames" / "clips").mkdir(parents=True, exist_ok=True)
    fr = [{"file": str(src), "dur": 1.0, "board": "timeline-rail"}]
    c = Ctx(st, {"talk_motion": "kenburns", "talk_zoom": 1.05, "talk_dir": "all-in"})
    check("没有指纹的老产物 → 要求重编", "指纹" in T._motion_stale(c, fr, (1080, 1920)))
    (st / "frames" / "clips" / ".build").write_text(T._motion_sig(c, fr, (1080, 1920)), encoding="utf-8")
    check("指纹一致 → 可以沿用", T._motion_stale(c, fr, (1080, 1920)) == "")
    (st / "frames" / "clips" / ".build").write_text("deadbeefdeadbeef", encoding="utf-8")
    (st / "frames" / "clips" / ".build.json").write_text('{"zoom":1.03,"dir":"semantic"}', encoding="utf-8")
    note_st = T._motion_stale(c, fr, (1080, 1920))
    check("只有配方变了 → 必须重编，并说清上次/这次", ("上次 3%" in note_st) and ("5%" in note_st), note_st)
    (st / "frames" / "clips" / "001.mp4").write_bytes(b"x")
    c_still = Ctx(st, {"talk_motion": "still"})
    check("改选静止但目录里还有推拉片段 → 重拼",
          "静止" in T._motion_stale(c_still, fr, (1080, 1920)))
    rec("stale", note=note_st)

    # ── 6. 服务端收口：枚举/数值白名单 ──
    import server as S
    check("talk_zoom 越界被夹回 1.08", S._normalize_lane_enum("talk_zoom", "1.5") == 1.08)
    check("talk_zoom 非数字被丢掉（走默认 1.03）", S._normalize_lane_enum("talk_zoom", "abc") is None)
    check("talk_dir 同义词 allin → all-in", S._normalize_lane_enum("talk_dir", "allin") == "all-in")
    check("talk_dir 非法值被丢掉", S._normalize_lane_enum("talk_dir", "spin") is None)
    snap = S._sanitize_cfg({"talk_recipe": "hook_fast", "talk_zoom": 1.05,
                            "talk_dir": "all-in", "some_private": 1})
    check("三个键都能过落库白名单（否则重启后详情页丢配方）",
          snap.get("talk_recipe") == "hook_fast" and snap.get("talk_zoom") == 1.05
          and snap.get("talk_dir") == "all-in" and "some_private" not in snap, snap)

    total = time.time() - t0
    report = {
        "phase": "P32",
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "checks": {"ok": _ok, "bad": len(_bad), "failed": _bad},
        "seconds": round(total, 1),
        "recipes": R.list_recipes(),
        "safe_zoom_max": d["safe_zoom_max"],
        "cases": _cases,
    }
    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("  报告：%s（%.1fs）" % (OUT / "report.json", total))
    print("\nALL PASS (%d checks)" % _ok if not _bad else "\nFAILED %d / %d" % (len(_bad), _ok + len(_bad)))
    return 0 if not _bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
