"""handlers_jobs/deps.py — 可打桩面的唯一落点（P189）。

为什么单开这一层
----------------
拆包前测试是这样打桩的：

    import handlers_jobs as hj
    hj.jobs = _fake_jobs
    hj.JOBS_DIR = _idx_dir

单文件时这有效：整个模块只有一份 `jobs`，handler 方法读的就是它。
拆成子包后，每个子模块各自 `from server import jobs` 会拿到**各自的一份副本**，
测试改门面那份，子模块读的还是真身 —— 断言静默变假绿，且不会报错。

所以这五个名字统一收在这里，子模块一律 `_deps.jobs` 属性访问，
测试改成 `hj.deps.jobs = …`。

为什么用 `from server import …` 而不是 `import server` 再属性访问
--------------------------------------------------------------
`server.JOBS_DIR` 会被 `init_runtime()` 里 `global JOBS_DIR` 重新绑定，
动态读反而更"正确"，但那是**行为变化**（本批只做结构重排，不改行为）。
这里按 import 时取值，与拆包前完全一致。

⚠ 禁止重跑 scripts/_split_handler_mixin.py：那是一次性迁移脚本，读的是
webapp.bak-handler-split/ 的旧快照基线，重跑会把生成后新增的业务（视频补跑/
单段重出、SystemExit 兜底、产出目录越界防护等）整包覆盖。本文件是 P189 从
handlers_jobs.py 机械拆出的，此后由手工维护；要改直接编辑本文件。
"""
from server import (
    JOBS_DIR,
    _cancel_job_runtime,
    _delete_jobs_cascade,
    _save_job,
    jobs,
)

__all__ = ["jobs", "JOBS_DIR", "_save_job", "_delete_jobs_cascade", "_cancel_job_runtime"]
