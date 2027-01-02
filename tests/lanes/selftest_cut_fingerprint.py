#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""selftest_cut_fingerprint.py — P40：源目录指纹不再整库全读。

旧实现：C1 与 C4 各把源目录里每个文件读最多 8MB 做 sha256。样片目录只有一个
3MB 文件时不痛；换成几百个文件的素材库，光这两步就能吃掉几分钟——而它们要回答
的问题只有一个：**这条支路有没有往源目录里写过**。

这份测试钉三件事：
  ① 快速指纹（名字/大小/mtime）该抓到的都必须抓到（增删、大小变、内容变）
  ② 只碰时间戳不能冤枉成"源目录被改了"（这正是一味加严会犯的错）
  ③ 预算外的文件不许装成"已验"——三态里必须有 None

跑法（项目根目录）：
  PYTHONPATH=<root>\\scripts;<root>\\webapp <项目 python> tests\\lanes\\selftest_cut_fingerprint.py
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from _src import src_path      # noqa: E402  (P191 拆包后读碎片拼接)；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
from lanes import cut as CUT  # noqa: E402

FAILS = []
OK = [0]


def check(name, cond, detail=""):
    if cond:
        OK[0] += 1
        print("  ok   %s" % name)
    else:
        FAILS.append(name)
        print("  FAIL %s   %s" % (name, str(detail)[:400]))


def mk(folder, name, size, byte=b"a"):
    p = Path(folder) / name
    p.write_bytes(byte * size)
    return p


def touch(p, delta=5):
    t = time.time() + delta
    os.utime(p, (t, t))


