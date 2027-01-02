# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P19 单测：口播侧「忽略已有产物重算」（talk_force）。

P18 在拆片侧做了同一件事；口播侧的病更重——T1 稿 / T2 语音 / T3 编排 / T4 图板 /
T5 成片与逐镜片段，每一步都是"产物比上游新就沿用"。同一个目录把语速从 +0% 改成
+25% 再交一次，整条链 5 个 skip、5 秒"完成"，出来的还是 +0% 的成片。

测五件事：
  1. 白名单：server.py 收了 talk_force（不然表单勾了到不了 cfg）
  2. _force 的写法兼容：True / "1" / "true" / "yes" 为真，False / "0" / "" / None 为假
  3. 六处 skip 判据都带 not _force(ctx)——防以后只改一半
  4. 行为：T2 上 force=0 skip 且不起子进程；force=1 真的起 voice_track
  5. 快照 req 记下 talk_force

不起 ffmpeg / 不连 edge-tts：T2 的子进程用假 ctx.run 顶掉。

直接跑：python tests/lanes/selftest_talk_force.py
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of  # noqa: E402  P185：talk.py 已拆成 9 个模块
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from lanes import talk as tk  # noqa: E402
from lanes.talk import view as _tk_view  # noqa: E402  P185：打桩要打真身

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
    def __init__(self, out, cfg=None, resume=True):
        self.output_path = Path(out)
        self.job_id = "jid-talk-force"
        self.resume = resume
        self.cfg = dict(cfg or {})
        self.steps = []
        self.errors = []
        self.warnings = []
        self.runs = []
        self.text = ""

    def notify(self):
        pass

    def run(self, name, args, timeout=None, beat=None, **kw):
        # P60：真 Ctx.run 多了 beat 关键字，假 Ctx 同步吞掉，否则埋点一加就报 TypeError
        self.runs.append({"name": name, "args": list(args), "beat": beat})
        # 冒充 voice_track 写产物：只为让 _fresh 下次看到更新的文件
        out = Path(args[args.index("--out") + 1])
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"engine": "stub", "total_sec": 3.0,
                                   "sentences": [{"i": 1, "text": "x", "dur": 3.0}]},
                                  ensure_ascii=False), encoding="utf-8")
        self.steps.append({"name": name, "status": "ok",
                           "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                           "finished_at": time.strftime("%Y-%m-%d %H:%M:%S")})
        return 0


def _mk_narration(out, older_than=None):
    out.mkdir(parents=True, exist_ok=True)
    p = out / "narration.json"
    p.write_text(json.dumps({"sentences": [{"i": 1, "text": "一句测试。", "chars": 5}]},
                            ensure_ascii=False), encoding="utf-8")
    if older_than is not None:
        old = time.time() - 600
        os.utime(p, (old, old))


def _bracket_block(s, needle, limit=20000):
    """取 needle 所在的那一个括号块（[ ] / { } / ( )），按括号配对，不按字符数截。

    原先这里写的是 `s[i:i+6500]`：只要白名单前面多插一个键，后面的键就被挤出窗口，
    测试报「没收到 talk_force」——而这跟 talk_force 有没有被收毫无关系。
    P129 加 codev_denoise 时正好把它从 6550 推到 6593，撞了这条。
    """
    i = s.find(needle)
    if i < 0:
        return ""
    cands = [s.find(ch, i) for ch in "[{("]
    cands = [k for k in cands if k >= 0]
    if not cands:
        return s[i:i + limit]
    st = min(cands)
    pair = {"[": "]", "{": "}", "(": ")"}[s[st]]
    depth, k = 0, st
    while k < len(s) and k - i < limit:
        if s[k] == s[st]:
            depth += 1
        elif s[k] == pair:
            depth -= 1
            if depth == 0:
                return s[i:k + 1]
        k += 1
    return s[i:i + limit]


def main():
    print("① 白名单")
    srv = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
    seg = _bracket_block(srv, "_PIPELINE_CFG_KEYS")
    check("_PIPELINE_CFG_KEYS 收 talk_force", '"talk_force"' in seg)
    check("拆片那一条 reverse_force 仍在（没有互相覆盖）", '"reverse_force"' in seg)
    check("取到的是整块（闭合了，不是截断的）", seg.endswith("}") or seg.endswith("]"), seg[-40:])

    print("② _force 的写法")
    def f(v):
        return tk._force(Ctx(".", cfg={"talk_force": v}))
    for v, want in [(True, True), ("1", True), ("true", True), ("YES", True), ("on", True),
                    (False, False), ("0", False), ("", False), (None, False), ("no", False)]:
        check("_force(%r) == %s" % (v, want), f(v) is want, "得到 %s" % f(v))
    check("cfg 里没这个键 → 假（老链路不受影响）", tk._force(Ctx(".")) is False)

    print("③ 六处 skip 判据都挂了 force")
    src = src_of("lanes/talk.py")
    n = len(re.findall(r'not _force\(ctx, "t[1-6]"\)', src))
    bare = len(re.findall(r"not _force\(ctx\)", src))
    keys = sorted(set(re.findall(r'not _force\(ctx, "(t[1-6])"\)', src)))
    check("六处 skip 都按 key 放行（T1..T5 + 逐镜 t5）", n == 6 and bare == 0,
          "带键 %d / 裸调 %d" % (n, bare))
    check("用的 key 就是 t1..t5", keys == ["t1", "t2", "t3", "t4", "t5"], str(keys))
    check("没有漏网的裸判据 ctx.resume and _fresh(",
          "ctx.resume and _fresh(" not in src)

    print("④ T2 行为：force=0 沿用 / force=1 重算")
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        _mk_narration(p)
        (p / "voice.json").write_text(json.dumps({"engine": "edge-tts", "total_sec": 3.0}),
                                      encoding="utf-8")
        c = Ctx(td, cfg={"talk_force": False, "talk_engine": "stub"})
        tk._t2_voice(c)
        check("force=0 → T2 skip", (c.steps[-1] if c.steps else {}).get("status") == "skip",
              str(c.steps)[:120])
        check("force=0 → 没起 voice_track", not c.runs)

    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        _mk_narration(p)
        (p / "voice.json").write_text(json.dumps({"engine": "edge-tts", "total_sec": 3.0}),
                                      encoding="utf-8")
        c = Ctx(td, cfg={"talk_force": True, "talk_engine": "stub", "talk_rate": "+25%"})
        tk._t2_voice(c)
        check("force=1 → 起了 voice_track", any("voice_track" in " ".join(r["args"]) for r in c.runs),
              str(c.runs)[:160])
        _a = " ".join(c.runs[0]["args"]) if c.runs else ""
        check("force=1 → 命令带上本次语速 --rate +25%", "--rate +25%" in _a, _a[-160:])
        check("force=1 → 没有记 skip", all(s.get("status") != "skip" for s in c.steps),
              str(c.steps)[:120])

    print("⑤ 快照 req 记下 talk_force")
    orig_view, orig_merge = _tk_view._view_from_disk, tk._snap.merge
    got = {}
    _tk_view._view_from_disk = lambda out: {
        "narration": {}, "voice": {}, "plan": {}, "sentences": [], "shots": [],
        "checks": [], "report": {}, "final": {"duration": 0},
    }
    tk._snap.merge = lambda out, jid, part, **kw: got.update(part)
    try:
        with tempfile.TemporaryDirectory() as td:
            c = Ctx(td, cfg={"talk_force": True, "talk_rate": "+25%", "talk_voice": "v1"})
            tk._snap_flush(c)
            req = (got.get("req") or {})
            check("req.talk_force = True", req.get("talk_force") is True, str(req)[:160])
            check("req.talk_rate 仍是原值", str(req.get("talk_rate")) == "+25%", str(req)[:160])

        got.clear()
        with tempfile.TemporaryDirectory() as td:
            c = Ctx(td, cfg={})
            tk._snap_flush(c)
            check("不勾时记 False（老任务/正常续跑行为不变）",
                  (got.get("req") or {}).get("talk_force") is False)
    finally:
        _tk_view._view_from_disk, tk._snap.merge = orig_view, orig_merge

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
