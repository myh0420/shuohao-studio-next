# -*- coding: utf-8 -*-
"""④b 出图必须逐张回报进度（2026-12-16 报障回归）。

现场：④b 场景道具在步骤表里只有一行「运行中…」，而网关其实在正常出图
（S01~S04、P01~P03 陆续落盘）。父进程 run_checked 只会解析 stdout 的
`[done/total]`，子进程不打印 → job["progress"] 永远空 → 前端无进度条、
无 ETA，看着就像卡死。

判据：
  [1] 有提示词的条目才计入 total（无提示词的条目不算数，也不占进度）
  [2] 每张图结束（成功/失败/已提交异步）都推进一格，编号连续 1..N
  [3] 失败也推进（否则一批里有失败项时进度永远到不了 N）
  [4] only_ids 过滤后 total 同步收窄
  [5] 4b 步骤带 progress_label + 空闲续期（结构锁）

用法：python tests/image/selftest_image_progress_lines.py
"""
import io
import json
import re
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT  # noqa: E402

sys.path.insert(0, str(ROOT / "scripts"))
import provider_gen as pg  # noqa: E402
from _src import src_of  # noqa: E402  P188 拆包后按碎片清单拼源码

passed = 0
failures = []


def check(cond, label, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failures.append("%s %s" % (label, detail))


PROG_RE = re.compile(r"^\[(\d+)/(\d+)\]", re.M)


def _art(tmp):
    art = {
        "scenes": [
            {"id": "S01", "name": "演武台", "image": {"prompt": "wide shot"}},
            {"id": "S02", "name": "思过崖", "image": {"prompt": "cliff"}},
            {"id": "S03", "name": "无提示词", "image": {"prompt": "  "}},
        ],
        "props": [
            {"id": "P01", "name": "衡律鞭", "image": {"prompt": "whip, white bg"}},
            {"id": "P02", "name": "死气", "image": {"prompt": "black mist"}},
        ],
    }
    p = Path(tmp) / "art.json"
    p.write_text(json.dumps(art, ensure_ascii=False), encoding="utf-8")
    return p, art


def _run(art_file, outdir, fail_ids=(), only_ids=None):
    def gen_func(prompt, neg, size):
        if any(k in prompt for k in fail_ids):
            raise RuntimeError("boom")
        return b"\x89PNG fake"

    buf = io.StringIO()
    with redirect_stdout(buf):
        pg.gen_images_from_art(gen_func, str(art_file), str(outdir), only_ids=only_ids)
    return buf.getvalue()


def test_progress_shape():
    with tempfile.TemporaryDirectory() as td:
        art_file, _ = _art(td)
        out = _run(art_file, Path(td) / "out")
    hits = [(int(a), int(b)) for a, b in PROG_RE.findall(out)]
    check(hits and hits[0] == (0, 4), "首行 [0/4]（无提示词条目不计入）", str(hits[:2]))
    seq = [d for d, _ in hits]
    check(seq == sorted(seq), "编号单调递增", str(seq))
    finished = [d for d, _ in hits if d > 0]
    check(finished == [1, 2, 3, 4], "四张图各推进一格且连续", str(finished))
    check(all(t == 4 for _, t in hits), "total 恒为 4", str(hits))


def test_failure_advances():
    with tempfile.TemporaryDirectory() as td:
        art_file, _ = _art(td)
        out = _run(art_file, Path(td) / "out", fail_ids=("cliff",))
    seq = [int(d) for d, _ in PROG_RE.findall(out)]
    check(seq[-1] == 4 if seq else False, "有失败项也推进到 N", str(seq))
    check(seq == [0, 1, 2, 3, 4], "失败项不漏格", str(seq))


def test_only_ids():
    with tempfile.TemporaryDirectory() as td:
        art_file, _ = _art(td)
        out = _run(art_file, Path(td) / "out", only_ids=["P02"])
    hits = [(int(a), int(b)) for a, b in PROG_RE.findall(out)]
    check(hits and hits[0] == (0, 1) and hits[-1] == (1, 1), "补图时 total 收窄到 1", str(hits))


def test_pipeline_wiring():
    src = (ROOT / "webapp" / "pipeline_steps.py").read_text(encoding="utf-8")
    i = src.find('run("④b场景道具"')
    check(i > 0, "找到 ④b 步骤")
    seg = src[i:i + 1200] if i > 0 else ""
    check('progress_label="④b场景道具"' in seg, "④b 传入 progress_label")
    check("progress_idle_timeout=" in seg, "④b 带空闲续期，慢图不被固定预算误杀")
    pv = src_of("scripts/provider_gen.py")
    check("[%d/%d] %s %s %s" in pv, "provider_gen 打印 [done/total] 进度行")


def main():
    test_progress_shape()
    test_failure_advances()
    test_only_ids()
    test_pipeline_wiring()
    if failures:
        print("✗ %d 项失败：" % len(failures))
        for f in failures:
            print("  -", f)
        return 1
    print("✓ %d 项自测全部通过" % passed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
