"""handlers_lanes — 支路工作台（/lanes）的 HTTP mixin 子包（P191 从 10053 行单文件拆出）。

原文件头（保留全文，测试有按这段字面做的断言）：
    handlers_lanes.py — 支路工作台（/lanes）的 HTTP mixin。

    为什么单开一个 mixin 而不塞进 handlers_jobs：
      handlers_jobs 是 2026-11-22 由旧 if 链自动拆出来的 119KB 大文件，改动面越大回归越难控。
      支路工作台是**新增页面 + 新增只读接口**，独立成文件后 drama 的 16 步与既有详情弹窗
      一行都不用动，出问题只需要删掉 server.py 里那 4 条路由 + 注入那一行即可回滚。

    提供的接口（全部只读，提交仍走既有 POST /api/run）：
      GET /lanes              支路工作台页面（static/lanes.html）
      GET /api/lanes          支路注册表（label/desc/enabled/default_cfg）
      GET /api/lanes/jobs     任务列表，?lane=talk 过滤；带口播摘要（时长/镜数/是否通过）
      GET /api/job/<id>/talk  口播明细：句级时间轴 + 分镜 + 帧图 + 成片 + 校验报告
      GET /api/job/<id>/reverse  拆片明细：probe.json + pace_baseline.json + 三联帧接触表

对外只有一个入口：`from handlers_lanes import Lanes_Mixin`（server.py 用它组 MRO）。六个 mixin 由一个空壳类多重继承组合，类里没有同名方法，MRO 顺序只影响解析优先级。
**门面不导出可打桩面**（jobs / jobs_lock / PROJECT_ROOT / load_config / _json_safe /publish / _jr / _detaicache / _cold_cache_path / _cold_worker / _voices_cache_file /_voices_live / _cut_timeline）：它们各在 deps.py 或某个子模块里有一份真身，测试要打桩请打 `handlers_lanes.deps.xxx` / `handlers_lanes.<子模块>.xxx`。门面里再导一份，只会得到「改了也没人读」的副本——那正是 P188/P189 反复踩的坑。
⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，重跑会覆盖此后新增的业务。
"""
from . import deps  # noqa: F401  （可打桩面，测试走 handlers_lanes.deps.xxx）
from . import detail  # noqa: F401
from . import rerun  # noqa: F401
from . import sumcache  # noqa: F401
from . import timebook  # noqa: F401
from . import costbook  # noqa: F401
from . import roweigh  # noqa: F401
from . import weighthist  # noqa: F401
from . import warmup  # noqa: F401
from . import summaries  # noqa: F401
from . import views  # noqa: F401
from . import voices  # noqa: F401
from . import cutcheck  # noqa: F401
from . import timeline  # noqa: F401

