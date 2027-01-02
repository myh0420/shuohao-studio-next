# -*- coding: utf-8 -*-
"""P138 单测：离线账的读法 / 并账（dry→confirm→去重）/ 剔账换一本 /
语音引擎探活（TCP 与 TLS 两段）/ 列表分段计时 / 页面那几处的源码断言。

跑法（项目根目录为 cwd，PYTHONPATH 含 scripts、webapp、tests/lanes）：
    python tests/lanes/selftest_p138_batch.py

这一批要验的核心是"两本账"这件事能不能收口：
  * 真账旁边那本离线账，读得出条数与逐条（还带"无工作号"这个事实）；
  * 并进去要三件事同时成立——先看不动盘、真并两本都备份、目标桶超了要报"挤掉几条"；
  * 已经有的条目不能并成两条（去重键是 桶+时刻+工作号+秒+兆）；
  * 剔账那条口子换个 `src` 只能动离线账，真账一个字节不变；
  * 语音引擎探活必须探到 TLS：本机就是这个坑——443 很痛快地连上了、握手被掐，
    只测 TCP 会得出"引擎好好的"，然后白等二十秒；
  * 列表四段耗时：源码里四段各记一次，接口上四个字段都在、总数不小于各段之和。
"""
import hashlib
import importlib
import json
import os
import socket
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _js  # noqa: E402

ROOT = Path(os.environ.get("LANES_ROOT") or Path(__file__).resolve().parents[2])
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "tests" / "lanes")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
from _src import src_path  # noqa: E402  P191：读碎片拼接

JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HLANE = src_path("handlers_lanes.py").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
TMP = Path(tempfile.mkdtemp(prefix="p138ut_"))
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


def h(b):
    return hashlib.sha1(b).hexdigest()[:12]


try:
    HL = importlib.import_module("handlers_lanes")
except Exception as e:                          # noqa: BLE001
    HL = None
    print("导入失败：%s" % e)


def mk(path, buckets, at="2026-12-28 18:00"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"v": 1, "at": at, "buckets": buckets},
                               ensure_ascii=False, indent=1), encoding="utf-8")


print("[1] 离线账读法：条数、逐条、按时刻倒序、只列最近 N 条")
if HL:
    tp = TMP / "logs_a" / "codev-cost-test.json"
    mk(tp, {
        "1080|na|full": [
            {"at": "2026-12-28 20:28", "sec": 25.2, "mb": 0.002, "job": ""},
            {"at": "2026-12-28 20:30", "sec": 15.0, "mb": 1.9, "job": ""},
        ],
        "1080|na|try": [{"at": "2026-12-28 20:31", "sec": 1.0, "mb": 0.1, "job": ""}],
    })
    d = HL.cost_anon_doc(limit=40, test_path=tp)
    eq("有账", d.get("has"), True)
    eq("一共 3 条", d.get("n"), 3)
    eq("按桶数对了", d.get("buckets"), {"1080|na|full": 2, "1080|na|try": 1})
    eq("逐条 3 条", len(d.get("rows") or []), 3)
    eq("最新的在最前", (d.get("rows") or [{}])[0].get("at"), "2026-12-28 20:31")
    eq("逐条带桶名", (d.get("rows") or [{}])[0].get("bucket"), "1080|na|try")
    eq("文件名说得出是哪一本", d.get("file"), "codev-cost-test.json")
    eq("只列最近 2 条", len(HL.cost_anon_doc(limit=2, test_path=tp).get("rows") or []), 2)
    # 条数是全量、rows 是被截过的：页面那句"另有 N 条"读的是 n，不能被 limit 带偏
    eq("截过以后 n 仍是全量", HL.cost_anon_doc(limit=2, test_path=tp).get("n"), 3)
    gap = HL.cost_anon_doc(test_path=TMP / "logs_a" / "nope.json")
    eq("没有这本账时说没有", (gap.get("has"), gap.get("n")), (False, 0))


