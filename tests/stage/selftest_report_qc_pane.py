# -*- coding: utf-8 -*-
"""QC 质检必须进总报告，且报告里得挂待检帧 / 基准卡图片。

两个真实缺陷（2026-11-28 用户反馈「QC质检图片没有显示出来 / QC质检报告
也没有在总报告中列出来」）：

  1. board.py::_render_run_reports 拼 pane_args 时漏了 --qc → 根 report.html
     永远没有 QC 面板，只有独立 qc-report.html。
  2. buildQCPane / character-qc cmdReport 只渲染文字表格，从不解析帧名对应
     的真实图片路径 → 就算面板出来了也没图可核对。

  3. QC 在 ⑧报告 之后跑；只有「重出过帧」才补渲染 → 纯 QC 无 fail 帧时
     总报告永远缺 QC 面板。要在 QC 报告生成后无条件补渲染一次。

纯函数 + 源码形状断言，不启动服务、不联网、不改文件。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402
from _src import src_of  # noqa: E402  P186：board 拆子包后源码走 src_of 拼接
sys.path.insert(0, str(WEBAPP))
import board  # noqa: E402

_fail = 0


def check(label, cond, detail=""):
    global _fail
    print(("PASS " if cond else "FAIL ") + label + (("  " + detail) if detail else ""))
    if not cond:
        _fail += 1
    return bool(cond)


def main():
    bd = src_of("board.py")
    ps = (WEBAPP / "pipeline_steps.py").read_text(encoding="utf-8")
    rm = (ROOT / "skills" / "shuohao-report" / "scripts" / "report.mjs").read_text(encoding="utf-8")
    cq = (ROOT / "skills" / "character-qc" / "scripts" / "character-qc.mjs").read_text(encoding="utf-8")

    # [1] 总报告拼参数真接上 --qc，且路径在 run 根（不是 frames/）
    start = bd.index("def _render_run_reports(")
    seg = bd[start:]
    end = seg.find("\n    env = env or os.environ.copy()")
    if end > 0:
        seg = seg[:end]
    check("总报告渲染段声明 qc-results.json", "qc_results_json = output_path / \"qc-results.json\"" in seg)
    check("总报告参数挂上 --qc", 'pane_args += ["--qc", str(qc_results_json)]' in seg,
          "漏传的话根 report.html 里没有 QC 面板")

    # [2] QC 跑完无条件补渲染总报告（不是只在 regen_total 时）
    qc_fn = ps[ps.index("def _S15_qc("):]
    qc_fn = qc_fn[:qc_fn.index("\ndef ")] if "\ndef " in qc_fn[1:] else qc_fn
    check("QC 报告生成后有补渲染", "⑧报告·QC后补渲染" in qc_fn)
    check("补渲染在 QC 报告命令之后", qc_fn.index("⑧报告·QC后补渲染") > qc_fn.index('"⑩QC报告"'))

    # [3] report.mjs 的 QC 面板真挂图，且路径按 run 根解析
    check("总报告 QC 面板扫图", "scanQCAssets" in rm and "qcRowImages" in rm)
    check("QC 面板输出 <img>", 'class="qc-thumb"' in rm)
    check("QC 面板用 run 根解析图", "buildQCPane(results, p, lang, dirname(jsonPath))" in rm)
    check("rebaseAssets 覆盖 href（点图看原图）", "poster|href" in rm)

    # [4] 独立 qc-report.html 也挂图
    check("独立 QC 报告渲染缩略图", 'class="qc-thumb"' in cq)
    check("独立报告按结果文件目录算图", "const runDir = dirname(file)" in cq)

    print("FAILED %d 项" % _fail if _fail else "ALL PASS")
    if _fail:
        sys.exit(1)


if __name__ == "__main__":
    main()
