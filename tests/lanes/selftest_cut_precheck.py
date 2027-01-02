"""P37：轻剪辑的提交前体检（lane=cut）+ 填单覆盖二次确认，单测。

守两件事：
  1. **坏单在提交前就该被拦**：源片不在 / 单子解析不过 / 段数对不上 —— 这三类
     以前要等 C1 跑起来才被拒（白跑一趟、还建了个空目录）；
  2. **体检不许改盘**：它是只读的，跑完目录里不能多出任何文件。

外加前端那两处（体检接线、覆盖二次确认）的静态断言：node --check 之外的
"代码里真的有这段逻辑"。

跑法：
    PYTHONPATH=<root>\webapp;<root>\scripts <项目 python> tests\lanes\selftest_cut_precheck.py
"""
import hashlib
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from _src import src_path      # noqa: E402  (P191 拆包后读碎片拼接)；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
import handlers_lanes as HL            # noqa: E402

OUT = ROOT / "output" / "_tests" / "p37"
OUT.mkdir(parents=True, exist_ok=True)
SAMPLE = ROOT / "output" / "_tests" / "p33-src" / "E01_36s.mp4"
GOOD = "0-3.2\n7.8-12\n20.4-end"
BAD = "0-2\n1-3\n40-50"

_ok = 0
_bad = []
_rows = []


def check(label, cond, detail=""):
    global _ok
    if cond:
        _ok += 1
        print("  ok   %s" % label)
    else:
        _bad.append(label)
        print("  FAIL %s   %s" % (label, detail))


def digest(folder):
    h = hashlib.sha256()
    files = sorted(p for p in Path(folder).rglob("*") if p.is_file())
    for p in files:
        h.update(p.name.encode("utf-8"))
        h.update(p.read_bytes()[:4096])
    return h.hexdigest()[:16], len(files)


