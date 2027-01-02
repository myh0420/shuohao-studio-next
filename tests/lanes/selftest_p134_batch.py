# -*- coding: utf-8 -*-
"""P134 单测：续跑口铺到 talk/reverse/cut / 试片上列表 / 成本账取中位数 /
逐镜 SSIM 放宽到全镜并做成可点 / prev 目录体积账与自动清理 / 混音自检进列表。

跑法（项目根目录为 cwd，PYTHONPATH 含 scripts、webapp、tests/lanes）：
    python tests/lanes/selftest_p134_batch.py

原则同前几批：能真跑的绝不只做字符串比对——
  * `lane_rerun_material` 真造目录真调（不经过 HTTP）；
  * `_median` 真喂六种数列；
  * `_ssim_by_shot` 真造 8 镜片真比（这条正是"默认全镜"的证据）；
  * `prev_dir_stat` / `_prev_trim` 真建文件真删；
  * 页面两个分流函数丢进 node 真跑。
跑不了的（HTTP handler 的 400/409 分支、真 ffmpeg 长编码）只做源码级断言，
并把"为什么只到源码级"写清。
"""
import importlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _js  # noqa: E402

ROOT = Path(os.environ.get("LANES_ROOT") or Path(__file__).resolve().parents[2])
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "tests" / "lanes")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
HLANE = src_path("handlers_lanes.py").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
CODEV = src_of("lanes/codev.py")
VOICE = (ROOT / "scripts" / "codev_voice.py").read_text(encoding="utf-8")
TMP = Path(tempfile.mkdtemp(prefix="p134ut_"))
OK = [0, 0]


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


# ---------------------------------------------------------------- 模块导入
try:
    CV = importlib.import_module("lanes.codev")
    _imp = ""
except Exception as e:                                   # noqa: BLE001
    CV, _imp = None, str(e)[:200]
try:
    HL = importlib.import_module("handlers_lanes")
    _imp2 = ""
except Exception as e:                                   # noqa: BLE001
    HL, _imp2 = None, str(e)[:200]

print("[0] 模块与源码壳")
eq("lanes.codev 能导入", _imp, "")
eq("handlers_lanes 能导入", _imp2, "")
ok("四条支路的续跑清单在模块上", "LANE_RERUN_LANES = (" in HLANE)
ok("材料判定是模块级函数（能被单测真调）", "def lane_rerun_material(" in HLANE)
ok("路径解析按项目根拼", "def _rerun_src_path(" in HLANE)
ok("有通用 handler", "def _h_post_job_lane_rerun(" in HLANE)
ok("codev 那条口子变成薄壳（只剩转发）",
   "return self._h_post_job_lane_rerun(ctx, only=\"codev\")" in HLANE)
ok("薄壳还在老位置（P133 单测的 split 边界没破）",
   HLANE.split("def _h_post_job_codev_rerun(")[-1].split("def _h_get_job_codev_ledger(")[0]
   .find("def _h_post_job_lane_rerun(") >= 0)
ok("server 挂了通用的 /rerun 路由", "'^/api/job/([^/]+)/rerun$'" in SRV)
ok("codev 专用路由仍保留（老入口不破）", "'^/api/job/([^/]+)/codev/rerun$'" in SRV)
ok("codev 有 prev 上限常量", "PREV_KEEP_FILES = " in CODEV)
ok("codev 有 prev 体积账", "def prev_dir_stat(" in CODEV)
ok("codev 有 prev 裁剪", "def _prev_trim(" in CODEV)
ok("metrics.prev 带体积账", '"dir": (_prev.get("dir") or prev_dir_stat(final_dir))' in CODEV)
ok("metrics.prev 带裁掉的名字", '"trimmed": _prev.get("trimmed") or []' in CODEV)
# P136 把 mix 账从两格（ok / msg）扩成三格：多一格 voice_lost。
# 断言跟着当前口径走——这里认的是"这三格都在、voice_lost 确实进了账"，
# 不把某一行的字面写法钉死。
ok("C6 把混音自检结论写进 info",
   '"mix": {"ok": bool(_mix_ok), "msg": _mix_msg or ""' in CODEV
   and '"voice_lost": _voice_lost' in CODEV)
