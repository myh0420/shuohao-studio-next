# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P51 单测：T4 那笔账（探针缓存 + 子进程自付的导入）记不记得住、说没说清。

为什么单测这个：这批改的两处都是"省时间"的改动，而省时间的改动最容易悄悄错——
缓存键少一个字段就会命中过期结论（用户装了 Chrome，页面还坚持说没有）；
缓存不过期就会把一次偶发失败记一辈子；账算错了页面会理直气壮地报假数。
逐条钉住：
  - 第一次探针真起子进程，第二次同 key 不再起（只调用一次 subprocess.run）
  - 失败也缓存，但 TTL 更短；ttl=0 关掉缓存，每次都真探
  - 脚本 mtime / NODE_PATH 变了 → 缓存不命中（结论确实可能变）
  - 缓存最多留 8 条（env 反复变不会无限长）
  - `_finish_t4` 把探针 + 子进程 timing + 墙钟并成 frames/t4.json
  - `_t4_note` 四种情形各说各的话；没文件/坏文件不抛，返回空
  - 前端那行确实渲染 note（不需要新 UI，但别被后来的改动吞掉）

直接跑：python tests/lanes/selftest_talk_probe.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path    # noqa: E402  P185：talk.py 已拆成 9 个模块；P191 拆包后读碎片拼接
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

import handlers_lanes as hl               # noqa: E402
from lanes import talk as ltalk           # noqa: E402

FAILS = []
CHECKS = [0]


