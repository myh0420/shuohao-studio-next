# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P18 单测：「忽略已有产物重算」（reverse_force）。

要治的病：续跑里 R1/R2 的判据是"产物合格 + 比输入新就沿用"，于是同一个目录
只改切镜灵敏度再交一次，R1 被 skip、3 秒就"完成"，人看到的数一点没变——
分不清是"改了没用"还是"根本没重算"。

这里测四件事：
  1. 白名单：server.py 的 _PIPELINE_CFG_KEYS 里有 reverse_force，否则表单勾了不生效
  2. R1：force=0 + 产物合格 → skip；force=1 + 产物合格 → 不 skip，真的起子进程
  3. R2：同上（force=1 时不能因为"比 probe 新"就沿用）
  4. 快照 req：把 reverse_force 记进去，历史里能认出哪次是强制重算

不起 ffmpeg：probe_ok / pace_ok 打桩，测的是"要不要重算这个决定"。

直接跑：python tests/lanes/selftest_reverse_force.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from lanes import reverse as rv  # noqa: E402

FAILS = []
CHECKS = [0]


def check(name, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("  ok   %s" % name)
    else:
        FAILS.append("%s %s" % (name, detail))
        print("  FAIL %s %s" % (name, detail))


class Ctx:
    """够 _r1_probe / _r2_baseline 跑起来的假 ctx（不碰 ffmpeg）"""

    def __init__(self, out, cfg=None, resume=True):
        self.output_path = Path(out)
        self.job_id = "jid-force"
        self.resume = resume
        self.cfg = dict(cfg or {})
        self.steps = []
        self.errors = []
        self.warnings = []
        self.runs = []          # 记录起过哪些子进程
        self.notified = 0

    def notify(self):
        self.notified += 1

    def run(self, name, args, timeout=None):
        self.runs.append({"name": name, "args": list(args)})
        return None             # None = 已取消/不继续；_r1/_r2 会直接 return


def _touch_probe(out):
    out.mkdir(parents=True, exist_ok=True)
    (out / "probe.json").write_text(json.dumps({"media": {}, "shots": [], "shot_stats": {},
                                                "cut_sources": {}, "cuts": []}), encoding="utf-8")


def _touch_pace(out):
    (out / "pace_baseline.json").write_text(json.dumps({"shots": 7, "avg_shot_sec": 5.0}),
                                            encoding="utf-8")


def main():
    print("① 白名单")
    srv = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
    # P126：这段以前是"从 _PIPELINE_CFG_KEYS 起切 6000 字符"看，白名单里一加注释就把后面的键
    # 挤出窗口、误报"不在白名单"。改成按列表自身的边界截（从 `= [` 到行首的 `]`）。
    i = srv.find("_PIPELINE_CFG_KEYS = [")
    j = srv.find("\n]", i) if i >= 0 else -1
    seg = srv[i:j + 2] if (i >= 0 and j > i) else ""
    check("截到了白名单本体（不是空段）", len(seg) > 2000, "len=%d" % len(seg))
    check("_PIPELINE_CFG_KEYS 收 reverse_force", '"reverse_force"' in seg,
          "不在白名单里的话，表单勾了也进不了 cfg")
    check("白名单同时保留 reverse_scene（没被顺手改坏）", '"reverse_scene"' in seg)

    clip = ROOT / ".tmp" / "p17" / "E01_36s.mp4"
    has_clip = clip.is_file()

    # ── R1 ────────────────────────────────────────────────
    print("② R1：force=0 沿用 / force=1 重算")
    if not has_clip:
        print("  (skip) 找不到取样片 .tmp/p17/E01_36s.mp4，跳过 R1/R2 行为用例")
    else:
        orig_probe_ok, orig_pace_ok = rv.probe_ok, rv.pace_ok
        rv.probe_ok = lambda p, s=None, **k: (True, "7 镜 / 36.9s（打桩）")
        rv.pace_ok = lambda p, d: (True, "7 镜（打桩）")
        try:
            with tempfile.TemporaryDirectory() as td:
                _touch_probe(Path(td))
                c = Ctx(td, cfg={"reverse_src": str(clip), "reverse_force": False})
                rv._r1_probe(c)
                st = c.steps[-1] if c.steps else {}
                check("force=0 → R1 skip", st.get("status") == "skip", str(st)[:120])
                check("force=0 → 没起子进程", not c.runs, str(c.runs)[:120])

            with tempfile.TemporaryDirectory() as td:
                _touch_probe(Path(td))
                c = Ctx(td, cfg={"reverse_src": str(clip), "reverse_force": True, "reverse_scene": "0.45"})
                rv._r1_probe(c)
                st = c.steps[-1] if c.steps else {}
                check("force=1 → R1 不 skip（status 不是 skip）", st.get("status") != "skip",
                      str(st)[:120])
                check("force=1 → 真的起了 reverse_probe 子进程",
                      any("reverse_probe" in " ".join(r["args"]) for r in c.runs), str(c.runs)[:160])
                _args = " ".join(c.runs[0]["args"]) if c.runs else ""
                check("force=1 → 子进程命令带上了本次灵敏度 --scene 0.45",
                      "--scene 0.45" in _args, _args[-160:])
                check("force=1 → 子进程命令带上了参考片路径",
                      "--scene" in _args and "E01_36s.mp4" in _args, _args[-160:])

            # ── R2 ────────────────────────────────────────
            print("③ R3 画像：force=0 沿用 / force=1 重算")
            with tempfile.TemporaryDirectory() as td:
                p = Path(td)
                _touch_probe(p)
                _touch_pace(p)
                c = Ctx(td, cfg={"reverse_src": str(clip), "reverse_force": False})
                rv._r3_baseline(c)
                st = c.steps[-1] if c.steps else {}
                check("force=0 → R3 skip", st.get("status") == "skip", str(st)[:120])
                check("force=0 → R3 没起子进程", not c.runs)

            with tempfile.TemporaryDirectory() as td:
                p = Path(td)
                _touch_probe(p)
                _touch_pace(p)
                c = Ctx(td, cfg={"reverse_src": str(clip), "reverse_force": True, "reverse_scene": "0.45"})
                rv._r3_baseline(c)
                st = c.steps[-1] if c.steps else {}
                check("force=1 → R3 不 skip", st.get("status") != "skip", str(st)[:120])
                check("force=1 → 起了 pace_baseline 子进程",
                      any("pace_baseline" in " ".join(r["args"]) for r in c.runs), str(c.runs)[:160])
        finally:
            rv.probe_ok, rv.pace_ok = orig_probe_ok, orig_pace_ok

    # ── 快照 req ──────────────────────────────────────────
    print("④ 快照 req 记下 reverse_force")
    with tempfile.TemporaryDirectory() as td:
        c = Ctx(td, cfg={"reverse_src": "E:/x/a.mp4", "reverse_scene": "0.45",
                         "reverse_sheet": "8", "reverse_force": True})
        rv._snap_merge(c, {"media": {"shots": 11}})
        snap = rv._snap_path(c)
        doc = json.loads(snap.read_text(encoding="utf-8"))
        req = doc.get("req") or {}
        check("req.reverse_force = True", req.get("reverse_force") is True, str(req))
        check("req.reverse_scene 仍是原值", str(req.get("reverse_scene")) == "0.45", str(req))

    with tempfile.TemporaryDirectory() as td:
        c = Ctx(td, cfg={"reverse_src": "E:/x/a.mp4"})
        rv._snap_merge(c, {"media": {"shots": 7}})
        doc = json.loads(rv._snap_path(c).read_text(encoding="utf-8"))
        check("不传 force 时记为 False（老链路行为不变）",
              (doc.get("req") or {}).get("reverse_force") is False)

    print()
    if FAILS:
        print("FAILED %d / %d" % (len(FAILS), CHECKS[0]))
        for f in FAILS:
            print("  -", f)
        return 1
    print("ALL PASS (%d checks)" % CHECKS[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())

