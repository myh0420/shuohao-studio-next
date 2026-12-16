# -*- coding: utf-8 -*-
"""同一 run 续跑时「单集时长」参数继承的回归自测。

背景：主任务设了 90 秒，前 3 个子任务还是 90 秒，从第 4 个子任务起悄悄变成
120 秒（= 全局 config.json 默认值）。根因是前端的单集时长只活在表单 DOM 里，
页面一刷新输入框就回到 index.html 的静态默认值 120，续跑请求带过来的是
「被重置后的默认值」，后端 cfg = load_config() 又正好是 120 → 任务语义被改掉。

本自测直接驱动真实实现 server._inherit_run_params，并用真实 jobs.db 数据
交叉验证历史现场。

跑法：python scripts/selftest_run_param_inherit.py
"""
import io
import json
import os
import sqlite3
import sys

from pathlib import Path
# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
sys.path.insert(0, os.path.join(ROOT, "webapp"))
os.chdir(ROOT)

import server  # noqa: E402

PASSED = 0
FAILURES = []


def ok(cond, msg):
    global PASSED
    if cond:
        PASSED += 1
        print("  ✓ " + msg)
    else:
        FAILURES.append(msg)
        print("  ✗ " + msg)


def eq(a, b, msg):
    ok(a == b, "%s（期望 %r，实际 %r）" % (msg, b, a))


# 后端合并请求参数的键集合（与 server._h_post_run 里的列表一致）
MERGE_KEYS = [
    "default_episodes", "default_duration", "default_episode_seconds",
    "default_genre", "default_look", "default_resolution", "default_duration_seconds",
    "skip_scene_props", "skip_video_generation", "skip_drift_qc",
    "force_restage", "video_grade", "episode_grade",
    "video_first_frame", "qc_regen_rounds", "qc_fail_action", "qc_block_max_fails",
]


def simulate(data, parent_id="parent01"):
    """复刻 _h_post_run 的 cfg 组装：全局默认 → 合并请求参数 → 继承主任务。"""
    glob = dict(server.load_config())
    cfg = dict(glob)
    for k in MERGE_KEYS:
        if k in data:
            cfg[k] = data[k]
    server._inherit_run_params(cfg, data, parent_id, glob)
    return cfg, glob


print("=" * 64)
print("单集时长参数继承 —— 同 run 续跑不得静默回落成全局默认值")
print("=" * 64)

glob = server.load_config()
GLOB_SEC = glob.get("default_episode_seconds")
GLOB_EPS = glob.get("default_episodes")
print("全局默认（config.json）：单集 %s 秒 / %s 集\n" % (GLOB_SEC, GLOB_EPS))

# ── 造一个主任务（90 秒 / 10 集），内存里 config 还带密钥 ──────────
# 注意：server.jobs 是会自动落盘的 JobStore（JSON 镜像 + SQLite），
# 直接往里塞假任务会污染 webapp/.jobs/。这里换成普通 dict：_inherit_run_params
# 只做 jobs.get(parent_id)，普通 dict 完全够用，且零副作用。
_orig_jobs = server.jobs
server.jobs = {}
server.jobs["parent01"] = {
    "id": "parent01",
    "config": {
        "default_episode_seconds": 90,
        "default_duration": 1.5,
        "default_episodes": 10,
        "default_genre": "悬疑犯罪",
        "agnes_api_key": "SECRET-SHOULD-NOT-LEAK",
    },
}

print("[1] 表单被页面刷新重置（请求值 == 全局默认）→ 纠正为主任务的值")
cfg, _ = simulate({"default_episode_seconds": GLOB_SEC, "default_duration": GLOB_SEC and 2,
                   "default_episodes": GLOB_EPS})
eq(cfg["default_episode_seconds"], 90, "单集时长纠正为 90 秒（不是全局默认 %s）" % GLOB_SEC)
eq(cfg["default_duration"], 1.5, "default_duration 纠正为 1.5 分钟")
eq(cfg["default_episodes"], 10, "集数纠正为 10 集")

print("\n[2] 用户明确改过（请求值 != 全局默认）→ 听用户的")
cfg, _ = simulate({"default_episode_seconds": 150, "default_duration": 2.5})
eq(cfg["default_episode_seconds"], 150, "单集时长用用户填的 150 秒")
eq(cfg["default_duration"], 2.5, "default_duration 用用户填的 2.5 分钟")

print("\n[3] 用户明确改过且带 _cfg_override → 无条件听用户的")
cfg, _ = simulate({"default_episode_seconds": GLOB_SEC, "_cfg_override": 1})
eq(cfg["default_episode_seconds"], GLOB_SEC, "带 override 标记 → 即使等于全局默认也用请求值")

print("\n[4] 请求根本没带这些键 → 继承主任务的值")
cfg, _ = simulate({"default_genre": "悬疑犯罪"})
eq(cfg["default_episode_seconds"], 90, "缺省键继承主任务的 90 秒")
eq(cfg["default_episodes"], 10, "缺省键继承主任务的 10 集")