ok("摘要透出纯配乐标记", 'out["voiceless"] = str(_mix.get("msg")' in HLANE)
ok("摘要透出 prev 体积", 'out["prev_bytes"] = int(_pd.get("bytes") or 0)' in HLANE)

# ---------------------------------------------------------------- [1] 材料判定
print("[1] 续跑材料：四条支路各要什么，真造目录真调")
if HL:
    eq("四条支路（不多不少）", tuple(HL.LANE_RERUN_LANES), ("codev", "talk", "reverse", "cut"))
    _o, _p, _w = HL.lane_rerun_material("drama", {}, TMP)
    ok("主线不给续跑口", _o is False)
    ok("并且说清有哪几条", "现有：" in _w, _w)
    _o, _p, _w = HL.lane_rerun_material("persona", {}, TMP)
    ok("没开放的支路也不给（不假装能做）", _o is False)

    # codev：认剪辑表
    _o, _p, _w = HL.lane_rerun_material("codev", {}, TMP)
    ok("codev 没表就不让跑", _o is False)
    ok("并且指出材料名", "剪辑表" in _w, _w)
    _o, _p, _w = HL.lane_rerun_material("codev", {"codev_edit": '{"shots":[]}'}, TMP)
    eq("codev 有表就放行", _o, True)
    eq("说的材料是剪辑表", _p.get("what"), "剪辑表")
    eq("字节数照算", _p.get("bytes"), len('{"shots":[]}'.encode("utf-8")))

    # talk：读盘上的 input.txt
    _d = TMP / "talk_ok"
    _d.mkdir(parents=True, exist_ok=True)
    (_d / "input.txt").write_text("这是一条口播稿。", encoding="utf-8")
    _o, _p, _w = HL.lane_rerun_material("talk", {}, _d)
    eq("talk 盘上有稿就放行", _o, True)
    eq("说的材料是口播稿", _p.get("what"), "口播稿")
    eq("来源写 input.txt", _p.get("from"), "input.txt")
    _d2 = TMP / "talk_blank"
    _d2.mkdir(parents=True, exist_ok=True)
    (_d2 / "input.txt").write_text("   \n\n", encoding="utf-8")
    _o, _p, _w = HL.lane_rerun_material("talk", {}, _d2)
    ok("talk 只有空白就不让跑（空白稿等于没稿）", _o is False)
    _o, _p, _w = HL.lane_rerun_material("talk", {}, TMP / "nope")
    ok("talk 目录都没有也不让跑", _o is False)

    # reverse：config 路径 / 盘上退查
    _src = TMP / "ref.mp4"
    _src.write_bytes(b"x" * 1234)
    _o, _p, _w = HL.lane_rerun_material("reverse", {"reverse_src": str(_src)}, TMP)
    eq("reverse 参考片在盘就放行", _o, True)
    eq("字节数照算", _p.get("bytes"), 1234)
    _o, _p, _w = HL.lane_rerun_material("reverse", {"reverse_src": str(TMP / "gone.mp4")}, TMP)
    ok("reverse 参考片不在就不让跑", _o is False)
    ok("并且把路径说出来", "gone.mp4" in _w, _w)
    _d3 = TMP / "rev_probe"
    _d3.mkdir(parents=True, exist_ok=True)
    (_d3 / "probe.json").write_text(json.dumps({"src": str(_src)}), encoding="utf-8")
    _o, _p, _w = HL.lane_rerun_material("reverse", {}, _d3)
    ok("config 缺时退看 probe.json.src（老任务救回来）", _o is True, _w)
    _o, _p, _w = HL.lane_rerun_material("reverse", {}, TMP)
    ok("两边都没有就不让跑", _o is False)

    # cut：源片 + 剪辑单，缺哪样说哪样
    _o, _p, _w = HL.lane_rerun_material("cut", {}, TMP)
    ok("cut 两样全缺也不让跑", _o is False)
    ok("缺的时候先点剪辑单", "剪辑单" in _w, _w)
    _o, _p, _w = HL.lane_rerun_material("cut", {"cut_edits": "0-3"}, TMP)
    ok("cut 有单没源片也不让跑", _o is False)
    ok("并且改口说源片", "源片" in _w, _w)
    _o, _p, _w = HL.lane_rerun_material(
        "cut", {"cut_edits": "0-3", "cut_src": str(_src)}, TMP)
    eq("cut 两样都在就放行", _o, True)
    eq("说的材料是两样一起", _p.get("what"), "源片 + 剪辑单")
    _d4 = TMP / "cut_plan"
    _d4.mkdir(parents=True, exist_ok=True)
    (_d4 / "plan.json").write_text(json.dumps(
        {"src": str(_src), "edits_raw": "0-5"}, ensure_ascii=False), encoding="utf-8")
    _o, _p, _w = HL.lane_rerun_material("cut", {}, _d4)
    ok("cut 缺 config 时退看 plan.json", _o is True, _w)

    # 相对路径按项目根拼（同一份 config 两处解析出两个路径是经典坑）
    eq("相对路径解析到项目根", str(HL._rerun_src_path("output/a.mp4")),
       str(Path(HL.deps.PROJECT_ROOT) / "output" / "a.mp4"))
    eq("绝对路径原样保留", str(HL._rerun_src_path(str(_src))), str(_src))
    eq("带引号的路径去引号", str(HL._rerun_src_path('"%s"' % _src)), str(_src))

