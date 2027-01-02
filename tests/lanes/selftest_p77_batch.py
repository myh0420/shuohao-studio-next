"""P77 批次单测：列表汇总索引、启动自曝、判冻口径进报告。

只测纯逻辑与源码约束，不碰真实任务数据：
- `list_view` 是纯模块，用临时目录测读写/指纹/剪枝/坏文件；
- `handlers_jobs._facts_for` 用替身 `_facts_live`，只验证"什么时候信索引"；
- server / 前端 / 报告生成器的接线用源码断言（它们分别要起服务、起浏览器，代价太大）。
"""
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

import list_view  # noqa: E402

N = 0
BAD = []


def check(name, cond, extra=""):
    global N
    N += 1
    if cond:
        print("  ok   %s" % name)
    else:
        BAD.append(name)
        print("  FAIL %s  %s" % (name, extra))


print("[1] list_view：读不到就是没有，读坏了也是没有")
tmp = tempfile.mkdtemp(prefix="p77_lv_")
jd = Path(tmp)
idx = list_view.load(jd)
check("空目录 → 空索引", idx == {"v": 1, "entries": {}}, idx)
check("空索引里取不到", list_view.get(idx, "a", "t1") is None)

list_view.save(jd, idx)
check("保存空索引后文件存在", list_view.index_path(jd).is_file())
check("读回来仍是空索引", list_view.load(jd)["entries"] == {})

list_view.index_path(jd).write_text("{这不是 json", encoding="utf-8")
check("坏 json → 空索引（不抛）", list_view.load(jd)["entries"] == {})

list_view.index_path(jd).write_text(json.dumps({"v": 99, "entries": {"a": {}}}),
                                   encoding="utf-8")
check("版本不符 → 空索引（老结构不迁移）", list_view.load(jd)["entries"] == {})

print("[2] list_view：指纹、写回、剪枝")
idx = {"v": 1, "entries": {}}
check("首次 put 报告有改动", list_view.put(idx, "run1", "t1",
                                          {"report_ready": True}, "书名", {}) is True)
check("同内容再 put 不报改动", list_view.put(idx, "run1", "t1",
                                           {"report_ready": True}, "书名", {}) is False)
check("指纹相同 → 命中", (list_view.get(idx, "run1", "t1") or {}).get("title") == "书名")
check("指纹不同 → 不命中（重跑自动失效）", list_view.get(idx, "run1", "t2") is None)
check("不存在的 rel → 不命中", list_view.get(idx, "run2", "t1") is None)
check("put 指纹变化 → 报改动", list_view.put(idx, "run1", "t2",
                                           {"report_ready": False}, "书名", {}) is True)
list_view.save(jd, idx)
back = list_view.load(jd)
check("落盘再读，条目还在", (back["entries"].get("run1") or {}).get("fin") == "t2")
check("条目里带三样事实",
      set(back["entries"]["run1"].keys()) >= {"fin", "flags", "title", "health"})
# P78：`at` 改成可选（默认不写，省 19KB），P77 的"必须有 at"随之改口径。
check("默认不写 at（P78 瘦身）", "at" not in back["entries"]["run1"])
n = list_view.prune(back, {"run1", "run9"})
check("剪枝：不存在的 rel 被清掉", n == 0 and "run1" in back["entries"])
idx2 = {"v": 1, "entries": {"gone": {"fin": "x", "flags": {}}, "run1": {}}}
check("剪枝：删掉不在 jobs 里的目录", list_view.prune(idx2, {"run1"}) == 1
      and "gone" not in idx2["entries"])

big = jd / list_view.VIEW_NAME
big.write_text("x" * (list_view.MAX_BYTES + 10), encoding="utf-8")
check("超大文件当读坏（不解析）", list_view.load(jd)["entries"] == {})

print("[3] _rel_fingerprints：索引是目录的事实，不是行的事实")
import server  # noqa: E402  （测试进程内导入；不改它的全局，下面直接打 handlers_jobs 的属性）
import handlers_jobs as HJ  # noqa: E402
from _src import src_norm  # noqa: E402  P189：handlers_jobs 已拆子包，断言按原字面比

jobs_map = {
    "j1": {"output_rel": r"output\a", "finished_at": "2026-01-01 10:00:00", "status": "done"},
    "j2": {"output_rel": r"output\a", "finished_at": "2026-01-01 10:05:00", "status": "done"},
    "j3": {"output_rel": r"output\b", "finished_at": "2026-01-01 10:00:00", "status": "running"},
    "j4": {"output_rel": "", "status": "done"},
}
fp = HJ._rel_fingerprints(jobs_map)
check("同一目录取最新 finished_at", fp[r"output\a"][0] == "2026-01-01 10:05:00", fp)
check("同一目录里有跑着的任务 → busy", fp[r"output\b"][1] is True)
check("没有产出目录的行不进指纹表", "" not in fp)
check("干净目录 busy=False", fp[r"output\a"][1] is False)

print("[4] _facts_for：只有指纹对上才信索引")
calls = {"n": 0}


