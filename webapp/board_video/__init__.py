#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""视频域门面（P187 由 1909 行单文件拆成 7 个模块）。

原 docstring 保留在这里：

    分镜域（P4 从 server.py 抽出，定义与原处逐字一致）：
    ⑦ 分镜切镜 / 调度与站位 / ⑨ 关键帧 / ⑨ 视频 / ⑧ 报告。

    依赖方向：app_state + job_runtime + story_bible + cast_anchor + grade_concat
              → 本模块 → server。本模块不 import server，可独立 import 单测。

P187 拆成 7 个模块后，这里只剩引导 import 与显式 re-export：

  board_video/budget.py      轮次上限、冷却、等待/轮询预算、已有视频复用
  board_video/probe.py       video_probe.json sidecar
  board_video/refs.py        参考图拼装/合并/上限、三种提示词、project.json 回写
  board_video/progress.py    连续失败计数、冷却等待、步骤 stdout 合并
  board_video/catalog.py     board 段清单、集号映射、画幅隔离、复查段确认
  board_video/asyncflow.py   场景表、尾帧、在飞排空、待恢复、异步结算、关键帧等待
  board_video/generate.py    generate_videos_for_board（994 行，本模块只有这一个函数）
  board_video/deps.py        唯一的外部依赖入口（time / job_runtime / grade_concat）

**deps 这一层是本批的核心**：原来 time / _beat_job / _check_cancelled / run_checked /
_find_ffmpeg / _find_ffprobe 六个名字是模块级全局，测试直接 `board_video.time = 假时钟` 打桩，
一次替换全场生效。拆成 7 个模块后，同一个名字会在 4 个子模块里各有一份副本，
打门面只改到门面那份 —— 桩静默失效。所以本包规定：这六个名字只在 deps.py 里 import 一次，
其余子模块一律 `from . import deps as _deps` 后用 `_deps.time` / `_deps._beat_job`。
测试的打桩入口随之变成 `board_video.deps.time = 假时钟`，一处生效全场。

对外契约不变：原来 `board_video.xxx` 与 `from board_video import xxx` 的调用一行不用改。
门面**不**re-export deps 里的名字（`time` 之类），只暴露 `deps` 本身作为打桩入口 ——
否则会多出一份没人调用的副本，R11 判据会把它算成「打不全」。
"""
import sys
from pathlib import Path

_WEBAPP_DIR = Path(__file__).resolve().parents[1]
if str(_WEBAPP_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBAPP_DIR))

from app_state import SCRIPTS_DIR  # noqa: F401

# grade_concat 在 scripts/ 下；独立 import 本包时这里补上 sys.path
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from . import deps  # noqa: F401  P187 打桩入口：把 deps.time 换掉，全场生效

from .budget import (  # noqa: F401
    _WEBAPP_DIR,
    VIDEO_COOLDOWN_SEC,
    VIDEO_FAIL_MAX_ROUNDS,
    VIDEO_MAX_WAIT_DEFAULT,
    VIDEO_POLL_WAIT_DEFAULT,
    _video_max_rounds,
    _video_cooldown_sec,
    _seg_wait_budget,
    _seg_poll_budget,
    reuse_existing_video,
)
from .probe import (  # noqa: F401
    PROBE_STATE_NAME,
    _write_video_probe,
)
from .refs import (  # noqa: F401
    _REF_IMAGE_HINT,
    _REF_IMAGE_HINT_NO_KF,
    _REF_IMAGE_HINT_SCENE,
    VIDEO_REF_HARD_CAP,
    _rel_ref_path,
    _refs_from_args,
    _merge_refs,
    _assemble_ref_list,
    _pj_set_prompt,
    _pj_update_refs,
    _pick_split_prompt,
)
from .progress import (  # noqa: F401
    VIDEO_FAIL_STREAK,
    _video_retry_on_result,
    _video_cooldown,
    _merge_step_stdout,
)
from .catalog import (  # noqa: F401
    list_board_seg_ids,
    plan_missing_video_segs,
    seg_ids_to_eps,
    quarantine_old_aspect_videos,
    _confirmed_segments,
    _check_confirmed_segments,
)
from .asyncflow import (  # noqa: F401
    scene_map_from_board,
    _build_tail_prev,
    _inflight_drain,
    _extract_tail_frame,
    _recover_pending_async,
    _settle_video_async,
    _wait_keyframe_async,
)
from .generate import (  # noqa: F401
    generate_videos_for_board,
)