# ---------------------------------------------------------------- [2] 中位数
print("[2] 成本账的中位数：探针不许把结论带偏")
if HL and CV:
    eq("空数列给 None（不假装 0）", HL._median([]), None)
    eq("一条就是它自己", HL._median([15.0]), 15.0)
    eq("奇数取中间", HL._median([1.0, 15.0, 16.0]), 15.0)
    eq("偶数取中间两值均值", HL._median([1.0, 15.0]), 8.0)
    eq("探针混进去也拉不动", HL._median(sorted([1.0, 15.0, 15.2, 15.4, 15.6])), 15.2)
    eq("平均值会被拉成谁都不是", round(sum([1.0, 15.0, 15.2, 15.4, 15.6]) / 5, 1), 12.4)
    # 现役账的形状：last 里既有"这一档一般多少"也有"最近一次到底多少"
    _doc = HL.codev_cost_doc()
    ok("成本账读得出来", isinstance(_doc, dict))
    ok("账里 has 是布尔", isinstance(_doc.get("has"), bool))
    _last = _doc.get("last") or {}
    if _last:
        _k = sorted(_last)[0]
        _v = _last[_k] or {}
        ok("last 每桶带 sec/mb", "sec" in _v and "mb" in _v, _v)
        ok("last 带样本数 n", "n" in _v, _v)
        ok("last 带同桶条数 rows", "rows" in _v, _v)
        ok("最近一次的真值另放 newest（两个问题分开答）",
           isinstance(_v.get("newest"), dict), _v)
    else:
        ok("last 每桶带 sec/mb", False, "现役账是空的，这条只能算没验到")

