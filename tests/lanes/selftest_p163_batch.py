# -*- coding: utf-8 -*-
"""P163 单测：三件「一直没启动」的事各落地一次，加两条皮肤收尾。

用户这一批的原话：数字人形象库卡在口型门禁、上百套模板要内容模型支撑、Three.js 只议过片头三秒。
所以这份单测量的是「有没有真的做出来」，不是「有没有写代码」：
1. 形象库：六套定义齐全 + 声明非真人 + 嘴真的动（嘴高序列不是常量）；
2. 口型：与音频原始包络相关 ≥ 0.6，且换一段不相干音频后明显掉下来（判别性，不是自证）；
3. 模板：校验 0 问题 + 套数是乘出来的（216）+ 骨架引用的画板在 manifest 里都存在；
4. Three：第三方库排在内核之前内联 + 图板真的注册 + 动画只吃时间入参；
5. 皮肤：八套对比度无硬性不达标 + 语义条跟着皮肤走（不再有写死琥珀/红）；
6. 入口：创作库页面/路由/两处导航都在，版本号已升（不然老缓存盖住新皮肤）。
"""
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "scripts", ROOT / "webapp", ROOT / "webapp" / "lanes"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

OK = [0, 0]
ST = ROOT / "webapp" / "static"

from _fixtures import need  # noqa: E402  P192：缺历史产物夹具就 SKIP，不当失败
need("output/_tests/persona-gate-demo/in.wav", why='p163 拿门禁实验音频')


def ok(name, cond, why=""):
    if cond:
        OK[0] += 1
        print("  ok    %s" % name)
    else:
        OK[1] += 1
        print("  FAIL  %s%s" % (name, ("  " + str(why)) if why else ""))
    return bool(cond)


def eq(name, got, want):
    return ok(name, got == want, "got=%r want=%r" % (got, want))


# ── 1. 形象库定义 ───────────────────────────────────────────────────────
print("[1] 形象库定义")
import persona_lib as PL  # noqa: E402

eq("内置六套形象", len(PL.PERSONAS), 6)
ids = [p["id"] for p in PL.PERSONAS]
eq("id 不重复", len(set(ids)), 6)
need = {"id", "name", "face", "hair", "glasses", "skin", "hair_color", "coat", "accent", "note"}
ok("每套字段齐全（少一个就渲不出来）",
   all(need <= set(p) for p in PL.PERSONAS),
   [p["id"] for p in PL.PERSONAS if not need <= set(p)])
ok("脸型只用允许的三种", {p["face"] for p in PL.PERSONAS} <= {"round", "oval", "square"})
ok("发型只用允许的四种", {p["hair"] for p in PL.PERSONAS} <= {"short", "long", "cap", "bun"})
lib = PL.library()
ok("库清单带「非真人」这句声明", "非真人" in lib["note"], lib["note"])
frame_src = (ROOT / "webapp" / "lanes" / "persona_lib.py").read_text(encoding="utf-8")
ok("画面上写了非真人角标（不是只在文档里说）", "非真人" in frame_src)
ok("明确不做换脸（源码里写明不带真人照片）", "不换脸" in frame_src)

# ── 2. 口型：真的动、且跟声音对得上 ─────────────────────────────────────
print("[2] 口型同步（真渲一条短的）")
AUD = ROOT / "output" / "_tests" / "persona-gate-demo" / "in.wav"
FFPROBE = shutil.which("ffprobe") or str(
    ROOT.parent / "OpenMontage" / "tools" / "ffmpeg" / "ffprobe.exe")