def main():
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "src"
        src.mkdir()
        a = mk(src, "A.mp4", 200_000)
        b = mk(src, "B.mp4", 100_000)

        print("\n── 1. 快速指纹：稳定、只看 stat ───────────────────")
        f0 = CUT.fingerprint(src)
        f1 = CUT.fingerprint(src)
        check("同一目录两次算出的身份指纹相同", f0["quick"] == f1["quick"], (f0["quick"], f1["quick"]))
        check("数得清文件数", f0["count"] == 2, f0["count"])
        check("小目录内容哈希全覆盖（没有跳过）", f0["content_skipped"] == 0, f0)
        check("如实报读了多少钱", f0["content_hashed_bytes"] == 300_000, f0["content_hashed_bytes"])
        check("mode 说清是全覆盖", f0["mode"] == "quick+content", f0["mode"])

        print("\n── 2. 该抓到的都得抓到 ─────────────────────────────")
        v, lvl, why = CUT._zero_write_verdict(f0, CUT.fingerprint(src))
        check("什么都没动 → True/ok", v is True and lvl == "ok", (v, lvl, why))
        check("说明里点出没重算内容哈希", "没有重算内容哈希" in why, why)

        mk(src, "B.mp4", 100_000)
        touch(b, 30)
        v, lvl, why = CUT._zero_write_verdict(f0, CUT.fingerprint(src))
        check("只碰 mtime、内容没变 → 不冤枉（True/warn）", v is True and lvl == "warn", (v, lvl, why))
        check("并明说只有时间戳变了", "只有时间戳" in why, why)

        mk(src, "C.mp4", 10_000)
        v, lvl, why = CUT._zero_write_verdict(f0, CUT.fingerprint(src))
        check("新增文件 → False/fail", v is False and lvl == "fail", (v, lvl, why))
        check("新增点名", "C.mp4" in why, why)
        (Path(src) / "C.mp4").unlink()

        b.write_bytes(b"b" * 100_000)
        touch(b, 40)
        v, lvl, why = CUT._zero_write_verdict(f0, CUT.fingerprint(src))
        check("同大小改内容 → False/fail", v is False and lvl == "fail", (v, lvl, why))
        check("明说是内容变了（不是大小）", "内容变了" in why, why)

        b.write_bytes(b"b" * 120_000)
        touch(b, 50)
        v, lvl, why = CUT._zero_write_verdict(f0, CUT.fingerprint(src))
        check("改了大小 → False/fail", v is False and lvl == "fail", (v, lvl, why))
        check("大小变化点名到具体文件", "B.mp4" in why and "→" in why, why)

        (Path(src) / "A.mp4").unlink()
        v, lvl, why = CUT._zero_write_verdict(f0, CUT.fingerprint(src))
        check("删了文件 → False/fail", v is False and lvl == "fail", (v, lvl, why))

        print("\n── 3. 预算：目录再大也有上限 ───────────────────────")
        big = Path(td) / "big"
        big.mkdir()
        for i in range(12):
            mk(big, "V%02d.mp4" % i, 1024 * 1024)
        fb = CUT.fingerprint(big, budget=4 * 1024 * 1024)
        check("12 个 1MB：内容只读预算那几 MB",
              fb["content_hashed_bytes"] <= 4 * 1024 * 1024 + CUT.FP_FILE_CAP,
              fb["content_hashed_bytes"])
        check("确实跳过了预算外的文件", fb["content_skipped"] > 0, fb["content_skipped"])
        check("跳过时 mode 不再自称全覆盖", fb["mode"] == "quick+partial-content", fb["mode"])
        check("但 stat 清单还是全的（12 个都在）", fb["count"] == 12 and len(fb["files"]) == 12, fb["count"])
        check("目录总字节照实报", fb["bytes_total"] == 12 * 1024 * 1024, fb["bytes_total"])

        fb2 = CUT.fingerprint(big, budget=1)      # 极端预算：至少算一个文件，不能一个都不算
        check("预算为 1 字节时仍至少算 1 个文件", len(fb2["content"]) == 1, fb2["content"].keys())
        # 只碰时间戳：只补算被碰过的那几个（不该为了判它重算整库）
        touch(big / "V00.mp4", 70)
        t = time.perf_counter()
        fb3 = CUT.fingerprint(big, budget=4 * 1024 * 1024)
        _cost = time.perf_counter() - t
        v, lvl, why = CUT._zero_write_verdict(fb, fb3)
        check("只碰 1 个 mtime（大目录）→ 仍能验成 True/warn", v is True and lvl == "warn", (v, lvl, why))
        check("并明说只重算了被碰过的文件", "被碰过的文件逐个重算" in why and "其余 11" in why, why)
        check("这一判定没有重算整个目录（声称 1 个，不是 12 个）", "1 个被碰过" in why, why)
        # 被碰过的文件不在 C1 内容预算内 → 必须 None，不许装成验过
        touch(big / "V05.mp4", 80)
        fb4 = CUT.fingerprint(big, budget=1)
        v, lvl, why = CUT._zero_write_verdict(fb2, fb4)
        check("被碰的文件不在 C1 预算内 → None/warn（不装成验过）",
              v is None and "无法判定" in why, (v, lvl, why))

        print("\n── 3b. 碎文件：只按字节封顶是不够的 ─────────────────")
        many = Path(td) / "many"
        many.mkdir()
        for i in range(400):
            mk(many, "clip_%03d.mp4" % i, 4096)
        fm = CUT.fingerprint(many)
        check("400 个碎文件总字节才 1.6MB，也必须按个数封顶",
              fm["content_files"] == CUT.FP_FILE_COUNT, fm["content_files"])
        check("超出个数的记进 content_skipped", fm["content_skipped"] == 400 - CUT.FP_FILE_COUNT,
              fm["content_skipped"])
        check("count 仍是全目录（stat 一个都没漏）", fm["count"] == 400, fm["count"])
        check("文件个数上限不超过 200", CUT.FP_FILE_COUNT <= 200, CUT.FP_FILE_COUNT)

        focus = "clip_399.mp4"          # 排最后、正常情况下抢不到预算
        ff = CUT.fingerprint(many, budget=1024 * 1024, focus=[focus])
        check("focus 的文件一定在内容覆盖里（源片自己不能被跳过）", focus in ff["content"], list(ff["content"])[:3])

        print("\n── 4. 三态：验不成就说验不成 ───────────────────────")
        v, lvl, why = CUT._zero_write_verdict({}, CUT.fingerprint(src))
        check("没有 C1 指纹（旧任务）→ None", v is None and lvl == "warn", (v, lvl, why))
        check("并说清是缺数据不是缺检查", "没留下" in why, why)

        empty = Path(td) / "empty"
        empty.mkdir()
        fe = CUT.fingerprint(empty)
        check("空目录：0 个文件也不崩", fe["count"] == 0 and fe["quick"], fe)
        missing = CUT.fingerprint(Path(td) / "no-such-dir")
        check("目录不存在：给空清单，不抛", missing["count"] == 0, missing)

        print("\n── 5. 旧口径兼容（P34–P39 的 plan.json 没有 quick）──")
        legacy_dir = Path(td) / "legacy"
        legacy_dir.mkdir()
        mk(legacy_dir, "X.mp4", 50_000)
        oldfp = CUT.fingerprint_full(legacy_dir)
        check("旧口径函数仍在，且 digest 是内容哈希", bool(oldfp.get("digest")) and "quick" not in oldfp,
              oldfp)
        v, lvl, why = CUT._zero_write_verdict(oldfp, CUT.fingerprint(legacy_dir))
        check("旧指纹 + 没动 → True", v is True, (v, lvl, why))
        check("旧口径的比较用整目录内容哈希（不是 stat）", "旧口径" in why, why)
        mk(legacy_dir, "X.mp4", 50_000)
        touch(Path(legacy_dir) / "X.mp4", 60)   # 内容不变、只碰时间
        v, lvl, why = CUT._zero_write_verdict(oldfp, CUT.fingerprint(legacy_dir))
        check("旧口径下只碰时间也不喊被改", v is True, (v, lvl, why))

        print("\n── 6. 接线：C4 用三态、plan 存说明、页面分三档 ────")
        cu = (ROOT / "webapp" / "lanes" / "cut.py").read_text(encoding="utf-8")
        check("C4 走 _zero_write_verdict", "_zero_write_verdict(fp0, fp1)" in cu, "")
        check("plan 存零写入说明", 'plan["src_zero_write_note"] = zw_why' in cu, "")
        check("plan 存指纹代价", 'plan["src_fp_cost"]' in cu, "")
        check("None 时步骤是 warn 而不是 ok", 'if zero_write is None:' in cu, "")
        check("自检也不把 None 说成零写入", "源目录零写入没验成" in cu, "")
        hl = src_path("handlers_lanes.py").read_text(encoding="utf-8")
        check("接口给 zero_note", '"zero_note": plan.get("src_zero_write_note")' in hl, "")
        check("接口给 fp_cost", '"fp_cost": plan.get("src_fp_cost")' in hl, "")
        check("详情页把 None 归到 warns", "源目录零写入没验成" in hl, "")
        check("同一条警告不会在页面上出现两遍（去重）",
              "def _dedupe(" in hl and '"problems": _dedupe(problems)' in hl, "")
        js = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
        check("页面三档文案（零写入/变了/没验成）",
              "零写入</span>" in js and "变了！" in js and "没验成</span>" in js, "")
        check("页面显示指纹代价", "指纹代价" in js and "内容哈希" in js, "")

    print("\n%d 项通过 / %d 项失败" % (OK[0], len(FAILS)))
    if FAILS:
        print("失败项：" + "；".join(FAILS))
    out = ROOT / "output" / "_tests" / "p40"
    out.mkdir(parents=True, exist_ok=True)
    (out / "selftest-fingerprint.json").write_text(json.dumps(
        {"ok": OK[0], "fail": len(FAILS), "failed": FAILS,
         "at": time.strftime("%Y-%m-%d %H:%M:%S")}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
