# -*- coding: utf-8 -*-
"""⑧关键帧必须在「跑的时候」就出现在步骤表里，并实时报进度（2026-12-17 报障回归）。

现场：stage_plan 跳过 ④~⑦、直接跑 ⑧ 时，界面在 ⑦分镜(阶段跳过) 之后什么都没有，
而网关其实在源源不断出图（E01 一集 16 张、并发 4）。原因两层：
  1) `board._generate_keyframes` 把 `⑧关键帧-E01` 这一行**放在 run_checked 返回之后**
     才 append —— 十几分钟的出图期间步骤表里完全没有该步骤；
  2) 脚本不发 `[done/total]` 进度行 —— 即便有步骤行，也只是「运行中…」不动。

判据：
  [1] 函数体内：`steps.append(_st)` 出现在 run_checked 之前（running 行先挂上）
  [2] 函数体内只有一个步骤名 f-string（不得前后各 append 一次造重复行）
  [3] run_checked 传 progress_label=_st_name 与 progress_idle_timeout
  [4] agnes_keyframes.py：`[0/total]` 起始行 + 逐张 `[done/total]`
  [5] 推进行在成功/失败/异步三分支之后统一执行（失败也推进）

用法：python tests/image/selftest_keyframe_progress_steps.py
"""
import ast
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402
from _src import src_of  # noqa: E402  P186：board 拆子包后源码走 src_of 拼接

passed = 0
failures = []


def check(cond, label, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failures.append("%s %s" % (label, detail))


def _fn_src(path, name):
    # P186：path 可为仓库相对路径（str）—— board 拆成子包后要拼接碎片才能拿到函数体
    src = src_of(path) if isinstance(path, str) else path.read_text(encoding="utf-8")
    tree = ast.parse(src)
    fn = next((n for n in ast.walk(tree)
               if isinstance(n, ast.FunctionDef) and n.name == name), None)
    if fn is None:
        return None
    lines = src.splitlines()
    return "\n".join(lines[fn.lineno - 1:fn.end_lineno])


def test_board_step_before_run():
    seg = _fn_src("board.py", "_generate_keyframes")
    check(seg is not None, "找到 _generate_keyframes")
    if not seg:
        return
    check("steps.append(_st)" in seg, "先挂 running 行 steps.append(_st)")
    i_append = seg.find("steps.append(_st)")
    i_run = seg.find("run_checked(job_id, args")
    check(i_run > 0, "找到 run_checked 调用")
    check(i_append > 0 and i_run > 0 and i_append < i_run,
          "append 在 run_checked 之前", "append=%s run=%s" % (i_append, i_run))
    check(seg.count("steps.append(_st)") == 1, "函数内只 append 一次步骤对象",
          str(seg.count("steps.append(_st)")))
    # 旧实现（报障来源）：返回后才 append 一行带名字的步骤 → 出图期间界面上没有该步
    check('steps.append({"name": f"⑧关键帧-E{int(ep):02d}"' not in seg,
          "不再用「跑完才 append」的旧写法")
    check('_st["status"] = "ok" if r.returncode == 0 else "warn"' in seg,
          "结束后就地翻 status")


def test_progress_label_wired():
    seg = _fn_src("board.py", "_generate_keyframes") or ""
    check("progress_label=_st_name" in seg, "run_checked 传 progress_label=_st_name")
    check("progress_idle_timeout=900" in seg, "run_checked 带空闲续期 900s")


def test_script_progress_lines():
    src = (ROOT / "skills" / "character-refs" / "scripts" / "agnes_keyframes.py").read_text(encoding="utf-8")
    check('[0/%d] 本集待出图 %d 张' in src, "起始 [0/total] 行")
    check('prog["total"] = len(tasks)' in src, "total 取本集实际待出图数")
    check('log("[%d/%d] %s %s"' in src, "逐张 [done/total] 推进行")
    fn_src = _fn_src(ROOT / "skills" / "character-refs" / "scripts" / "agnes_keyframes.py",
                     "finish_one")
    check(fn_src is not None, "找到 finish_one")
    if fn_src:
        idx_tick = fn_src.find('prog["done"] += 1')
        idx_fail = fn_src.find("failed += 1")
        idx_ok = fn_src.find("done += 1")
        check(idx_tick > 0, "存在统一推进行")
        check(idx_fail > 0 and idx_ok > 0 and idx_tick > max(idx_fail, idx_ok),
              "推进行在成功/失败分支之后统一执行",
              "tick=%s ok=%s fail=%s" % (idx_tick, idx_ok, idx_fail))


def main():
    test_board_step_before_run()
    test_progress_label_wired()
    test_script_progress_lines()
    if failures:
        print("✗ %d 项失败：" % len(failures))
        for f in failures:
            print("  -", f)
        return 1
    print("✓ %d 项自测全部通过" % passed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