if AUD.is_file():
    env, meta = PL.envelope(AUD, fps=30, total=1.2)
    eq("1.2 秒按 30fps 出 36 个开度", len(env), 36)
    ok("开度全是 0..1 之间", all(0.0 <= v <= 1.0 for v in env), (min(env), max(env)))
    ok("开度不是常量（旧门禁失败就是这里不动）", max(env) - min(env) > 0.25,
       round(max(env) - min(env), 3))
    r = PL._pearson(env, meta["raw"])
    ok("与音频原始包络相关 ≥ 0.6", r >= 0.6, round(r, 3))
    other = ROOT / "output" / "_voice_try" / "chain_b594657e67.wav"
    if other.is_file():
        o, _ = PL.envelope(other, fps=30, total=1.2)
        r2 = PL._pearson(env, o)
        ok("换一段不相干的音频后相关明显掉下来（判别性检验）", r2 < r - 0.2,
           "self=%.3f other=%.3f" % (r, r2))
    tmp = Path(tempfile.mkdtemp(prefix="p163t_"))
    try:
        out = tmp / "c.mp4"
        got = PL.render_clip("archivist", AUD, out, size=(360, 640), fps=10,
                             tail_pause=0.3)
        ok("真渲出 mp4（>5KB）", out.is_file() and out.stat().st_size > 5000,
           out.stat().st_size if out.is_file() else 0)
        eq("帧数 = 时长 × fps", got["frames"], int(round(got["seconds"] * 10)))
        ok("嘴的开合幅度够大（≥0.25）", got["mouth_range"] >= 0.25, got["mouth_range"])
        if Path(FFPROBE).is_file():
            txt = subprocess.run([FFPROBE, "-v", "error", "-show_entries",
                                  "stream=codec_type", "-of", "default=nw=1", str(out)],
                                 capture_output=True, text=True).stdout
            ok("成片带画面流", "codec_type=video" in txt, txt[:80])
            ok("成片带音轨（不是静音哑片）", "codec_type=audio" in txt, txt[:80])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
else:
    ok("（缺门禁实验那段音频，口型那几条跳过）", False, str(AUD))

# ── 3. 模板模型 ─────────────────────────────────────────────────────────
print("[3] 模板模型")
import templates_model as TM  # noqa: E402

eq("校验零问题", TM.validate(), [])
eq("套数是乘出来的：12×6×3", TM.combos(), 12 * 6 * 3)
have = TM.board_ids()
bad_ref = [(s["id"], b[0]) for s in TM.SKELETONS for b in s["beats"] if b[0] not in have]
eq("骨架引用的画板全部真实存在", bad_ref, [])
ok("每条骨架权重和≈1",
   all(abs(sum(b[2] for b in s["beats"]) - 1.0) <= 0.02 for s in TM.SKELETONS),
   [(s["id"], round(sum(b[2] for b in s["beats"]), 3)) for s in TM.SKELETONS][:3])
families = {s["family"] for s in TM.SKELETONS}
ok("骨架分成了多个家族（不是同一套换名字）", len(families) >= 3, sorted(families))
textures = {v["texture"] for v in TM.VISUALS}
ok("视觉包纹样不止一种", len(textures) >= 4, sorted(textures))
plan, meta = TM.build("dossier", "paper-ink", "slow",
                      "第一句在这里。第二句补充细节。第三句给出反转。第四句收住。第五句落点。")
eq("五镜骨架出的镜头数", len(plan["shots"]), 5)
ok("镜头首尾相接（out 等于下一镜的 in）",
   all(abs(plan["shots"][i]["out"] - plan["shots"][i + 1]["in"]) < 1e-6
       for i in range(len(plan["shots"]) - 1)))
ok("每镜时长落在慢叙区间 7–10 秒",
   all(7.0 <= s["dur"] <= 10.0 for s in plan["shots"]), [s["dur"] for s in plan["shots"]])
ok("生成的计划带视觉包色值（渲染端直接吃）",
   set(meta["style"]) >= {"bg", "fg", "accent", "panel", "rule"}, sorted(meta["style"]))
try:
    TM.build("nope", "cold-file", "mid", "x")
    ok("三元组不存在时要报错", False)
except KeyError:
    ok("三元组不存在时要报错", True)

# ── 4. Three.js 片头 ────────────────────────────────────────────────────
print("[4] Three 片头")
man = json.loads((ROOT / "scenes" / "manifest.json").read_text(encoding="utf-8"))
vend = [v["file"] for v in (man.get("vendor") or [])]
ok("注册表里有 three 这一份第三方库", any("three" in v for v in vend), vend)
ok("three 库文件真的在盘上（不是只写了个名字）",
   all((ROOT / "scenes" / v).is_file() for v in vend),
   [v for v in vend if not (ROOT / "scenes" / v).is_file()])
boards = {b["id"] for b in man["boards"]}
ok("片头图板已登记", "three-intro" in boards)
import talk_render_html as RH  # noqa: E402