print("[2] 并账：dry 不动盘 → confirm 真并 → 两本都备份 + 超了报挤掉")
if HL:
    base = TMP / "logs_b"
    real = base / "codev-cost.json"
    test = base / "codev-cost-test.json"
    # 真账 10 条（满仓）+ 另一桶 2 条；离线账 3 条，其中 2 条要并进满仓那个桶
    mk(real, {
        "1080|na|full": [{"at": "2026-12-27 %02d:00" % (10 + i), "sec": 15.0 + i * 0.1,
                          "mb": 1.9, "job": "real%04d" % i} for i in range(10)],
        "4K|off|full": [{"at": "2026-12-27 09:00", "sec": 40.0, "mb": 6.4, "job": "real4k01"}],
    })
    mk(test, {
        "1080|na|full": [
            {"at": "2026-12-28 20:28", "sec": 25.2, "mb": 0.002, "job": ""},
            {"at": "2026-12-28 20:30", "sec": 15.0, "mb": 1.9, "job": ""},
        ],
    })
    h_real, h_test = h(real.read_bytes()), h(test.read_bytes())
    dry = HL.cost_absorb_rows(confirm=False, real_path=real, test_path=test)
    ok("预览成功", dry.get("ok"), dry)
    eq("预览说并 2 条", dry.get("move_n"), 2)
    eq("预览是 dry_run", dry.get("dry_run"), True)
    eq("满仓那个桶会挤掉 2 条旧的", dry.get("squeezed_n"), 2)
    eq("并完满仓还是 10 条", (dry.get("buckets_after") or {}).get("1080|na|full"), 10)
    eq("预览时真账一个字节没动", h(real.read_bytes()), h_real)
    eq("预览时离线账也一个字节没动", h(test.read_bytes()), h_test)

    done = HL.cost_absorb_rows(confirm=True, real_path=real, test_path=test)
    ok("真并成功", done.get("ok"), done)
    eq("真并也是 2 条", done.get("move_n"), 2)
    ok("真账备份落在书里", bool(done.get("backup")) and (base / done["backup"]).is_file(), done.get("backup"))
    ok("离线账也备份了一份", bool(done.get("backup_test"))
       and (base / done["backup_test"]).is_file(), done.get("backup_test"))
    ok("审计文件写了", (base / "codev-cost-merge.json").is_file())
    rd = json.loads(real.read_text(encoding="utf-8"))
    eq("真账满仓桶仍是 10 条（不涨）", len((rd.get("buckets") or {}).get("1080|na|full")), 10)
    eq("另一桶没被牵连", len((rd.get("buckets") or {}).get("4K|off|full")), 1)
    ats = [x.get("at") for x in (rd.get("buckets") or {}).get("1080|na|full") or []]
    ok("并进来的两条在最尾（时间最新）", ats[-1] == "2026-12-28 20:30", ats)
    ok("被挤掉的是最旧的两条", "2026-12-27 10:00" not in ats, ats)
    td = json.loads(test.read_text(encoding="utf-8"))
    eq("离线账这边被搬空了", len((td.get("buckets") or {}).get("1080|na|full") or []), 0)
    eq("搬空的桶留着（不是把键删了）", "1080|na|full" in (td.get("buckets") or {}), True)
    eq("并完再看离线账：0 条", HL.cost_anon_doc(test_path=test).get("n"), 0)
    # 再并一次：没东西可并，必须报清楚而不是"成功并 0 条"
    again = HL.cost_absorb_rows(confirm=True, real_path=real, test_path=test)
    eq("空账再并会拒绝", (again.get("ok"), "没有可并" in str(again.get("why"))), (False, True))
    # 备份文件不覆盖：三份改名后都在
    baks = sorted(x.name for x in base.glob("codev-cost*.bak-*.json"))
    ok("两个备份文件名都带时间戳", len([x for x in baks if ".bak-" in x]) >= 2, baks)


