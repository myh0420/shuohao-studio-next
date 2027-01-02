# -*- coding: utf-8 -*-
"""P135 单测：逐镜代价入账+超时降级 / 混音回落离线真跑 / prev 钉住 /
成本账旧键收口 / 续跑尝试回执 / 试片胶囊可点。

跑法（项目根目录为 cwd，PYTHONPATH 含 scripts、webapp、tests/lanes）：
    python tests/lanes/selftest_p135_batch.py

原则同前几批：能真跑的绝不只比字符串——
  * `_ssim_by_shot_timed` 真造 6 镜片，一条不设预算（全比）、一条把预算压到 0（必须降级）；
  * `prev_pin_write/_prev_trim/_prev_clean` 真建文件：钉住的那份必须活下来；
  * `cost_merge_apply` 真造账文件：dry-run 不许动盘、confirm 才改、改完有备份与审计；
  * `rerun_try_log` 真写环文件、真验 20 条上限；
  * 页面那条"点了开详情并滚到这条片子"丢进 node 真跑（含 finder 退路）。
跑不了的只有 HTTP 分支本身（400/409 的 send_json），做源码级断言并注明原因。
"""
import importlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _js  # noqa: E402

ROOT = Path(os.environ.get("LANES_ROOT") or Path(__file__).resolve().parents[2])
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "tests" / "lanes")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

JS = src_of("static/lanes.js")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
HLANE = src_path("handlers_lanes.py").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
CODEV = src_of("lanes/codev.py")
TMP = Path(tempfile.mkdtemp(prefix="p135ut_"))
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


# ---------------------------------------------------------------- 模块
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
ok("逐镜计时版是独立函数", "def _ssim_by_shot_timed(" in CODEV)
ok("旧名 `_ssim_by_shot` 还是薄壳（老调用点不用改）",
   "def _ssim_by_shot(" in CODEV and "return _ssim_by_shot_timed(" in CODEV)
ok("预算常量在模块上", "SSIM_BUDGET_SEC_DEFAULT" in CODEV)
ok("C6 调用的是计时版", "_bs_td = _ssim_by_shot_timed(" in CODEV)
ok("超预算会写进 warnings", 'ctx.warnings.append("C6 逐镜比超预算' in CODEV)
ok("prev 钉的接口路由在表里",
   "'_h_post_job_codev_prev_pin'" in SRV and "codev/prev-pin" in SRV)
ok("成本旧键合并路由在表里",
   "'_h_post_lanes_codev_cost_merge'" in SRV and "codev-cost/merge" in SRV)
ok("续跑回执环形上限写在模块上", "RERUN_TRY_KEEP = 20" in HLANE)

