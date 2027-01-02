"""handlers_jobs —— 兼容门面（P189 从单文件 3346 行拆成子包）。

对外只有一个入口：`from handlers_jobs import Jobs_Mixin`（server.py 用它组 MRO）。
七个 mixin 由一个空壳类多重继承组合，类里没有同名方法，MRO 顺序只影响解析优先级。

**门面不导出可打桩面**（jobs / JOBS_DIR / _save_job / _delete_jobs_cascade /
_cancel_job_runtime / _facts_live / _abs_run_dir）：它们只在 deps.py 与 facts.py
各有一份真身，测试要打桩请打 `handlers_jobs.deps.xxx` / `handlers_jobs.facts.xxx`。
门面里再导一份，只会得到「改了也没人读」的副本——那正是 P188/P189 反复踩的坑。

⚠ 禁止重跑 scripts/_split_handler_mixin.py：那是一次性迁移脚本，读的是
webapp.bak-handler-split/ 的旧快照基线，重跑会把生成后新增的业务（视频补跑/
单段重出、SystemExit 兜底、产出目录越界防护等）整包覆盖。本文件是 P189 从
handlers_jobs.py 机械拆出的，此后由手工维护；要改直接编辑本文件。
"""
from . import cache, deps, facts, glossary, queue        # noqa: F401
from .queue import _QUEUE_SEQ_MAX, _QUEUE_STALE_SEC, _queue_key, _next_queue_seq, _queue_ahead, _q1
from .cache import _health_flags, _list_ttl, _HEALTH_CACHE, _HEALTH_TTL, _HEALTH_MAX, _FLAGS_CACHE, _TITLE_CACHE, _cache_clear_all, _cache_get, _cache_put, _health_flags_cached, _flags_cached, _title_cached
from .facts import _resolve_doc_base, _fix_zombie_steps, _facts_for, _rel_fingerprints
from .glossary import _tmark, lane_of, lane_match, _ua_tag, _warm_list_views, _ts_job, _codev_head

from .mixins_delete import JobsDeleteMixin
from .mixins_get import JobsGetMixin
from .mixins_char import JobsCharMixin
from .mixins_video import JobsVideoMixin
from .mixins_run import JobsRunMixin
from .mixins_render import JobsRenderMixin
from .mixins_doc import JobsDocMixin


class Jobs_Mixin(
    JobsDeleteMixin,
    JobsGetMixin,
    JobsCharMixin,
    JobsVideoMixin,
    JobsRunMixin,
    JobsRenderMixin,
    JobsDocMixin,
):
    """七个 mixin 的组合壳（P189）。这里不放任何方法实现。

    拆之前是一个 2801 行的类；拆之后每个族一个文件，改哪族就看哪个文件。
    """