print("[2b] 并账的去重与挑着并")
if HL:
    base2 = TMP / "logs_b2"
    real2 = base2 / "codev-cost.json"
    test2 = base2 / "codev-cost-test.json"
    mk(real2, {"1080|na|full": [{"at": "2026-12-28 20:28", "sec": 25.2, "mb": 0.002,
                                 "job": ""}]})
    mk(test2, {"1080|na|full": [
        {"at": "2026-12-28 20:28", "sec": 25.2, "mb": 0.002, "job": ""},   # 真账里一模一样
        {"at": "2026-12-28 20:40", "sec": 15.0, "mb": 1.9, "job": ""},     # 新的
    ]})
    dry = HL.cost_absorb_rows(confirm=False, real_path=real2, test_path=test2)
    eq("同一条不并第二遍", dry.get("skip_n"), 1)
    eq("只并新的那条", dry.get("move_n"), 1)
    done = HL.cost_absorb_rows(confirm=True, real_path=real2, test_path=test2)
    rd = json.loads(real2.read_text(encoding="utf-8"))
    eq("真账里那条旧的还在（没被重复写）",
       len([x for x in (rd.get("buckets") or {}).get("1080|na|full") or []
            if x.get("at") == "2026-12-28 20:28"]), 1)
    td = json.loads(test2.read_text(encoding="utf-8"))
    # 被认成"真账里已有"的那条，从离线账里清掉：留着它只会让"另有 N 条"永远挂着，
    # 而每次点并都是"跳过"——那种"点了没变化"的按钮比没有更坏。回执里有 skip_n 交代。
    eq("重复那条从离线账里清掉（由 skip_n 说清）",
       len((td.get("buckets") or {}).get("1080|na|full") or []), 0)
    # 挑着并：只点其中一条
    base3 = TMP / "logs_b3"
    real3 = base3 / "codev-cost.json"
    test3 = base3 / "codev-cost-test.json"
    mk(real3, {})
    mk(test3, {"k|a|full": [
        {"at": "2026-12-28 21:00", "sec": 12.0, "mb": 1.5, "job": ""},
        {"at": "2026-12-28 21:05", "sec": 13.0, "mb": 1.6, "job": ""},
    ]})
    picks = [{"bucket": "k|a|full", "at": "2026-12-28 21:05", "job": ""}]
    d3 = HL.cost_absorb_rows(picks=picks, confirm=True, real_path=real3, test_path=test3)
    eq("只并点名的那条", d3.get("move_n"), 1)
    eq("真账只多那一条", len((json.loads(real3.read_text(encoding="utf-8"))
                             .get("buckets") or {}).get("k|a|full") or []), 1)
    eq("没点名那条留在离线账",
       len((json.loads(test3.read_text(encoding="utf-8"))
            .get("buckets") or {}).get("k|a|full") or []), 1)
    # 点了一条账里没有的：要报"找不到"，不能默默算成功
    d4 = HL.cost_absorb_rows(picks=[{"bucket": "k|a|full", "at": "1999-01-01 00:00", "job": ""}],
                             confirm=False, real_path=real3, test_path=test3)
    eq("点空条目会被报出来", (d4.get("ok"), len(d4.get("miss") or [])), (False, 1))