def _fake_live(rel):
    calls["n"] += 1
    return ({"report_ready": True}, "现场算的书名", {"opened": 1})


HJ.facts._facts_live = _fake_live
HJ.facts._abs_run_dir = lambda rel: (Path(tmp) if rel else None)

idx = {"v": 1, "entries": {}}
dirty = []
f, t, h, src = HJ._facts_for("run1", {"status": "done"}, idx=idx, fin="t1",
                             terminal=True, dirty=dirty)
check("索引空 → 真算", src == "live" and calls["n"] == 1, (src, calls))
check("真算后写进内存索引", list_view.get(idx, "run1", "t1") is not None and dirty)
f, t, h, src = HJ._facts_for("run1", {"status": "done"}, idx=idx, fin="t1",
                             terminal=True, dirty=dirty)
check("第二次同指纹 → 命中索引", src == "index" and calls["n"] == 1, (src, calls["n"]))
check("命中时返回的是索引里的值", t == "现场算的书名" and f.get("report_ready") is True)
f, t, h, src = HJ._facts_for("run1", {"status": "done"}, idx=idx, fin="t2",
                             terminal=True, dirty=dirty)
check("指纹变了 → 重算", src == "live" and calls["n"] == 2)
f, t, h, src = HJ._facts_for("run1", {"status": "done"}, idx=idx, fin="t2",
                             fresh=True, terminal=True, dirty=dirty)
check("fresh 无视索引", src == "live" and calls["n"] == 3)
before = calls["n"]
f, t, h, src = HJ._facts_for("run2", {"status": "running"}, idx=idx, fin="t3",
                             terminal=False, dirty=dirty)
check("非终态不读索引", src == "live" and calls["n"] == before + 1)
check("非终态不写索引", "run2" not in (idx.get("entries") or {}))
HJ.facts._abs_run_dir = lambda rel: None
before = calls["n"]
HJ._facts_for("run3", {"status": "done"}, idx=idx, fin="t4", terminal=True, dirty=dirty)
check("目录不存在的行照样真算", calls["n"] == before + 1)
check("目录不存在不写索引（写了也没人读）", "run3" not in (idx.get("entries") or {}))

print("[5] 预热：只补缺的、跳过在跑的、顺手剪枝")
imported = list_view.load
jd2 = Path(tempfile.mkdtemp(prefix="p77_warm_"))
HJ.deps.JOBS_DIR = jd2
HJ.facts._abs_run_dir = lambda rel: (Path(tmp) if rel else None)
HJ.facts._facts_live = lambda rel: ({"report_ready": rel.endswith("a")}, "T-" + rel, {})

idx0 = {"v": 1, "entries": {}}
list_view.put(idx0, r"output\a", "2026-01-01 10:05:00", {"old": True}, "旧", {})
list_view.put(idx0, r"output\gone", "2026-01-01 09:00:00", {}, "", {})
list_view.save(jd2, idx0)
jobs_map2 = {
    "j1": {"output_rel": r"output\a", "finished_at": "2026-01-01 10:05:00", "status": "done"},
    "j2": {"output_rel": r"output\b", "finished_at": "2026-01-01 11:00:00", "status": "done"},
    "j3": {"output_rel": r"output\c", "finished_at": "", "status": "running"},
}
st = HJ._warm_list_views(jobs_map2, jobs_dir=jd2)
check("预热补了缺的那一个", st["built"] == 1, st)
check("已有的不重算、在跑的整体跳过（两项都计 skip）", st["skipped"] == 2, st)
check("没有坏目录", st["bad"] == 0, st)
check("剪掉已删目录", st["pruned"] == 1, st)
after = list_view.load(jd2)["entries"]
check("新目录进了索引", r"output\b" in after)
check("老目录保持原指纹", after[r"output\a"]["fin"] == "2026-01-01 10:05:00")
check("已删目录不在索引里", r"output\gone" not in after)

print("[6] 接线：列表接口、启动自愈、报告生成器")
hj = src_norm("handlers_jobs.py")  # P189：剥掉 _deps./_facts. 别名前缀
# P79 起：fresh 不再从空索引重建（那样配合支路过滤会把别的支路条目整批剪掉），
# 一律载入旧索引、本行强制真算后盖回去。断言改成新口径。
check("列表请求读一次汇总索引", "_idx = list_view.load(JOBS_DIR)" in hj)
check("命中失败的行算完塞回索引", "list_view.put(idx, rel, fin, flags, title, health)" in hj)
check("有改动才落盘", "if _dirty or _fresh_idx:" in hj)
check("fresh 时按全量 rel 剪枝重写",
      "list_view.prune(_idx, _keep_rels)" in hj and
      '_keep_rels = {(j.get("output_rel") or "") for j in jobs.values()}' in hj)
check("响应头带服务端耗时", '"X-Jobs-Ms"' in hj)
check("响应头带索引命中数", '"X-List-Idx"' in hj)
check("索引读写都在锁外", hj.index("_idx = list_view.load(JOBS_DIR)") > hj.index("with jobs_lock:"))
check("预热按目录归并", "fps = _rel_fingerprints(jobs_map)" in hj)

