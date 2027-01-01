#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P16 单测：把"这条是拿什么参数跑的"存下来 + 详情能取回。

三件事必须守住：
* 稿子优先用**这条任务记下的**，不能拿目录里的 input.txt 冒充（那是最后一次跑的）；
* 取不到就明说取不到（text_source 为空），前端才知道该提示用户核对；
* 参数要能穿过 load_talk_view 出到接口，光写进快照不算数。
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "webapp"))

from lanes import snapshot as sn          # noqa: E402
from lanes import talk as tk              # noqa: E402
import handlers_lanes as hl               # noqa: E402

OK = 0
FAIL = []


def check(name, cond, detail=""):
    global OK
    if cond:
        OK += 1
        print("  ok   " + name)
    else:
        FAIL.append(name)
        print("  FAIL " + name + ("　" + str(detail) if detail else ""))


tmp = Path(tempfile.mkdtemp(prefix="p16req-"))

print("\n── 快照里记参数：merge 不丢 ──")
out = tmp / "r1"
out.mkdir(parents=True, exist_ok=True)
sn.merge(out, "j1", {"req": {"talk_render": "pil", "aspect_ratio": "9:16",
                             "talk_baseline": "", "text": "第一句。"}}, lane="talk")
sn.merge(out, "j1", {"voice": {"total_sec": 3.2}}, lane="talk")
doc = sn.read_snap(out, "j1")
check("req 还在", (doc.get("req") or {}).get("talk_render") == "pil", doc.get("req"))
check("同一次跑后面的步骤不冲掉 req", (doc.get("req") or {}).get("text") == "第一句。", doc.get("req"))

print("\n── _talk_req：稿子优先用快照里的 ──")
(out / "input.txt").write_text("这是目录里最后一次跑的稿子。", encoding="utf-8")
req = hl._talk_req(out, {"req": doc["req"]})
check("text 取快照里的", req["text"] == "第一句。", req["text"])
check("text_source=snapshot", req["text_source"] == "snapshot", req["text_source"])
check("参数原样带出", req["talk_render"] == "pil" and req["aspect_ratio"] == "9:16", req)
check("text_bytes 是字节数不是字数", req["text_bytes"] == len("第一句。".encode("utf-8")), req["text_bytes"])

print("\n── 快照没记稿子：退回 input.txt，并说清来源 ──")
req2 = hl._talk_req(out, {"req": {"talk_render": "pil"}})
check("退回 input.txt", req2["text"] == "这是目录里最后一次跑的稿子。", req2["text"])
check("text_source=input.txt（前端据此提醒核对）", req2["text_source"] == "input.txt", req2["text_source"])

print("\n── 两边都没有：明说没有，不硬造 ──")
empty = tmp / "empty"
empty.mkdir()
req3 = hl._talk_req(empty, {})
check("text 为空", req3["text"] == "", req3["text"])
check("text_source 为空", req3["text_source"] == "", req3["text_source"])
check("text_bytes=0", req3["text_bytes"] == 0, req3)

print("\n── 超长稿：截断但标出来 ──")
big = tmp / "big"
big.mkdir()
long_text = "字" * 500
(big / "input.txt").write_text(long_text, encoding="utf-8")
req4 = hl._talk_req(big, {"req": {"text": long_text}})
check("200k 以内不标截断", req4["text_truncated"] is False, req4["text_truncated"])
check("长度没变", len(req4["text"]) == 500, len(req4["text"]))
huge = "字" * 200001
req5 = hl._talk_req(big, {"req": {"text": huge}})
check("超过 20 万字 → 截到 200000", len(req5["text"]) == 200000, len(req5["text"]))
check("并标 text_truncated=True", req5["text_truncated"] is True, req5["text_truncated"])

print("\n── 参数要穿过 load_talk_view ──")
view = tk.load_talk_view(out, "j1")
check("view 里有 req", (view.get("req") or {}).get("talk_render") == "pil", view.get("req"))
check("view 里 snapshot=True", view.get("snapshot") is True, view.get("snapshot"))
view2 = tk.load_talk_view(tmp / "nodir", "zzz")
check("没有快照时 req 是空字典（不是 None）", view2.get("req") == {}, view2.get("req"))

print()
if FAIL:
    print("TALK REQ UNIT: %d 项失败 / %d 项通过" % (len(FAIL), OK + len(FAIL)))
    for f in FAIL:
        print("  - " + f)
    sys.exit(1)
print("TALK REQ UNIT: ALL PASS（%d 项通过，0 项失败）" % OK)