# ---------------------------------------------------------------- [1] 逐镜计时
print("[1] 逐镜计时：全比 / 降级 / 账里五格")
if CV:
    ok("计时版返回五样（rows/ms/n/shots/degraded/why 里至少这些）",
       all(k in CODEV for k in ('"rows"', '"ms"', '"n"', '"shots"', '"degraded"')))
    _shots = [{"t0": round(i * 0.34, 2), "t1": round((i + 1) * 0.34, 2),
               "dur": 0.34, "i": i + 1} for i in range(6)]
    _a, _b = TMP / "a135.mp4", TMP / "b135.mp4"
    import subprocess                                # noqa: E402
    _made = True
    for _pth, _col in ((_a, "0x22303f"), (_b, "0x1c2430")):
        _r = subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                             "-f", "lavfi", "-i", "color=c=%s:s=320x180:r=10:d=2.1" % _col,
                             "-c:v", "libx264", "-pix_fmt", "yuv420p", str(_pth)],
                            capture_output=True, text=True, timeout=120)
        if _r.returncode != 0 or not _pth.is_file():
            _made = False
    ok("两版样片真造出来了（逐镜比要有真 mp4）", _made)
    if _made:
        _r_all = CV._ssim_by_shot_timed(_a, _b, _shots)
        eq("不设预算：六镜全比", _r_all.get("n"), 6)
        eq("六镜全都出了数", len([r for r in (_r_all.get("rows") or [])
                                  if r.get("ssim") is not None]), 6)
        ok("不设预算时不算降级", _r_all.get("degraded") is False, _r_all)
        ok("用时真量到了（> 0 毫秒）", int(_r_all.get("ms") or 0) > 0, _r_all)
        ok("预算那一格写的是这位的全镜数", int(_r_all.get("shots") or 0) == 6, _r_all)
        # 预算压到 1 毫秒：第一镜之前就该停手
        _r0 = CV._ssim_by_shot_timed(_a, _b, _shots, budget_sec=0.001)
        ok("预算极小即降级", _r0.get("degraded") is True, _r0)
        ok("降级时给了 why（说清停在哪一镜）",
           "超过预算" in str(_r0.get("why") or ""), _r0)
        ok("降级时仍报全镜数", int(_r0.get("shots") or 0) == 6, _r0)
        ok("降级时比完的镜数小于 6", int(_r0.get("n") or 0) < 6, _r0)
        # 预算写 0 的老语义：0 当"不设预算"（表单一格留空就是 0）
        _r_zero = CV._ssim_by_shot_timed(_a, _b, _shots, budget_sec=0)
        ok("预算填 0 当不设预算（不会一镜都不比）", int(_r_zero.get("n") or 0) == 6, _r_zero)
    # 账里五格：C6 把它们写进 metrics.prev
    ok("账里带 by_shot_ms", '"by_shot_ms": _bs_td.get("ms")' in CODEV)
    ok("账里带 by_shot_n", '"by_shot_n": _bs_td.get("n")' in CODEV)
    ok("账里带 by_shot_all", '"by_shot_all": _bs_td.get("shots")' in CODEV)
    ok("账里带 by_shot_degraded", '"by_shot_degraded": bool(_bs_td.get("degraded"))' in CODEV)
    ok("账里带 by_shot_why", '"by_shot_why": _bs_td.get("why") or ""' in CODEV)
    ok("摘要透出 prev_bs_ms", 'out["prev_bs_ms"]' in HLANE)
    ok("摘要透出 prev_bs_all", 'out["prev_bs_all"]' in HLANE)
    ok("只降级时才透出 why", 'out["prev_bs_why"]' in HLANE)
    ok("页面写了这句话（逐镜这一段用掉 N 秒）", "逐镜这一段用掉" in JS)
    ok("页面写了超预算那句", "超预算提前停手" in JS)

# ---------------------------------------------------------------- [2] 混音回落
print("[2] 混音回落离线真跑：账在 docs/P135/mix-fallback.json")
_p = ROOT / "docs" / "P135" / "mix-fallback.json"
ok("离线真跑账已落盘", _p.is_file(), str(_p))
if _p.is_file():
    _d = json.loads(_p.read_text(encoding="utf-8"))
    _v = _d.get("verdict") or {}
    ok("坏链被静态层拦下", _v.get("bad_blocked_static") is True, _v)
    ok("坏链真编码也失败（不是只判字符串）", _v.get("bad_fails_really") is True, _v)
    ok("回落链真出了片且带音轨", _v.get("fallback_makes_mp4") is True, _v)
    ok("连配乐都没有时静音占位也能出片", _v.get("silence_makes_mp4") is True, _v)
    _cases = _d.get("cases") or []
    ok("三条形状都留了账（坏链/回落/静音）", len(_cases) == 3, len(_cases))
    _bad = (_cases[0] if _cases else {})
    ok("坏链那一条记了 ffmpeg 尾巴", bool(((_bad.get("encode") or {}).get("tail"))), _bad)
    ok("坏链那一条没留下 mp4", (_bad.get("encode") or {}).get("mp4_exists") is False, _bad)
    _fb = (_cases[1] if len(_cases) > 1 else {})
    eq("回落链的音轨在", "audio" in (_fb.get("streams") or []), True)

