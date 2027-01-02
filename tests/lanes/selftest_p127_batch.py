# -*- coding: utf-8 -*-
"""P127 单测：长片按镜 4K 的规模效应 / 全轨试听 / 表和片的时刻 / 表读不出的四态 /
预热限额 / 启动耗时账。

跑法（项目根目录为 cwd）：
    python tests/lanes/selftest_p127_batch.py

原则同前几批：纯函数真跑（预热挑选、历史合并、codev 摘要的 mtime 判定、
页面上的四态文案与喇叭状态机），真跑账只在文件存在时验（不替它编数）。
"""
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _src import src_path  # noqa: E402  P191：读碎片拼接
import _js  # noqa: E402

ROOT = Path(os.environ.get("LANES_ROOT") or Path(__file__).resolve().parents[2])
JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HLANE = src_path("handlers_lanes.py").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
TMP = Path(tempfile.mkdtemp(prefix="p127ut_"))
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


# ---------------------------------------------------------------- ① 预热挑任务
print("\n[① 预热只热最近改过的那些]")
import handlers_lanes as HL  # noqa: E402


class J(dict):
    pass


def ent(hot, mt, jid):
    """第 1 位是冷位：0 = 在跑/排队，1 = 跑完了（跟 `_warm_pick` 的入参同构）。"""
    return (0 if hot else 1, -mt, jid, J({"id": jid}), TMP / jid)


picked, skip = HL._warm_pick([ent(False, 100.0, "a"), ent(False, 900.0, "b"),
                              ent(False, 500.0, "c")], cap=2)
eq("冷的按目录新旧取，新的先来", [x[0] for x in picked], ["b", "c"])
eq("超出的记成跳过", skip, 1)
picked, skip = HL._warm_pick([ent(True, 1.0, "run1"), ent(True, 2.0, "run2"),
                              ent(False, 900.0, "old")], cap=1)
eq("在跑的不受限额限制，一律热", sorted(x[0] for x in picked), ["run1", "run2"])
eq("在跑的没把冷名额吃掉（cap=1 时冷的全跳过）", skip, 1)
picked, skip = HL._warm_pick([], cap=10)
eq("空库返回空", (picked, skip), ([], 0))
picked, _s = HL._warm_pick([ent(False, 1.0, "x"), ent(False, 2.0, "y")], cap=0)
eq("cap=0 时只有热的能进来（这里没有热的，所以空）", [x[0] for x in picked], [])
ok("限额能从环境变量关掉/调（SHUOHAO_WARM_MAX 真的被读）",
   'os.environ.get("SHUOHAO_WARM_MAX")' in HLANE)
ok("预热回话里有 all/jobs/skip/cap 四个数",
   all(k in HLANE.split("def warm_summaries")[1][:3600]   # P171：开头多了预付费那一段，窗口跟着放大
       for k in ('"all"', '"jobs"', '"skip"', '"cap"')))

# ---------------------------------------------------------------- ② 历史合并
print("\n[② 启动耗时账的历史合并]")
h = HL.merge_time_hist(None, [{"lane": "talk", "cold_ms": 300.0}], "2026-12-27 10:00:00")
eq("第一次只有一条", len(h), 1)
eq("第一条的时刻是这次的", h[0]["at"], "2026-12-27 10:00:00")
old = {"at": "2026-12-27 09:00:00", "rows": [{"lane": "talk"}]}
h = HL.merge_time_hist(old, [{"lane": "all"}], "2026-12-27 10:00:00")
eq("老账只有一期（没有 history）时先把它收进来", len(h), 2)
eq("老的那期在最前", h[0]["at"], "2026-12-27 09:00:00")
many = {"history": [{"at": "t%d" % i, "rows": []} for i in range(30)]}
h = HL.merge_time_hist(many, [{"lane": "x"}], "now", keep=20)
eq("只留最近 keep 期", len(h), 20)
eq("最新一期在最后", h[-1]["at"], "now")
eq("坏账（字符串）不炸，只留这一次", len(HL.merge_time_hist("坏的", [], "t")), 1)
bad = {"history": [None, {"at": ""}, {"rows": []}]}
eq("历史里没 at 的脏条目被剔掉", len(HL.merge_time_hist(bad, [], "t")), 1)

# ---------------------------------------------------------------- ③ 表和片的时刻
print("\n[③ 列表行：表改过没重渲]")
d = TMP / "codev_a"
(d / "final").mkdir(parents=True)
ed = d / "edit.json"
ed.write_text(json.dumps({"title": "t", "shots": [{"type": "title", "dur": 3.0}],
                          "total_sec": 3.0, "fps": 30}, ensure_ascii=False), encoding="utf-8")