print("[3] 剔账换一本：只动离线账，真账一个字节不变")
if HL:
    base4 = TMP / "logs_b4"
    real4 = base4 / "codev-cost.json"
    test4 = base4 / "codev-cost-test.json"
    mk(real4, {"1080|na|full": [{"at": "2026-12-28 10:00", "sec": 15.0, "mb": 1.9,
                                 "job": "realkeep"}]})
    mk(test4, {"1080|na|full": [
        {"at": "2026-12-28 20:28", "sec": 25.2, "mb": 0.002, "job": ""},
        {"at": "2026-12-28 20:30", "sec": 15.0, "mb": 1.9, "job": ""},
    ]})
    h_real = h(real4.read_bytes())
    picks = [{"bucket": "1080|na|full", "at": "2026-12-28 20:28", "job": ""}]
    dr = HL.cost_drop_rows(picks, path=test4, confirm=False)
    eq("预览说剔 1 条", dr.get("drop_n"), 1)
    eq("预览时真账没动", h(real4.read_bytes()), h_real)
    re = HL.cost_drop_rows(picks, path=test4, confirm=True)
    eq("真剔 1 条", re.get("drop_n"), 1)
    eq("真账仍然一个字节不动", h(real4.read_bytes()), h_real)
    eq("离线账剩 1 条", len((json.loads(test4.read_text(encoding="utf-8"))
                          .get("buckets") or {}).get("1080|na|full") or []), 1)
    ok("离线账的备份也带时间戳", bool(re.get("backup")) and (base4 / re["backup"]).is_file(),
       re.get("backup"))
    # 同一条再剔一次：必须说"找不到"，不能装作剔成功
    re2 = HL.cost_drop_rows(picks, path=test4, confirm=True)
    eq("重复剔会报找不到", (re2.get("drop_n"), len(re2.get("miss") or [])), (0, 1))


print("[4] 语音引擎探活：TCP 不通 / TCP 通但握手不成（本机就是这个坑）")
if HL:
    # 4a 连不上：拿一个刚关掉的端口（关监听后同端口极难被立刻占用）
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    dead_port = s.getsockname()[1]
    s.close()
    r1 = HL.voice_engine_probe(timeout=1.0, host="127.0.0.1", port=dead_port)
    eq("连不上时说连不上", r1.get("ok"), False)
    eq("这一档记成 tcp", r1.get("stage"), "tcp")
    ok("理由不为空", bool(r1.get("why")), r1)
    # 4b 端口通、握手不成：起一个裸 TCP 监听，接一次就关，客户端 TLS 必然失败
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(2)
    live_port = srv.getsockname()[1]

    def _serve():
        for _ in range(2):
            try:
                c, _a = srv.accept()
                c.close()
            except Exception:                    # noqa: BLE001
                return
    th = threading.Thread(target=_serve, daemon=True)
    th.start()
    r2 = HL.voice_engine_probe(timeout=1.0, host="127.0.0.1", port=live_port)
    try:
        srv.close()
    except Exception:                            # noqa: BLE001
        pass
    eq("端口通但握手不成 → 仍判不通", r2.get("ok"), False)
    eq("这一档要记成 tls（不是 tcp）", r2.get("stage"), "tls")
    ok("探活从不抛、总带耗时", isinstance(r2.get("ms"), int), r2)
    # 4c 源码：重混先探活，不通直接 503 + kind，且这时不碰成片
    ok("remix handler 里先探活", "voice_engine_probe()" in HLANE)
    ok("不通时回 503", '}, 503)' in HLANE)
    ok("带 kind=engine_offline", '"kind": "engine_offline"' in HLANE)
    ok("文案说画面没动", "画面一个字节都没动" in HLANE)
    probe_at = HLANE.find("_pr = voice_engine_probe()")
    remix_at = HLANE.find("remix_voice_only")
    ok("探活排在重混之前", 0 < probe_at < remix_at, (probe_at, remix_at))
    ok("TLS 那段真在代码里", "wrap_socket" in HLANE and 'stage": "tls"' in HLANE)