# ---------------------------------------------------------------- [3] prev 钉
print("[3] prev 钉住：真建文件真删")
if CV:
    _root = TMP / "pin3"
    _fd = _root / "final"
    _pd = _fd / "prev"
    _pd.mkdir(parents=True, exist_ok=True)
    for _i, _nm in enumerate(["a.mp4", "b.mp4", "c.mp4", "d.mp4", "e.mp4"]):
        _f = _pd / _nm
        _f.write_bytes(b"z" * (1024 * (_i + 1)))
        _t = time.time() - (10 - _i) * 60
        os.utime(str(_f), (_t, _t))
    eq("五个文件就位", len(list(_pd.glob("*.mp4"))), 5)
    _w = CV.prev_pin_write(_fd, days=30)
    ok("钉成功", _w.get("ok") is True, _w)
    _pin = CV.prev_pin_read(_fd)
    ok("pin.json 读得回来", bool(_pin), _pin)
    eq("钉的名字是当前五份", len(_pin.get("names") or []), 5)
    ok("到期日形如 YYYY-MM-DD", len(str(_pin.get("until") or "")) == 10, _pin)
    ok("还剩天数 > 0", int(_pin.get("days_left") or 0) >= 29, _pin)
    ok("未过期", _pin.get("expired") is False, _pin)
    _stat = CV.prev_dir_stat(_fd)
    ok("体积账里带着钉的状态", bool(_stat.get("pin")), _stat)
    # 全部钉住 → 裁剪一份都不该删（钉优先于上限）
    _gone = CV._prev_trim(_fd)
    eq("全钉住时裁剪一份也不删", _gone, [])
    eq("五份还在", CV.prev_dir_stat(_fd).get("n"), 5)
    # 解钉 → 回到 3 份
    _off = CV.prev_pin_write(_fd, off=True)
    ok("解钉成功", _off.get("ok") is True and _off.get("pin") is None, _off)
    ok("解钉后 pin.json 没了", not (_pd / "pin.json").is_file())
    _gone2 = CV._prev_trim(_fd)
    eq("解钉后裁到 3 份（删 2 份）", len(_gone2), 2)
    eq("删的是最老的两份", sorted(_gone2), ["a.mp4", "b.mp4"])
    # 只钉一份：cap 之外的钉住那份必须留下
    _w2 = CV.prev_pin_write(_fd, days=7)
    ok("再钉一次（现在 3 份）", _w2.get("ok") is True, _w2)
    _pd2 = _fd / "prev"
    for _i, _nm in enumerate(["f.mp4", "g.mp4"]):
        _f = _pd2 / _nm
        _f.write_bytes(b"y" * 2048)
    eq("塞到 5 份", CV.prev_dir_stat(_fd).get("n"), 5)
    _gone3 = CV._prev_trim(_fd)
    _left = sorted(x.name for x in _pd2.glob("*.mp4"))
    ok("钉住的三份都留着", all(n in _left for n in ("c.mp4", "d.mp4", "e.mp4")), _left)
    ok("新来的两份也都留着（钉不占 cap 名额，cap 管的是没钉的那些）",
       all(n in _left for n in ("f.mp4", "g.mp4")), _left)
    eq("盘上共 5 份（3 钉 + 2 常规）", len(_left), 5)
    ok("pin.json 不算成一份片子", "pin.json" not in _left, _left)
    # 过期：把 until_ts 改到过去，钉就不该再保护
    _pp = _pd2 / "pin.json"
    _doc = json.loads(_pp.read_text(encoding="utf-8"))
    _doc["until_ts"] = time.time() - 10
    _pp.write_text(json.dumps(_doc, ensure_ascii=False), encoding="utf-8")
    _pin2 = CV.prev_pin_read(_fd)
    ok("过期能读出来（不是消失）", bool(_pin2), _pin2)
    ok("过期标成 expired", _pin2.get("expired") is True, _pin2)
    eq("过期后不再受保护（名字集合空）", len(CV._pinned_names(_fd)), 0)
    # 口径 off 撞上钉：听钉的
    _root2 = TMP / "pin4"
    _fd2 = _root2 / "final"
    (_fd2 / "prev").mkdir(parents=True, exist_ok=True)
    (_fd2 / "prev" / "k.mp4").write_bytes(b"q" * 512)
    CV.prev_pin_write(_fd2, days=5)
    _r = CV.stash_prev(_fd2, "k.mp4", keep_sec=0, mode="off")
    ok("口径 off 时钉住的那份留着", (_fd2 / "prev" / "k.mp4").is_file(), _r)
    ok("off 被钉挡下时 why 说清了", "钉" in str(_r.get("why") or ""), _r)
    ok("off 被钉挡下时 cleaned=False", _r.get("cleaned") is False, _r)