def check(name, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("  ok   %s" % name)
    else:
        FAILS.append("%s %s" % (name, detail))
        print("  FAIL %s %s" % (name, detail))


class FakeRun:
    """替掉 talk.subprocess.run：记次数，按预设返回 rc。"""

    def __init__(self, rc=0, sleep=0.0, out="", err=""):
        self.calls = 0
        self.rc = rc
        self.sleep = sleep
        self.out = out
        self.err = err

    def __call__(self, args, **kw):
        self.calls += 1
        if self.sleep:
            time.sleep(self.sleep)

        class R:
            returncode = self.rc
            stdout = self.out
            stderr = self.err
        return R()


def reset(cache=True):
    ltalk._PROBE_CACHE.clear()
    ltalk._PROBE_STAT.update({"ms": None, "cached": False, "at": 0.0})
    if cache:
        return
    ltalk._PROBE_CACHE.clear()


def main():
    # 探针依赖 scene_render_pw.js 存在 + 能找到 node，本机都有；找不到就跳过这组，
    # 免得单测在别的机器上误报（但要把原因说出来，别静默跳过）。
    has_js = (ROOT / "scripts" / "scene_render_pw.js").is_file()
    import shutil as _sh
    has_node = bool(_sh.which("node"))

    print("① 首次真探 / 第二次命中缓存（不再起 Chrome）")
    real_run = ltalk.subprocess.run
    if not (has_js and has_node):
        print("  -- 缺 node 或 scene_render_pw.js，跳过真探这组（本机应两者都有）")
    else:
        fake = FakeRun(rc=0, sleep=0.05)
        ltalk.subprocess.run = fake
        try:
            reset()
            ok1, why1 = ltalk._html_probe_ok()
            ms1, c1 = ltalk._PROBE_STAT["ms"], ltalk._PROBE_STAT["cached"]
            ok2, why2 = ltalk._html_probe_ok()
            ms2, c2 = ltalk._PROBE_STAT["ms"], ltalk._PROBE_STAT["cached"]
            check("第一次探通", ok1 is True, str((ok1, why1)))
            check("第一次真起了子进程（调用 1 次）", fake.calls == 1, str(fake.calls))
            check("第一次记了耗时（>0）", ms1 and ms1 > 0, str(ms1))
            check("第一次不是缓存", c1 is False, str(c1))
            check("第二次同样探通", ok2 is True)
            check("第二次没有再起子进程（调用仍 1 次）", fake.calls == 1, str(fake.calls))
            check("第二次记的是缓存命中", c2 is True, str(c2))
            check("缓存命中记 0ms", ms2 == 0.0, str(ms2))

            print("①b ttl=0 关缓存：每次都真探")
            reset()
            fake.calls = 0
            ltalk._html_probe_ok(0)
            ltalk._html_probe_ok(0)
            check("ttl=0 每次都起子进程", fake.calls == 2, str(fake.calls))
            check("ttl=0 一条都不缓存", len(ltalk._PROBE_CACHE) == 0, str(ltalk._PROBE_CACHE))

            print("② 失败也缓存，但 TTL 更短")
            ltalk.subprocess.run = FakeRun(rc=3, out="", err="playwright 没装\n")
            reset()
            ok, why = ltalk._html_probe_ok()
            check("失败返回 False", ok is False)
            check("失败带原因", "playwright 没装" in why, why)
            check("失败进缓存", len(ltalk._PROBE_CACHE) == 1, str(len(ltalk._PROBE_CACHE)))
            ltalk._html_probe_ok()
            check("失败第二次不再起子进程", ltalk.subprocess.run.calls == 1,
                  str(ltalk.subprocess.run.calls))
            # 把时间戳往回拨 130s（越过 PROBE_TTL_BAD=120，但没到 PROBE_TTL_OK=600）
            for k in ltalk._PROBE_CACHE:
                ltalk._PROBE_CACHE[k]["at"] -= 130
            ltalk.subprocess.run.calls = 0
            ltalk._html_probe_ok()
            check("过了失败 TTL 就重探", ltalk.subprocess.run.calls == 1,
                  str(ltalk.subprocess.run.calls))
            # 通了的结论不会在同一个 130s 点过期
            ltalk.subprocess.run = FakeRun(rc=0)
            reset()
            ltalk._html_probe_ok()
            for k in ltalk._PROBE_CACHE:
                ltalk._PROBE_CACHE[k]["at"] -= 130
            ltalk.subprocess.run.calls = 0
            ltalk._html_probe_ok()
            check("通的结论 130s 内仍命中（成功 TTL 更长）",
                  ltalk.subprocess.run.calls == 0, str(ltalk.subprocess.run.calls))

            print("③ 结论可能变的东西必须进缓存键")
            ltalk.subprocess.run = FakeRun(rc=0)
            reset()
            ltalk._html_probe_ok()
            key0 = list(ltalk._PROBE_CACHE)[0]
            check("键里记着当时的 NODE_PATH",
                  key0[4] == ltalk.os.environ.get("NODE_PATH", ""), str(key0))
            check("键里记着脚本 mtime（非 0）", key0[1] != 0, str(key0))
            old = ltalk.os.environ.get("NODE_PATH")
            ltalk.os.environ["NODE_PATH"] = "Z:\\nope\\node_modules"
            ltalk.subprocess.run.calls = 0
            ltalk._html_probe_ok()
            check("NODE_PATH 改了 → 不命中旧结论", ltalk.subprocess.run.calls == 1,
                  str(ltalk.subprocess.run.calls))
            if old is None:
                ltalk.os.environ.pop("NODE_PATH", None)
            else:
                ltalk.os.environ["NODE_PATH"] = old
            check("键里带 node 与 chrome 位置",
                  len(key0) == 5 and isinstance(key0[2], str), str(key0))

            print("④ 缓存最多留 8 条")
            reset()
            for i in range(11):
                ltalk.os.environ["NODE_PATH"] = "X%d" % i
                ltalk.subprocess.run = FakeRun(rc=0)
                ltalk._html_probe_ok()
            check("缓存条数钉在 8", len(ltalk._PROBE_CACHE) == 8, str(len(ltalk._PROBE_CACHE)))
            if old is None:
                ltalk.os.environ.pop("NODE_PATH", None)
            else:
                ltalk.os.environ["NODE_PATH"] = old
        finally:
            ltalk.subprocess.run = real_run
            reset()

    print("⑤ _finish_t4：探针 + 子进程 timing + 墙钟并成一份账")
    with tempfile.TemporaryDirectory() as td:
        frames = Path(td) / "frames"
        frames.mkdir(parents=True, exist_ok=True)
        (frames / "timing.json").write_text(json.dumps(
            {"channel": "html", "frames": 84, "import_ms": 461.2, "work_ms": 21134.5,
             "proc_ms": 21595.7, "at": "2026-12-22 20:01:00"}), encoding="utf-8")
        rec = ltalk._finish_t4(frames, "html", 5980.4, False, 21903.1)
        check("文件落在 frames/t4.json", (frames / "t4.json").is_file())
        check("记着通道", rec.get("mode") == "html", str(rec.get("mode")))
        check("记着探针毫秒", rec.get("probe_ms") == 5980.4, str(rec.get("probe_ms")))
        check("记着探针是否缓存", rec.get("probe_cached") is False)
        check("记着整段墙钟", rec.get("wall_ms") == 21903.1, str(rec.get("wall_ms")))
        ch = rec.get("child") or {}
        check("子进程账并进来：自付导入", ch.get("import_ms") == 461.2, str(ch))
        check("子进程账并进来：干活", ch.get("work_ms") == 21134.5, str(ch))
        check("子进程账并进来：帧数", ch.get("frames") == 84, str(ch))
        check("带时间戳", bool(rec.get("at")), str(rec.get("at")))

        print("⑤b 子进程没交 timing.json 也不抛")
        frames2 = Path(td) / "frames2"
        frames2.mkdir(parents=True, exist_ok=True)
        rec2 = ltalk._finish_t4(frames2, "pil", None, False, 3000.0)
        check("child 为空", rec2.get("child") == {}, str(rec2.get("child")))
        check("没探针时 probe_ms 是 None", rec2.get("probe_ms") is None, str(rec2.get("probe_ms")))
        print("⑤c 沿用上次渲染也要留一句")
        ltalk._write_t4(frames2, {"mode": "html", "skipped": True})
        d = json.loads((frames2 / "t4.json").read_text(encoding="utf-8"))
        check("skipped 落盘", d.get("skipped") is True, str(d))

    print("⑥ _t4_note：四种情形四句话")
    with tempfile.TemporaryDirectory() as td:
        out = Path(td)
        job = {"output_dir": str(out), "lane": "talk"}
        check("没有 t4.json → 空（不抛）", hl._t4_note(job) == "", hl._t4_note(job))

        (out / "frames").mkdir(parents=True, exist_ok=True)
        (out / "frames" / "t4.json").write_text("{坏 json", encoding="utf-8")
        check("坏 json → 空（不抛）", hl._t4_note(job) == "", hl._t4_note(job))

        (out / "frames" / "t4.json").write_text(json.dumps({
            "mode": "html", "probe_ms": 5980.4, "probe_cached": False, "wall_ms": 21903.1,
            "child": {"channel": "html", "import_ms": 461.2, "work_ms": 21134.5,
                      "proc_ms": 21595.7, "frames": 84}}), encoding="utf-8")
        n1 = hl._t4_note(job)
        check("现探：写明起了 Chrome", "探针 6.0s（起了一次 Chrome）" in n1, n1)
        check("现探：写明子进程自付导入", "子进程 21.9s = 自付导入 461ms + 干活 21.1s" in n1, n1)
        check("现探：带通道", n1.startswith("通道 html"), n1)

        (out / "frames" / "t4.json").write_text(json.dumps({
            "mode": "html", "probe_ms": 0.0, "probe_cached": True, "wall_ms": 19800.0,
            "child": {"channel": "html", "import_ms": 470.0, "work_ms": 19280.0}},
            ), encoding="utf-8")
        n2 = hl._t4_note(job)
        check("缓存命中：说清这一轮没再起 Chrome", "缓存命中" in n2 and "Chrome" in n2, n2)

        (out / "frames" / "t4.json").write_text(json.dumps({
            "mode": "pil", "probe_ms": None, "probe_cached": False, "wall_ms": 2600.0,
            "child": {}}), encoding="utf-8")
        n3 = hl._t4_note(job)
        check("配置写死通道：说没探", "没探" in n3, n3)
        check("子进程没交账也不装懂", "没交账" in n3 and "2.6s" in n3, n3)

        (out / "frames" / "t4.json").write_text(json.dumps(
            {"mode": "html", "skipped": True}), encoding="utf-8")
        n4 = hl._t4_note(job)
        check("沿用：说清没重渲", "沿用上次渲染" in n4 and "没重渲" in n4, n4)

        print("⑥b _timeline 把它挂到 t4 那一行（别的行不动）")
        tl = {"loop": 1, "rows": [{"key": "t4", "label": "T4 图板渲染", "sec": 21, "note": ""},
                                  {"key": "t5", "label": "T5 合成", "sec": 3, "note": ""}]}

        class J(dict):
            pass
        jobs = J({"output_dir": str(out), "lane": "talk"})
        (out / "frames" / "t4.json").write_text(json.dumps({
            "mode": "html", "probe_ms": 6100.0, "probe_cached": False, "wall_ms": 22000.0,
            "child": {"import_ms": 460.0, "work_ms": 21300.0}}), encoding="utf-8")
        real_cut = hl.timeline._cut_timeline
        hl.timeline._cut_timeline = lambda job, tally=None: json.loads(json.dumps(tl))
        try:
            got = hl._timeline(jobs)
        finally:
            hl.timeline._cut_timeline = real_cut
        t4 = [r for r in got["rows"] if r["key"] == "t4"][0]
        t5 = [r for r in got["rows"] if r["key"] == "t5"][0]
        check("t4 行有脚注", "探针" in (t4.get("note") or ""), str(t4))
        check("t5 行没被顺手写脏", t5.get("note") == "", str(t5))

    print("⑦ 前端：时间账那一行本来就渲染 note（这批不用改 UI）")
    js = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
    check("行 note 有渲染位置", "${esc(r.note || '')}" in js)
    py = src_path("handlers_lanes.py").read_text(encoding="utf-8")
    check("_t4_note 只有一处定义", py.count("def _t4_note(") == 1)
    check("_timeline 里挂了 _t4_note", "_t4_note(job)" in py)
    tk = src_of("lanes/talk.py")
    check("探针缓存键含 NODE_PATH（换环境不命中）", 'os.environ.get("NODE_PATH"' in tk)
    check("探针有可关闭的开关（ttl<=0）", "ttl_ok > 0" in tk)
    for f in ("talk_render.py", "talk_render_html.py"):
        s = (ROOT / "scripts" / f).read_text(encoding="utf-8")
        check("%s 里量了 import_ms" % f, "IMPORT_MS" in s)
        check("%s 写了 timing.json" % f, "timing.json" in s)

    print()
    if FAILS:
        print("FAILED %d / %d" % (len(FAILS), CHECKS[0]))
        for x in FAILS:
            print("  -", x)
        return 1
    print("ALL PASS (%d checks)" % CHECKS[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