(d / "final" / "E01.mp4").write_bytes(b"0" * 2048)
now = time.time()
os.utime(ed, (now - 600, now - 600))          # 表比片老
s = HL._codev_summary(d)
ok("摘要挂了 edit_at", bool(s.get("edit_at")), s.get("edit_at"))
ok("摘要挂了 film_at", bool(s.get("film_at")))
eq("片的文件名记下来了", s.get("film_name"), "E01.mp4")
ok("表比片老 → 不报改了没渲", s.get("edit_newer") in (False, None))
os.utime(ed, (now + 60, now + 60))            # 表比片新
s2 = HL._codev_summary(d)
eq("表比片新 → 报改了没重渲", s2.get("edit_newer"), True)
os.utime(ed, (now - 1, now - 1))              # 误差两秒以内不算
s3 = HL._codev_summary(d)
ok("两秒内的先后不算改了没渲", s3.get("edit_newer") in (False, None))
d2 = TMP / "codev_b"
d2.mkdir()
(d2 / "edit.json").write_text("{}", encoding="utf-8")
s4 = HL._codev_summary(d2)
ok("没成片时只报表的时刻", bool(s4.get("edit_at")) and not s4.get("film_at"))
ok("前端把表/片都画到行上", "bits.push('build:'" in JS and "' · 片 '" in JS)
ok("'改了没重渲'有专门的警示样式", "b === '改了没重渲'" in JS and "var(--bad)" in JS)
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
ok("--bad 这个变量在样式表里真有定义（不然 30 处 var(--bad) 全是空声明）",
   "--bad:" in HTML, HTML.count("--bad:"))
ok("悬停解释了这两个时刻是怎么来的",
   "「表」是剪辑表" in JS and "「片」是 final 目录里最新一条 mp4" in JS)

# ---------------------------------------------------------------- ④ 全轨试听
print("\n[④ 小喇叭：再点一下听整条]")
ok("接口认 ?full=1", '"full"' in HLANE and 'in ("1", "true", "yes")' in HLANE)
ok("全轨不再切，直接给原文件地址",
   HLANE.count('"mode": "full"') == 1 and "wav.relative_to(PROJECT_ROOT)" in HLANE)
ok("先认 audio/sfx.wav（音效层），再退账里的名字",
   HLANE.index('("sfx.wav", (sj.get("wav")') < HLANE.index('"bed.wav"'))
ok("回话里带 wav_kind（音效层/底乐合轨）", "wav_kind" in HLANE)
ok("页面第二下换全轨", "sfxTryMode === 'sample'" in JS and "'full'" in JS)
ok("第三下停", "sfxTryMode === 'full'" in JS and "sfxTryAudio.pause()" in JS)
ok("全轨那一下的地址带 full=1", "'?full=1'" in JS)

sfx_fn = "async " + _js.func_of(JS, "sfxTry")
ok("抽得到 sfxTry（含 async）", bool(sfx_fn and "async function sfxTry" in sfx_fn))
body = """
const calls = [];
const el = { textContent: 'Sfx 9 个 · 文字套', dataset: {}, title: '' };
class FakeAudio {
  constructor() { this.paused = true; this.src = ''; }
  pause() { this.paused = true; }
  play() { this.paused = false; return Promise.resolve(); }
}
const Audio = FakeAudio;
async function fetch(u) {
  calls.push(u);
  return { ok: true, status: 200, json: async () => ({ url: '/x.wav', sec: 18.0, note: 'n' }) };
}
const setTimeout = (fn, ms) => 0;
out = {};
(async () => {
  await sfxTry('j1', el);
  out.t1 = el.textContent;
  out.u1 = calls[0];
  await sfxTry('j1', el);
  out.t2 = el.textContent;
  out.u2 = calls[1];
  await sfxTry('j1', el);
  out.t3 = el.textContent;
  out.n = calls.length;
  console.log(JSON.stringify(out));
})();
"""
r, err = _js.run_node([sfx_fn], body, timeout=30)
ok("喇叭状态机能在 node 里跑", r is not None, err)
if r:
    ok("第一下是 3 秒样带（地址不带 full）", "full=1" not in str(r.get("u1")))
    ok("第二下换全轨（地址带 full=1）", "full=1" in str(r.get("u2")))
    ok("全轨的标签写全轨与秒数", "全轨" in str(r.get("t2")) and "18.0" in str(r.get("t2")))
    eq("第三下停，不再发请求", r.get("n"), 2)
    ok("停下后标签回到原文", "Sfx" in str(r.get("t3")), r.get("t3"))