# ---------------------------------------------------------------- [4] 成本合并
print("[4] 成本账旧键收口：dry-run 不动盘 / confirm 真改 / 有备份有审计")
if CV:
    _cp = TMP / "cost4" / "codev-cost.json"
    _cp.parent.mkdir(parents=True, exist_ok=True)
    _docs = {"v": 1, "at": "2026-12-20 10:00:00", "buckets": {
        "1080|na": [
            {"at": "2026-12-18 10:00:00", "job": "j1", "sec": 15.0, "mb": 1.9, "kind": "full"},
            {"at": "2026-12-19 10:00:00", "job": "j2", "sec": 1.0, "mb": 0.3, "kind": "try"},
            {"at": "2026-12-19 11:00:00", "job": "j3", "sec": 20.0, "mb": 2.4, "kind": "full"},
        ],
        "1080|na|full": [
            {"at": "2026-12-20 09:00:00", "job": "j9", "sec": 16.0, "mb": 2.0, "kind": "full"},
        ],
        "4K|light|try": [
            {"at": "2026-12-20 09:30:00", "job": "j8", "sec": 1.2, "mb": 0.6, "kind": "try"},
        ]}}
    _cp.write_text(json.dumps(_docs, ensure_ascii=False), encoding="utf-8")
    _before = _cp.read_text(encoding="utf-8")
    _dry = CV.cost_merge_apply(confirm=False, path=_cp)
    ok("dry-run 返回 ok", _dry.get("ok") is True, _dry)
    ok("dry-run 标记为 dry", _dry.get("dry_run") is True, _dry)
    ok("dry-run 要人确认", _dry.get("need_confirm") is True, _dry)
    eq("dry-run 之后盘上一字未动", _cp.read_text(encoding="utf-8"), _before)
    _plan = _dry.get("plan") or []
    eq("只盯两段旧键（三条段的不管）", len(_plan), 1)
    if _plan:
        eq("旧键是谁", _plan[0].get("from"), "1080|na")
        eq("旧键里三条", _plan[0].get("n"), 3)
        eq("其中整片两条", (_plan[0].get("moved") or {}).get("full"), 2)
        eq("其中试片一条", (_plan[0].get("moved") or {}).get("try"), 1)
    _real = CV.cost_merge_apply(confirm=True, path=_cp)
    ok("confirm 后真改成了", _real.get("ok") is True and _real.get("dry_run") is False, _real)
    _after = json.loads(_cp.read_text(encoding="utf-8"))
    _b = _after.get("buckets") or {}
    ok("旧键没了", "1080|na" not in _b, list(_b))
    eq("整片并到 |full（1+2=3 条）", len(_b.get("1080|na|full") or []), 3)
    eq("试片并到 |try（0+1=1 条）", len(_b.get("1080|na|try") or []), 1)
    ok("不相干的桶没动", len(_b.get("4K|light|try") or []) == 1, _b)
    ok("并进去的账按时间排好了",
       [x.get("at") for x in (_b.get("1080|na|full") or [])]
       == sorted([x.get("at") for x in (_b.get("1080|na|full") or [])]), _b)
    ok("留了备份", bool(_real.get("backup")), _real)
    ok("备份文件真在盘上", (_cp.parent / str(_real.get("backup") or "x")).is_file(), _real)
    ok("留了审计", (_cp.parent / "codev-cost-merge.json").is_file(), _real)
    _aud = json.loads((_cp.parent / "codev-cost-merge.json").read_text(encoding="utf-8"))
    ok("审计里记了并了哪几个键",
       bool(_aud) and _aud[-1].get("plan", [{}])[0].get("from") == "1080|na", _aud)
    # 幂等：第二次并应该"没得并"
    _again = CV.cost_merge_apply(confirm=True, path=_cp)
    ok("再并一次说没得并（不重复搬）", not (_again.get("plan") or []), _again)
    ok("再并一次也不删桶", len((json.loads(_cp.read_text(encoding="utf-8")).get("buckets")
                                or {}).get("1080|na|full") or []) == 3)
    ok("页面有「看一眼要并什么」的入口", "账里还有 " in JS and "旧键" in JS)
    ok("页面两次点击（先预览后确认）", "cvMergePlan.need_confirm" in JS)
    ok("页面说了会备份", "codev-cost.bak-" in JS)