sv = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
check("对账结果带 slow 标记", '"slow": _el_ms > _mirror_slow_sec() * 1000.0' in sv)
check("慢的门槛可配", 'SHUOHAO_MIRROR_SLOW_SEC' in sv)
check("看门狗边跑边写 running/slow", '"running": True, "slow": True' in sv)
check("看门狗随对账启动", "_mirror_sync_watchdog" in sv and "mirror-sync-watchdog" in sv)
check("索引预热线程随服务启动", 'name="list-view-warm"' in sv)
check("索引预热可关", 'SHUOHAO_NO_LIST_VIEW' in sv)
check("同步对账也留账", 'mode="sync"' in sv)
check("新增 /api/boot 路由", "'/api/boot', '_h_get_boot'" in sv)
check("_send_json 支持附加响应头", "def _send_json(self, data, status=200, headers=None):" in sv)

hc = (ROOT / "webapp" / "handlers_config.py").read_text(encoding="utf-8")
check("boot 只读内存状态", "def _h_get_boot" in hc and "_MIRROR_SYNC_RESULT" in hc)
check("boot 报告索引预热结果", "_LIST_VIEW_WARM" in hc)

rm = (ROOT / "skills" / "shuohao-report" / "scripts" / "report.mjs").read_text(encoding="utf-8")
check("报告有判冻口径条", "export function renderHudBand" in rm)
check("报告自动找 run 目录的 talk_report.json", "readHudParams(runDir)" in rm)
check("口径条插在健康表之后", "${healthHtml}\n${hudHtml}" in rm)
check("口径弱时给警示", "rp-hb-warn" in rm)
check("外壳接收 hudHtml", "hudHtml = ''" in rm and "hudHtml, impactHtml" in rm)

print("[7] 判冻口径：抽稀片子不再被误报")
ct = (ROOT / "scripts" / "check_talk.py").read_text(encoding="utf-8")
check("口径按采样点算（step_px 已是每采样点步长，不再除 stride）",
      "_eff_px" not in ct and "_step_px = float(m.get(\"step_px\") or 0)" in ct)
check("抽稀提示在口径提示之前",
      ct.index("进度条按每 %d 帧抽一次判定") < ct.index("判冻口径偏弱：量化台阶"))
import check_talk as CT  # noqa: E402

# P114：口径警告的触发条件收紧了 —— 不只看台阶，还看「量化台阶占台阶多少」和
# 「窗口被拉到多长」。这两组用例保留原片（0.8px / 0.97px 都是真细），
# 但按旧尺子（quant 2px、窗口 3 帧）给字段，它仍然该报；
# 再补一组换成面积法口径（quant 0.2、窗口 2），同一片子就不该再报。
m_sparse = {"verdict": "ok", "max_jump_px": 3, "max_jump_steps": 1.0, "frozen_pct": 0.0,
            "frozen": 0, "series": 60, "stride": 4, "step_px": 0.8, "fps": 30, "samples": 60,
            "freeze_window": 3, "quant_px": 2.0}
p, w = CT.judge_hud(m_sparse)
check("抽稀 4 帧、每采样点 0.8px → 先报抽稀", "每 4 帧抽一次" in w[0], w)
check("同一片子也报口径偏弱（0.8px < 3px 是真的细）",
      any("口径偏弱" in x for x in w), w)
m_sparse_sub = dict(m_sparse)
m_sparse_sub.update({"freeze_window": 2, "quant_px": 0.2})
p, w2 = CT.judge_hud(m_sparse_sub)
check("换面积法口径（0.2px / 窗口 2）同一片子就不报了",
      not any("口径偏弱" in x for x in w2), w2)
check("但抽稀那条还在（它和口径是两件事）", any("每 4 帧抽一次" in x for x in w2), w2)
m_dense = {"verdict": "ok", "max_jump_px": 5, "max_jump_steps": 1.0, "frozen_pct": 0.0,
           "frozen": 0, "series": 60, "stride": 4, "step_px": 3.2, "fps": 30, "samples": 60,
           "freeze_window": 3, "quant_px": 2.0}
p, w = CT.judge_hud(m_dense)
check("抽稀 4 帧、每采样点 3.2px → 不报口径偏弱", not any("口径偏弱" in x for x in w), w)
m_thin = {"verdict": "ok", "max_jump_px": 2, "max_jump_steps": 1.0, "frozen_pct": 0.0,
          "frozen": 0, "series": 60, "stride": 1, "step_px": 0.97, "fps": 30, "samples": 60,
          "freeze_window": 3, "quant_px": 2.0}
p, w = CT.judge_hud(m_thin)
check("台阶 0.97px → 报口径偏弱（真实竖屏成片就这样）",
      any("口径偏弱" in x for x in w), w)
check("口径偏弱只进 warn 不进 problem", p == [], p)

print("\n" + "=" * 60)
if BAD:
    print("P77 批单测：%d 项通过，%d 项失败" % (N - len(BAD), len(BAD)))
    for b in BAD:
        print("  - " + b)
    sys.exit(1)
print("P77 批单测：%d 项通过，0 项失败" % N)
