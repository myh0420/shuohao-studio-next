"""handlers_lanes/deps.py — 可打桩面的唯一落点（P191）。

拆包后每个子模块若各自 `from server import jobs`，测试改门面那份也打不到子模块里的副本，
断言会静默假绿。所以这八个名字统一收在这里，子模块一律 `_deps.jobs` 属性访问：

    import handlers_lanes as hl
    hl.deps.jobs = fake_jobs          # 现在唯一有效的一处

为什么不用 `import server` 再 `server.jobs` 动态读：
`server.JOBS_DIR` 会在 init_runtime() 里 `global` 重新绑定，动态读虽然"更正确"，
但那是**行为变化**——本批只做结构重排，所以按 import 时取值，与拆包前完全一致。

publish / _jr / _detaicache 也收在这一层，理由同 P117 / P92 的注释：
- publish：写片本地的 nosplit_block.json 走同一个原子写（`.part` → replace），
  不自己拼 open()——半截写在渲染器读到的那一刻就是"名单是空的"。
- _jr（job_runtime）：确认门的门票与状态都在运行时那本账里（和取消标记同一处），
  不另立第三份状态，免得"页面说在等、运行时装不知道"。

⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，读的是切前快照（archive/2027-01-02_p191/）。
"""
from server import PROJECT_ROOT, _json_safe, jobs, jobs_lock, load_config

import detail_cache as _detaicache
import job_runtime as _jr
import publish

__all__ = [
    "PROJECT_ROOT", "_json_safe", "jobs", "jobs_lock", "load_config",
    "_detaicache", "_jr", "publish",
]