# ---------------------------------------------------------------- [5] 续跑回执
print("[5] 续跑尝试回执：真写环文件")
if HL:
    _od = TMP / "rtry5"
    _od.mkdir(parents=True, exist_ok=True)
    _r1 = HL.rerun_try_log(_od, True, "已起跑（第 1 次）", 200, "codev", "j1", "api", n=1)
    ok("第一条写进去了", bool(_r1), _r1)
    _r2 = HL.rerun_try_log(_od, False, "这条还在跑", 409, "codev", "j1", "fail-group")
    ok("挡下那条也写进去了", bool(_r2), _r2)
    _h = HL.rerun_try_read(_od, limit=10)
    eq("两条都读得回来", len(_h), 2)
    eq("第一条是放行", _h[0].get("ok"), True)
    eq("第二条是挡下", _h[1].get("ok"), False)
    eq("挡下那条带 409", _h[1].get("http"), 409)
    ok("挡下那条带原因", bool(_h[1].get("why")), _h[1])
    for _i in range(25):
        HL.rerun_try_log(_od, True, "第 %d 次" % (_i + 3), 200, "codev", "j1", "api", n=_i + 3)
    _all = json.loads((_od / "rerun_try.json").read_text(encoding="utf-8"))
    eq("环着只留 20 条", len(_all), HL.RERUN_TRY_KEEP)
    eq("留的是新的（最后一条 n 是 27）", _all[-1].get("n"), 27)
    ok("detail 里带着最近 5 条", '"rerun_try": rerun_try_read(out_dir, limit=5)' in HLANE)
    ok("detail 里带着总条数", '"rerun_try_n": len(rerun_try_read(' in HLANE)
    ok("页面把它摊开了", "续跑试过 " in JS)
    ok("页面把放行与挡下分成两种颜色", "放行" in JS and "挡下" in JS)
    # 404 那条（任务不存在）没有目录可落 —— 照实说没账
    ok("没有 out_dir 时不报错也不编账", HL.rerun_try_log(None, False, "x") is None)