# ---------------------------------------------------------------- ⑤ 表读不出时说什么
print("\n[⑤ 清晰度提示：表读不出要说清是哪一种]")
import re  # noqa: E402


def safe_const(name):
    """`_js.const_of` 遇到"分号后面还跟着行尾注释"会把下一条 const 一起吞进来
    （P126 撞过，报 `Identifier already declared`）。这里只留自己这一条——
    常量都在函数体里缩进过，所以按"换行 + 若干空白 + const"切。"""
    seg = _js.const_of(JS, name)
    if not seg:
        return ""
    m = re.search(r"\n[ \t]*const[ \t]", seg[5:])
    if m:
        seg = seg[:5 + m.start()].rstrip() + ";"
    return seg


parts = [safe_const(n) for n in ("CV_4K_EXTRA_PER_SEC", "CV_4K_BASE_PER_SEC",
                                 "CV_4K_HI_PER_SEC", "CV_4K_UP_PER_SEC",
                                 "CV_HI_AUTO_SHARE")]
parts = [p for p in parts if p]
ok("五段常量都抽到了", len(parts) == 5, len(parts))
ok("常量之间没有互相吞（同名只出现一次）",
   sum(p.count("const CV_4K_HI_PER_SEC") for p in parts) == 1,
   sum(p.count("const CV_4K_HI_PER_SEC") for p in parts))
for fn in ("cvTableWhy", "cvTableSeconds", "cvFmtMin", "cvHiSeconds", "cvScaleHint"):
    parts.append(_js.func_of(JS, fn))
ok("五段常量 + 五个函数都抽到了", len(parts) == 10, len(parts))
body = """
// P133：cvScaleHint 现在不管哪一档都去看成本账（1080 档也会报实账），
// 所以桩里必须有页面那个 S，并把 codevCostAt 设成"刚拉过"，免得它去发请求。
const S = {codevCostAt: Date.now(), codevCost: {has: false, last: {}}};
const vals = {
  empty: '', badjson: '{"shots": [', noshots: '{"title":"x"}',
  nodur: '{"shots":[{"type":"title","title":"a"}]}',
  ok: '{"shots":[{"type":"title","dur":4},{"type":"kpi","dur":3}]}',
  auto: '{"shots":[{"type":"title","dur":20},{"type":"kpi","dur":20}]}',
};
let cur = 'empty', hiSpec = '';
const cache = {};
function $(id) {
  if (cache[id]) return cache[id];
  let node;
  if (id === 'codevEdit') node = { get value() { return vals[cur]; } };
  else if (id === 'codevScale') {
    const op = { textContent: '' };
    node = { querySelector: () => op, _op: op };
  } else if (id === 'codevScaleHint') node = { textContent: '' };
  else if (id === 'codevHiShots') node = { get value() { return hiSpec; } };
  else node = { textContent: '', value: '' };
  cache[id] = node;
  return node;
}
out = { why: {}, hint: {}, opt: {} };
for (const k of Object.keys(vals)) {
  cur = k;
  out.why[k] = cvTableWhy();
  $('codevScaleHint').textContent = '（没写）';
  cvScaleHint();
  out.hint[k] = $('codevScaleHint').textContent;
  out.opt[k] = $('codevScale')._op.textContent;
  $('codevScale')._op.textContent = '';
}
"""
r, err = _js.run_node(parts, body, timeout=30)
ok("四态判定能在 node 里跑", r is not None, err)
if r:
    w = r["why"]
    eq("空表", w.get("empty"), "empty")
    eq("坏 JSON", w.get("badjson"), "badjson")
    eq("没有 shots", w.get("noshots"), "noshots")
    eq("镜里没有 dur", w.get("nodur"), "nodur")
    eq("合法表", w.get("ok"), "ok")
    ok("空表说的是「填了表才报得出时长」", "填了表" in r["hint"]["empty"], r["hint"]["empty"])
    ok("坏 JSON 说的是先修表", "先修好表" in r["hint"]["badjson"], r["hint"]["badjson"])
    ok("没有 dur 说的是判断不了时长", "判断不了时长" in r["hint"]["nodur"])
    ok("时长未知时下拉不再假装 4×", "4×" not in r["opt"]["badjson"], r["opt"]["badjson"])
    ok("合法表报得出 1080 与 4K 两个数",
       "1080 约" in r["hint"]["ok"] and "4K 约" in r["hint"]["ok"], r["hint"]["ok"])
ok("改表/粘表都会重算（input 监听还在）",
   "('codevEdit').addEventListener('input', cvScaleHint)" in JS)

# ---------------------------------------------------------------- ⑥ 启动耗时账
print("\n[⑥ 启动后自己量列表耗时]")
ok("server 里有这条后台线程", "_lane_time_probe_background" in SRV
   and "_start_lane_time_probe" in SRV)
