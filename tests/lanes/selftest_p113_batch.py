# -*- coding: utf-8 -*-
"""P113 单测：进度条真在动·安全区切值·比点反查·stale 就地补算·附表行数·响度。

跑法（项目根目录为 cwd）：python tests/lanes/selftest_p113_batch.py

依赖真机成片（`output/_tests/p96/gate3_9x16/final/E01.mp4`，465 帧 1080×1920）。
它不在就只跑源码与纯函数那部分，并在开头明确报出来——不假装跑过。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接

from _fixtures import need  # noqa: E402  P192：缺历史产物夹具就 SKIP，不当失败
need("output/_tests/p96/gate3_9x16", why='p113 拿成片量条高')
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
os.environ.setdefault("LANES_ROOT", str(ROOT))

import check_talk  # noqa: E402
import codev_md  # noqa: E402
import codev_render as cr  # noqa: E402
import handlers_lanes as H  # noqa: E402

JS = src_of("static/lanes.js")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
CT = (ROOT / "scripts" / "check_talk.py").read_text(encoding="utf-8")
SCENE = (ROOT / "scenes" / "codev.js").read_text(encoding="utf-8")
CODEV = src_of("lanes/codev.py")
HL = src_path("handlers_lanes.py").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")

OUT = ROOT / "output" / "_tests" / "p96" / "gate3_9x16"
MP4 = OUT / "final" / "E01.mp4"
EDIT = json.loads((OUT / "edit.json").read_text(encoding="utf-8"))
HAS_MP4 = MP4.is_file()

OK = [0, 0]


def ok(name, cond, detail=""):
    if cond:
        OK[0] += 1
        print("  ok    %s" % name)
    else:
        OK[1] += 1
        print("  FAIL  %s  %s" % (name, detail))


def eq(name, got, want):
    ok(name, got == want, "got=%r want=%r" % (got, want))


def near(name, got, want, tol):
    try:
        cond = abs(float(got) - float(want)) <= tol
    except (TypeError, ValueError):
        cond = False
    ok(name, cond, "got=%r want=%r±%r" % (got, want, tol))


# ── 1. 条在哪：先定位再量（竖屏的条不贴底、也不从第 0 列起） ──────────────
print("\n── 1. 定位：条不贴底也不从左边起 ──")
print("  真机成片：%s" % ("在" if HAS_MP4 else "缺（后面依赖它的项会失败）"))
FB = {}
if HAS_MP4:
    FB = check_talk.find_bar(MP4, 1080, 1920, 15.5, zone=0.20)
    ok("找条成功", FB.get("ok") is True, FB)
    ok("条离底在 180–230px（底部安全区里）", 180 <= int(FB.get("off") or 0) <= 230, FB.get("off"))
    ok("条高 3–6px", 3 <= int(FB.get("bh") or 0) <= 6, FB.get("bh"))
    ok("左端在左边距上（80–110 列）", 80 <= int(FB.get("left") or 0) <= 110, FB.get("left"))
    ok("条与底色的对比够（≥12）", float(FB.get("contrast") or 0) >= check_talk.HUD_MIN_CONTRAST,
       FB.get("contrast"))
else:
    ok("找条成功（缺成片）", False, "没有 %s" % MP4.name)

# ── 2. 治本：crop 的 y 必须是偶数，否则 4px 带子整条被挪走 ───────────────
print("\n── 2. crop 的 y 取偶：差一行就整条落到背景上 ──")
if HAS_MP4:
    RAW = {}
    for d in (0, -1, 1):
        top = max(0, int(FB.get("off") or 0) + d)
        raw, err, bh = check_talk._hud_raw(MP4, 1080, 4, 30, top=top)
        ws, bg, hi, thr, left = check_talk._hud_span_widths(raw, 1080, bh) if not err else ([], 0, 0, 0, 0)
        RAW[d] = {"top": top, "contrast": hi - bg, "left": left, "bg": bg, "hi": hi,
                  "w_last": ws[-1] if ws else -1}
    ok("按定位给的偏移直接裁就能量到条（对比 ≥12）", RAW[0]["contrast"] >= 12, RAW[0])
    ok("偏移减 1 行也能量到（y 取偶把奇偶差吃掉了）", RAW[-1]["contrast"] >= 12, RAW[-1])
    eq("两处量到的左端一致（都是同一条）", len({RAW[0]["left"], RAW[-1]["left"]}), 1)
    ok("左端落在左边距上", RAW[0]["left"] >= 80, RAW[0]["left"])
    # 条只有七行高：再往上一行走就落到背景上——位置必须准，这也是为什么要取偶 + 兜底
    ok("偏移加 1 行就落到背景上（条只有七行高）", RAW[1]["contrast"] < 12, RAW[1])
    # 挪出条的范围就该看不见了：证明"条很薄，位置必须准"
    raw2, err2, bh2 = check_talk._hud_raw(MP4, 1080, 4, 30, top=max(0, int(FB.get("off") or 0) + 8))
    ws2, bg2, hi2, thr2, l2 = check_talk._hud_span_widths(raw2, 1080, bh2) if not err2 else ([], 0, 0, 0, 0)
    ok("挪出 8 行就落在背景上（对比 <12）", (hi2 - bg2) < 12, "contrast=%.1f" % (hi2 - bg2))
    ok("源码里 y 走了向上取偶", "ceil((ih-" in CT)
else:
    for _ in ("按定位给的偏移直接裁就能量到条", "偏移减 1 行也能量到", "偏移加 1 行就落到背景上",
              "偏移加 1 行也能量到"):
        ok(_ + "（缺成片）", False, "没有成片")
    ok("源码里 y 走了向上取偶", "ceil((ih-" in CT)

# ── 3. 产物级判据：verdict / 填充 / 推进 / 跳变 ──────────────────────────
print("\n── 3. 判据：在动、走满、不跳、不冻 ──")
M = {}
if HAS_MP4:
    M = check_talk.probe_hud_motion(MP4, total=15.5, w=1080, h=1920, bar_zone=0.20)
    eq("verdict 是 ok", M.get("verdict"), "ok")
    eq("定位结果就是 find_bar 那一处", int(M.get("bar_off") or 0), int(FB.get("off") or 0))
    ok("条左端写进了账", int(M.get("bar_left") or 0) >= 80, M.get("bar_left"))
    ok("填充 ≥97%", float(M.get("fill_pct") or 0) >= 97, M.get("fill_pct"))
    ok("推进 ≥90%", float(M.get("rate_ratio") or 0) >= 0.90, M.get("rate_ratio"))
    _jump = M.get("max_jump_steps")
    ok("最大跳变 ≤3 帧步长", float(_jump if _jump is not None else 9) <= 3.0, _jump)
    _fz = M.get("frozen_pct")
    ok("冻帧 ≤10%", float(_fz if _fz is not None else 99) <= 10.0, _fz)
    ok("条全长按条宽算（800–1080）", 800 <= int(M.get("bar_full_px") or 0) <= 1080,
       M.get("bar_full_px"))
    ok("判据没给 problem", not (M.get("problems") or []), M.get("problems"))
    # talk 老路（不传 bar_zone）必须保持原样：贴底那把尺子量竖屏的条就是量不到
    M0 = check_talk.probe_hud_motion(MP4, total=15.5, w=1080, h=1920)
    eq("不传 bar_zone 时老路仍判「贴底没有条」", M0.get("verdict"), "no_bar")
else:
    for _ in ("verdict 是 ok", "定位结果就是 find_bar 那一处", "填充 ≥97%", "推进 ≥90%",
              "最大跳变 ≤3 帧步长", "冻帧 ≤10%", "条全长按条宽算（800–1080）",
              "判据没给 problem", "不传 bar_zone 时老路仍判「贴底没有条」"):
        ok(_ + "（缺成片）", False, "没有成片")

# ── 4. 真没条就必须判死（行为造一条纯色片） ─────────────────────────────
print("\n── 4. 没有条就得判「没有条」，不许因为便宜就放过 ──")
tmp = Path(tempfile.mkdtemp(prefix="p113_nobar_"))
try:
    plain = tmp / "plain.mp4"
    r = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "lavfi", "-i", "color=c=0x0d1117:s=1080x1920:r=30:d=3",
                        "-pix_fmt", "yuv420p", str(plain)], capture_output=True)
    ok("造出纯色试片", r.returncode == 0 and plain.is_file(),
       (r.stderr or b"")[-160:].decode("utf-8", "replace"))
    if plain.is_file():
        mp = check_talk.probe_hud_motion(plain, total=3.0, w=1080, h=1920, bar_zone=0.20)
        eq("纯色片判 no_bar", mp.get("verdict"), "no_bar")
        p2, _w2 = check_talk.judge_hud(mp)
        ok("judge 会给出一条 problem", bool(p2), p2)
        ok("判语点明是底部没有条", any("没有进度条" in str(x) for x in (p2 or [])), p2)
finally:
    shutil.rmtree(tmp, ignore_errors=True)

# ── 5. 安全区：几何账能取到、能解析、能上账 ─────────────────────────────
print("\n── 5. 安全区切值：几何账 ──")
G = cr._parse_geom('noise\nGEOM {"safe_bottom":216,"hud_y":1716,"overlap_n":0}\nnoise')
eq("从逐帧器输出里取到安全区", G.get("safe_bottom"), 216)
eq("取到条顶", G.get("hud_y"), 1716)
eq("取到压条计数", G.get("overlap_n"), 0)
eq("没有 GEOM 行时返回空", cr._parse_geom("STATIC_REUSE {}"), {})
eq("GEOM 不是 JSON 时返回空", cr._parse_geom("GEOM {oops}"), {})
ok("场景里导出了几何", "window.__geom" in SCENE)
ok("逐帧器打印 GEOM 行", "GEOM " in (ROOT / "scripts" / "scene_render_pw.js").read_text(encoding="utf-8"))
ok("渲染账里带了 geom", '"geom"' in (ROOT / "scripts" / "codev_render.py").read_text(encoding="utf-8"))
ok("压条会在 C4 里变成告警", "压到进度条" in CODEV)
ok("详情把 geom 带给页面", '"geom"' in HL)
_fj = OUT / "frames" / "frames.json"
if _fj.is_file():
    _g = ((json.loads(_fj.read_text(encoding="utf-8")).get("codev") or {}).get("static") or {}).get("geom") or {}
    eq("真机账：底部安全区 216", int(_g.get("safe_bottom") or 0), 216)
    ok("真机账：条顶在安全区之上", int(_g.get("hud_y") or 0) > 0)
    eq("真机账：没有内容压条", int(_g.get("overlap_n") if _g.get("overlap_n") is not None else -1), 0)
else:
    ok("真机 frames.json 缺（这一条只验代码）", True)

# ── 6. 比点可反查：帧号 → 第几镜、第几秒 ───────────────────────────────
print("\n── 6. 比点反查：一帧说清在哪一镜 ──")
FPM = H._fill_pick_meta([{"idx": 30, "ok": True, "grad": 6.1},
                         {"idx": 200, "ok": None}, {"idx": 464, "ok": True}], EDIT)
eq("三个点都还在", len(FPM), 3)
eq("第 30 帧 = 第 1 镜第 1 秒", (FPM[0].get("shot"), round(float(FPM[0].get("t") or 0), 2)), (1, 1.0))
eq("第 200 帧 = 第 2 镜", FPM[1].get("shot"), 2)
near("第 200 帧的秒数", FPM[1].get("t"), 6.67, 0.05)
eq("末帧落在最后一镜", FPM[2].get("shot"), len(EDIT.get("shots") or []))
eq("原来的判语没被吃掉", (FPM[0].get("ok"), FPM[1].get("ok")), (True, None))
eq("原来的结构度没被吃掉", FPM[0].get("grad"), 6.1)
eq("空清单还是空", H._fill_pick_meta([], EDIT), [])
eq("非 list 也不炸", list(H._fill_pick_meta(None, EDIT)), [])
_fpm = H._fill_pick_meta([{"idx": 999999}], EDIT)
ok("越界帧号不抛异常", isinstance(_fpm, list) and len(_fpm) == 1)
ok("详情里比点表走过这一步", "_fill_pick_meta" in HL)
ok("页面上写着哪一镜第几秒", "哪一镜 / 第几秒" in JS)
ok("每行有一颗「只比这点」", "只比这点" in JS)
ok("「只比这点」调的是单点探活", "LanesUI.probeOne(" in JS)
ok("单点探活导出了", "probeOne," in JS)

# ── 7. stale 行就地补算 ────────────────────────────────────────────────
print("\n── 7. 改过没重算的镜：就地补算 ──")
ok("补算接口存在", hasattr(H.Lanes_Mixin, "_h_post_job_codev_render"))
ok("补算接口注册了路由", "codev/render" in SRV)
ok("同一任务同时只许一趟", isinstance(H._RERENDER_BUSY, set) and H._RERENDER_LOCK is not None)
ok("忙的时候回 409", "409" in HL)
ok("补算走的是同一条渲染函数（没造第二条路）", "codev_render.render" in HL or "_cr2.render(" in HL)
ok("补算的账单独落盘", "rerender.json" in HL)
tmp2 = Path(tempfile.mkdtemp(prefix="p113_put_"))
try:
    p = tmp2 / "x.json"
    H._json_put(p, {"a": 1})
    eq("写进盘了", json.loads(p.read_text(encoding="utf-8")), {"a": 1})
    eq("不留 .part", sorted(x.name for x in tmp2.iterdir()), ["x.json"])
    H._json_put(p, {"a": 2})
    eq("覆盖写是整份替换", json.loads(p.read_text(encoding="utf-8")), {"a": 2})
finally:
    shutil.rmtree(tmp2, ignore_errors=True)
ok("页面上有「补算这一镜」", "补算这一镜" in JS)
# P114：提示不再挂到详情底部，改写进「每镜最后一次真算」表那一行的行内槽
ok("页面上补算完挂提示条", "正在补算第" in JS or "从第" in JS and "在补算" in JS)
ok("P114 回话挂在行内槽上（不再往详情底部塞）",
   "data-rr-msg" in JS and "_rrSay" in JS)
ok("改过没重算的行才出按钮", "r.stale" in JS)

# ── 8. 附表行数上表单 + 落盘带上限 ──────────────────────────────────────
print("\n── 8. 附表行数：表单能改、账里写清上限 ──")
tmp3 = Path(tempfile.mkdtemp(prefix="p113_sheet_"))
try:
    frames = tmp3 / "frames"
    frames.mkdir(parents=True)
    from PIL import Image  # noqa: E402
    for idx in (90, 120, 150, 180):
        Image.new("RGB", (1080, 1920), (13, 17, 23)).save(frames / ("%05d.jpg" % idx))
    ada1 = {"rows": [{"idx": 90, "has_old": False}]}
    r1 = codev_md._archive_sheet(tmp3, ada1, max_rows=6)
    eq("一帧就画一行", (r1.get("drawn"), r1.get("total")), (1, 1))
    eq("账里写上上限 6", r1.get("cap"), 6)
    eq("没超上限就不标截断", r1.get("truncated"), False)
    ada4 = {"rows": [{"idx": i} for i in (90, 120, 150, 180)]}
    r2 = codev_md._archive_sheet(tmp3, ada4, max_rows=2)
    eq("上限 2 就只画 2 行", r2.get("drawn"), 2)
    eq("超过上限要标截断", r2.get("truncated"), True)
    eq("总帧数照实说 4", r2.get("total"), 4)
    eq("配置写成 3 时按 3 画", codev_md.set_sheet_rows(3), 3)
    eq("不传参数就按配置的上限", codev_md._archive_sheet(tmp3, ada4).get("cap"), 3)
    codev_md.set_sheet_rows(6)
    eq("恢复默认 6", codev_md.SHEET_ROWS, 6)
    eq("盘上一帧都没有就返回空", codev_md._archive_sheet(tmp3 / "nope", ada4), {})
finally:
    shutil.rmtree(tmp3, ignore_errors=True)
ok("表单里有「附表行数」输入框", 'id="codevSheetRows"' in HTML)
ok("输入框夹在 2–20 行", 'min="2" max="20"' in HTML)
ok("提交时带上这个数", "codev_sheet_rows" in JS)
ok("配置读取时调了 setter", "codev_md.set_sheet_rows" in CODEV)
ok("详情把上限交给页面", '"cap"' in HL and '"truncated"' in HL)
ok("页面按上限说人话", "上限" in JS and "全部画下" in JS)

# ── 9. 响度：量得出来、能上列表 ────────────────────────────────────────
print("\n── 9. 响度：真峰单警告、区间内不乱报 ──")
if HAS_MP4:
    L = check_talk.probe_loudness(MP4)
    ok("量出整体响度", isinstance(L.get("lufs"), (int, float)) and -40 <= float(L["lufs"]) <= 0, L)
    ok("量出真峰", isinstance(L.get("tp"), (int, float)) and float(L["tp"]) <= 1.0, L.get("tp"))
    ok("给了判定", L.get("verdict") in ("ok", "quiet", "loud"), L.get("verdict"))
    ok("给了区间", isinstance(L.get("range"), list) and len(L["range"]) == 2, L.get("range"))
    near("目标写的是 −14 LUFS", L.get("target"), -14.0, 0.01)
else:
    for _ in ("量出整体响度", "量出真峰", "给了判定", "给了区间", "目标写的是 −14 LUFS"):
        ok(_ + "（缺成片）", False, "没有成片")
ok("C6 把响度写进报告", '"loud"' in CODEV)
ok("真峰过高只报一条警告", "dBTP" in CODEV)
ok("列表行带响度", "loud_note" in HL)
ok("详情块带响度", "响度" in JS)

# ── 10. 三处接线（列表行 / 详情块） ────────────────────────────────────
print("\n── 10. 页面与接口接线 ──")
ok("列表行说「条在动」", "条在动" in JS)
ok("列表行用的是后端算好的那句", "hud_note" in JS)
ok("列表行带判定色（ok 才绿）", "hud_ok" in JS)
ok("详情有「画面在动吗」块", "画面在动吗" in JS)
ok("详情说清量条用的带子在哪", "hud.bar_off" in JS and "hud.bar_left" in JS)
ok("详情写清版面", "版面" in JS)
ok("列表接口吐 hud", '"hud"' in HL)
ok("列表接口吐 hud_note", "hud_note" in HL)
ok("C6 里真的调了这把尺子", "probe_hud_motion" in CODEV)
ok("C6 里判语进了 problems", "judge_hud" in CODEV)
ok("报告里落的是 metrics.hud", '"hud"' in CODEV)

# ── 11. 安全区真跑一遍（P117）─────────────────────────────────────────
# 本节之前，P113 对安全区的断言全是"源码里有没有 0.20 / 0.085 这几个字"。
# 那种断言验的是文本，不是行为：把 0.20 挪到 top 上去、或者三元写反，
# 文本一个字都没少，断言照样全绿。P116 把抽源码跑 node 的东西提成了
# tests/lanes/_js.py，这里就用它把这段真的算一遍。
print("\n── 11. 安全区：抽出来真跑（第 10 节往后，P117 补的） ──")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _js  # noqa: E402

_SAFE_SRC = _js.const_of(SCENE, "SAFE")
ok("抽得到 SAFE 那块", bool(_SAFE_SRC), "抽到空串说明源码形状变了")


def _safe_of(w, h):
    parts = ["const W = %d, H = %d;" % (w, h),
             "const M = Math.round(Math.min(W, H) * 0.085);",
             _SAFE_SRC]
    body = ("const out = { kind: SAFE.kind, top: SAFE.top, bottom: SAFE.bottom,"
            " side: SAFE.side };")
    return _js.run_node(parts, body)


_pt, _e1 = _safe_of(1080, 1920)
ok("竖屏 1080×1920 跑得通", _pt is not None, _e1[:200])
if _pt:
    eq("竖屏判成 portrait", _pt.get("kind"), "portrait")
    eq("竖屏底边 216（短边 20%）", _pt.get("bottom"), 216)
    eq("竖屏顶边仍是 92（短边 8.5%）", _pt.get("top"), 92)
_ld, _e2 = _safe_of(1920, 1080)
ok("横屏 1920×1080 跑得通", _ld is not None, _e2[:200])
if _ld:
    eq("横屏判成 landscape", _ld.get("kind"), "landscape")
    eq("横屏四边同宽 92", (_ld.get("top"), _ld.get("bottom")), (92, 92))
_ld2, _ = _safe_of(2560, 1080)
if _ld2:
    # 21:9 短边也是 1080 → 与 16:9 同一边距，说明公式跟的是短边而不是宽
    eq("21:9 与 16:9 边距一致（跟短边，不跟宽）",
       (_ld2.get("top"), _ld2.get("bottom")), (92, 92))
# 反证：把 20% 写在 top 上会怎样——这里不真改源码，只钉住"底边必须大于顶边"
ok("竖屏底边大于顶边（不是两头都 8.5%）",
   bool(_pt) and int(_pt.get("bottom") or 0) > int(_pt.get("top") or 0))

print("\nP113 单测：%d 通过 / %d 失败" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