# ---------------------------------------------------------------- [6] 试片胶囊
print("[6] 试片胶囊可点：开详情并滚到这条片子")
ok("胶囊带 probe-jump 类", 'class="probe-pill probe-jump"' in JS)
ok("胶囊带 data-jid", 'data-jid="${esc(j.id)}"' in JS)
ok("悬停补了「点开看整段」", "点开看整段" in JS)
ok("样式里手型光标", ".probe-pill.probe-jump{cursor:pointer" in HTML)
ok("样式里悬停亮一档", ".probe-pill.probe-jump:hover" in HTML)
ok("「这条片子」块有 id", 'id="filmBlock"' in JS)
ok("点击拦了冒泡（不滚两次）", "t.closest('.probe-jump')" in JS)
# 真跑：把页面里那一份源码**原样**抽出来，塞进一个只有 closest/document 的小环境执行。
# 抄一遍事件体不算验——抄的那份和页面跑的不是同一份（P113 那一课）。
# P177 起行上入口不再逐行挂监听：列表容器上一条 click，用 closest 认目标。
# 所以这里抽的是 jumpDetail + onJobsClick，给一个"只认 .probe-jump"的 target 当点了胶囊。
_s = JS.index("function jumpDetail(jid, finder)")
_e = JS.index("function onJobsChange(ev)", _s)
_snip = JS[_s:_e]
_body = """
let scrolled = 0, opened = '', finderGot = '';
function $(x) { return null; }
const S = {};
function openDetail(jid) { opened = jid; return Promise.resolve({}); }
function scrollToWhenReady(fn) { scrolled += 1; finderGot = String(!!fn()); return true; }
const document = {getElementById: (id) => (id === 'filmBlock' ? {id: 'filmBlock'} : null)};
function qArPick() {}
function delOne() {}
function sfxTry() {}
function copyText() {}
let handler = null, prevented = 0, stopped = 0;
const pill = {dataset: {jid: 'e0321ab2'}};
const ev = {target: {closest: (sel) => (sel === '.probe-jump' ? pill : null)},
            stopPropagation: () => { stopped += 1; },
            preventDefault: () => { prevented += 1; }};
__SNIP__
handler = onJobsClick;
var out = {attached: false};
try { onJobsClick(ev); out.attached = true; } catch (e) { out.err = String(e); }
Promise.resolve().then(() => Promise.resolve()).then(() => {
  out.opened = opened; out.scrolled = scrolled;
  out.stopped = stopped; out.prevented = prevented;
  console.log(JSON.stringify(out));
});
"""
_body = _body.replace("__SNIP__", _snip)
_r, _err = _js.run_node([], _body, timeout=45)
ok("试片胶囊的绑定在 node 里跑得起来", _err == "", _err)
_r = _r or {}
ok("真挂上了点击", _r.get("attached") is True, _r)
eq("点了真开详情", _r.get("opened"), "e0321ab2")
eq("点了真滚一次", _r.get("scrolled"), 1)
eq("拦了冒泡（整卡点击不会跟着开一次）", _r.get("stopped"), 1)
# ---------------------------------------------------------------- [7] 真机踩出来的三处
# 这三处单测原本一条都测不出来，全是真机点出来的：
#   ① 点了「钉住这版」，接口 200、pin.json 也落了，页面文案却一直写着「钉住这版 30 天」
#      ——详情回包里读的是 codev_report.json 那份"出片那一刻"的快照，出片时还没钉。
#   ② 修了①还是不刷新：pinPrev 里那句 `S.jid && String(S.jid) === id` 在 codev 详情
#      下恒假（codev 详情不写 S.jid），所以 openDetail 根本没被调用。
#   ③ _prev_trim 把 pin.json 当成一份片子参与"留最近的 N 份"，prev 里片子少时会把
#      钉的标记裁掉——钉就在没有任何提示的情况下失效了。
print("[7] 真机踩出来的三处：pin 现读 / pinPrev 无条件重刷 / pin.json 不被裁")

if CV:
    _fd7 = TMP / "pin7" / "final"
    (_fd7 / "prev").mkdir(parents=True)
    (_fd7 / "prev" / "keepme.mp4").write_bytes(b"\x00" * 4096)
    _w7 = CV.prev_pin_write(_fd7, days=30)
    ok("钉先写进去了", bool((_w7 or {}).get("pin")), _w7)
    _g7 = CV._prev_trim(_fd7, keep=0)
    ok("keep=0 全裁时 pin.json 仍在（钉不会无声失效）",
       (_fd7 / "prev" / "pin.json").is_file(), _g7)
    ok("keep=0 时钉住的那份也在", (_fd7 / "prev" / "keepme.mp4").is_file(), _g7)
    _st7 = CV.prev_dir_stat(_fd7)
    eq("统计里 pin.json 不算一份片子", _st7.get("n"), 1)
    eq("统计里带上了钉的名字", list(_st7.get("pinned") or []), ["keepme.mp4"])
    # 现读：读出来的 days_left 必须是活的数（不是写死）
    _rd7 = CV.prev_pin_read(_fd7)
    ok("现读的钉还剩 29–30 天", 29 <= int((_rd7 or {}).get("days_left") or 0) <= 30, _rd7)
    ok("过期判断在（未到期时 expired 不为真）", not (_rd7 or {}).get("expired"), _rd7)