ok("启动时真的起来了", "_start_lane_time_probe(delay=" in SRV)
ok("能关掉", "SHUOHAO_NO_TIME_PROBE" in SRV)
ok("六个支路都量", '"talk", "reverse", "codev", "cut", "drama", ""' in SRV)
ok("每个支路连打两发（冷/热）", "for _ in range(2):" in SRV)
ok("账落在 logs/list-time.json", '"list-time.json"' in SRV)
ok("历史保留 20 期", "keep=20" in SRV)
ok("日志里会说最慢的是哪一支", "冷最慢" in SRV)

# ---------------------------------------------------------------- ⑦ 长片真跑账
print("\n[⑦ 40 秒 8 镜三轮（跑了才验）]")
lp = ROOT / "docs" / "P127" / "long4k.json"
if lp.is_file():
    doc = json.loads(lp.read_text(encoding="utf-8"))
    runs = doc.get("runs") or []
    eq("三轮都在账里", len(runs), 3)
    names = [(r.get("scale"), r.get("hi") or "") for r in runs]
    eq("顺序是 1080 / 整片 4K / 按镜 4K", names, [(1, ""), (2, ""), (2, "auto")])
    for r in runs:
        ok("%dK%s 是 done" % (r.get("scale") * 2, ("·" + r["hi"]) if r.get("hi") else ""),
           r.get("status") == "done", r.get("err"))
        ok("  耗时有数", (r.get("sec") or 0) > 10)
    ok("三条都是 2160×3840（成片画幅统一）",
       all((r.get("w"), r.get("h")) == (2160, 3840) for r in runs[1:]),
       [(r.get("w"), r.get("h")) for r in runs])
    ok("整片 4K 比 1080 慢（倍率 > 1）", (doc.get("ratio_full") or 0) > 1.0, doc.get("ratio_full"))
    # 这一条不再假定"按镜一定更省"：P126 的 18 秒片省 2%，这批 40 秒片实测反而亏 8%。
    # 断言的是"账里必须如实记着这个数，且亏得不能超过它能省的理论上限"。
    ok("账里记着这一档相对整片 4K 的省/亏", isinstance(doc.get("save_vs_full"), (int, float)),
       doc.get("save_vs_full"))
    hj = doc.get("hi") or {}
    frames, hi_n = int(hj.get("frames") or 0), 0
    for one in (hj.get("hi") or []):
        if one.get("ok"):
            hi_n += int(one.get("n") or 0)
    ok("账里有帧总数", frames > 0, frames)
    ok("真渲帧不超过全片三成（硬预算没破）",
       frames > 0 and hi_n <= int(frames * 0.3001), "%d/%d" % (hi_n, frames))
    ok("省/亏都关在真渲占比里（|比例| ≤ 占比 + 5%）",
       abs(doc.get("save_vs_full") or 0) <= (hi_n / float(frames or 1)) + 0.05,
       "%s vs %d/%d" % (doc.get("save_vs_full"), hi_n, frames))
    ok("按镜 4K 里真的有放大帧", int(hj.get("up_frames") or 0) > 0, hj.get("up_frames"))
    ok("没漏帧", int(hj.get("miss_n") or 0) == 0, hj.get("miss_n"))
    fd = doc.get("frame_diff") or []
    ok("帧差抽查有结果", len(fd) >= 4, len(fd))
    for one in fd:
        if one.get("why"):
            ok("  第 %s 帧缺" % one.get("i"), False, one.get("why"))
            continue
        ok("  第 %s 帧 4K 是 2160×3840" % one.get("i"), one.get("size4k") == [2160, 3840],
           one.get("size4k"))
    ok("数不出的（放大帧）与 1080 几乎一样（差 < 1）",
       all((x.get("diff") or 0) < 1.0 for x in fd if not x.get("in_hi")),
       [(x.get("i"), x.get("diff")) for x in fd if not x.get("in_hi")])
    ok("真渲帧与 1080 的差在 6 个灰度内（4K 下字更锐，差几个灰度是正常的）",
       all((x.get("diff") or 0) < 6.0 for x in fd if x.get("in_hi")),
       [(x.get("i"), x.get("diff")) for x in fd if x.get("in_hi")])
else:
    ok("长片真跑账已落盘", False, "缺 docs/P127/long4k.json")

shutil.rmtree(TMP, ignore_errors=True)
print("\n清理临时目录 %s" % TMP)
print("\nP127：通过 %d，失败 %d" % (OK[0], OK[1]))
sys.exit(0 if OK[1] == 0 else 1)
