# -*- coding: utf-8 -*-
"""P89 单测：codev（代码视频）支路第一阶段 —— C1 剪辑表 → C2 场景 → C4 逐帧 → C6 合成。

这一批的自证分六块，每块对着一个"不测就一定会翻车"的地方：

1. **认表要严、拒表要说清**：非 JSON、缺 shots、未知类型、越界时长、总长越界，
   都要在 C1 就整表拒收，并把每一条问题带回去。半截开跑比拒收更贵。
2. **轴要能对齐帧**：t0/t1 首尾相接、总时长按帧回round。差半帧，ffmpeg 最后一帧
   就凑不满，成片比账短。
3. **归一化只有一份口径**：bars 的 v 夹到 0–1、line 的 points 归一到 0–1 且 raw 原值留档、
   长文本按字数截并加省略号。渲染器不许自己做第二套。
4. **画面不是幻灯片**：codev.js 里光斑按 t 漂、颗粒按帧错位，任何"整帧像素全等"
   的可能都得先堵掉 —— 否则静帧复用会把成片冻住（v1 实测 756 帧里 500 帧是复制）。
5. **版心居中**：每镜先算块高再 vAnchor 到安全区中间，不许回退成"贴 0.24H 往下写"。
6. **三本账通到底**：edit.json（表）/ frames.json（帧）/ codev_report.json（成片），
   列表摘要、详情、交付自检三处都要读到它们。

跑法：python tests/lanes/selftest_p89_batch.py
（真渲那一块需要 playwright 可解析；找不到就跳过并打印原因，不伪装成通过。）
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in (str(ROOT / "scripts"), str(ROOT / "webapp")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.environ.setdefault("LANES_ROOT", str(ROOT))
# 逐帧器要 require('playwright')：测试环境常常没带 NODE_PATH，这里按项目约定补一下
_NM = ROOT.parent / "VoiceStudio" / "node_modules"
if _NM.is_dir():
    os.environ.setdefault("NODE_PATH", str(_NM))

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    (PASS if cond else FAIL).append(name + ("" if cond else " | " + str(detail)))


def eq(name, got, want):
    ok(name, got == want, "got=%r want=%r" % (got, want))


import codev_plan as cp
import codev_render as cr
from _src import src_norm, src_of, src_path    # noqa: E402  P189：handlers_jobs 已拆子包；P191 拆包后读碎片拼接

TMP = Path(tempfile.mkdtemp(prefix="p89_"))

SHEET = {
    "title": "探针表",
    "shots": [
        {"type": "title", "dur": 3.2, "kicker": "题头", "title": "第九层", "sub": "副题"},
        {"type": "kpi", "dur": 4.4, "label": "份数", "num": 417, "unit": "份", "cap": "副题"},
        {"type": "bars", "dur": 4.8, "title": "三种", "items": [{"k": "原声", "v": 0.98},
                                                          {"k": "克隆", "v": 0.12}]},
        {"type": "line", "dur": 5.0, "title": "走势", "points": [12, 18, 41, 52],
         "labels": ["一", "二", "三", "四"]},
        {"type": "steps", "dur": 4.2, "title": "四道手", "items": ["登记", "分离", "比对", "出意见"]},
        {"type": "quote", "dur": 3.6, "text": "录音不会撒谎。", "by": "林砚"},
    ],
}


def _sheet(mut=None):
    d = json.loads(json.dumps(SHEET))
    if mut:
        mut(d)
    return d


def _rej(raw, why):
    """整表拒收：返回的问题里要能看见 why。"""
    try:
        cp.build(raw)
        ok("拒收：" + why, False, "居然没抛 EditError")
    except cp.EditError as e:
        ok("拒收：" + why, any(why in p for p in e.problems), e.problems[:3])


try:
    # ── 1. 认表：只收 JSON，拒就要说清 ──────────────────────────────────
    _, probs = cp.parse("第一镜：标题「第九层」，三秒。")
    ok("中文 DSL 被明确拒掉", bool(probs) and "JSON" in probs[0], probs)
    _, probs = cp.parse("")
    eq("空表拒收", probs[:1], ["剪辑表是空的"])
    _rej(json.dumps({"title": "没镜头"}), "缺 shots")
    _rej(json.dumps({"shots": [{"type": "pie", "dur": 4}]}), "不认识")
    _rej(json.dumps({"shots": [{"type": "title", "dur": 4}]}), "缺字段")
    # 单镜越界 / 总长越界 / 镜数超限：都是整表拒，不"跳过坏的那条继续跑"
    _rej(json.dumps({"shots": [{"type": "title", "dur": 0.4, "title": "太短"}]}), "越界")
    _rej(json.dumps({"shots": [{"type": "title", "dur": 13, "title": "太长"}]}), "越界")
    _rej(json.dumps({"shots": [{"type": "title", "dur": 3, "title": "短总长"}]}), "总时长")
    many = {"shots": [{"type": "title", "dur": 3, "title": "x"}] * 31}
    _rej(json.dumps(many), "超过上限")
    _rej(json.dumps({"shots": [{"type": "bars", "dur": 4, "items": [{"k": "只有一条", "v": 0.5}]}]}),
         "2–8")
    _rej(json.dumps({"shots": [{"type": "line", "dur": 4, "points": [1]}]}), "2–12")

    # ── 2. 排轴：首尾相接 + 总长对齐帧 ──────────────────────────────────
    edit = cp.build(json.dumps(_sheet()), ar="9:16", fps=30, style="signal")
    eq("镜数", len(edit["shots"]), 6)
    eq("第一镜从 0 起", edit["shots"][0]["t0"], 0.0)
    cont = all(abs(edit["shots"][i]["t1"] - edit["shots"][i + 1]["t0"]) < 1e-6
               for i in range(len(edit["shots"]) - 1))
    ok("镜与镜首尾相接（不许留缝/重叠）", cont)
    eq("总时长 = 末镜 t1", edit["total_sec"], edit["shots"][-1]["t1"])
    eq("帧数 = round(总时长×fps)", edit["frames"], int(round(edit["total_sec"] * 30)))
    eq("总时长按帧回 round", edit["total_sec"], round(edit["frames"] / 30.0, 4))
    eq("9:16 尺寸", (edit["w"], edit["h"]), (1080, 1920))
    eq("16:9 尺寸", cp.norm_size("16:9"), (1920, 1080))
    eq("未知画幅退回 9:16", cp.norm_size("4:3"), (1080, 1920))
    eq("越界 fps 退回 30", cp.build(json.dumps(_sheet()), fps=300)["fps"], 30)
    eq("预览档 12fps 认", cp.build(json.dumps(_sheet()), fps=12)["fps"], 12)
    eq("未知风格退回 signal", cp.build(json.dumps(_sheet()), style="nope")["style"], "signal")
    eq("archive 认得", cp.build(json.dumps(_sheet()), style="archive")["style"], "archive")
    ok("dur 省略时按类型给默认",
       cp.build(json.dumps({"shots": [{"type": "title", "title": "a"},
                                      {"type": "kpi", "num": 1},
                                      {"type": "bars", "items": [{"k": "a", "v": 1},
                                                                 {"k": "b", "v": 0.5}]},
                                      {"type": "line", "points": [1, 2]}]}))["shots"][0]["dur"] == 3.0)

    # ── 3. 归一化只有一份口径 ───────────────────────────────────────────
    bars = [s for s in edit["shots"] if s["type"] == "bars"][0]
    ok("bars 的 v 保留 0–1", all(0 <= it["v"] <= 1 for it in bars["items"]), bars["items"])
    # P100 起：柱子越界不再"夹到 1"，而是当场拒绝——夹断会让落盘内容和上一轮
    # 一字不差，渲出来一帧没变，账上却写着"改了"。
    try:
        cp.build(json.dumps({"shots": [
            {"type": "bars", "dur": 12, "items": [{"k": "a", "v": 3.0}, {"k": "b", "v": 0.2}]},
            {"type": "title", "dur": 3, "title": "凑总长"}]}))
        ok("bars 的 v>1 被拒（不再静默夹到 1）", False, "没抛")
    except cp.EditError as e:
        ok("bars 的 v>1 被拒（不再静默夹到 1）",
           any("0–1" in x for x in e.problems), str(e.problems))
    ln = [s for s in edit["shots"] if s["type"] == "line"][0]
    eq("line 归一到 0–1（最小值是 0）", min(ln["points"]), 0.0)
    eq("line 归一到 0–1（最大值是 1）", max(ln["points"]), 1.0)
    eq("line 的原值留档", ln["raw"], [12.0, 18.0, 41.0, 52.0])
    long = cp.build(json.dumps({"shots": [
        {"type": "title", "dur": 3, "title": "标" * 40, "kicker": "头" * 30,
         "sub": "副" * 60},
        {"type": "quote", "dur": 3, "text": "引" * 90, "by": "署" * 30},
        {"type": "steps", "dur": 3, "items": ["一" * 30, "二" * 30]},
        {"type": "kpi", "dur": 3, "num": 5, "cap": "注" * 80},
        {"type": "line", "dur": 3, "points": [1, 2], "labels": ["标签" * 10, "b"]}]}))
    t0 = long["shots"][0]
    ok("title 截到 26 字", len(t0["title"]) == 26 and t0["title"].endswith("…"), t0["title"])
    ok("kicker 截到 22 字", len(t0["kicker"]) == 22 and t0["kicker"].endswith("…"))
    ok("sub 截到 42 字", len(t0["sub"]) == 42 and t0["sub"].endswith("…"))
    ok("quote 截到 60 字", len(long["shots"][1]["text"]) == 60)
    ok("steps 每条截到 16 字", len(long["shots"][2]["items"][0]) == 16)
    ok("kpi 的 cap 截到 48 字（P89 起从 34 放宽，渲染端能排三行）",
       len(long["shots"][3]["cap"]) == 48)
    ok("line 的轴标签截到 8 字", len(long["shots"][4]["labels"][0]) == 8)
    est = cp.estimate(edit)
    ok("预估带帧数与口径", est["frames"] == edit["frames"] and "帧" in est["est_text"],
       est.get("est_text"))
    ok("竖屏按 80ms/帧估", est["est_sec"] >= int(edit["frames"] * 0.08))

    # ── 4. 画面不是幻灯片：底必须每帧都在动 ─────────────────────────────
    js = (ROOT / "scenes" / "codev.js").read_text(encoding="utf-8")
    ok("没有 Math.random（同 t 必须同图）", "Math.random" not in js)
    ok("光斑按 t 漂移", "Math.sin(t * 0.37)" in js and "drawImage(glowCv, dx, dy" in js)
    ok("颗粒按帧错位", "const gi = Math.round(t * FPS)" in js and "g.translate(ox, oy)" in js)
    ok("进度条画在画面里", "bw * p" in js and "D.total_sec" in js)
    ok("HUD 会写第几镜 / 共几镜", "CODEV · " in js and "shots.length" in js)

    # ── 5. 版心居中：块高算完再 vAnchor ─────────────────────────────────
    ok("有 vAnchor 且按块高居中", "function vAnchor(blockH)" in js and "CY - blockH / 2" in js)
    ok("六种镜头都走 vAnchor", js.count("vAnchor(") >= 7, js.count("vAnchor("))
    ok("题头不再画在 HUD 那一行", "g.fillText(k, M, M)" not in js)
    ok("超行用省略号收尾", "function fitLines" in js and "last + '…'" in js)

    # ── 6. C2 场景：自包含，不引外网 ────────────────────────────────────
    out = TMP / "run1"
    html = cr.build_html(edit, out)
    src = html.read_text(encoding="utf-8")
    ok("scene.html 落了盘", html.is_file() and html.stat().st_size > 20000, html.stat().st_size)
    ok("内联了 window.D", "window.D" in src and "\"shots\"" in src)
    ok("内联了 codev.js", "function drawAt" in src)
    ok("没有外链（自包含）", "http://" not in src and "https://" not in src
       and "src=\"./" not in src and "src='./" not in src)
    ok("页面带尺寸", "width:1080px" in src or "1080" in src)

    # ── 7. C4 真渲一小段（需要 playwright；没有就明说跳过）──────────────
    probe = subprocess.run(["node", "-e", "require.resolve('playwright')"],
                           capture_output=True, text=True,
                           env=dict(os.environ))
    if probe.returncode == 0:
        small = cp.build(json.dumps({"shots": [
            {"type": "title", "dur": 5, "title": "短表", "kicker": "k", "sub": "s"},
            {"type": "bars", "dur": 5, "title": "t", "items": [{"k": "a", "v": 0.9},
                                                              {"k": "b", "v": 0.3}]},
            {"type": "quote", "dur": 5, "text": "一句话。", "by": "署"},
        ]}), ar="9:16", fps=12, style="signal")
        fdir = TMP / "run2" / "frames"
        ext, static, log = cr.render(small, fdir, reuse=True, max_copy=6, shot="jpg")
        eq("真渲出的是 jpg", ext, "jpg")
        doc = cr.write_ledgers(small, fdir, static, ext, 1, True, 6)
        eq("盘上帧数 = 账上帧数", doc["frames"], doc["expect"])
        eq("帧数 = 15s×12fps", doc["frames"], 180)
        eq("hud_bar 记 true", doc["hud_bar"], True)
        eq("尺寸进账", tuple(doc["size"]), (1080, 1920))
        ok("真渲帧数 > 0", int((doc.get("codev") or {}).get("static", {}).get("rendered") or 0) > 0)
        # v2 的核心断言：底在动 → 复制必须是 0（v1 这里会是几百）
        eq("复制帧数 = 0（每帧都不一样）",
           int((doc.get("codev") or {}).get("static", {}).get("copied") or 0), 0)
        eq("撞上限次数 = 0",
           int((doc.get("codev") or {}).get("static", {}).get("capped") or 0), 0)
        timing = json.loads((fdir / "timing.json").read_text(encoding="utf-8"))
        ok("timing.json 有账", timing.get("frames") == doc["frames"], timing.get("frames"))
    else:
        print("  （跳过真渲：当前环境 require('playwright') 不可解析）")

    # ── 8. 支路四步 / 交付自检 / 三本账 ─────────────────────────────────
    import lanes.codev as lc
    names = [s.name for s in lc.CODEV_PIPELINE]
    # P90 补了 C3 接触表（渲后门）与 C5 配乐，四步变六步。顺序是事实决定的：
    # 接触表要用帧，所以它排 C4 之后；配乐要用 t0 与总时长，排 C6 之前。
    # P92 起多一道 C3b 确认门；P93 把门往前挪一层——先 C3s 采样表（每镜 1 帧），
    # 人点头了才 C4 渲整段。所以门现在排在采样表之后、逐帧之前。
    eq("管线八步", names, ["C1 剪辑表", "C2 场景", "C3s 采样表", "C3b 确认门",
                          "C4 逐帧", "C3 接触表", "C5 配乐", "C6 合成质检"])
    steps = []
    lc.checks_codev(steps, TMP / "run1")
    eq("缺成片时自检报 warn", steps[0]["status"], "warn")
    ok("自检说清缺什么", "codev_report.json" in steps[0]["stderr"], steps[0])
    steps = [{"name": "C1", "status": "fail"}]
    lc.checks_codev(steps, TMP / "run1")
    eq("上游已失败就不复读交付", len(steps), 1)
    steps = [{"name": "C4", "status": "cancelled"}]
    lc.checks_codev(steps, TMP / "run1")
    eq("取消不判交付完整度", steps[-1]["status"], "skip")
    (TMP / "run1" / "final").mkdir(parents=True, exist_ok=True)
    (TMP / "run1" / "final" / "E01.mp4").write_bytes(b"00")
    (TMP / "run1" / "edit.json").write_text("{}", encoding="utf-8")
    (TMP / "run1" / "frames").mkdir(parents=True, exist_ok=True)
    (TMP / "run1" / "frames" / "frames.json").write_text("{}", encoding="utf-8")
    (TMP / "run1" / "codev_report.json").write_text(json.dumps(
        {"ok": True, "info": {"shots": 6, "total_sec": 25.2}}), encoding="utf-8")
    steps = []
    lc.checks_codev(steps, TMP / "run1")
    eq("三本账齐了判 ok", steps[0]["status"], "ok")

    # ── 9. 注册 / 路由 / 白名单 / 前端接线 ──────────────────────────────
    import lanes.registry as reg
    ids = list(reg.LANES.keys())
    ok("registry 里有 codev", "codev" in ids, ids)
    cv = reg.LANES["codev"]
    # P90 加了配乐与接触表三个键；P91 又加了试片秒数与卡点强度两个；
    # P92 再加确认门与等待秒数两个；P133 加 prev 留档口径一个
    eq("codev 十四个默认键", sorted(cv["default_cfg"].keys()), sorted([
        "codev_edit", "codev_style", "codev_fps", "codev_shot",
        "codev_reuse", "codev_max_copy",
        "codev_music", "codev_music_seed", "codev_contact",
        "codev_preview", "codev_music_intensity",
        "codev_gate", "codev_gate_wait", "codev_prev_keep"]))
    eq("codev 的步骤来自自己", cv["steps"], "lanes.codev:CODEV_PIPELINE")
    import lane_scope
    ok("口径表里有 codev", "codev" in lane_scope.LANE_ORDER, lane_scope.LANE_ORDER)
    eq("口径表标签", lane_scope.LANE_LABELS.get("codev"), "代码视频")

    srv = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
    ok("路由注册了 /codev", "'^/api/job/([^/]+)/codev$', '_h_get_job_codev'" in srv)
    ok("白名单带 codev_edit", '"codev_edit"' in srv)
    ok("枚举带 codev_style", '"codev_style"' in srv and '"codev_shot"' in srv)
    import server
    keys = set(getattr(server, "_PIPELINE_CFG_KEYS", []) or [])
    ok("六个 codev 键全进白名单",
       set(["codev_edit", "codev_style", "codev_fps", "codev_shot",
            "codev_reuse", "codev_max_copy"]) <= keys, sorted(keys)[:5])
    # P92 起白名单是 132 键（P91 的 130 + codev_gate + codev_gate_wait）
    ok("白名单至少 135 键且含 P105/P110 新键", len(keys) >= 135 and "codev_probe_floor" in keys and "talk_art_max" in keys, "got=%d" % len(keys))

    hj = (src_path("handlers_jobs.py")).read_text(encoding="utf-8")
    ok("codev 允许空稿提交", "_codev_in" in hj and "lane==\"codev\"" in hj.replace(" ", ""))
    hl = src_path("handlers_lanes.py").read_text(encoding="utf-8")
    ok("列表有 codev 分支", "elif lane == \"codev\":" in hl)
    ok("摘要函数读两个小 JSON", "def _codev_summary" in hl and "frames.json" in hl)
    # 详情页的 edit 包漏 total_sec/ar/style/fps 的话，页面只能拼出「6 镜 · —s」
    # （P88 白名单漏 scene 是同一个坑），所以直接盯住那几行字面量。
    ok("详情 edit 包带 total_sec/ar/style/fps",
       '"total_sec": edit.get("total_sec")' in hl and '"ar": edit.get("ar")' in hl
       and '"style": edit.get("style")' in hl and '"fps": edit.get("fps")' in hl)

    lj = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
    ok("前端有提交入口", "async function submitCodev" in lj)
    ok("前端有详情版式", "function renderCodevDetail" in lj)
    ok("详情按 lane 分流到 /codev", "'/codev'" in lj)
    ok("列表行会写真渲/复用", "' 真渲'" in lj and "'复用 '" in lj)
    ok("刷新能落回 codev 页签", "lastLane === 'codev'" in lj)
    # 提交回执与另外三条支路共用同一句（receiptNote）。这处计数同时是"四条支路口径一致"的锚。
    eq("codev 回执也走 receiptNote", lj.count("+ receiptNote()"), 4)
    ok("样例表按钮有实现", "function fillCodevSample" in lj)
    lh = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
    ok("页面有 codevCard", 'id="codevCard"' in lh and 'id="codevEdit"' in lh)
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("=" * 60)
print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
for f in FAIL:
    print("  FAIL " + f)
print("all good" if not FAIL else "有失败项")
sys.exit(1 if FAIL else 0)