print("\n[5] 全新任务（没有父任务）→ 保持全局默认，绝不凭空继承")
cfg, _ = simulate({"default_episode_seconds": GLOB_SEC}, parent_id="")
eq(cfg["default_episode_seconds"], GLOB_SEC, "全新任务仍用全局默认 %s 秒" % GLOB_SEC)

print("\n[6] 继承不得把父任务内存里的密钥带进子任务配置")
cfg, _ = simulate({"default_episode_seconds": GLOB_SEC})
# 全局 config.json 本来就带 agnes_api_key（那是给流水线用的），要断言的是
# 「父任务 config 里的那份密钥」没有被继承过去。
ok(cfg.get("agnes_api_key") != "SECRET-SHOULD-NOT-LEAK",
   "子任务 config 里没有父任务的 api_key")
ok("SECRET" not in json.dumps(cfg, ensure_ascii=False),
   "子任务 config 里不含父任务 config 的任何密钥内容")

print("\n[7] stage_plan 不参与继承（每个阶段的阶段计划不同）")
ok("stage_plan" not in server._PIPELINE_CFG_KEYS, "stage_plan 不在可继承白名单里")

print("\n[7b] 配置中心的 QC 旋钮：旧任务快照不能压过刚改过的全局值")
# 真实事故：配置页把并发从 6 改成 2，重启旧任务仍按 6 跑（job.config 是旧快照）。
_orig_load_config = server.load_config
_glob_qc = dict(glob)
_glob_qc.update({"drift_qc_concurrency": 2, "drift_qc_per_check_timeout": 45,
                 "drift_qc_idle_timeout": 600})
server.load_config = lambda: dict(_glob_qc)
server.jobs["parent01"]["config"].update({
    "drift_qc_concurrency": 6, "drift_qc_per_check_timeout": 60,
    "drift_qc_idle_timeout": 900,
})
cfg, _ = simulate({"drift_qc_concurrency": 6})
eq(cfg["drift_qc_concurrency"], 2, "QC 并发跟随配置中心当前的 2（不是旧任务的 6）")
eq(cfg["drift_qc_per_check_timeout"], 45, "单组预算跟随配置中心当前的 45")
eq(cfg["drift_qc_idle_timeout"], 600, "空闲续期跟随配置中心当前的 600")
eq(cfg["default_episode_seconds"], 90, "非旋钮参数仍继承主任务 90 秒")
cfg, _ = simulate({"drift_qc_concurrency": 9, "_cfg_override": 1})
eq(cfg["drift_qc_concurrency"], 2,
   "请求体没有这些键的合并通道 → 不会出现第三个真相源，仍用全局值")
server.load_config = _orig_load_config
_srv_src = (Path(server.__file__)).read_text(encoding="utf-8")
ok("_apply_global_tuning(cfg, glob_cfg)" in _srv_src,
   "重启路径也用当前全局值覆盖旧任务快照")

# ── 用真实 jobs.db 交叉验证历史现场 ───────────────────────────────
print("\n[8] 真实 jobs.db 交叉验证（主任务 90s 的那个 run）")
db = os.path.join(ROOT, "webapp", ".jobs", "jobs.db")
if os.path.exists(db):
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    row = con.execute(
        "select id, config_json from jobs where output_dir like '%run-1794846537-8a5cad52%' "
        "and coalesce(parent_id, '') = '' order by rowid limit 1").fetchone()
    if row:
        pcfg = json.loads(row["config_json"] or "{}")
        psec = pcfg.get("default_episode_seconds")
        peps = pcfg.get("default_episodes")
        print("    主任务 %s：单集 %s 秒 / %s 集" % (row["id"][:8], psec, peps))
        server.jobs = {}
        server.jobs[row["id"]] = {"id": row["id"], "config": pcfg}
        # 第 4 个子任务当时的请求：值 = 全局默认（表单被刷新重置）
        cfg, _ = simulate({"default_episode_seconds": GLOB_SEC, "default_episodes": GLOB_EPS},
                          parent_id=row["id"])
        eq(cfg["default_episode_seconds"], psec,
           "历史现场重放：第 4 个子任务恢复成主任务的 %s 秒" % psec)
        eq(cfg["default_episodes"], peps, "历史现场重放：集数恢复成 %s 集" % peps)
    else:
        print("    · 跳过：库里没有该 run 的主任务记录")
    con.close()
else:
    print("    · 跳过：jobs.db 不存在")

server.jobs = _orig_jobs   # 还原真实 JobStore，测试零副作用

print("\n" + "=" * 64)
if FAILURES:
    print("通过 %d 项，失败 %d 项" % (PASSED, len(FAILURES)))
    print("\n失败明细：")
    for f in FAILURES:
        print("  - " + f)
    sys.exit(1)
print("✓ 全部通过（%d 项）" % PASSED)
sys.exit(0)