from .detail import LANES_PAGE_PATH, LANE_RERUN_LANES, _COLD, _COLD_LOCK, _CUM_CACHE, _FH_META, _FINAL_WARM, _LANES_HTML_CACHE, _RERENDER_BUSY, _RERENDER_LOCK, _TL_MEMO, _detail_sig, _edit_span, _gate_cfg, _gate_ledger, _gate_on, _gate_one_line, _gate_rounds, _gate_timeline_url, _gate_wait, _html_frame_meta, _item_tracks, _job_out_dir, _json_put, _out_url, _patch_impact, _read_json, _render_cum, _round_wall, _send_detail_cached, _shot_thumb_url, _thumb_url, _wait_split, _warm_final_verdict, cold_cost_state, lanes_page_text, stamp_static_urls  # noqa: F401
from .rerun import RERUN_TRY_KEEP, _rerun_src_path, lane_rerun_material, rerun_try_group, rerun_try_log, rerun_try_read  # noqa: F401
from .sumcache import _MISS, _SIG_CACHE, _SIG_TTL, _SUM_CACHE, _SUM_DISK, _SUM_DISK_EVERY, _SUM_DISK_MAX, _SUM_DISK_VER, _SUM_LOCK, _SUM_POOL, _SUM_STAT, _SUM_TTL, _SUM_TTL_DONE, _SUM_WORKERS, _WARM_POOL, _cacheable, _clone, _dir_sig, _sum_cached, _sum_disk_flush, _sum_disk_get, _sum_disk_load, _sum_disk_on, _sum_disk_path, _sum_disk_put, _sum_disk_stat, _sum_drop, _sum_many, _sum_pool, _sum_stat, _sum_ttl_of, _warm_pick, _warm_pick_lanes, _warm_pool, warm_sum_disk  # noqa: F401
from .timebook import _VISIT, _VISIT_KEEP_DAYS, _VISIT_LOCK, _VISIT_MAX_BONUS, _VISIT_OPEN_WEIGHT, _VISIT_WINDOW_DAYS, _visit_load, _visit_path, _visit_save, _visit_today, _visit_trim, lane_visit_note, lane_visit_weights, list_time_verdict  # noqa: F401
from .costbook import COST_MB_PER_SEC_MIN, ROWEIGHT_KEEP, _AT_FMT, _COST_WINS, _MERGE_AUDIT_NAME, _MERGE_KIND_TXT, _RUN_DIR_RE, _baseline_last, _bucket_medians, _cost_test_path, _dir_film_mb, _epoch_of_at, _mb_txt, _median, _run_dirs, codev_cost_doc, cost_absorb_rows, cost_anon_doc, cost_anon_kind_counts, cost_bad_rows, cost_merge_hist, cost_where_trace, cost_window  # noqa: F401
from .roweigh import VOICE_ENGINE_HOST, VOICE_ENGINE_PORT, _probe_log_path, _probe_note, _probe_verdict, _roweight_brief, _roweight_path, roweight_doc, roweight_record, voice_engine_probe, voice_probe_doc  # noqa: F401
from .weighthist import _cost_path, cost_drop_rows, lane_weight_hist, merge_time_hist, trim_time_hist  # noqa: F401
from .warmup import warm_screen, warm_summaries  # noqa: F401
from .summaries import T2_ABORT_NOTE, _STEP_LABELS, _codev_summary, _codev_voice_rows, _fill_pick_meta, _media_into, _nosplit_sources, _nosplit_src, _nosplit_words, _proposal_verify, _reuse_summary, _reverse_summary, _script_head_of, _steps_brief, _talk_req, _talk_summary  # noqa: F401
from .views import _AUTO_VALS, _DIR_IX_CACHE, _DIR_IX_LOCK, _DIR_IX_TTL, _PRED_EDGES, _PRED_LABELS, _VOICE_CN, _VOICE_FALLBACK, _VOICE_TTL, _bytes_text, _cascade, _count_idx, _count_in, _cut_disk, _dir_index, _dir_index_cached, _down_map, _est_text, _fs_stat, _last_durs, _last_req, _param_changes, _pred_row, _pred_summary, _predict, _predict_cut, _predict_reverse, _predict_talk, _rev_marks, _reverse_disk, _stat_in, _state_of, _truthy, _with_predict, clear_dir_index_cache  # noqa: F401
from .voices import _VOICE_DESC, _voice_label, _voices  # noqa: F401
from .cutcheck import _cut_edits_check, _cut_est_fill, _cut_numbers, _cut_reconcile, _precheck  # noqa: F401
from .timeline import _boot_row, _dedupe, _fmt_ms, _human_bytes, _lane_step_rows, _max_overlap, _read_boot, _submit_record, _t4_data, _t4_note, _talk_disk, _timeline, _ts2sec, _union_sec, _warm_info, _warm_snapshot_of  # noqa: F401

from .mixins_lanes import LanesPagesMixin
from .mixins_codev import LanesCodevMixin
from .mixins_rerun import LanesRerunMixin
from .mixins_codev2 import LanesCodevEditMixin
from .mixins_talk import LanesTalkMixin
from .mixins_voice import LanesVoiceMixin


class Lanes_Mixin(
    LanesPagesMixin,
    LanesCodevMixin,
    LanesRerunMixin,
    LanesCodevEditMixin,
    LanesTalkMixin,
    LanesVoiceMixin,
):
    """六个 mixin 的组合壳（P191）。这里不放任何方法实现。

    拆之前是一个 4213 行的 class；拆之后每族一个文件，改哪族就看哪个文件。
    """