ok("详情回包把现读的 pin 塞回 metrics.prev", '_pvr["pin"] = _pin_now' in HLANE)
ok("现读用的是 prev_pin_read（不是抄 report）",
   '_cvpin.prev_pin_read(out_dir / "final")' in HLANE)
ok("连 dir 里那份也一起换成现读的", '_pvr["dir"]["pin"] = _pin_now' in HLANE)
# 预算写小数时的 why 文案：%g（原来 %.0f 会把 0.001 秒写成"0 秒"，看着像没设预算）
_r7 = globals().get("_r0") or {}
if _r7:
    ok("预算小于 1 秒时 why 照实写小数（不是「0 秒」）",
       "0.001" in str(_r7.get("why") or ""), _r7.get("why"))
ok("格式化用的是 %g", "超过预算 %g 秒" in CODEV)

ok("pinPrev 不再按 S.jid 决定是否重刷详情",
   "S.jid && String(S.jid) === id) openDetail" not in JS)
# P192：原来写死 6 空格（`"      openDetail(id);"`）—— IIFE 内那层缩进是 6；
# 平铺后整体左移 2 格变 4。改成「行首任意空格 + openDetail(id);」，只锁这句话在、不锁缩进。
ok("pinPrev 无条件 openDetail", bool(re.search(r"^\s*openDetail\(id\);", JS, re.M)))
_pin_src = "async " + _js.func_of(JS, "pinPrev")
ok("pinPrev 的源码抽出来了", bool(_pin_src.strip()))
if _pin_src.strip():
    _body7 = """
var out = {};                            // run_node 末尾会自己打印它；异步结果另打一行在后
let opened = '', msgs = [], hitUrl = '';
const S = {jid: ''};                     // 真机的样子：codev 详情下 S.jid 是空的
function laneMsg(t) { msgs.push(String(t)); }
async function fetch(u) {
  hitUrl = u;
  return {ok: true, status: 200, json: async () => ({ok: true, pin: {until: '2027-01-27'}})};
}
function openDetail(jid) { opened = String(jid); }
__SRC__
pinPrev('e0321ab2', 30).then(() => {
  console.log(JSON.stringify({opened, hitUrl, msgs, out: null}));
});
"""
    _body7 = _body7.replace("__SRC__", _pin_src)
    _r7b, _e7 = _js.run_node([], _body7, timeout=45)
    ok("pinPrev 在 node 里跑得起来（S.jid 为空的情形）", _e7 == "", _e7)
    _r7b = _r7b or {}
    eq("S.jid 为空也照样重刷详情", _r7b.get("opened"), "e0321ab2")
    ok("打的是 prev-pin 接口", "codev/prev-pin" in str(_r7b.get("hitUrl") or ""),
       _r7b.get("hitUrl"))
    ok("回话里带了钉到哪天", any("2027-01-27" in m for m in (_r7b.get("msgs") or [])),
       _r7b.get("msgs"))

# 预算这一键必须两条路都能进来：P87 的对账把它判成"两条路都进不来"过一次，
# 表现是表单填了预算被丢掉、后端永远按 90 秒掐（而且只在超预算时才显形）。
ok("预算键进了请求体白名单", '"codev_ssim_budget_sec"' in SRV)
ok("表单有这一格", 'id="codevSsimBudget"' in HTML)
ok("提交时把这一格带上", "codev_ssim_budget_sec: (() => {" in JS)
ok("留空当不设上限（不传负值）", "v > 0 ? v : 0" in JS)

print("\n清理临时目录 %s" % TMP)
shutil.rmtree(str(TMP), ignore_errors=True)
print("\nP135：通过 %d，失败 %d" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