def main():
    t0 = time.time()
    tmp = Path(tempfile.mkdtemp(prefix="p37_"))
    try:
        # ── 1. 无目录：验单不依赖目录 ─────────────────────────
        r = HL._precheck("cut", "", {"cut_src": str(SAMPLE), "cut_edits": GOOD})
        check("无目录+好单：判 empty（可以提交）", r["verdict"] == "empty", r["verdict"])
        check("无目录+好单：给出源片与段数两条事实",
              {f["key"] for f in r["facts"]} == {"cut_src", "cut_plan"}, r["facts"])
        check("无目录+好单：没有任何告警", not r["alerts"], r["alerts"])

        r = HL._precheck("cut", "", {"cut_src": str(SAMPLE), "cut_edits": BAD})
        check("无目录+坏单：判 partial（会被拦）", r["verdict"] == "partial", r["verdict"])
        check("无目录+坏单：把 C1 的原话带出来（越界 + 重叠）",
              "超出片长" in r["alerts"][0]["text"] and "重叠" in r["alerts"][0]["text"],
              r["alerts"])

        r = HL._precheck("cut", "", {"cut_src": "E:\\nope\\nope.mp4", "cut_edits": GOOD})
        check("无目录+源片不存在：判 partial 且说源片",
              r["verdict"] == "partial" and "源片不存在" in r["alerts"][0]["text"], r["alerts"])
        r = HL._precheck("cut", "", {"cut_src": str(SAMPLE)})
        check("无目录+空剪辑单：判 partial 且说没单",
              r["verdict"] == "partial" and "没有剪辑单" in r["alerts"][0]["text"], r["alerts"])
        # 空剪辑单能退回 plan.json 里上次那张（老目录重跑）
        old = tmp / "old"
        old.mkdir(parents=True)
        (old / "plan.json").write_text(json.dumps(
            {"src": str(SAMPLE), "edits_raw": GOOD, "ranges": [{"dur": 20.766}]},
            ensure_ascii=False), encoding="utf-8")
        r = HL._precheck("cut", str(old), {"cut_src": str(SAMPLE)})
        check("老目录：表单没给单子时退回 plan.json 那张（不误判缺单）",
              r["verdict"] in ("warn", "done", "partial") and
              not any("没有剪辑单" in a["text"] for a in r["alerts"]), r["alerts"])

        # ── 2. 只读：体检不许动盘 ─────────────────────────────
        before = digest(old)
        HL._precheck("cut", str(old), {"cut_src": str(SAMPLE), "cut_edits": GOOD})
        after = digest(old)
        check("只读：体检前后目录指纹一致", before == after, (before, after))
        check("只读：没有新建目录",
              not (old / "parts").exists() and not (old / "final").exists())
        r = HL._precheck("cut", str(tmp / "never"), {"cut_src": str(SAMPLE), "cut_edits": GOOD})
        check("只读：体检不创建 output_dir", not (tmp / "never").exists())

        # ── 3. 有产物：覆盖与残缺都要说 ───────────────────────
        full = tmp / "full"
        (full / "parts").mkdir(parents=True)
        (full / "final").mkdir(parents=True)
        (full / "plan.json").write_text(json.dumps(
            {"src": str(SAMPLE), "edits_raw": GOOD,
             "ranges": [{"dur": 3.2}, {"dur": 4.2}, {"dur": 13.366}]}), encoding="utf-8")
        for i in (1, 2, 3):
            (full / "parts" / ("%02d.mp4" % i)).write_bytes(b"x" * 2048)
        (full / "final" / "E01.mp4").write_bytes(b"y" * 4096)
        r = HL._precheck("cut", str(full), {"cut_src": str(SAMPLE), "cut_edits": GOOD})
        check("有产物：判 warn 并明说会覆盖成片",
              r["verdict"] == "warn" and any("覆盖" in a["text"] for a in r["alerts"]),
              (r["verdict"], r["alerts"]))
        check("有产物：四行事实齐全（剪辑单/切段/成片/素材包）",
              [f["key"] for f in r["facts"]][-4:] == ["c1", "c2", "c3", "c4"],
              [f["key"] for f in r["facts"]])
        check("有产物：预测明说没有沿用（不骗人说会省几步）",
              r["predict"]["reuse"] == 0 and "没有沿用" in r["predict"]["text"],
              r["predict"])
        check("有产物：预测四步全重算", (r["predict"]["redo"] or 0) == 4, r["predict"]["rows"])
        check("有产物：抬头不说「忽略已有产物／强制重算」（这页没有那个开关）",
              "强制重算" not in (r["hint"] or "") and "忽略已有产物" not in (r["hint"] or "")
              and ("从头" in (r["hint"] or "") or "全跑" in (r["hint"] or "")),
              r["hint"])

        # 坏单 + 有产物目录：抬头必须说"会被拒"，不能只说"上次没跑完"
        r = HL._precheck("cut", str(full), {"cut_src": str(SAMPLE), "cut_edits": BAD})
        check("有产物+坏单：抬头改成「这张单现在提交会被拒」",
              r["verdict"] == "partial" and r["title"] == "这张单现在提交会被拒",
              (r["verdict"], r["title"]))
        check("有产物+坏单：提示只说 C1 会退回，不谈沿用",
              "C1" in (r["hint"] or "") and "沿用" not in (r["hint"] or ""), r["hint"])

        # 残缺：单子三段、只有两个片段
        (full / "parts" / "03.mp4").unlink()
        r = HL._precheck("cut", str(full), {"cut_src": str(SAMPLE), "cut_edits": GOOD})
        check("残缺：段数与片段数对不上要报 bad",
              any(a["level"] == "bad" and "只有 2 个片段" in a["text"] for a in r["alerts"]),
              r["alerts"])

        # 剪辑单和上次不同
        (full / "parts" / "03.mp4").write_bytes(b"x" * 2048)
        r = HL._precheck("cut", str(full), {"cut_src": str(SAMPLE),
                                           "cut_edits": "0-5\n5-10"})
        check("换单：提示会重写 plan.json、旧片段被删",
              any("不同" in a["text"] or "换了一条源片" in a["text"] for a in r["alerts"]),
              r["alerts"])

        # ── 4. 别的支路没被带坏 ───────────────────────────────
        rt = HL._precheck("talk", "", {})
        check("回归：talk 无目录仍是「需要目录」的老行为（不因 cut 改动而变）",
              rt["verdict"] == "empty" and rt["lane"] == "talk", rt)
        rv = HL._precheck("reverse", str(tmp / "rv"), {})
        check("回归：reverse 仍按老逻辑（无目录 → empty）", rv["verdict"] == "empty", rv)

        # ── 5. 接口与前端接线 ─────────────────────────────────
        srv = src_path("handlers_lanes.py").read_text(encoding="utf-8")
        js = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
        check("接口：precheck 白名单已含 cut",
              '"talk", "reverse", "cut"' in srv)
        check("接口：cut 允许不填 output_dir",
              'if lane == "cut":' in srv and "还没填输出目录也要能验单" in srv)
        check("前端：submitCut 里有体检门", "precheckGate('cut'" in js)
        check("前端：cut 允许无目录体检", "lane !== 'cut'" in js)
        check("前端：cut 每次全跑不该拦人（无告警时直接过）",
              "p.verdict === 'empty' && !(p.alerts || []).length" in js)
        check("前端：没有强制重算复选框的支路不画那个按钮",
              "${p.force_key ?" in js)
        check("前端：填单覆盖二次确认（不用原生弹窗）",
              "再点一次就覆盖" in js and
              not any(l.strip().startswith(("window.confirm(", "if (window.confirm"))
                      for l in js.splitlines()))
        check("前端：确认态 6 秒后自己回退",
              "S.cutFillTimer = setTimeout" in js and "}, 6000)" in js)
        check("前端：记下「这张是机器填的」", "S.cutFilled = $('cutEdits').value" in js)

        rep = {"ok": _ok, "fail": len(_bad), "failed": _bad,
               "sec": round(time.time() - t0, 1),
               "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        (OUT / "selftest-precheck.json").write_text(
            json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
        print("\n%d 项通过 / %d 项失败 · %.1fs" % (_ok, len(_bad), time.time() - t0))
        if _bad:
            print("失败项：" + "；".join(_bad))
        return 0 if not _bad else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
