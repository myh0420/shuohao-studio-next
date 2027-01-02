# -*- coding: utf-8 -*-
"""P133 单测：支路自己的续跑口 / 成本账分整片与试片 / prev 留档口径交表单 /
SSIM 掉分点名到镜 / 混音链形状自检进 C6 / 列表行「比上一版」入口。

跑法（项目根目录为 cwd，PYTHONPATH 含 scripts、webapp、tests/lanes）：
    python tests/lanes/selftest_p133_batch.py

原则同前几批：能被真跑的一律真跑（临时目录造 mp4、真 ffmpeg 跑滤镜图），
页面函数抽出来丢进 node（DOM / fetch 自己 stub）；跑不了的（后台线程、真接口）
只做源码级断言，并把"为什么只到源码级"写清。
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
REG = (ROOT / "webapp" / "lanes" / "registry.py").read_text(encoding="utf-8")
TMP = Path(tempfile.mkdtemp(prefix="p133ut_"))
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
    CVO = importlib.import_module("codev_voice")
    _imp2 = ""
except Exception as e:                                   # noqa: BLE001
    CVO, _imp2 = None, str(e)[:200]

print("[0] 模块与源码壳")
eq("lanes.codev 能导入", _imp, "")
eq("codev_voice 能导入", _imp2, "")
ok("codev 里有 _ssim_by_shot", "def _ssim_by_shot(" in CODEV)
ok("codev 里有 prev_keep_sec", "def prev_keep_sec(" in CODEV)
ok("codev 里有 PREV_KEEP_MODES", "PREV_KEEP_MODES = {" in CODEV)
ok("stash_prev 收了 mode", "job_dir=None, mode=" in CODEV)
ok("codev_voice 里有 validate_mix", "def validate_mix(" in VOICE)
ok("C6 里真的调了自检", "_cv0.validate_mix(" in CODEV)
ok("C6 里自检不过就回落纯配乐", "混音链自检没过，已回落纯配乐" in CODEV)
ok("metrics.prev 带 by_shot", '"by_shot": _by_shot' in CODEV)
ok("metrics.prev 带 keep_mode", '"keep_mode": _prev.get("keep_mode")' in CODEV)
ok("成本桶按真实成片时长分档", "cost_bucket([edit[\"w\"], edit[\"h\"]], _dn_mode, dur)" in CODEV)
ok("handlers 有 rerun 处理器", "def _h_post_job_codev_rerun(" in HLANE)
ok("rerun 不要求盘上有 edit.json", "缺 edit.json，没有可重开的表" not in HLANE.split(
    "def _h_post_job_codev_rerun(")[-1].split("def _h_get_job_codev_ledger(")[0])
ok("server 挂了 rerun 路由", "'^/api/job/([^/]+)/codev/rerun$'" in SRV)
ok("续跑次数认盘上那份账（不然重启就回到 1）",
   'out_dir / "rerun.json"' in HLANE.split("def _h_post_job_codev_rerun(")[-1]
   .split("def _h_get_job_codev_ledger(")[0])
ok("rerun.json 的 by 是调用方给的（不再是写死的那一个来源）",
   '"by": _by' in HLANE)
ok("白名单收了 codev_prev_keep", '"codev_prev_keep",' in SRV)
ok("枚举收口收了 codev_prev_keep", '"codev_prev_keep": (' in SRV)
ok("registry 默认 1h", '"codev_prev_keep": "1h"' in REG)
ok("表单有那格下拉", 'id="codevPrevKeep"' in HTML)
ok("提交 payload 带上那一格", "codev_prev_keep: (() => {" in JS)

# ---------------------------------------------------------------- [1] 成本桶
print("[1] 成本桶：整片 / 试片分得开")
if CV:
    eq("不给时长还是老两段（老调用点不破）", CV.cost_bucket([1080, 1920], "na"), "1080|na")
    eq("15 秒整片", CV.cost_bucket([1080, 1920], "na", 15.0), "1080|na|full")
    eq("1 秒试片", CV.cost_bucket([1080, 1920], "na", 1.0), "1080|na|try")
    eq("3.5 秒仍是试片（线含端点）", CV.cost_bucket([1080, 1920], "na", 3.5), "1080|na|try")
    eq("3.6 秒算整片", CV.cost_bucket([1080, 1920], "na", 3.6), "1080|na|full")
    eq("4K + 轻降噪整片", CV.cost_bucket([2160, 3840], "light", 30.0), "4K|light|full")
    eq("kind 与桶段同一个尺子", CV.cost_kind(3.5), "try")
    eq("kind 整片", CV.cost_kind(15), "full")
    eq("时长认不出就不分段", CV.cost_bucket([1080, 1920], "na", "abc"), "1080|na")
    # 真写一份账：键带段、记录里带 kind、每桶只留 keep 条
    _cp = TMP / "cost.json"
    CV.cost_append("1080|na|full", 15.0, 1.874, job="j1", path=_cp)
    CV.cost_append("1080|na|try", 1.0, 0.20, job="j2", path=_cp)
    CV.cost_append("1080|na|full", 15.2, 1.88, job="j3", path=_cp)
    _doc = json.loads(_cp.read_text(encoding="utf-8"))
    _b = _doc.get("buckets") or {}
    eq("整片桶两条", len(_b.get("1080|na|full") or []), 2)
    eq("试片桶一条（没跟整片混）", len(_b.get("1080|na|try") or []), 1)
    eq("记录里写明是整片", (_b.get("1080|na|full") or [{}])[0].get("kind"), "full")
    eq("记录里写明是试片", (_b.get("1080|na|try") or [{}])[0].get("kind"), "try")

# ---------------------------------------------------------------- [2] prev 口径
print("[2] prev 留档口径：off / 1h / manual 三种行为都不一样")
if CV:
    eq("off 是 0 秒", CV.prev_keep_sec("off"), 0.0)
    eq("1h 是一小时", CV.prev_keep_sec("1h"), 3600.0)
    eq("manual 是 30 天", CV.prev_keep_sec("manual"), 86400.0 * 30)
    eq("陌生口径退回 fallback", CV.prev_keep_sec("bogus", 3600.0), 3600.0)
    eq("空口径退回 fallback", CV.prev_keep_sec("", 1800.0), 1800.0)

    def _mk_case(name, prev_files, mp4_bytes=4096):
        d = TMP / name
        (d / "final" / "prev").mkdir(parents=True, exist_ok=True)
        (d / "final" / "E01.mp4").write_bytes(b"x" * mp4_bytes)
        for fn, age in prev_files:
            p = d / "final" / "prev" / fn
            p.write_bytes(b"y" * 1024)
            t = time.time() - age
            os.utime(str(p), (t, t))
        return d

    _d1 = _mk_case("off", [("E01.mp4", 10)])
    _r1 = CV.stash_prev(_d1 / "final", "E01.mp4", mode="off")
    eq("off：不搬", _r1.get("stashed"), False)
    eq("off：口径照实写", _r1.get("keep_mode"), "off")
    ok("off：旧 prev 被清掉", not (_d1 / "final" / "prev").exists())
    ok("off：当前成片原地不动（还要交给人）", (_d1 / "final" / "E01.mp4").is_file())

    _d2 = _mk_case("manual", [("old.mp4", 7200)])   # 两小时前那份
    _r2 = CV.stash_prev(_d2 / "final", "E01.mp4", mode="manual")
    eq("manual：搬了", _r2.get("stashed"), True)
    eq("manual：留 30 天", _r2.get("keep_sec"), 86400.0 * 30)
    eq("manual：口径照实写", _r2.get("keep_mode"), "manual")
    ok("manual：两小时前的旧片没被清（不是一小时口径）",
       (_d2 / "final" / "prev" / "old.mp4").is_file())
    ok("manual：这一版进了 prev", (_d2 / "final" / "prev" / "E01.mp4").is_file())

    _d3 = _mk_case("oneh", [("old.mp4", 7200)])
    _r3 = CV.stash_prev(_d3 / "final", "E01.mp4", mode="1h")
    eq("1h：搬了", _r3.get("stashed"), True)
    eq("1h：留一小时", _r3.get("keep_sec"), 3600.0)
    ok("1h：两小时前的旧片被清", not (_d3 / "final" / "prev" / "old.mp4").exists())

# ---------------------------------------------------------------- [3] 逐镜 SSIM
print("[3] 逐镜 SSIM：真造两段片子真比")
_ssim_ok = True
try:
    _a = TMP / "a.mp4"
    _b = TMP / "b.mp4"
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=c=gray:s=160x120:r=10:d=2",
                    "-pix_fmt", "yuv420p", str(_a)], check=True, timeout=120)
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "color=c=gray:s=160x120:r=10:d=2",
                    "-vf", "drawbox=x=0:y=0:w=160:h=120:color=white:t=fill:enable='gte(t,1)'",
                    "-pix_fmt", "yuv420p", str(_b)], check=True, timeout=120)
except Exception as e:                                  # noqa: BLE001
    _ssim_ok = False
    _ssim_err = str(e)[:200]
ok("两段测试片造得出来", _ssim_ok, globals().get("_ssim_err", ""))
if _ssim_ok and CV:
    _rows = CV._ssim_by_shot(_a, _b, [{"dur": 1.0}, {"dur": 1.0}])
    eq("两镜各一行", len(_rows), 2)
    eq("第一镜从 0 秒起", _rows[0].get("t0"), 0.0)
    eq("第二镜从 1 秒起", _rows[1].get("t0"), 1.0)
    _s1 = _rows[0].get("ssim")
    _s2 = _rows[1].get("ssim")
    ok("第一镜一样（灰对灰）", _s1 is not None and _s1 > 0.95, _s1)
    ok("第二镜不一样（灰对白）", _s2 is not None and _s2 < float(_s1), (_s1, _s2))
    _rows2 = CV._ssim_by_shot(_a, _b, [{"dur": 0.0}, {"dur": 1.0}, {"dur": 1.0}])
    eq("零长度镜跳过、不出行", len(_rows2), 2)
    _rows3 = CV._ssim_by_shot(_a, _b, [{"dur": 0.5}] * 10, max_shots=3)
    eq("只比前 max_shots 镜", len(_rows3), 3)

# ---------------------------------------------------------------- [4] 混音链自检
print("[4] 混音链自检：真 ffmpeg 空跑，坏链必须被拦")
if CVO:
    _fk1, _fc1 = CVO.mix_args(None, "voice.wav", 10.0, -15.0)
    _ok1, _m1 = CVO.validate_mix(_fc1, 2)
    ok("无配乐那条链合法", _ok1, _m1)
    ok("无配乐那条链里没有中间标签", "[vo]" not in _fc1 and ",," not in _fc1, _fc1)
    _fk2, _fc2 = CVO.mix_args("music.wav", "voice.wav", 10.0, -15.0)
    _ok2, _m2 = CVO.validate_mix(_fc2, 3)
    ok("有配乐那条链合法", _ok2, _m2)
    ok("有配乐那条链里有 amix", "amix" in _fc2, _fc2)
    # 这正是 P132 修的那个病根，拿来当"坏链"标本
    _bad = "[1:a]aresample=44100[vo];[vo],loudnorm=I=-15:TP=-1.5:LRA=11[aout]"
    _okb, _mb = CVO.validate_mix(_bad, 2)
    ok("旧的空 filter 形状被拦下", _okb is False)
    ok("拦下时给出人话原因", "空 filter" in _mb, _mb)
    _okc, _mc = CVO.validate_mix("", 2)
    ok("空串被拦下", _okc is False, _mc)
    _okd, _md = CVO.validate_mix("[1:a]bogusfilter=1[aout]", 2)
    ok("不认识的滤镜也被真跑抓出来（不是纯字符串游戏）", _okd is False, _md)

# ---------------------------------------------------------------- [5] 页面：成本键带段
print("[5] 页面：成本键带「整片」那一段，服务端账才查得到")
_cost_body = """
const store = {};
const localStorage = {getItem: (k) => (k in store ? store[k] : null),
                      setItem: (k, v) => { store[k] = String(v); }};