__all__ = ["Lanes_Mixin", "deps"] + [
    "LANES_PAGE_PATH", "LANE_RERUN_LANES", "_COLD", "_COLD_LOCK", "_CUM_CACHE", "_FH_META", "_FINAL_WARM", "_LANES_HTML_CACHE", "_RERENDER_BUSY", "_RERENDER_LOCK", "_TL_MEMO", "_detail_sig", "_edit_span", "_gate_cfg", "_gate_ledger", "_gate_on", "_gate_one_line", "_gate_rounds", "_gate_timeline_url", "_gate_wait", "_html_frame_meta", "_item_tracks", "_job_out_dir", "_json_put", "_out_url", "_patch_impact", "_read_json", "_render_cum", "_round_wall", "_send_detail_cached", "_shot_thumb_url", "_thumb_url", "_wait_split", "_warm_final_verdict", "cold_cost_state", "lanes_page_text", "stamp_static_urls",
    "RERUN_TRY_KEEP", "_rerun_src_path", "lane_rerun_material", "rerun_try_group", "rerun_try_log", "rerun_try_read",
    "_MISS", "_SIG_CACHE", "_SIG_TTL", "_SUM_CACHE", "_SUM_DISK", "_SUM_DISK_EVERY", "_SUM_DISK_MAX", "_SUM_DISK_VER", "_SUM_LOCK", "_SUM_POOL", "_SUM_STAT", "_SUM_TTL", "_SUM_TTL_DONE", "_SUM_WORKERS", "_WARM_POOL", "_cacheable", "_clone", "_dir_sig", "_sum_cached", "_sum_disk_flush", "_sum_disk_get", "_sum_disk_load", "_sum_disk_on", "_sum_disk_path", "_sum_disk_put", "_sum_disk_stat", "_sum_drop", "_sum_many", "_sum_pool", "_sum_stat", "_sum_ttl_of", "_warm_pick", "_warm_pick_lanes", "_warm_pool", "warm_sum_disk",
    "_VISIT", "_VISIT_KEEP_DAYS", "_VISIT_LOCK", "_VISIT_MAX_BONUS", "_VISIT_OPEN_WEIGHT", "_VISIT_WINDOW_DAYS", "_visit_load", "_visit_path", "_visit_save", "_visit_today", "_visit_trim", "lane_visit_note", "lane_visit_weights", "list_time_verdict",
    "COST_MB_PER_SEC_MIN", "ROWEIGHT_KEEP", "_AT_FMT", "_COST_WINS", "_MERGE_AUDIT_NAME", "_MERGE_KIND_TXT", "_RUN_DIR_RE", "_baseline_last", "_bucket_medians", "_cost_test_path", "_dir_film_mb", "_epoch_of_at", "_mb_txt", "_median", "_run_dirs", "codev_cost_doc", "cost_absorb_rows", "cost_anon_doc", "cost_anon_kind_counts", "cost_bad_rows", "cost_merge_hist", "cost_where_trace", "cost_window",
    "VOICE_ENGINE_HOST", "VOICE_ENGINE_PORT", "_probe_log_path", "_probe_note", "_probe_verdict", "_roweight_brief", "_roweight_path", "roweight_doc", "roweight_record", "voice_engine_probe", "voice_probe_doc",
    "_cost_path", "cost_drop_rows", "lane_weight_hist", "merge_time_hist", "trim_time_hist",
    "warm_screen", "warm_summaries",
    "T2_ABORT_NOTE", "_STEP_LABELS", "_codev_summary", "_codev_voice_rows", "_fill_pick_meta", "_media_into", "_nosplit_sources", "_nosplit_src", "_nosplit_words", "_proposal_verify", "_reuse_summary", "_reverse_summary", "_script_head_of", "_steps_brief", "_talk_req", "_talk_summary",
    "_AUTO_VALS", "_DIR_IX_CACHE", "_DIR_IX_LOCK", "_DIR_IX_TTL", "_PRED_EDGES", "_PRED_LABELS", "_VOICE_CN", "_VOICE_FALLBACK", "_VOICE_TTL", "_bytes_text", "_cascade", "_count_idx", "_count_in", "_cut_disk", "_dir_index", "_dir_index_cached", "_down_map", "_est_text", "_fs_stat", "_last_durs", "_last_req", "_param_changes", "_pred_row", "_pred_summary", "_predict", "_predict_cut", "_predict_reverse", "_predict_talk", "_rev_marks", "_reverse_disk", "_stat_in", "_state_of", "_truthy", "_with_predict", "clear_dir_index_cache",
    "_VOICE_DESC", "_voice_label", "_voices",
    "_cut_edits_check", "_cut_est_fill", "_cut_numbers", "_cut_reconcile", "_precheck",
    "_boot_row", "_dedupe", "_fmt_ms", "_human_bytes", "_lane_step_rows", "_max_overlap", "_read_boot", "_submit_record", "_t4_data", "_t4_note", "_talk_disk", "_timeline", "_ts2sec", "_union_sec", "_warm_info", "_warm_snapshot_of",
]