# ---------------------------------------------------------------- [3] 逐镜全镜
print("[3] 逐镜 SSIM：默认比全部镜（P133 只比前 6 镜）")
if CV:
    _a8 = TMP / "a8.mp4"
    _b8 = TMP / "b8.mp4"
    _mk = True
    try:
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "color=c=gray:s=128x96:r=10:d=2.4",
                        "-pix_fmt", "yuv420p", str(_a8)], check=True, timeout=120)
        # 后半段变白：第 5 镜以后应该掉分，前 4 镜一样
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                        "-f", "lavfi", "-i", "color=c=gray:s=128x96:r=10:d=2.4",
                        "-vf", "drawbox=x=0:y=0:w=128:h=96:color=white:t=fill:enable='gte(t,1.2)'",
                        "-pix_fmt", "yuv420p", str(_b8)], check=True, timeout=120)
    except Exception as e:                                # noqa: BLE001
        _mk, _mkerr = False, str(e)[:200]
    ok("8 镜测试片造得出来", _mk, globals().get("_mkerr", ""))
    if _mk:
        _shots8 = [{"dur": 0.3}] * 8
        _r = CV._ssim_by_shot(_a8, _b8, _shots8)
        eq("默认比全部 8 镜（不再卡在 6）", len(_r), 8)
        eq("第 8 镜也真的在表里", _r[-1].get("i"), 8)
        _early = [x for x in _r[:4] if x.get("ssim") is not None]
        _late = [x for x in _r[4:] if x.get("ssim") is not None]
        ok("前 4 镜没掉（都在 0.95 以上）",
           bool(_early) and all(float(x["ssim"]) > 0.95 for x in _early),
           [_x.get("ssim") for _x in _early])
        ok("第 5 镜以后掉了（后半段被改过）",
           bool(_late) and min(float(x["ssim"]) for x in _late) < 0.9,
           [_x.get("ssim") for _x in _late])
        _r6 = CV._ssim_by_shot(_a8, _b8, _shots8, max_shots=6)
        eq("显式给 max_shots 仍然只比 6 镜（口子留着）", len(_r6), 6)

# ---------------------------------------------------------------- [4] prev 体积
print("[4] prev 体积账与裁剪：真建文件真删")
if CV:
    _pd = TMP / "pv4"
    ( _pd / "final" / "prev").mkdir(parents=True, exist_ok=True)
    for _i, _nm in enumerate(["a.mp4", "b.mp4", "c.mp4", "d.mp4", "e.mp4"]):
        _f = _pd / "final" / "prev" / _nm
        _f.write_bytes(b"z" * (1024 * (_i + 1)))
        _t = time.time() - (10 - _i) * 60       # a 最老、e 最新
        os.utime(str(_f), (_t, _t))
    _st = CV.prev_dir_stat(_pd / "final")
    eq("五份都数到", _st.get("n"), 5)
    eq("字节数加起来", _st.get("bytes"), 1024 * (1 + 2 + 3 + 4 + 5))
    eq("上限写在账里", _st.get("cap"), CV.PREV_KEEP_FILES)
    eq("列表第一行是最新的那份", (_st.get("files") or [{}])[0].get("name"), "e.mp4")
    ok("每份都带时刻", bool((_st.get("files") or [{}])[0].get("at")))
    ok("内部账字段不泄到外面（_mt 不留）",
       all("_mt" not in f for f in (_st.get("files") or [])))
    _gone = CV._prev_trim(_pd / "final")
    eq("裁到 3 份，删掉 2 份", len(_gone), 2)
    eq("删的是最老的两份", sorted(_gone), ["a.mp4", "b.mp4"])
    eq("留下的正好 3 份", CV.prev_dir_stat(_pd / "final").get("n"), 3)
    _empty = TMP / "pv0"
    (_empty / "final").mkdir(parents=True, exist_ok=True)
    _st0 = CV.prev_dir_stat(_empty / "final")
    eq("没有 prev 目录也是 0 份（不报错）", _st0.get("n"), 0)
    eq("没有 prev 目录字节是 0", _st0.get("bytes"), 0)
    eq("空目录裁剪不报错", CV._prev_trim(_empty / "final"), [])

# ---------------------------------------------------------------- [5] 页面
print("[5] 页面：试片胶囊 / 纯配乐胶囊 / 逐镜可点")
ok("列表行有 probe 前缀", "bits.push('probe:'" in JS)
# P136 起这条编码带了 kind（`voiceless:voice\u0001原因` / `voiceless:mix\u0001原因`），
# 两种掉线在页面上措辞不同。断言认"voiceless 前缀还在、且带 kind"，不钉死旧字面。
ok("列表行有 voiceless 前缀", "bits.push('voiceless:'" in JS
   and "'voiceless:' + _vk" in JS)