const EL = {codevScale: {value: '2'}, codevDenoise: {value: 'light'}};
function $(id) { return EL[id] || null; }
const S = {codevCost: {has: false, last: {}}};
__K__;
__L__;
const out = (function () {
  const r = {};
  r.key = cvCostKey();
  S.codevCost = {has: true, last: {'4K|light|full': {sec: 177.9, mb: 9.43,
    at: '2026-12-28 07:00:00', n: 3}}};
  const srv = cvLastCost();
  r.srvDn = srv && srv.dn;
  r.srvKind = srv && srv.kind;
  r.srvSec = srv && srv.sec;
  r.delta = srv ? cvCostDelta({dn: 'light', sec: 190, mb: 10, secs: 16}) : '';
  return r;
})();
"""
_cost_body = (_cost_body
              .replace("__K__;", _js.const_of(JS, "CV_LAST_KEY") + ";")
              .replace("__L__;", "\n".join([_js.func_of(JS, "cvCostKey"),
                                            _js.func_of(JS, "cvLastCost"),
                                            _js.func_of(JS, "cvCostDelta")])))
_c, _cerr = _js.run_node([], _cost_body, timeout=60)
ok("cvCostKey/cvLastCost/cvCostDelta 在 node 里跑得起来", _cerr == "", _cerr)
_c = _c or {}
eq("4K 轻降噪整片的键", _c.get("key"), "4K|light|full")
eq("服务端那条带出降噪档（P132 漏的）", _c.get("srvDn"), "light")
eq("服务端那条带出整片/试片", _c.get("srvKind"), "full")
eq("秒数照读", _c.get("srvSec"), 177.9)
ok("同一档就能真的比出数（不再说「另一档降噪」）",
   "比上次提交" in str(_c.get("delta") or ""), _c.get("delta"))

# P133 顺手修的真缺陷：1080 档降噪不生效，后端记 `1080|na`，页面原先算 `1080|light`，
# 于是账里那条 1080 的实账永远被当成"别的档"。这一段把两边钉在同一个键上。
_hint_body = """
const EL = {codevScale: {value: '1'}, codevDenoise: {value: 'light'},
            codevEdit: {value: ''},
            // P137 起这一格要写两行（style.whiteSpace），假元素得有 style 才跑得动
            codevCostHint: {textContent: '', title: '', style: {}}};