files = [f.relative_to(ROOT / "scenes").as_posix() for f in RH.scene_files()]
ok("内联顺序：第三方库排在内核之前", files.index(vend[0]) < files.index("core.js"), files[:3])
eq("boot 永远最后", files[-1], "boot.js")
ti = (ROOT / "scenes" / "boards" / "three-intro.js").read_text(encoding="utf-8")
ok("图板真的注册进内核", 'SCENE.register("three-intro"' in ti)
ok("没有自走动画（不用 performance.now / Date.now 算进度）",
   "performance.now" not in ti and "Date.now" not in ti)
ok("WebGL 起不来时有 2D 兜底（不留黑屏）", "tiFallback" in ti and "tiEnsure" in ti)
ok("相机距离按画幅分（竖屏退远，不然环顶到画框边）", "portrait" in ti)

# ── 5. 皮肤：对比度 + 语义条 ─────────────────────────────────────────────
print("[5] 皮肤收尾")
import skin_contrast as SC  # noqa: E402

rep = SC.audit()
eq("八套皮肤都检到", len(rep["skins"]), 8)
eq("硬性不达标 0 处（4.5:1 这条线）", len(rep["bad"]), 0)
eq("提示级也不留（自设的 6.0 舒适线）", len(rep["warn"]), 0)
lanes = (ST / "lanes.html").read_text(encoding="utf-8")
eq("列表里的固定琥珀/红全部清掉", lanes.count("rgba(226,"), 0)
ok("语义条改用语义色的半透明版（color-mix 至少 8 处）",
   lanes.count("color-mix(in srgb,var(--bad)") + lanes.count("color-mix(in srgb,var(--warn)") >= 8,
   lanes.count("color-mix(in srgb,"))
eq("皮肤样式引用已升版本（老缓存会盖住新颜色）", lanes.count("?v=163"), 2)

# ── 6. 入口 ─────────────────────────────────────────────────────────────
print("[6] 创作库入口")
srv = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
for path in ("/lanes/studio", "/api/lanes/persona", "/api/lanes/persona/thumb",
             "/api/lanes/templates", "/api/lanes/templates/plan"):
    ok("路由已注册 %s" % path, ("'%s'" % path) in srv)
ok("生成试片走 POST 表（写盘不该是 GET）", "'/api/lanes/persona/clip'" in srv)
ok("mixin 已注入", "Studio_Mixin" in srv)
site = (ST / "index.html").read_text(encoding="utf-8")
ok("主站侧栏有创作库入口", "/lanes/studio" in site)
ok("支路顶栏有创作库入口", "/lanes/studio" in lanes)
studio_html = (ST / "lanes_studio.html").read_text(encoding="utf-8")
ok("创作库页引了共享皮肤（两页同一套定义）", "skin.css?v=163" in studio_html)
ok("创作库页引了皮肤切换脚本", "skin.js?v=163" in studio_html)
ui = ROOT / "docs" / "P163" / "ui-p163-studio.json"
if ui.is_file():
    d = json.loads(ui.read_text(encoding="utf-8"))
    eq("真机：六张形象卡", d.get("personaCards"), 6)
    eq("真机：六张缩略图都加载出真尺寸", d.get("thumbsLoaded"), 6)
    eq("真机：套数显示 216", d.get("combos"), "216")
    eq("真机：骨架 12 / 视觉 6 / 节奏 3",
       [d.get("skeletonRows"), d.get("visualRows"), d.get("paceRows")], [12, 6, 3])
    ok("真机：镜头表已按选择画出来（≥3 行）", (d.get("planRows") or 0) >= 3, d.get("planRows"))
    eq("真机：控制台零错误", len(d.get("consoleErrors") or []), 0)
    ok("真机：试片真的播起来（readyState≥1 且有长度）",
       (d.get("clipInfo") or {}).get("readyState", 0) >= 1
       and (d.get("clipInfo") or {}).get("duration", 0) > 1, d.get("clipInfo"))
    ok("真机：视频嘴部区域两帧有差（不是一张静图）",
       (d.get("frameDiff") or 0) > 1.0, d.get("frameDiff"))
    ok("真机：生成耗时与按钮承诺同量级（<60s）",
       (d.get("clipMs") or 99999) < 60000, d.get("clipMs"))
else:
    ok("（缺 docs/P163/ui-p163-studio.json，真机那几条跳过）", False, str(ui))

print("\n汇总：%d 项通过，%d 项失败" % (OK[0], OK[1]))
sys.exit(0 if OK[1] == 0 else 1)