print("[5] 页面与路由：入口、两击、计时行、横幅续期")
# 成本格脚下那一行
ok("成本格脚上有入口", "codevCostAnonBtn" in JS)
ok("入口文案说清「不算这一档」", "不算这一档" in JS)
ok("点开是逐条列表", "codevCostAnonList" in JS)
ok("没工作号的条目写明「无工作号」", "无工作号" in JS)
ok("两颗按钮都在", "data-anon-drop" in JS and "data-anon-absorb" in JS)
ok("没勾就是「全部」", "全部剔掉" in JS and "全部并入真账" in JS)
ok("剔之前先报要剔几条", "将要剔 " in JS)
ok("并之前先报要并几条", "将要并 " in JS)
ok("并之前报「会挤掉几条旧的」", "会挤掉 " in JS)
ok("并之前说要动盘要再点一下", "再点一下「确认并进来」才动盘" in JS)
ok("并完说两本各备份到哪", "离线账备份 " in JS)
ok("成本格读的是真账的 anon 字段", "S.codevCost.anon" in JS)
ok("账刷新会把这一行也一起重画", "cvAnonMount(); } catch" in JS)
ok("剔账那条口子带 src=test", "src: 'test'" in JS)
# 试片桶那一行
ok("成本格会读同档的试片桶", "_k.replace('|full', '|try')" in JS)
ok("试片那句只说有工作号的", "String(_ts.newest.job || '').trim()" in JS)
ok("试片那句叫「本档试片」", "本档试片" in JS)
# 重混之后
ok("jobNote 能挂一颗链接", "function jobNote(text, kind, act)" in JS)
ok("成功后给「去改音色」", "去改音色" in JS)
ok("成功后还教一句下一步", "要再换一个" in JS)
ok("失败按 kind 分开说", "engine_offline" in JS and "网络不通，不是片子的问题" in JS)
# 列表计时
ok("列表顶上那行有 id", "listTick" in JS)
ok("四段都写出来", "取任务 " in JS and "判定 " in JS and "摘要 " in JS and "拼装 " in JS)
ok("载入时就画这一行", "listTickBar();" in JS)
ok("读的是响应里的 timing", "S.listTiming" in JS)
# 横幅续期
ok("横幅每条后面挂「续 30 天」", "续 30 天" in JS)
ok("续期走 prev-pin 这条口子", "'/codev/prev-pin'" in JS and "days: 30" in JS)
ok("续期函数导出了（否则点了没反应）", "pinSoonRenew," in JS)
ok("续上了会在顶部条说一句", "已续 30 天：" in JS)
ok("续不上也说清了", "续不上：" in JS)
# 后端路由与字段
ok("并账路由进了 POST 表", "'/api/lanes/codev-cost/absorb'" in SRV
   and "_h_post_lanes_codev_cost_absorb" in SRV)
ok("剔账 handler 认 src", 'src = str(d.get("src") or "real")' in HLANE)
ok("剔账换文件走 _cost_test_path", "_cost_test_path() if src == \"test\"" in HLANE)
ok("成本接口回 anon", '"anon": _anon' in HLANE)
ok("列表接口回 timing", '"timing": _timing' in HLANE)
ok("四段各记一次 perf_counter",
   HLANE.count("time.perf_counter()") >= 5, HLANE.count("time.perf_counter()"))
ok("计时里带条数与全表条数", '"n": len(items), "all": len(rows)' in HLANE)


print("[6] 列表分段计时：接口上四个字段都在，总数不小于各段之和")
try:
    with urllib.request.urlopen("http://127.0.0.1:8799/api/lanes/jobs?lane=codev",
                                timeout=25) as resp:
        live = json.loads(resp.read().decode("utf-8"))
except Exception as e:                           # noqa: BLE001
    live = None
    print("  （服务没起，这一段只验源码：%s）" % str(e)[:80])
if live is not None:
    t = live.get("timing") or {}
    ok("响应里有 timing", isinstance(t, dict) and bool(t), t)
    for k in ("total_ms", "rows_ms", "base_ms", "sum_ms", "pack_ms", "n", "all"):
        ok("timing 有 %s" % k, k in t, t)
    parts = sum(Numberish for Numberish in [t.get("rows_ms", 0), t.get("base_ms", 0),
                                            t.get("sum_ms", 0), t.get("pack_ms", 0)])
    ok("四段之和不超过总数（差值是记账与传输）",
       float(t.get("total_ms") or 0) + 1.0 >= float(parts), (t, parts))
    ok("这一屏条数不超过全表", int(t.get("n") or 0) <= int(t.get("all") or 0), t)
    ok("items 条数与 timing.n 一致", len(live.get("items") or []) == int(t.get("n") or -1), t)


print()
print("结果：%d 过 / %d 挂" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