function $(id) { return EL[id] || null; }
const S = {codevCost: {has: true, last: {'1080|na|full': {sec: 15.0, mb: 1.876,
  at: '2026-12-28 10:38:11', n: 1}}}};
// P153：成本格上多了"按上次用的档摆好了"这句与其档位对照，桩里给两个空值即可。
var cvKeySavedSay = '';
var cvKeyRestoredKey = '';
__C__;
__F__;
const r = {key: cvCostKey()};
cvCostHint();
r.text = EL.codevCostHint.textContent;
r.title = EL.codevCostHint.title;
S.codevCost = {has: true, last: {}};
cvCostHint();
r.empty = EL.codevCostHint.innerHTML;
EL.codevScale.value = '2';
r.key4k = cvCostKey();
console.log(JSON.stringify(r));
"""
_hint_body = (_hint_body
              .replace("__C__;", _js.const_of(JS, "CV_DN") + ";")
              .replace("__F__;", "\n".join([_js.func_of(JS, "cvTableSeconds"),
                                            _js.func_of(JS, "cvCostKey"),
                                            _js.func_of(JS, "cvCostHint")])))
_h, _herr = _js.run_node([], _hint_body, timeout=60)
ok("cvCostHint 在 node 里跑得起来", _herr == "", _herr)
_h = _h or {}
eq("1080 档的键写 na（跟后端 _dn_mode 同口径）", _h.get("key"), "1080|na|full")
ok("1080 档有实账就报实账，不说「不在这本账里」",
   "这一档一般" in str(_h.get("text") or ""), _h.get("text"))
ok("把档位口径也写清（降噪只在 4K 生效）",
   "降噪只在 4K 生效" in str(_h.get("text") or ""), _h.get("text"))
ok("1080 档真没账才照实说没有", "1080 档不在这本账里" in str(_h.get("empty") or ""), _h.get("empty"))
eq("4K 档键照旧按降噪档分", _h.get("key4k"), "4K|light|full")

# ---------------------------------------------------------------- [6] 页面：续跑分流
print("[6] 页面：续跑按 lane 分流")
_resume_body = """
const API = '';
let calls = [];
const S = {jobs: [{id: 'c1', lane: 'codev'}, {id: 't1', lane: 'talk'}]};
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
const btn = {textContent: '续跑', disabled: false};
resumeFew(['c1', 't1'], 'C6 合成质检: 缺 frames/frames.json', btn).then(() => {
  out = {calls: calls.slice(), note: lastNote, text: btn.textContent};
  console.log(JSON.stringify(out));
});
"""
_resume_body = _resume_body.replace("__FN__", "async " + _js.func_of(JS, "resumeFew"))
_r, _rerr = _js.run_node([], _resume_body, timeout=60)
ok("resumeFew 在 node 里跑得起来", _rerr == "", _rerr)
_r = _r or {}
_calls = _r.get("calls") or []
eq("两条各一次请求", len(_calls), 2)
# P134 改了口径：那条口子从 codev 一家铺到全部支路，codev 也走通用的
# `/api/job/<id>/rerun`（老 P133 断言钉的是 `/c1/codev/rerun`，产品行为变了）。
ok("codev 走它自己的 rerun 口", "/c1/rerun" in str(_calls[0] if _calls else ''), _calls)
ok("别的支路也走 rerun（不再被 lane_scope 挡回 restart）",
   "/t1/rerun" in str(_calls[1] if len(_calls) > 1 else ''), _calls)
eq("跑完按钮文案还原", _r.get("text"), "续跑")

# ---------------------------------------------------------------- [7] 页面：列表行与详情
print("[7] 页面：列表行「比上一版」入口与详情逐镜明细")
ok("行上有 prevssim 这一项", "'prevssim:'" in JS)
ok("行上那颗标可点", 'class="prev-cmp"' in JS)
ok("点了会滚到并排画质那行", "jumpDetail(prev.dataset.jid, prevCmpFinder)" in JS)
ok("finder 认文本不认 id", "function prevCmpFinder(" in JS and "/并排画质/" in JS)
ok("详情写明掉得最多的镜号", "掉得最多的是第" in JS)
ok("同表重渲（逐镜全 1）时不谎报掉分", "这一版实质没变" in JS)
ok("详情有逐镜明细折叠", "逐镜看（" in JS)
ok("详情按口径说留多久（三选一）", "上限是留 30 天" in JS or "口径是留 30 天" in JS)
ok("off 口径说清没留", "口径是出片即删" in JS)
ok("列表摘要透出 prev_ssim", 'out["prev_ssim"]' in HLANE)
ok("列表摘要透出 prev_worst", 'out["prev_worst"]' in HLANE)
ok("列表摘要透出 prev_keep", 'out["prev_keep"]' in HLANE)

print("")
print("清理临时目录 %s" % TMP)
import shutil as _sh                                      # noqa: E402
_sh.rmtree(str(TMP), ignore_errors=True)
print("")
print("P133：通过 %d，失败 %d" % (OK[0], OK[1]))
raise SystemExit(0 if OK[1] == 0 else 1)