# P135 把这一颗从 <span> 换成可点的 <a>（点了开详情），类名照旧留着；
# 断言认"胶囊这个类名还在"，不把标签名钉死——否则改一次可点就得改一次单测。
ok("试片渲染成胶囊", 'class="probe-pill' in JS)
ok("纯配乐渲染成胶囊", 'class="voiceless-pill"' in JS)
ok("试片胶囊样式在表里", ".probe-pill" in HTML)
ok("纯配乐胶囊样式在表里", ".voiceless-pill" in HTML)
ok("逐镜每行做成可点", 'class="pv-seek"' in JS)
ok("点了走 seekCodev", 'onclick="LanesUI.seekCodev(${_t0})"' in JS)
ok("逐镜行 title 说清跳到哪一秒", "把成片跳到这一镜的起点" in JS)
ok("详情报了 prev 体积", "prev 现占" in JS)
ok("详情报了上限份数", "最多留 " in JS)
ok("裁掉的名字照实说", "这次裁掉了" in JS)

# ---------------------------------------------------------------- [6] 分流
print("[6] 页面：支路续跑与批次重试都改走 /rerun")
_resume_body = """
const API = '';
let calls = [];
const S = {jobs: [{id: 'c1', lane: 'codev'}, {id: 't1', lane: 'talk'},
                  {id: 'r1', lane: 'reverse'}, {id: 'k1', lane: 'cut'},
                  {id: 'd1', lane: 'drama'}]};
const fetch = (url) => {
  calls.push(url);
  return Promise.resolve({ok: true, status: 200, json: async () => ({})});
};
function sleep() { return Promise.resolve(); }
let lastNote = '';
function jobNote(t) { lastNote = (t || ''); }
function loadJobs() {}
function refreshBatches() {}
const setTimeout = () => 0;
__FN__
var out = null;
const btn = {textContent: '↻ 续跑', disabled: false};
resumeFew(['c1', 't1', 'r1', 'k1', 'd1'], 'C6 合成质检: 缺 frames', btn).then(() => {
  out = {calls: calls.slice(), note: lastNote, text: btn.textContent};
  console.log(JSON.stringify(out));
});
"""
_resume_body = _resume_body.replace("__FN__", "async " + _js.func_of(JS, "resumeFew"))
_r, _rerr = _js.run_node([], _resume_body, timeout=60)
ok("resumeFew 在 node 里跑得起来", _rerr == "", _rerr)
_r = _r or {}
_calls = _r.get("calls") or []
eq("五条各一次请求", len(_calls), 5)
for _i, _want in enumerate(["/c1/rerun", "/t1/rerun", "/r1/rerun", "/k1/rerun", "/d1/restart"]):
    ok("第 %d 条走 %s" % (_i + 1, _want),
       _want in str(_calls[_i] if len(_calls) > _i else ''), _calls)
eq("跑完按钮文案还原", _r.get("text"), "↻ 续跑")
ok("全成功就给一条绿的", "续跑 5 条" in str(_r.get("note") or ""), _r.get("note"))

# ---------------------------------------------------------------- [7] 混音账
print("[7] 混音自检结论：进账、上列表")
ok("codev 里自检不过会回落（P133 的兜底还在）", "混音链自检没过，已回落纯配乐" in CODEV)
ok("回落时也把原因写进 voice_why", 'voice_why = "混音链自检没过' in CODEV)
ok("账里 mix.ok 跟随真结论", '"ok": bool(_mix_ok)' in CODEV)
ok("账里 mix.msg 是真原因", '"msg": _mix_msg or ""' in CODEV)
ok("摘要只认 ok is False（放过的不挂胶囊）",
   '_mix.get("ok") is False' in HLANE)
ok("validate_mix 还在（这条链本来就是真跑判的）", "def validate_mix(" in VOICE)

print("\n清理临时目录 %s" % TMP)
import shutil                                            # noqa: E402
shutil.rmtree(str(TMP), ignore_errors=True)
print("\nP134：通过 %d，失败 %d" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
