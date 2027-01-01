#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分镜域（P4 从 server.py 抽出，定义与原处逐字一致）：
⑦ 分镜切镜 / 调度与站位 / ⑨ 关键帧 / ⑨ 视频 / ⑧ 报告。

依赖方向：app_state + job_runtime + story_bible + cast_anchor + grade_concat
          → 本模块 → server。本模块不 import server，可独立 import 单测。
"""
import json
import re
import subprocess
import sys
import time
from pathlib import Path

_WEBAPP_DIR = Path(__file__).parent.resolve()
if str(_WEBAPP_DIR) not in sys.path:
    sys.path.insert(0, str(_WEBAPP_DIR))

from app_state import PROJECT_ROOT, SCRIPTS_DIR, SKILLS_DIR
# P5 增强名字解析检查发现：_generate_storyboard_agnes 的嵌套修复闭包会用到
# _llm_chat / _loads_llm，generate_videos_for_board 用 time.strftime 记步骤时间；
# P4 搬运时漏了这三个 import（只在特定分支运行时才 NameError）。
from qc_loop import parse_qc_results, pick_first_frame

# grade_concat 在 scripts/ 下；server.py 启动时插过，独立 import 时这里补上。
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from job_runtime import (
    _PipelineCancelled, _check_cancelled, _current_job_id, run_checked,
    _beat_job,
)
from grade_concat import _find_ffmpeg, _find_ffprobe, _grade_single_clip
# 告警 sidecar：报告页顶部的「执行告警」面板读它（run_warnings 零依赖）

# 拆分遗留：video helpers defined in board.py，在需要处做 lazy import（避免循环导入）

VIDEO_FAIL_STREAK = 5

# P75 复查段的结局要能被"不在这个函数里的人"看到（健康表、列表小标），
# 所以落成一个几百字节的 sidecar，而不是只活在局部变量里。
PROBE_STATE_NAME = "video_probe.json"


def _write_video_probe(run_dir, seg, ok, why=""):
    """把复查段的结果写进 <run>/video_probe.json（原子替换，失败静默）。

    ok=True  → 闸开时放出去的那一段真出片了，闸当场解开；
    ok=False → 放出去的那一段还是失败，"这次不是误拦"。
    只记最后一条：复查段被重排后重试成功，后写的成功覆盖前面的失败，正是想要的。
    """
    try:
        p = Path(run_dir) / PROBE_STATE_NAME
        tmp = p.with_name(PROBE_STATE_NAME + ".tmp")
        tmp.write_text(json.dumps({
            "seg": str(seg or "")[:24],
            "ok": bool(ok),
            "why": str(why or "")[:200],
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)          # 原子替换：读的人要么读到旧的，要么读到新的
        return True
    except Exception:
        return False


# ⑨ 多图参考的图序说明（仅在「关键帧排第一」时加到 prompt 首行）。
# 各家视频模型对无标注的多图输入理解不一，明确写出顺序比让模型自己猜稳。
_REF_IMAGE_HINT = ("参考图顺序：第 1 张是本镜首帧构图，其后依次为人物形象与场景参考；"
                   "第 1 张继承构图、站位与起始姿态，其后的图只继承人物长相、发型、服装、"
                   "道具与场景陈设；不继承各自原有的背景、人物姿势、光线与构图——这些一律按本段文字重新生成。\n")
# 没有关键帧时的图序说明（人物+场景吃满预算，关键帧未加入）：
# 不能再说「第 1 张是首帧构图」，否则模型会把第 1 张人物图当成首帧沿用。
_REF_IMAGE_HINT_NO_KF = ("参考图依次为人物形象与场景参考；只继承人物长相、发型、服装、道具与场景陈设，"
                         "不继承参考图里原有的背景、人物姿势、光线与构图——这些一律按本段文字重新生成。\n")
# 只有场景图（空镜/该段无角色定妆）时的图序说明。
_REF_IMAGE_HINT_SCENE = ("参考图为本镜场景参考；继承场景陈设、光线与色调，"
                         "不继承其中的人物与动作——人物按本段文字单独生成。\n")

# 硬上限：agnes /v1/videos 的 images 最多 5 张（400 max_images:5，2026-12-17 实测）。
# 与图片链路（6 张）不是同一预算；provider_gen 里还有一道 `_cap_video_refs` 兜底。
VIDEO_REF_HARD_CAP = 5


VIDEO_COOLDOWN_SEC = 20 * 60


VIDEO_FAIL_MAX_ROUNDS = 12


def _video_max_rounds(cfg):
    """最大冷却轮数：cfg.video_fail_max_rounds 可覆盖；0 = 不设上限（一直重试）；
    非法/缺省回落 12。"""
    raw = (cfg or {}).get("video_fail_max_rounds", None)
    if raw is None or raw == "":
        return VIDEO_FAIL_MAX_ROUNDS
    try:
        n = int(raw)
        return n if n >= 0 else VIDEO_FAIL_MAX_ROUNDS
    except (TypeError, ValueError):
        return VIDEO_FAIL_MAX_ROUNDS


def reuse_existing_video(cfg, out_video, explicit_targets=False):
    """⑨ 续跑语义：这段已有非空 mp4 时是否直接沿用、不再提交生成。

    2026-12-17 教训：中断后从 videos 阶段续跑，⑨ 把 111 段全量重投（49 段早已
    出片），既烧配额，也可能把已合格的一段换成更差的。默认改为「已有就跳过」；
    只有两种情况重跑：① 调用方点名要重出这段/这集（only_segs / only_eps），
    ② 显式设 video_skip_existing=false 做全量重烧。
    """
    if explicit_targets:
        return False
    raw = str((cfg or {}).get("video_skip_existing", True)).strip().lower()
    if raw in ("0", "false", "off", "no"):
        return False
    try:
        p = Path(out_video)
        return p.exists() and p.stat().st_size > 0
    except Exception:
        return False


def _video_cooldown_sec(cfg):
    """冷却时长：cfg.video_fail_cooldown_sec 可覆盖；非法/<=0 回落 20 分钟。"""
    try:
        n = int((cfg or {}).get("video_fail_cooldown_sec") or 0)
        if n > 0:
            return n
    except (TypeError, ValueError):
        pass
    return VIDEO_COOLDOWN_SEC


VIDEO_MAX_WAIT_DEFAULT = 360
VIDEO_POLL_WAIT_DEFAULT = 900


def _seg_wait_budget(cfg):
    """单段「提交阶段」预算（秒）：cfg.video_max_wait 可覆盖，默认 360，夹在 60~1800。

    这段预算管的是「排队 / 503 退避 / 换备用模型」：队满时它必须短，失败段立刻
    重排队尾，等冷却后整轮再来，而不是在一段上白等十几分钟。

    千万不要把它当成「出片总时长」——实测（2026-12-10）上游队列有积压时单段出片要
    4~7 分钟，历史上把它和出片时间挤在同一个 240s 里，结果网关卡上排满「✓ 完成」，
    本地 0 个 mp4。已提交之后的收片预算见 `_seg_poll_budget`。

    2026-12-18 竖屏试跑把默认 240 提到 360：直连 agnes 队列满时会先等 2 轮 45s 再
    放弃，240s 里留给备用通道的只剩不到 200s，本地网关那条能出片的通道常被判
    「预算不足：timed out」而整段 warn 掉（E01-02 实测）。360 让队满段仍有 ≥300s
    走 fallback，同时不至于在一段上白等十几分钟。
    """
    try:
        n = int((cfg or {}).get("video_max_wait") or VIDEO_MAX_WAIT_DEFAULT)
    except (TypeError, ValueError):
        n = VIDEO_MAX_WAIT_DEFAULT
    return max(60, min(1800, n))


def _seg_poll_budget(cfg):
    """单段「已提交后收片」预算（秒）：cfg.video_poll_wait 可覆盖，默认 900。

    任务一旦被上游受理，成品就在路上，此时按提交预算掐断等于白丢成品。900 与网关
    `task_max_wait_sec=900` 对齐；外层子进程硬超时 = 提交预算 + 收片预算 + 余量。
    """
    try:
        n = int((cfg or {}).get("video_poll_wait") or VIDEO_POLL_WAIT_DEFAULT)
    except (TypeError, ValueError):
        n = VIDEO_POLL_WAIT_DEFAULT
    return max(60, min(3600, n))


def _rel_ref_path(p, run_root=None):
    """参考图路径尽量写成相对 run 根的 posix 路径，便于换机器/搬目录后仍能追溯。

    不在 run 根下面（例如用户手填的绝对路径）就原样保留，不编造相对路径。
    """
    s = str(p or "")
    if not s:
        return ""
    if not run_root:
        return s.replace("\\", "/")
    try:
        return Path(s).resolve().relative_to(Path(run_root).resolve()).as_posix()
    except Exception:
        return s.replace("\\", "/")


def _refs_from_args(ref_args, run_root=None):
    """把 provider_gen 的参考图参数还原成可追溯的 refs 字典。

    `--ref-image` 单图 → {"image": 路径}；`--ref-images` 多图（H3 按 <Picture k> 顺序）
    → {"images": [路径, ...]}。没挂参考图返回 {}——不写假数据，`{}` 就是「本次纯文生视频」。

    这两个参数是真正决定引擎行为的入口，所以 refs 只认它们，不认 prompt 文本里的 @图片N。
    """
    args = [str(a) for a in (ref_args or [])]
    single = ""
    multi = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--ref-image" and i + 1 < len(args):
            single = args[i + 1]
            i += 2
            continue
        if a == "--ref-images" and i + 1 < len(args):
            multi = [x for x in args[i + 1].split(",") if x.strip()]
            i += 2
            continue
        i += 1
    if multi:
        return {"images": [_rel_ref_path(x.strip(), run_root) for x in multi]}
    if single:
        return {"image": _rel_ref_path(single, run_root)}
    return {}


def _merge_refs(existing, actual):
    """把实际用的参考图路径并进既有 refs，保留 `declared`（seedance.md 的 @图片N 图注）。

    声明归声明（每张图代表谁），实际归实际（这段真传了哪个文件），两者不互相覆盖。
    """
    base = {}
    if isinstance(existing, dict):
        for k, v in existing.items():
            if k in ("image", "images"):
                continue        # 旧值由本次实际结果替换
            if v:
                base[k] = v
    for k, v in (actual or {}).items():
        if v:
            base[k] = v
    return base


def _assemble_ref_list(keyframe, char_refs, scene_ref, max_refs=6):
    """⑨ 多图参考的组图顺序与上限：**人物+场景优先，关键帧只在还有余量时加入**。

    2026-12-17 用户拍板的优先级（原策略是「关键帧必保、砍人物」，反了）：
      - 人物定妆与场景图是人物长相、服装、陈设一致性的唯一来源，先占满预算；
      - 关键帧只锁「这一镜的起始构图」，属于增量信息：预算还空一格才加，
        人物+场景已经吃满上限就不加（否则必然超限被上游 400 或被迫砍人物）。
    因此有 4 个角色 + 1 个场景时（=5）不再塞关键帧；2 人物 + 场景（=3）时
    会得到「关键帧 → 人物 → 人物 → 场景」4 张。

    去重保序：同一张图（例如空镜的关键帧恰好就是场景图）不重复喂。
    """
    kf = str(keyframe or "").strip()
    chars = [str(c).strip() for c in (char_refs or []) if str(c or "").strip()]
    sc = str(scene_ref or "").strip()
    try:
        cap = int(max_refs)
    except (TypeError, ValueError):
        cap = 6
    cap = max(2, cap)
    # ① 人物 + 场景先站队（去重保序）
    seen, base = set(), []
    for p in chars + ([sc] if sc else []):
        if p not in seen:
            seen.add(p)
            base.append(p)
    # 人物+场景自己超限：保场景（末位锚点）、砍掉靠后的人物
    if len(base) > cap:
        room = cap - (1 if sc else 0)
        base = [p for p in base if p != sc][:max(0, room)] + ([sc] if sc else [])
    # ② 还有余量才把关键帧插到最前（图序说明依赖「第 1 张 = 首帧构图」）
    if kf and kf not in base and len(base) + 1 <= cap:
        return [kf] + base
    return base


def _pj_set_prompt(path, prompt):
    """把真正发出的 prompt 写回 prompt json（refs 不动）；返回是否真的写了。"""
    p = Path(path)
    try:
        if not p.exists():
            return False
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(data, dict) or data.get("prompt") == prompt:
        return False
    data["prompt"] = prompt
    try:
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except Exception:
        return False


def _pj_update_refs(path, actual):
    """把 refs 写回 prompt json（prompt/其它字段一字不动）；返回是否真的写了。

    文件不存在、内容不是对象、或 refs 没变化时都返回 False（不产生无意义写盘）。
    """
    p = Path(path)
    try:
        if not p.exists():
            return False
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return False
    if not isinstance(data, dict):
        return False
    new_refs = _merge_refs(data.get("refs"), actual)
    if data.get("refs") == new_refs:
        return False
    data["refs"] = new_refs
    try:
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return True
    except Exception:
        return False


def _pick_split_prompt(prompt_kind, ref_kf_first, split, base):
    """双段提示词的选择：返回 (真正发送的文本, 是否用了运动段)。

    关键帧已作第 1 张参考图时，第 0 秒构图由图片锁住，文本只发运动段——
    否则「首帧描述 + 图」双份静态信息会让模型倾向复读首帧不动。
    没有关键帧 / 非 agnes 族 / 没有双段字段时一律原样返回 base，旧行为零扰动。
    """
    motion = str((split or {}).get("motion") or "")
    if prompt_kind == "agnes" and ref_kf_first and motion:
        return motion, True
    return base, False


def _video_retry_on_result(streak, threshold, ok):
    """纯函数：一段视频结束后的调度决策 → (new_streak, requeue, cooldown)。

    失败 → 一定重新入队；失败**累计**到阈值再触发一次冷却（并非“连续”）。

    为什么是累计而不是连续：2026-12-19 实测 13 段里 4 成 9 败，但成败交错
    （03✗04✗05✗06✗07✓08✗09✗10✓11✗…），旧的「成功即清零」让 streak 永远到不了 5，
    冷却重排一次都没触发，9 段素材直接作废。队列满的典型形态就是「大面积失败＋零星成功」，
    连续计数在这个分布下等于永远不触发。
    成功不清零：它不重排、不占额度，只是不能把已经攒下的失败账抹掉；冷却轮开始时由调用方置 0。
    抽成纯函数是为了让这条链能脱离 8765 独立单测。
    """
    if ok:
        return int(streak), False, False
    n = int(streak) + 1
    if n >= int(threshold):
        return 0, True, True
    return n, True, False


def _video_cooldown(seconds, job_id, steps, _notify, *, reason="", pending=(),
                    round_no=1, tick=5, sleep_fn=None, beat_fn=None, cancel_fn=None):
    """连败后的冷却等待：分片 sleep + 心跳 + 取消检查 + 倒计时进度。

    看门狗 45min 无进度会杀任务，20 分钟冷却必须持续刷 last_update；
    用户点「停止」也必须几秒内生效，不能睡满 20 分钟才响应。
    sleep_fn / beat_fn / cancel_fn 仅供单测注入，生产走 time.sleep /
    _beat_job / _check_cancelled。
    """
    seconds = max(0, int(seconds or 0))
    tick = max(1, min(int(tick or 5), 30))
    _sleep = sleep_fn or time.sleep
    _beat = beat_fn or _beat_job
    _cancel = cancel_fn or (lambda jid, where: _check_cancelled(jid, where))
    _jid = job_id or _current_job_id()
    _names = "、".join(str(x) for x in list(pending)[:12])
    _suffix = ("：" + _names) if _names else ""
    _t0 = time.time()
    step = {
        "name": "⑨视频·冷却等待(第%d轮)" % int(round_no),
        "status": "running",
        "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "stdout": ("%s；%d 分钟后自动重试，共 %d 段待处理%s"
                   % (reason, int(seconds / 60), len(pending), _suffix)),
    }
    steps.append(step)
    try:
        _notify()
    except Exception:
        pass
    try:
        _next_ui = 0.0
        while True:
            _left = seconds - (time.time() - _t0)
            if _left <= 0:
                break
            _cancel(_jid, "⑨视频冷却等待")
            try:
                _beat(_jid)
            except Exception:
                pass
            _sleep(min(float(tick), float(_left)))
            if time.time() >= _next_ui:
                step["stdout"] = ("冷却中 %.1f/%.1f 分钟；%d 段待重试%s（点「停止」可立即中断）"
                                  % ((time.time() - _t0) / 60.0, seconds / 60.0,
                                     len(pending), _suffix))
                _next_ui = time.time() + 30
                try:
                    _notify()
                except Exception:
                    pass
        _cancel(_jid, "⑨视频冷却等待")
        step["status"] = "ok"
        # 结束态也要留着原因/段名 —— 前端只显示最终 stdout，覆盖掉就成了
        # 「冷却完了」却不知道刚才为什么失败、下一轮重试哪些段。
        step["stdout"] = ("%s；冷却 %.0f 分钟结束，开始第 %d 轮重试（%d 段待处理）%s"
                          % (reason, seconds / 60.0, int(round_no) + 1,
                             len(pending), _suffix))
    except _PipelineCancelled:
        step["status"] = "cancelled"
        step["stderr"] = "冷却期间收到停止信号"
        step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            _notify()
        except Exception:
            pass
        raise
    step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        _notify()
    except Exception:
        pass
    return True


def _merge_step_stdout(step, result_stdout, limit=2000):
    """把本次 stdout 并入 step，保留 rc=3 分支已写入的「已提交异步」说明。

    2026-11-27 实锤：原写法 `steps[-1]["stdout"] = steps[-1]["stdout"] or ...`
    在 rc!=3（正常出片 rc=0、或失败 rc=1）时，新建的 step 字典里根本没有
    `stdout` 键 → KeyError('stdout') → 被外层 except 吞成 status=error，步骤详情
    字面显示 `'stdout'`，⑨ 导出与全部同步视频段被误判失败（视频其实已出片）。
    用 .get() 读，键不存在时回落本次 stdout，两种退出码都不再抛。
    """
    return (step.get("stdout") or (result_stdout or "")[:limit])[:limit]


def list_board_seg_ids(board_file):
    """从 board.json 按 episode 顺序列出全部段 id（如 E01-01、E01-02）。
    纯函数、只读磁盘，供「只补未生成」与自测直接调用。读不到返回 []。"""
    try:
        data = json.loads(Path(board_file).read_text(encoding="utf-8"))
    except Exception:
        return []
    ids = []
    for ep in data.get("episodes") or []:
        for sg in ep.get("segments") or []:
            sid = str(sg.get("id") or "").strip()
            if sid and sid not in ids:
                ids.append(sid)
    return ids


def plan_missing_video_segs(board_file, frames_dir, min_bytes=1):
    """算出「还没生成成功」的视频段：board 里每个段对应 frames/<id>.mp4，
    文件不存在或小于 min_bytes 都算缺失。返回 (missing, existing) 两个有序列表。
    纯函数（只读磁盘），供 /api/regen-missing-videos 与自测共用。

    min_bytes 默认 1（空文件也算没生成）；判断口径与 ⑨ 主循环产出判据一致。
    """
    frames_dir = Path(frames_dir)
    missing, existing = [], []
    for sid in list_board_seg_ids(board_file):
        mp4 = frames_dir / (sid + ".mp4")
        try:
            ok = mp4.is_file() and mp4.stat().st_size >= min_bytes
        except OSError:
            ok = False
        (existing if ok else missing).append(sid)
    return missing, existing


def seg_ids_to_eps(seg_ids):
    """从段 id（如 E01-03、E12-01）提取集号列表（int，去重保序）；解析不出的忽略。
    用于「补缺失 / 单段重出」后只重拼受影响的集。纯函数，可直测。"""
    eps = []
    for sid in seg_ids or []:
        m = re.match(r"^E(\d+)-", str(sid))
        if m:
            ep = int(m.group(1))
            if ep not in eps:
                eps.append(ep)
    return eps


def quarantine_old_aspect_videos(frames_dir):
    """把旧画幅的段视频改名为 ``*.old-aspect.mp4``，返回改名条数。

    ⑦ 改画幅后旧段视频仍是旧宽高，⑨ 的「已有就沿用」会把它们拼进新片。
    改名 = 隔离：沿用判定失效（文件不在原名上）、⑪ 也找不到旧文件，
    但原文件仍在磁盘上可回溯。重复调用幂等（已隔离的跳过）。
    """
    moved = 0
    d = Path(frames_dir)
    if not d.is_dir():
        return 0
    for v in sorted(d.glob("E*-*.mp4")):
        if v.name.endswith(".old-aspect.mp4"):
            continue
        t = v.with_name(v.name[:-4] + ".old-aspect.mp4")
        try:
            if not t.exists():
                v.rename(t)
                moved += 1
        except Exception:
            pass
    return moved


def _confirmed_segments(run_dir):
    """读用户在投产清单里确认过的段数（<run>/.plan-confirm.json）。

    创建任务时由 /api/run 落盘（只有前端带 plan_hash 的提交才有）。老任务没有
    这个文件 → 返回 None → 不做漂移检查，行为与从前一字不差。
    """
    try:
        p = Path(run_dir) / ".plan-confirm.json"
        if not p.is_file():
            return None
        d = json.loads(p.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def _check_confirmed_segments(board_file, steps, _notify, only_eps=None, only_segs=None):
    """⑨ 段数漂移闸门：实际段数 > 确认段数 → 阻断提交（返回 True 表示已阻断）。

    为什么要有它（2026-12-19）：
        清单里报的是「预估 12 段」，⑦ 切镜可能切成 20 段。用户是按 12 段点的确认，
        多出的 8 段就是没人审过的花费。这里在提交前拦一次，差多少写得清清楚楚。
        少花（actual < want）一律放行——省下的不算事故。
    单集/单段重跑只提交子集，不与全量确认值比对，直接放行。
    """
    if only_eps or only_segs:
        return False
    try:
        run_dir = Path(board_file).parent.parent
        conf = _confirmed_segments(run_dir)
        if not conf:
            return False
        want = int(conf.get("segments") or 0)
        if want <= 0:
            return False
        board = json.loads(Path(board_file).read_text(encoding="utf-8"))
        actual = sum(len(e.get("segments") or []) for e in board.get("episodes") or [])
    except Exception:
        return False
    if actual <= want:
        return False
    steps.append({"name": "⑨投产确认", "status": "error",
                  "plan_gate": {"want": want, "actual": actual},
                  "stderr": ("实际段数 %d 超过确认时的 %d 段（多出 %d 段）：⑦ 重切把段数放大了，"
                             "为不超出确认过的花费，本次没有提交任何段。请先确认新的段数再跑本步。"
                             % (actual, want, actual - want))})
    try:
        _notify()
    except Exception:
        pass
    return True


def generate_videos_for_board(board_file, frames_dir, script_file, cast_dir, cfg, vid_profile, env, steps, _notify, vid_fb="", only_eps=None, job_id=None, only_segs=None):
    """⑨ 视频生成：把 board 的 segments 导出 seedance manifest，再逐段出视频。
    only_eps 非空时只重出指定集的视频（用于单集重跑），其余集不动。
    only_segs 非空时只重出指定段 id（如 ['E01-01','E03-02']，用于「只补未生成」/
    单段重出），优先级高于 only_eps；两者都不传才全量。"""
    # 单段硬超时 vs provider 内部预算：硬超时只作兜底，实际收尾由 provider_gen
    # 在预算内完成（含把机会让给备用模型）。
    # 两段预算：提交阶段（排队/退避/换模型）+ 已提交后的收片阶段。收片预算通过
    # 环境变量下发给子进程（provider_gen 的 SHUOHAO_VIDEO_POLL_WAIT），保证
    # 「子进程愿意等多久」与「父进程什么时候强杀」用同一份口径。
    VIDEO_MAX_WAIT = _seg_wait_budget(cfg)
    VIDEO_POLL_WAIT = _seg_poll_budget(cfg)
    VIDEO_SEG_TIMEOUT = VIDEO_MAX_WAIT + VIDEO_POLL_WAIT + 120
    env = dict(env or {})
    env["SHUOHAO_VIDEO_POLL_WAIT"] = str(VIDEO_POLL_WAIT)
    # 画幅：board.json 是 ⑦ 定的口径（16:9 横屏 / 9:16 竖屏），缺省回配置/16:9。
    # 不传 --aspect 时 provider_gen 吃默认 16:9，竖屏分镜会被出成横屏视频，
    # 关键帧与成片宽高对不上，比赛就被压扁或裁掉两侧。
    try:
        import aspect_util as _AU
        _bd = json.loads(Path(board_file).read_text(encoding="utf-8"))
        VIDEO_ASPECT = _AU.from_board(_bd, _AU.norm(cfg.get("aspect_ratio") or "16:9"))
    except Exception:
        VIDEO_ASPECT = "16:9"
    # 上游配额耗尽时「90 段串行逐段空等」曾白烧约 100 分钟、产出 0 个 mp4。
    # 2026-11-26 起不再熔断跳过：失败段重排队，连败 5 段冷却 20 分钟再重试，
    # 直到队列清空。冷却时长可由 cfg.video_fail_cooldown_sec 覆盖，随时可点停止。
    frames_dir = Path(frames_dir)
    frames_dir.mkdir(parents=True, exist_ok=True)
    if cfg.get("skip_video_generation", False):
        return

    # ⑨ 投产确认漂移：切镜后段数超过用户在清单里确认的值就停，一段都不提交。
    if _check_confirmed_segments(board_file, steps, _notify,
                                 only_eps=only_eps, only_segs=only_segs):
        return

    # ⑦ 画幅变更（标记由 pipeline_steps 在重切分镜时写）：旧段视频是旧画幅，与本次
    # 分镜不符。⑨ 默认「已有非空 mp4 就沿用」，不处理就会把竖屏分镜配上横屏片段，
    # 成片上下黑边、人物被裁。这里把旧段视频**改名隔离**（不删，留证据）：
    # 文件名一换，沿用判定自然失效，全部按新画幅重出；⑪ 也看不到旧文件，拼不进去。
    # 隔离完立刻删标记：即便本次中途停止，续跑时旧段已不在原名上，不会误沿用。
    _aspect_mark = Path(board_file).parent / "aspect-changed.json"
    if _aspect_mark.is_file():
        try:
            _mk = json.loads(_aspect_mark.read_text(encoding="utf-8"))
        except Exception:
            _mk = {}
        if str(_mk.get("to") or "") == VIDEO_ASPECT:
            _moved = quarantine_old_aspect_videos(frames_dir)
            try:
                _aspect_mark.unlink()
            except Exception:
                pass
            steps.append({"name": "⑨画幅变更", "status": "warn",
                          "stdout": ("⑦ 把画幅改成了 %s：%d 段旧画幅视频已改名为 "
                                     "*.old-aspect.mp4 隔离，本次全部按新画幅重出"
                                     % (VIDEO_ASPECT, _moved))})
            _notify()

    # ⑨ 视频异步（与 ④b/⑧ 同一套 P10 回调）：启用后每段「提交即释放」，网关出完直接
    # POST 回调写 frames/<seg>.mp4；不再用一条连接死等 5~10 分钟被自己的预算/看门狗切断。
    # 取不到 key 或 SHUOHAO_IMG_ASYNC=0 时参数为空 → provider_gen 走原来那条轮询路，
    # payload 与行为逐字不变（本地 ComfyUI / 直连 agnes 等不支持回调的引擎会自然跳过）。
    _async_args = []
    _submit_mode = str(cfg.get("video_submit_mode") or "auto").lower()
    if _submit_mode not in ("auto", "sync", "async"):
        _submit_mode = "auto"
    # B：异步最大在途窗口（0=不限，保持现状「全提完再统一 settle」）。
    # 仅异步提交路径（段 rc=3）会用；同步/直连本来就一段一段提，自动忽略。
    try:
        _inflight_limit = int(cfg.get("video_max_inflight") or 0)
    except (TypeError, ValueError):
        _inflight_limit = 0
    if _inflight_limit < 0:
        _inflight_limit = 0
    try:
        import img_cb as _img_cb
        _ca, _async_dir = _img_cb.cli_args_for(frames_dir.parent)
        if _ca:
            # 有网关回调可用。auto/async 走「提交即释放、等推送落盘」；
            # sync 走「一段出完再提交下一段」的原同步串行（不附加回调参数，
            # provider_gen 便回到原地轮询出片的旧行为）。
            if _submit_mode == "sync":
                _async_args = []
                steps.append({"name": "⑨视频提交模式", "status": "ok",
                              "stdout": "video_submit_mode=sync：强制同步串行（一段出完再提交下一段）；"
                                         "尾帧续接可用"})
                _notify()
            else:
                _async_args = list(_ca) + ["--async-mode", "async"]
                _tag = "强制多线程异步" if _submit_mode == "async" else "自动（配了回调→异步提交）"
                steps.append({"name": "⑨视频提交模式", "status": "ok",
                              "stdout": "video_submit_mode=%s：%s；提交即释放，等网关回调落盘（%s）"
                                         "；尾帧续接在异步提交下不生效"
                                         % (_submit_mode, _tag, _async_dir or "-")})
                _notify()
        else:
            # 直连上游（无 8799 回调）：天然同步串行，与 video_submit_mode 无关。
            if _submit_mode == "async":
                steps.append({"name": "⑨视频提交模式", "status": "warn",
                              "stdout": "video_submit_mode=async 但当前无网关回调（直连上游）→"
                                         "回落同步串行；尾帧续接可用"})
                _notify()
    except Exception:
        _async_args = []
    _pending_async = []     # [(seg_id, out_mp4)]：已提交、等回调的段

    def _step(name, args, out_file=None, timeout=300):
        # ⑨ 视频循环此前完全不查取消标记：任务被标 cancelled 后仍一段接一段出视频，
        # 每段还卡满 300s 超时，能继续烧几小时。启动前 + 运行中都查一次。
        _check_cancelled(job_id or _current_job_id(), name)
        steps.append({"name": name, "status": "running",
                      "started_at": time.strftime("%Y-%m-%d %H:%M:%S")})
        _notify()
        try:
            r = run_checked(job_id, args, timeout=timeout,
                            cwd=str(PROJECT_ROOT), env=env)
            # 退出码 3 = 「已提交异步」（provider_gen video 专用约定），不是失败：
            # 既不能算成功（文件还没来，质感/合集不能跑），也不能触发连续失败冷却。
            ok = r.returncode in (0, 3)
            steps[-1]["status"] = "ok" if ok else "warn"
            if r.returncode == 3:
                steps[-1]["queued"] = True
                steps[-1]["stdout"] = ((r.stdout or "")
                                       + "\n（退出码 3：已提交异步，等网关回调落盘）")[:2000]
            steps[-1]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            steps[-1]["stdout"] = _merge_step_stdout(steps[-1], r.stdout)
            steps[-1]["stderr"] = (r.stderr or "")[:2000]
            if out_file and r.stdout:
                Path(out_file).parent.mkdir(parents=True, exist_ok=True)
                Path(out_file).write_text(r.stdout, encoding="utf-8")
            _notify()
            return r.stdout
        except subprocess.TimeoutExpired:
            steps[-1]["status"] = "timeout"
            steps[-1]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            steps[-1]["stderr"] = f"超过 {timeout}s 未结束"
            _notify()
            return None
        except _PipelineCancelled:
            # 必须继续冒泡：若在这里吞掉，外层 for 循环会接着出下一段视频。
            steps[-1]["status"] = "cancelled"
            steps[-1]["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
            steps[-1]["stderr"] = "任务已取消"
            _notify()
            raise
        except Exception as e:
            steps[-1]["status"] = "error"
            steps[-1]["stderr"] = str(e)[:500]
            _notify()
            return None

    export_args = ["node", str(SKILLS_DIR / "novel-storyboard" / "scripts" / "novel-storyboard.mjs"),
                   "export", str(board_file), "--script", str(script_file), "--protocol", "seedance"]
    if cast_dir and Path(cast_dir).exists():
        export_args += ["--char-refs", str(cast_dir)]
    export_args += ["--out", str(frames_dir)]
    _step("⑨导出seedance", export_args)
    manifest_file = frames_dir / "seedance-manifest.json"
    if not manifest_file.exists():
        return

    # 按模型族选提示词源：agnes/media-gateway 沿用 agnesPrompt（零扰动）；
    # minimax_h3 用 ⑦ 内联的 h3Prompt（含 <Picture k> 对齐指令与切点时刻）；
    # seedance 族用 ⑨ export 出的 seedance.md（【镜头N】结构化字段表，不写秒数）。
    from board import _video_profile_family, _video_prompt_kind, _video_ref_capable  # noqa: F401
    _vid_family = _video_profile_family(vid_profile)
    _prompt_kind = _video_prompt_kind(_vid_family)
    _ref_ok, _ref_why = _video_ref_capable(vid_profile, _vid_family)
    _ref_cap_warned = False
    _board_agnes = {}   # agnesPrompt（原路径，零扰动）
    _board_split = {}   # 双段提示词：{段: {"first_frame":…, "motion":…}}
    _board_h3 = {}      # h3Prompt（H3 用）
    _board_segs = {}    # segment 原对象（H3 多图要读 cuts[].frame）
    try:
        _b = json.loads(Path(board_file).read_text(encoding="utf-8"))
        for _ep in _b.get("episodes") or []:
            for _sg in _ep.get("segments") or []:
                _sid = _sg.get("id")
                if not _sid:
                    continue
                _board_segs[_sid] = _sg
                if _sg.get("agnesPrompt"):
                    _board_agnes[_sid] = _sg["agnesPrompt"]
                if _sg.get("agnesMotionPrompt") or _sg.get("agnesFirstFramePrompt"):
                    _board_split[_sid] = {
                        "first_frame": _sg.get("agnesFirstFramePrompt") or "",
                        "motion": _sg.get("agnesMotionPrompt") or "",
                    }
                if _sg.get("h3Prompt"):
                    _board_h3[_sid] = _sg["h3Prompt"]
    except Exception:
        pass
    # 把「选的模型 → 最终提示词协议」摊开给用户看，便于核对是否跟随选择。
    try:
        _vmc = ((json.loads((PROJECT_ROOT / "config" / "models.json").read_text(encoding="utf-8"))
                 .get("profiles") or {}).get(vid_profile) or {}).get("video") or {}
        _vmid = _vmc.get("model_id") or "(未配置 model_id)"
    except Exception:
        _vmid = "(读取失败)"
    steps.append({"name": "⑨提示词协议", "status": "ok",
                  "stdout": ("模型=%s（model_id=%s）→ 引擎族=%s → 提示词=%s；"
                             "每段按此协议生成，协议文件=frames/<段>/%s-prompt.json"
                             % (vid_profile, _vmid, _vid_family or "(未识别)",
                                _prompt_kind, _prompt_kind))})
    _notify()

    # P1-5 尾帧续接：cfg.video_tail_frame（默认 False）→ 段 N+1 优先用同场景段 N 的
    # 尾帧作首帧（比场景图/关键帧连贯）。默认关闭=与现有行为一字不差。
    # 注意：开关必须在「建映射」之前求值，否则映射块读到未定义名直接 NameError。
    _tail_frame_on = bool(cfg.get("video_tail_frame"))
    _tail_used = 0

    # P1-5 尾帧续接：建「段 → 同场景前一段」映射（只跨同 sceneIndex、同集），
    # 以及「段 → 尾帧落点」frames/<seg>/tail-frame.png。只在开关开启时构建。
    _tail_prev = {}
    if _tail_frame_on:
        try:
            _tail_prev = _build_tail_prev(
                json.loads(Path(board_file).read_text(encoding="utf-8")))
        except Exception:
            _tail_prev = {}

    # sceneIndex → 场景名：⑨ 可选把场景图作为首帧（config.video_first_frame）
    _scene_name_by_idx = {}
    # 角色 id → 名字：reference 多图参考模式要用定妆图目录 cast/<名字>/default/
    _cast_id2name = {}
    try:
        _art = json.loads((Path(frames_dir).parent / "art" / "art.json").read_text(encoding="utf-8"))
        _bp = json.loads(Path(board_file).read_text(encoding="utf-8"))
        _scene_name_by_idx = scene_map_from_board(_bp, _art)
        _cast_json = Path(frames_dir).parent / "characters" / "cast.json"
        if _cast_json.exists():
            _cdata = json.loads(_cast_json.read_text(encoding="utf-8"))
            _cast_id2name = {str(c.get("id")): str(c.get("name") or c.get("id"))
                             for c in (_cdata.get("characters") or []) if c.get("id")}
    except Exception:
        _scene_name_by_idx = {}

    # ⑨ 首帧模式（⑩ 前移后才可能生效）：
    #   off/False      纯文生视频（默认，兼容旧行为）
    #   scene/True     ④b 场景图作首帧（旧 video_first_frame=true）
    #   keyframe       ⑧ 关键帧作首帧；若 ⑩ 出过报告，只取 pass/warn 的帧
    #   qc_passed      严格模式：没有 QC 结果或该段帧未通过，就不给首帧（回退文生视频）
    _vff = cfg.get("video_first_frame")
    _vff_s = str(_vff).lower() if _vff not in (None, False) else ""
    _vff_mode = ("scene" if _vff is True or _vff_s in ("true", "scene", "1") else
                 "qc_passed" if _vff_s in ("qc_passed", "qc", "pass") else
                 "keyframe" if _vff_s in ("keyframe", "frame") else "off")
    # ⑨ 多图参考模式（config.video_ref_mode=reference）：文字提示词 + 人物定妆图 +
    # 场景图当参考，不锁首帧。首帧模式让输出「续拍」输入图、人物一动就崩；reference
    # 把图当身份/场景参考，画面按提示词重画，一致性更好。默认 off=零扰动。
    _ref_mode_s = str(cfg.get("video_ref_mode") or "").strip().lower()
    # 只有这些族的契约真吃「多图数组」：agnes 直连=images、H3=ref_field。<Picture k>。
    # 8799 网关要按上游厂商指定字段（实测 agnes 上游拒绝 reference_images、网关又不转发
    # images），所以网关只有 profile 显式配了 video.ref_images_field 才算支持。
    # ark/seedance 只吃单图，强开 reference 会让图被静默丢掉、退化成纯文生视频。
    # 这些事实现在只在 scripts/video_caps.py 写一遍：这里读表，profile 可覆盖。
    try:
        _vprof = ((json.loads((PROJECT_ROOT / "config" / "models.json").read_text(encoding="utf-8"))
                   .get("profiles") or {}).get(vid_profile) or {}).get("video") or {}
    except Exception:
        _vprof = {}
    try:
        from video_caps import video_caps as _video_caps, describe as _caps_describe
    except ImportError:
        def _video_caps(fam, prof=None):
            return {"multi_ref": fam in ("agnes", "minimax_h3"), "max_ref_images": VIDEO_REF_HARD_CAP,
                    "family": fam or "(unknown)", "keyframe": "exclusive", "split_prompt": True}

        def _caps_describe(fam, prof=None):
            return ""
    _vc = _video_caps(_vid_family, _vprof)
    _ref_multi_ok = bool(_vc.get("multi_ref"))
    _ref_mode_want = _ref_mode_s in ("reference", "multi", "refs")
    _ref_mode_on = _ref_mode_want and _ref_multi_ok
    # 参考模式里是否把 ⑧ 关键帧排在 images 第一位（锁首帧构图）。默认开：
    # 只传人物+场景时，构图完全交给提示词，跨镜头容易跳；video_ref_keyframe=0 可退回旧行为。
    _ref_kf_on = str(cfg.get("video_ref_keyframe", "1")).strip().lower() not in ("0", "false", "off", "no")
    # 单段参考图上限：按引擎能力表的数字为准（agnes 视频 /v1/videos 只收 5 张，第 6 张
    # 整段 400；图片链路的 6 张不是同一预算）。配置只能往下调，不能越过能力表。
    try:
        _vc_max = int(_vc.get("max_ref_images") or VIDEO_REF_HARD_CAP)
    except (TypeError, ValueError):
        _vc_max = VIDEO_REF_HARD_CAP
    try:
        _ref_max = int(cfg.get("video_ref_max") or _vc_max)
    except (TypeError, ValueError):
        _ref_max = _vc_max
    _ref_max = min(_vc_max, max(2, _ref_max))
    if _ref_mode_want:
        steps.append({"name": "⑨参考图预算", "status": "ok" if _ref_mode_on else "warn",
                      "stdout": _caps_describe(_vid_family, _vprof)
                                + ("；本次上限 %d 张" % _ref_max if _ref_mode_on else "")})
        _notify()
    # 是否在 prompt 首行说明「图1=首帧构图，其余=人物/场景」；默认开，video_ref_hint=0 可关。
    _ref_hint_on = str(cfg.get("video_ref_hint", "1")).strip().lower() not in ("0", "false", "off", "no")
    if _ref_mode_want and not _ref_mode_on:
        steps.append({"name": "⑨多图参考(已关闭)", "status": "warn",
                      "stderr": ("video_ref_mode=reference 但引擎族 %s 不支持多图参考"
                                 "（agnes 需直连 profile；8799 网关要配 ref_images_field），"
                                 "请改用视频首帧模式" % (_vid_family or "(未识别)"))})
        _notify()
    _ref_used = 0
    _ref_kf_used = 0
    # 双段提示词命中数：关键帧已进参考图的段只发「运动段」文本
    _split_motion_used = 0
    _ref_trim_warned = False
    _ref_kf_missing = 0
    # 关键帧因「人物+场景吃满预算」未入选的段数（优先级让位，不算缺失）
    _ref_kf_dropped = 0
    _ref_kf_drop_warned = False
    # 本段参考图里是否含人物定妆图（决定用哪版图序说明）
    _ref_has_chars = False
    _qc_state = {}
    if _vff_mode in ("keyframe", "qc_passed") or (_ref_mode_on and _ref_kf_on):
        try:
            _qc_state, _, _ = parse_qc_results(frames_dir.parent / "qc-results.json")
        except Exception:
            _qc_state = {}
    _ff_used, _ff_skipped = 0, 0
    _ff_skipped_segs = []  # 回退文生视频的段 ID：终态 warn 里点名，不再只留一个计数
    _empty_prompt_segs = []  # prompt 为空、根本没提交生成的段：不能静默消失
    _reused_existing = []  # 已有 mp4、本轮按续跑语义跳过重烧的段

    # only_segs 优先（精确到段，用于只补未生成 / 单段重出）；否则 only_eps 按集过滤。
    # 两者都不传时 allowed=None → 全量。
    allowed = None
    # 显式点名要重出的段/集：这些段即使已有 mp4 也要重跑（重出 = 覆盖意图）。
    _explicit_targets = bool(only_segs or only_eps)
    if only_segs:
        allowed = set(str(x) for x in only_segs)
    elif only_eps:
        allowed = set()
        try:
            _b = json.loads(Path(board_file).read_text(encoding="utf-8"))
            for _ep in _b.get("episodes") or []:
                if _ep.get("ep") in only_eps:
                    for _sg in _ep.get("segments") or []:
                        allowed.add(_sg.get("id"))
        except Exception:
            allowed = None
    # 只跑变更段（config.video_only_changed）：⑦ 写下的 change-set.json 里有
    # 新增/改动段；没有变更集（旧 run）或显式给了 only_segs/only_eps 时都不覆盖。
    # 明确「无变化」时 allowed 为空集 —— 不提交任何段，比默默全量重烧省钱。
    if allowed is None and str(cfg.get("video_only_changed", "")).strip().lower() in ("1", "true", "on", "yes"):
        try:
            try:
                from change_set import changed_segments as _changed_segments
            except ImportError:
                from webapp.change_set import changed_segments as _changed_segments
            _chg = _changed_segments(Path(board_file).parent)
        except Exception:
            _chg = None
        if _chg is None:
            steps.append({"name": "⑨只跑变更段(跳过)", "status": "warn",
                          "stderr": "未找到 storyboard/change-set.json（旧 run 或 ⑦ 未跑），本轮仍全量"})
        else:
            allowed = set(_chg)
            steps.append({"name": "⑨只跑变更段", "status": "ok" if _chg else "skip",
                          "stdout": (f"变更集 {len(_chg)} 段：" + ", ".join(sorted(_chg)[:12])
                                     + (" …" if len(_chg) > 12 else "")) if _chg
                                    else "⑦ 之后没有段内容变化，本轮不提交视频生成"})
        _notify()

    def _grade_one(seg_id, out_video, vstat):
        """单段电影质感（三层：eq + vignette + noise）。

        从主循环里抽出来是为了**异步段也能补做**：回调落盘时视频早已不在本轮
        生成窗口内，不抽出来就只能给同步生成的段做质感。
        前置门：只有 mp4 真的存在且非空才跑 ffmpeg（上游失败/预算耗尽时绝不启动）。
        """
        if not cfg.get("video_grade", True):
            return
        _p = Path(out_video)
        if vstat == "ok" and _p.exists() and _p.stat().st_size > 0:
            vid_path = _p.resolve()
            _ffmpeg = _find_ffmpeg()
            if _ffmpeg:
                # 不用 _step(..., [])：空 argv 交给 run_checked → subprocess 在 Windows
                # 抛 [WinError 87]，凭空多一条 error step。这里手动插占位再回填状态。
                _qname = f"⑨质感-{seg_id}"
                _qstep = {"name": _qname, "status": "running",
                          "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
                steps.append(_qstep)
                _notify()
                _qok = _grade_single_clip(_ffmpeg, vid_path, vid_path, steps, _qname, True)
                _qstep["status"] = "ok" if _qok else "warn"
                _qstep["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                _notify()
            else:
                steps.append({"name": f"⑨质感-{seg_id}", "status": "warn",
                              "stderr": "未找到 ffmpeg，跳过单段重编码"})
        else:
            steps.append({"name": f"⑨质感-{seg_id}", "status": "skip",
                          "stderr": "视频未产出（上游失败/预算耗尽），跳过质感，待修好上游后续跑"})
            _notify()

    try:
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        # 失败段重新入队，连败 5 段冷却 20 分钟再来一轮，直到队列清空。
        # 队满/配额耗尽是暂时性的，直接熔断会把本次任务后面几十段全丢掉。
        from collections import deque as _deque
        _queue = _deque(seg for seg in manifest
                        if allowed is None or seg.get("segment") in allowed)
        _consec_fail = 0
        _cool_round = 0
        _cooldown_sec = _video_cooldown_sec(cfg)
        _max_rounds = _video_max_rounds(cfg)
        _give_up = False        # 到上限后：不再重排失败段，但剩余未试过的段照常跑
        _limit_notified = False  # 上限告警只写一次，避免后续失败刷屏
        _failed_segs = []       # 最终放弃的段（写进收尾告警）
        # P73：派发前读子进程流水账。上一段撞开闸之后，后面几段没必要再各起一个
        # 进程去撞同一个必败原因 —— 那已经不是"看得见"，而是"拦得住"。
        # 默认开；video_circuit_skip=off 可退回"每段都去试"的老行为。
        _gate_on = str(cfg.get("video_circuit_skip", "on")).strip().lower() \
            not in ("0", "off", "false", "no")
        try:
            _gate_window = float(cfg.get("video_circuit_skip_window") or 900)
        except Exception:
            _gate_window = 900.0
        _gate_journal = Path(frames_dir).parent / ".circuit.jsonl"
        # P74：跨 run 记忆。本 run 的流水账只能管到这一步跑完；隔天重跑同一份稿子，
        # 还会再白撞三次同一个必败上游。记忆文件是"上一次 run 刚撞开"的短名单，
        # 默认 6 小时，video_circuit_memory_hours=0 可关掉。
        try:
            _gate_mem_h = float(cfg.get("video_circuit_memory_hours", 6) or 6)
        except Exception:
            _gate_mem_h = 6.0
        _gate_mem_ttl = max(0.0, _gate_mem_h) * 3600.0
        _gate_skipped = []      # 被闸跳过的段（收尾统一告警，绝不静默丢段）
        _gate_reason = ""
        _gate_fp = ""           # 命中的指纹（收尾写进跨 run 记忆）
        _gate_host = ""         # 命中指纹的主机（复查与成功记账用）
        # P75：闸开了不等于"后面全都不许试"。第一段被拦时**放一段真的去跑**，
        # 它才是探针：跑通了说明上游已恢复，写一条成功记录把闸当场解开，
        # 后面的段落照常跑；跑不通就保持开闸，剩下的照样跳过。
        # 代价固定为"最多白跑一段"，收益是"上游恢复后不必人工重跑整步"。
        _gate_probe_on = str(cfg.get("video_circuit_probe", "on")).strip().lower() \
            not in ("0", "off", "false", "no")
        _gate_probe_used = False
        _gate_probe_seg = ""
        # P78：复查段的结局只写一次。此前只有「撞到重试上限」才写 sidecar，
        # 而默认路径下复查段失败一次后，下一轮就被仍然开着的闸拦下（跳过），
        # 永远到不了上限 → 「复查未过」这条小标实际上不可达。现在补在跳过那一刻记。
        _gate_probe_wrote = False
        # 上一次进程崩了/被取消，上游却可能还在出片：先找回这些任务去收口，不要当新任务重提。
        _rec_segs = []
        _recovered = _recover_pending_async(frames_dir.parent)
        if _recovered:
            _rec_segs = sorted(s for s, _ in _recovered)
            steps.append({"name": "⑨视频·找回未完成", "status": "running",
                          "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                          "stdout": "上次进程已提交但未落盘 %d 段：%s（本轮不重提，等回调）"
                                    % (len(_rec_segs), "、".join(_rec_segs))})
            _notify()
            _pending_async.extend(_recovered)
        while _queue:
            seg = _queue.popleft()
            seg_id = seg.get("segment", "")
            if seg_id in _rec_segs:
                steps.append({"name": f"⑨视频-{seg_id}", "status": "ok",
                              "stdout": "上游已在出片（上次进程遗留任务），跳过重提"})
                _notify()
                continue
            # 每段的显式检查点：即使某一步的异常被吞掉，也不会继续往下一段烧钱
            _check_cancelled(job_id or _current_job_id(), f"⑨视频-{seg_id}")
            # P73 派发前闸门：跳过不是丢弃 —— 段名照写进步骤、状态 skip、
            # 收尾再汇总一条 warn，让人一眼前知道"这些段没试，原因是上游开着闸"。
            if _gate_on:
                try:
                    from circuit_journal import gate_decision as _gate_dec
                    _gd = _gate_dec("⑨视频", path=_gate_journal, window=_gate_window,
                                    memory_ttl=_gate_mem_ttl)
                except Exception:
                    _gd = {"skip": False, "reason": ""}
                if _gd.get("skip"):
                    _gate_reason = _gd.get("reason") or _gate_reason
                    _gate_fp = _gd.get("fp") or _gate_fp
                    _gate_host = _gd.get("host") or _gate_host
                    # P75 复查：第一次被拦时放这一段真跑，成功即解闸（见上面 _gate_probe_on）
                    if _gate_probe_on and not _gate_probe_used:
                        _gate_probe_used = True
                        _gate_probe_seg = seg_id
                        steps.append({"name": f"⑨视频·开闸复查-{seg_id}", "status": "running",
                                      "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                      "stdout": "闸开着，但放这一段真跑去验一次上游：%s" % _gate_reason})
                        _notify()
                    else:
                        # P78：这一段就是刚验失败的复查段 —— 闸还开着，它不会再跑了，
                        # 就在这里把「复查未过」记下来，否则列表/报告上永远是"开闸中"，
                        # 没人知道到底验过没有。
                        if _gate_probe_seg == seg_id and not _gate_probe_wrote:
                            _write_video_probe(
                                frames_dir.parent, seg_id, False,
                                "复查段已试过仍失败，闸未解除：%s" % (
                                    _gate_reason or "同因开闸")[:120])
                            _gate_probe_wrote = True
                        _gate_skipped.append(seg_id)
                        steps.append({"name": f"⑨视频-{seg_id}", "status": "skip",
                                      "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                      "finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                      "stdout": "上游同因开闸，本次不再起子进程：%s" % _gate_reason})
                        _notify()
                        continue
            seedance_md = frames_dir / seg_id / "seedance.md"
            prompt_json = frames_dir / seg_id / ("%s-prompt.json" % _prompt_kind)
            prompt_text = ""
            _spl = _board_split.get(seg_id) or {}
            if _prompt_kind == "agnes":
                # 原路径逐字保留：优先 ⑦ 内联 agnesPrompt，否则 seedance.md 转 agnes
                _pj_payload = {"prompt": _board_agnes.get(seg_id) or "", "refs": {}}
                if _spl.get("first_frame"):
                    _pj_payload["first_frame_prompt"] = _spl["first_frame"]
                if _spl.get("motion"):
                    _pj_payload["motion_prompt"] = _spl["motion"]
                if _board_agnes.get(seg_id):
                    prompt_json.write_text(json.dumps(_pj_payload, ensure_ascii=False, indent=2), encoding="utf-8")
                elif seedance_md.exists():
                    _conv_args = [sys.executable, str(SCRIPTS_DIR / "convert-to-agnes.py"),
                                  "--seedance", str(seedance_md), "--out", str(prompt_json)]
                    # 与 ⑦ 内联生成同一题材来源：CLI 兜底路径不能退回写死的古装前缀。
                    _genre = ((cfg or {}).get("default_genre") or (cfg or {}).get("genre") or "")
                    _look = ((cfg or {}).get("look") or (cfg or {}).get("default_look") or "")
                    if _genre or _look:
                        _conv_args += ["--genre", _genre, "--look", _look]
                    run_checked(job_id, _conv_args,
                                timeout=60, env=env, cwd=str(PROJECT_ROOT))
                if prompt_json.exists():
                    try:
                        _pj_data = json.loads(prompt_json.read_text(encoding="utf-8"))
                        prompt_text = _pj_data.get("prompt", "")
                        # CLI 兜底出来的 json 只有 prompt：把 ⑦ 已算好的双段提示词补写进去，
                        # 保证「文件=实发」在两条路径上口径一致。
                        if _spl and (_spl.get("first_frame") or _spl.get("motion")):
                            if _spl.get("first_frame"):
                                _pj_data["first_frame_prompt"] = _spl["first_frame"]
                            if _spl.get("motion"):
                                _pj_data["motion_prompt"] = _spl["motion"]
                            prompt_json.write_text(json.dumps(_pj_data, ensure_ascii=False, indent=2),
                                                   encoding="utf-8")
                    except Exception:
                        prompt_text = ""
            elif _prompt_kind == "h3":
                # H3 官方协议：正文手写 h3Prompt（含 <Picture k> 对齐与切点时刻）。
                # 未生成时回落 agnesPrompt 并显式告警，不静默用错协议。
                prompt_text = _board_h3.get(seg_id) or ""
                if not prompt_text:
                    prompt_text = _board_agnes.get(seg_id) or ""
                    steps.append({"name": "⑨提示词回落", "status": "warn",
                                  "stderr": "%s 缺 h3Prompt，已回落 agnesPrompt（H3 对齐指令不可用）" % seg_id})
                    _notify()
                prompt_json.write_text(json.dumps({"prompt": prompt_text, "refs": {}}, ensure_ascii=False, indent=2), encoding="utf-8")
                # 兼容旧 CLI（resume_videos / run-full-pipeline）硬编码读 agnes-prompt.json
                (frames_dir / seg_id / "agnes-prompt.json").write_text(
                    json.dumps({"prompt": prompt_text, "refs": {}}, ensure_ascii=False, indent=2), encoding="utf-8")
            else:  # seedance 族：直接发 export 出的结构化镜头表，不写秒数
                if seedance_md.exists():
                    prompt_text = seedance_md.read_text(encoding="utf-8")
                elif _board_segs.get(seg_id, {}).get("blocking"):
                    # 兜底：从 board 段字段拼一份最小结构化文本（无 seedance.md 时）
                    _sg = _board_segs[seg_id]
                    prompt_text = "【人物关系与构图逻辑】%s\n%s" % (
                        _sg.get("blocking") or "", (seg.get("prompt") or ""))
                else:
                    prompt_text = _board_agnes.get(seg_id) or ""
                    steps.append({"name": "⑨提示词回落", "status": "warn",
                                  "stderr": "%s 缺 seedance.md，已回落 agnesPrompt" % seg_id})
                    _notify()
                prompt_json.write_text(json.dumps({"prompt": prompt_text, "refs": {}}, ensure_ascii=False, indent=2), encoding="utf-8")
                (frames_dir / seg_id / "agnes-prompt.json").write_text(
                    json.dumps({"prompt": prompt_text, "refs": {}}, ensure_ascii=False, indent=2), encoding="utf-8")
            if prompt_text:
                dur = min(max(int(seg.get("seconds", 10)), 4), 12)
                out_video = frames_dir / f"{seg_id}.mp4"
                # 续跑不重烧已有的段：这是「续跑」与本意「重出」的分界线。
                # 2026-12-17 实测教训：中断后从 videos 阶段续跑，⑨ 把 111 段全部
                # 重新提交（其中 49 段早已出片），既烧配额又可能把已合格的一段换成
                # 更差的。默认「已有非空 mp4 就跳过」，只有显式点名重出（only_segs/
                # only_eps）或 cfg.video_skip_existing=false 才重新提交。
                if reuse_existing_video(cfg, out_video, _explicit_targets):
                    _reused_existing.append(str(seg_id))
                    continue
                # provider_gen 内部对每个片段随机挑一个 key
                # 首帧参考图：scene=④b 场景图；keyframe/qc_passed=⑧ 关键帧（⑩ 通过后）。
                # 部分模型不支持 image 模式，provider_gen 内部会自动回落文生视频。
                _ref_args = []
                _refs = []
                _kf_ref = ""
                _ref_has_chars = False
                _ref_kf_ref_first = False
                # reference 多图参考模式：关键帧（锁构图）+ 出场角色定妆图 + 本段场景图。
                # 与首帧/尾帧互斥——开了 reference 就不走下面的 keyframe/scene/尾帧分支。
                if _ref_mode_on and _ref_ok:
                    # ① 关键帧：与 ⑧ 同一张，⑩ 有结论时跳过明确 fail/error 的帧
                    if _ref_kf_on:
                        _rkfp = pick_first_frame(frames_dir, seg_id, _qc_state or None,
                                                 require_pass=bool(_qc_state), allow_unknown=True)
                        if _rkfp:
                            _kf_ref = str(_rkfp)
                        else:
                            _ref_kf_missing += 1
                    # ② 该段所有 cut 的出场角色（去重、保序）→ cast/<名字>/default/front-full.v*.png
                    # 注意：这里的 seg 是 ⑨ export 出的 seedance-manifest 条目（cuts 是**数字**），
                    # 角色/场景索引在 board 段对象里，必须从 _board_segs 取（2026-12-16 修：
                    # 原来直接迭代 seg["cuts"] 会 TypeError 'int' object is not iterable）。
                    _bseg = _board_segs.get(seg_id) or {}
                    _cuts = _bseg.get("cuts")
                    if not isinstance(_cuts, list):
                        _cuts = []
                    _seen_chars = []
                    for _cut in _cuts:
                        for _cid in ((_cut or {}).get("characters") or []):
                            _cname = _cast_id2name.get(str(_cid))
                            if _cname and _cname not in _seen_chars:
                                _seen_chars.append(_cname)
                    _char_refs = []
                    for _cname in _seen_chars:
                        _cdir = Path(frames_dir).parent / "cast" / _cname / "default"
                        if not _cdir.is_dir():
                            _cdir = Path(frames_dir).parent / "cast" / _cname
                        _full = sorted(_cdir.glob("front-full.v*.png"))
                        if not _full:
                            _full = sorted(_cdir.glob("front-full*.png"))
                        if _full:
                            _char_refs.append(str(_full[-1]))  # 取最高版本定妆图
                    # ③ 本段场景图（场景索引同样以 board 段为准）
                    _scene_ref = ""
                    _sidx = _bseg.get("sceneIndex") or seg.get("sceneIndex")
                    _sname = _scene_name_by_idx.get(_sidx)
                    if _sname:
                        _scp = Path(frames_dir) / "scenes" / f"{_sname}.png"
                        if _scp.exists():
                            _scene_ref = str(_scp)
                    _refs = _assemble_ref_list(_kf_ref, _char_refs, _scene_ref, _ref_max)
                    _ref_has_chars = any(str(c) in _refs for c in _char_refs)
                    _ref_kf_ref_first = bool(_ref_hint_on and _kf_ref and _refs
                                             and _refs[0] == _kf_ref)
                    # 关键帧因「人物+场景已吃满上限」没进本次参考图：单独记一条，
                    # 报告里能直接看出这段是有构图锚但挤不进去，而不是关键帧缺失。
                    if _kf_ref and _refs and _kf_ref not in _refs:
                        _ref_kf_dropped += 1
                        if not _ref_kf_drop_warned:
                            steps.append({"name": "⑨参考图(关键帧未入)", "status": "ok",
                                          "stdout": ("人物+场景已达 video_ref_max=%d，"
                                                     "关键帧按优先级让位、不入参考图"
                                                     "（人物/场景一致性优先，首段即 %s）"
                                                     % (_ref_max, seg_id))})
                            _ref_kf_drop_warned = True
                            _notify()
                    if len(_refs) < ((1 if _kf_ref else 0) + len(_char_refs) + (1 if _scene_ref else 0)):
                        if not _ref_trim_warned:
                            steps.append({"name": "⑨多图参考(超上限截断)", "status": "warn",
                                          "stderr": ("单段参考图超过 video_ref_max=%d，已按"
                                                     "「人物+场景优先、关键帧只在余量时加入」"
                                                     "截掉部分图" % _ref_max)})
                            _ref_trim_warned = True
                            _notify()
                    if _refs:
                        _ref_args = ["--ref-images", ",".join(_refs)]
                        _ref_used += 1
                        if _kf_ref and _refs[0] == _kf_ref:
                            _ref_kf_used += 1
                    elif not _ref_cap_warned:
                        steps.append({"name": "⑨多图参考(无可用图)", "status": "warn",
                                      "stderr": "video_ref_mode=reference 但该段未找到关键帧/角色定妆图/场景图，回落纯文生视频"})
                        _ref_cap_warned = True
                        _notify()
                # P1-5 尾帧续接：同场景上一段的末帧（若已落盘）优先作首帧，
                # 比场景图/关键帧更连贯。仅当开关开、引擎支持参考图、尾帧确在才命中。
                _tail_hit = ""
                if _ref_mode_on and _ref_ok:
                    pass  # reference 模式已决定参考图，跳过首帧/尾帧分支
                elif _tail_frame_on and _ref_ok:
                    _prev = _tail_prev.get(seg_id)
                    if _prev:
                        _tp = Path(frames_dir) / _prev / "tail-frame.png"
                        if _tp.exists() and _tp.stat().st_size > 0:
                            _tail_hit = str(_tp)
                            _ref_args = ["--ref-image", str(_tp)]
                            _tail_used += 1
                if not _tail_hit and not (_ref_mode_on and _ref_ok):
                    # reference 模式已用 --ref-images 决定参考图，不再叠加首帧逻辑。
                    if _vff_mode != "off" and not _ref_ok:
                        # 首帧模式开着但引擎不支持：明确记一条，不再假装生效。
                        # provider_gen 也会在 set_ref_image 时打 [warn] 到步骤 stderr；
                        # 这里再加一条汇总级步骤，报告顶部告警面板能直接看到。
                        if not _ref_cap_warned:
                            steps.append({"name": "⑨首帧参考图(不可用)", "status": "warn",
                                          "stderr": _ref_why + "；本次按纯文生视频生成"})
                            _ref_cap_warned = True
                            _notify()
                    elif _vff_mode == "scene":
                        _sname = _scene_name_by_idx.get(seg.get("sceneIndex"))
                        if _sname:
                            _scp = Path(frames_dir) / "scenes" / f"{_sname}.png"
                            if _scp.exists():
                                _ref_args = ["--ref-image", str(_scp)]
                    elif _vff_mode in ("keyframe", "qc_passed"):
                        if _vff_mode == "qc_passed":
                            # 严格模式：没有 QC 结果或该段帧未通过，就不给首帧。
                            _kfp = pick_first_frame(frames_dir, seg_id, _qc_state,
                                                    require_pass=True, allow_unknown=False)
                        else:
                            # keyframe 模式：有 QC 结果时跳过明确 fail/error 的帧，
                            # 但“还没检过”的新帧要放行——单集重切后新段没跑 ⑩，
                            # 不能因为不在旧 qc-results.json 里就退化成纯文生视频。
                            _kfp = pick_first_frame(frames_dir, seg_id, _qc_state or None,
                                                    require_pass=bool(_qc_state),
                                                    allow_unknown=True)
                        if _kfp:
                            _ref_args = ["--ref-image", _kfp]
                            _ff_used += 1
                        else:
                            _ff_skipped += 1
                            _ff_skipped_segs.append(str(seg_id))
                # H3 的 h3Prompt 用 <Picture k> 对齐每段各 cut；按 cut 序号把该段
                # 所有关键帧按序传入，让对齐指令有实际图片可指。仅在 ref_field
                # 已配置（provider 真支持多图）时才传，否则上面已记「不可用」告警。
                if _prompt_kind == "h3" and _ref_ok and not _ref_mode_on and _vff_mode in ("keyframe", "qc_passed"):
                    # seg_id 形如 E01-01 → 帧在 frames/E01/E01-01-cN.png
                    _ep_dir = Path(frames_dir) / seg_id.split("-")[0] if "-" in seg_id else Path(frames_dir)
                    _seg_frames = sorted(_ep_dir.glob(f"{seg_id}-c*.png"))
                    if len(_seg_frames) > 1:
                        _ref_args += ["--ref-images", ",".join(str(p) for p in _seg_frames)]
                # 参考图定下来之后再回填 refs：原来这里写死 `refs: {}`，于是
                # agnes-prompt.json 永远看不出这段到底挂了哪张首帧（用户 2026-12-14 报障）。
                # 现在 refs 记录真正传给引擎的路径（相对 run 根），纯文生视频才留空 {}。
                _refs_actual = _refs_from_args(_ref_args, frames_dir.parent)
                for _pj in (prompt_json, frames_dir / seg_id / "agnes-prompt.json"):
                    _pj_update_refs(_pj, _refs_actual)
                # 图序说明：多图参考时告诉模型「第一张是首帧构图、其余是人物/场景」。
                # 不加这句，参考图只是一堆无标注的输入，模型可能按提示词重画而丢掉构图。
                # 关键帧没进参考图时改用「依次为人物与场景」版，绝不能把人物图说成首帧。
                _send_prompt = prompt_text
                # 双段提示词（首帧/运动）：关键帧已作第 1 张参考图时，第 0 秒构图由图片
                # 锁住，文本只发运动段；否则仍发整段（首帧描述 + 运动都写在里面）。
                prompt_text, _split_hit = _pick_split_prompt(
                    _prompt_kind, _ref_kf_ref_first, _spl, prompt_text)
                if _split_hit:
                    _send_prompt = prompt_text
                    _split_motion_used += 1
                if _ref_kf_ref_first:
                    _send_prompt = _REF_IMAGE_HINT + prompt_text
                elif _refs and _ref_hint_on:
                    _send_prompt = (_REF_IMAGE_HINT_NO_KF if _ref_has_chars
                                    else _REF_IMAGE_HINT_SCENE) + prompt_text
                if _send_prompt != prompt_text:
                    for _pj in (prompt_json, frames_dir / seg_id / "agnes-prompt.json"):
                        _pj_set_prompt(_pj, _send_prompt)
                # 画幅由 board.json 统一决定（见函数开头 VIDEO_ASPECT）
                _v_aspect = VIDEO_ASPECT
                _step(f"⑨视频-{seg_id}", [sys.executable, str(SCRIPTS_DIR / "provider_gen.py"), "video",
                                          "--profile", vid_profile, "--prompt", _send_prompt,
                                          "--out", str(out_video), "--duration", str(dur),
                                          "--resolution", cfg.get("default_resolution", "720P"),
                                          "--aspect", _v_aspect,
                                          "--fallback-profiles", vid_fb,
                                          "--max-wait", str(VIDEO_MAX_WAIT),
                                          *_async_args,
                                          *_ref_args], timeout=VIDEO_SEG_TIMEOUT)
                # 失败调度：段重新入队到队尾，连败到阈值就冷却一轮再来。
                # 必须在 ⑨质感 step 插入之前读 steps[-1]，否则读到的是质感步骤。
                _vstat = steps[-1].get("status")
                _queued = bool(steps[-1].get("queued"))
                # P75：这一段真出片了 → 给闸门写一条成功记录（"开闸之后又成功了"），
                # 并把跨 run 记忆改成"成功"。闸是单向阀的话，上游恢复了也要等满窗口，
                # 这里补上解除的那一半。
                if _vstat == "ok":
                    try:
                        from circuit_journal import note_ok as _note_ok
                        _note_ok("⑨视频", fp=_gate_fp, host=_gate_host,
                                 path=_gate_journal)
                    except Exception:
                        pass
                    if _gate_fp and _gate_mem_ttl > 0:
                        try:
                            from circuit_journal import remember as _remember_ok
                            _remember_ok("⑨视频", _gate_fp, host=_gate_host,
                                         ok=True)
                        except Exception:
                            pass
                    if _gate_probe_seg == seg_id:
                        _write_video_probe(frames_dir.parent, seg_id, True)
                        steps.append({
                            "name": "⑨视频·开闸解除",
                            "status": "ok",
                            "stdout": ("复查段 %s 出片成功，上游已恢复：闸当场解开，"
                                       "后面未跑的段照常提交（此前被拦下的段 %d 个）"
                                       % (seg_id, len(_gate_skipped))),
                        })
                        _notify()
                        _gate_reason = ""
                        _gate_fp = ""
                        _gate_probe_seg = ""
                _consec_fail, _requeue, _cool = _video_retry_on_result(
                    _consec_fail, VIDEO_FAIL_STREAK, _vstat == "ok")
                # 先判上限再决定要不要重排：到上限的那一段本身也要记为放弃，
                # 不能先 append 再关闭重试（否则它会永远留在队列里转）。
                _hit_limit = bool(_cool and _max_rounds and _cool_round >= _max_rounds)
                if _hit_limit:
                    _give_up = True
                if _requeue and not _give_up:
                    _queue.append(seg)      # 失败段留到下一轮，不跳过、不丢段
                elif _requeue:
                    _failed_segs.append(seg_id)
                    # 复查段放弃了 → 记下"这次不是误拦"，让列表小标能说清是白跑还是救回来了
                    if _gate_probe_seg == seg_id and not _gate_probe_wrote:
                        _write_video_probe(
                            frames_dir.parent, seg_id, False,
                            (steps[-1].get("stderr") or steps[-1].get("stdout") or "")[:160])
                        _gate_probe_wrote = True
                if _cool:
                    _verr = (steps[-1].get("stderr") or steps[-1].get("stdout") or "")[:220]
                    if _hit_limit:
                        if not _limit_notified:
                            steps.append({
                                "name": "⑨视频·重试上限",
                                "status": "warn",
                                "stderr": ("已冷却重试 %d 轮（约 %.1f 小时）仍有段失败：%s。"
                                           "按 cfg.video_fail_max_rounds=%d 停止重试；"
                                           "放弃的段不再重排，队列剩余 %d 段仍会各尝试一次。"
                                           "若上游需要更久，调大该值；设 0 则无限重试。"
                                           % (_cool_round,
                                              _cool_round * _cooldown_sec / 3600.0,
                                              _verr, _max_rounds, len(_queue))),
                            })
                            _notify()
                            _limit_notified = True
                        continue
                    _cool_round += 1
                    _video_cooldown(
                        _cooldown_sec, job_id, steps, _notify,
                        reason=("连续 %d 段视频失败，最后一因：%s；上游多半是队列满/配额耗尽"
                                % (VIDEO_FAIL_STREAK, _verr)),
                        pending=[s.get("segment", "") for s in _queue],
                        round_no=_cool_round)
                    continue
                # 已提交异步：文件还在网关队列里，本轮不做质感；收口阶段等回调落盘后
                # 由 `_settle_video_async` 统一补做（否则会报「未产出」的假 skip）。
                if _queued:
                    _pending_async.append((seg_id, out_video))
                    # B：异步最大在途窗口（_inflight_limit>0 才启用；0=现状「全提完再统一 settle」）。
                    # 本段已提交、已计入在途；达到上限就原地等到任一回调/轮询落盘
                    # （在途数回落到 < 上限）才放行下一段，避免上百段一次性打爆上游。
                    # 预算耗尽仍未腾出名额则照常继续提交（退化为全量提交，不丢段、不死等）。
                    if _inflight_limit > 0:
                        _inflight_drain(frames_dir.parent, _inflight_limit,
                                        job_id, _notify)
                    continue
                # ⑨后加：若 video_grade 开，则对单段再叠加电影质感（_GRADE 三层：eq + vignette + noise）
                # 前置门：只有视频真正产出 mp4 才叠加质感。上游配额耗尽/队列满时 out_video
                # 根本不存在，旧代码无条件跑 ffmpeg 降级阶梯 → 3 条 "No such file" 噪声。
                # 失败段已重排队，此处不再记 skip（20 分钟一轮会刷屏且误导）。
                _grade_one(seg_id, out_video, _vstat)
                # P1-5：段同步出片成功（含质感重编码后的最终 mp4）→ 抽末帧备给
                # 同场景下一段作首帧。抽不出静默回落，不影响出片。
                if _tail_frame_on and _vstat == "ok":
                    _extract_tail_frame(frames_dir, seg_id, out_video)
            else:
                # prompt 为空不是“已完成”：不提交生成、不占视频预算，但必须留痕。
                _empty_prompt_segs.append(str(seg_id))
                steps.append({"name": "⑨视频·空提示词", "status": "warn",
                              "stderr": "%s 的提示词为空，已跳过（未提交视频生成）" % seg_id})
                _notify()
        if _gate_skipped:
            # P74：把这次命中的指纹写进跨 run 记忆。跳过只解决了"本 run 后面几段"，
            # 记忆解决的是"过一会儿/明天再跑一次又白撞三次"。
            if _gate_fp and _gate_mem_ttl > 0:
                try:
                    from circuit_journal import remember as _remember
                    _remember("⑨视频", _gate_fp, host=_gate_host)
                except Exception:
                    pass
            _probe_note = ""
            if _gate_probe_used:
                _probe_note = ("已放 %s 先去验一次，仍失败 —— 这次不是误拦；"
                               % (_gate_probe_seg or "第一段"))
            steps.append({
                "name": "⑨视频·上游开闸跳过",
                "status": "warn",
                "stderr": ("%d 段没有尝试生成（不是失败，是被同因熔断拦下）：%s。%s原因：%s。"
                           "上游恢复后重跑本步即可补；不想跳过就把 video_circuit_skip 设 off"
                           "（跨 run 记忆用 video_circuit_memory_hours 调，设 0 关记忆；"
                           "复查段用 video_circuit_probe 关）。"
                           % (len(_gate_skipped), "、".join(_gate_skipped[:20]),
                              _probe_note, _gate_reason or "同因开闸")),
            })
            _notify()
        if _failed_segs:
            steps.append({
                "name": "⑨视频·未完成段",
                "status": "warn",
                "stderr": ("重试上限后仍有 %d 段未产出：%s。"
                           "可用「单集重跑」补跑，或调大 cfg.video_fail_max_rounds 后重跑本步。"
                           % (len(_failed_segs), "、".join(_failed_segs[:20]))),
            })
            _notify()
        # ⑨ 异步收口：所有段都提交完后一次性等回调（不是每段等），
        # 于是总耗时≈最慢一段，而不是「段数 × 超时」。
        if _pending_async:
            _settle_video_async(frames_dir, _pending_async, cfg, steps, _notify,
                                job_id=job_id, grade_one=_grade_one,
                                tail_frame_on=_tail_frame_on)
        # 异步是否真生效：参数下发 ≠ 上游接受。直连 agnes 会忽略/400 回调字段，
        # 表面「提交即释放」，实际一段一段同步等，总耗时=段数×出片时间。
        # 收尾做一次事实核对，下次别再把这件事当配置问题排查。
        if _async_args and not _pending_async:
            _adir = frames_dir.parent / ".img-async"
            _has_rec = _adir.exists() and any(_adir.glob("*.json"))
            if not _has_rec:
                steps.append({"name": "⑨异步提交·未生效", "status": "warn",
                              "stderr": ("已下发异步参数（video_submit_mode=%s），但本 run 没有任何"
                                         "异步提交记录：上游未接受回调字段，全部回落同步串行。"
                                         "总耗时≈段数×出片时间，这是 provider 能力限制，不是配置问题。"
                                         % _submit_mode)})
                _notify()
        # 参考模式优先生效时，首帧/尾帧分支本来就不执行，别再报「0 段用首帧」误导。
        if _ref_mode_on and _ref_ok:
            steps.append({"name": "⑨多图参考",
                          "status": "warn" if (_ref_kf_missing and _ref_kf_on) else "ok",
                          "stdout": (f"video_ref_mode=reference：{_ref_used} 段带参考图"
                                     f"（其中 {_ref_kf_used} 段含关键帧，{_ref_kf_dropped} 段因"
                                     f"人物+场景达上限未加关键帧），"
                                     f"{_split_motion_used} 段关键帧已锁首帧、提示词只发运动段；"
                                     f"优先级 人物/场景→有余量再加关键帧，单段上限 {_ref_max} 张"),
                          **({"stderr": "%d 段无可用关键帧（只传人物/场景）" % _ref_kf_missing}
                             if (_ref_kf_missing and _ref_kf_on) else {})})
            _notify()
        elif _vff_mode != "off":
            steps.append({"name": "⑨首帧模式",
                          "status": "warn" if _ff_skipped_segs else "ok",
                          "stdout": (f"video_first_frame={_vff_mode}：{_ff_used} 段使用首帧参考图，"
                                     f"{_ff_skipped} 段回退文生视频；⑩ 结论覆盖 {len(_qc_state)} 帧"),
                          **({"stderr": "以下段无可用首帧，已回退文生视频：" + "、".join(_ff_skipped_segs[:30])}
                             if _ff_skipped_segs else {})})
            _notify()
        if _tail_frame_on:
            steps.append({"name": "⑨尾帧续接", "status": "ok",
                          "stdout": (f"video_tail_frame=on：{_tail_used} 段以同场景上段尾帧作首帧"
                                     f"（比场景图/关键帧连贯）；其余段回落 {_vff_mode or '纯文'}")})
            _notify()
        if _reused_existing:
            steps.append({"name": "⑨续跑沿用", "status": "skip",
                          "stdout": (f"已有成片 {len(_reused_existing)} 段未重烧（续跑语义）："
                                     + "、".join(_reused_existing[:12])
                                     + (" …" if len(_reused_existing) > 12 else "")
                                     + "；要重出请点名段/集，或设 video_skip_existing=false")})
            _notify()

        # 交付完整度：状态仍可以是 done，但详情必须明确写“缺 N 段”，不能只靠日志。
        _expected_ids = [str(_s.get("segment")) for _s in manifest
                         if _s.get("segment") and (allowed is None or _s.get("segment") in allowed)]
        _produced_set = set()
        for _sid in _expected_ids:
            _vp = frames_dir / f"{_sid}.mp4"
            try:
                if _vp.exists() and _vp.stat().st_size > 0:
                    _produced_set.add(_sid)
            except Exception:
                pass
        _missing_ids = [_sid for _sid in _expected_ids if _sid not in _produced_set]
        if _expected_ids:
            _stderr_parts = []
            if _missing_ids:
                _stderr_parts.append("缺 %d 段：%s" % (len(_missing_ids), "、".join(_missing_ids[:30])))
            if _empty_prompt_segs:
                _stderr_parts.append("空提示词 %d 段：%s"
                                     % (len(_empty_prompt_segs), "、".join(_empty_prompt_segs[:30])))
            steps.append({
                "name": "⑨视频·交付完整性",
                "status": "warn" if (_missing_ids or _empty_prompt_segs) else "ok",
                "stdout": ("预期 %d 段，已产出 %d 段，缺 %d 段；空提示词 %d 段"
                           % (len(_expected_ids), len(_produced_set), len(_missing_ids),
                              len(_empty_prompt_segs))),
                **({"stderr": "；".join(_stderr_parts)} if _stderr_parts else {}),
            })
            _notify()
    except _PipelineCancelled:
        steps.append({"name": "⑨视频生成", "status": "cancelled", "stderr": "任务已取消"})
        _notify()
        raise
    except Exception as e:
        # 只把 str(e) 写进步骤时，「'int' object is not iterable」这类内部 bug 完全
        # 没有行号可查（2026-12-16 实测）。整段栈打到 stderr，步骤里仍只留一行摘要。
        try:
            import traceback as _tb
            sys.stderr.write("[⑨视频生成异常] %s\n%s\n" % (e, _tb.format_exc()[-2000:]))
            sys.stderr.flush()
        except Exception:
            pass
        steps.append({"name": "⑨视频生成", "status": "error", "stderr": str(e)[:300]})
        _notify()


def scene_map_from_board(board_obj, art_obj):
    """board 段 sceneIndex → 场景名（名字取自 art.json 的 id→name）。

    两代 board 结构都要认：
    - 旧：`episodes[].scenes[*]` 直接带 sceneIndex/sceneId；
    - 现行：`episodes[].segments[*]` 只有 sceneIndex，sceneId 藏在 cuts[].sceneId。
    漏掉后者，场景图永远进不了 ⑨ 的参考图（2026-12-16 实例：refs 只有关键帧+人物）。
    """
    id2name = {str(s.get("id")): str(s.get("name") or s.get("id"))
               for s in ((art_obj or {}).get("scenes") or []) if s.get("id")}
    out = {}
    for ep in (board_obj or {}).get("episodes") or []:
        for sc in ep.get("scenes") or []:
            if sc.get("sceneIndex") is not None and sc.get("sceneId") in id2name:
                out[sc["sceneIndex"]] = id2name[sc["sceneId"]]
        for sg in ep.get("segments") or []:
            idx = sg.get("sceneIndex")
            if idx is None or idx in out:
                continue
            scid = sg.get("sceneId")
            if scid not in id2name:
                for cut in (sg.get("cuts") if isinstance(sg.get("cuts"), list) else []):
                    cand = (cut or {}).get("sceneId")
                    if cand in id2name:
                        scid = cand
                        break
            if scid in id2name:
                out[idx] = id2name[scid]
    return out


def _build_tail_prev(board_obj):
    """P1-5：建「段 id → 同集同场景内的前一段 id」映射。

    只有同集（ep）且同 sceneIndex 的相邻段才续接：跨场景（换景）或跨集
    （时间/地点跳）串尾帧会穿帮，故不链。同一场景内按分镜顺序串成链：
    E01-02→E01-01、E01-03→E01-02 ……

    返回 {段id: 前一段id}；每场景首段不在映射里（没有前段）。
    数据异常（board 结构不合法）返回 {}，调用方静默回落。
    """
    if not isinstance(board_obj, dict):
        return {}
    prev_of = {}
    last_in_scene = {}
    for ep in board_obj.get("episodes") or []:
        if not isinstance(ep, dict):
            continue
        epn = ep.get("ep")
        for sg in ep.get("segments") or []:
            if not isinstance(sg, dict):
                continue
            sid = sg.get("id")
            if not sid:
                continue
            key = (epn, sg.get("sceneIndex"))   # 同集 + 同场景才续接
            prev_id = last_in_scene.get(key)
            if prev_id:
                prev_of[str(sid)] = str(prev_id)
            last_in_scene[key] = sid
    return prev_of


def _inflight_drain(run_dir, limit, job_id=None, _notify=None, budget_s=1800, poll_every=5):
    """B：异步提交节奏保护。已提交到 limit 段在途时，原地等到任一回调/轮询落盘
    （在途数 < limit）才放行下一段，避免上百段一次性全塞进网关队列打爆上游。

    只读 img_cb 的「视频」kind 记录在途数（status 非 done/failed），每 poll_every 秒
    刷一次心跳；任务取消立刻冒泡 _PipelineCancelled；预算耗尽仍未腾出名额则返回
    False，调用方照常继续提交（退化为现状「全提完再 settle」，不丢段、不死等）。
    默认 limit=0 时本函数根本不会被调用（零扰动）。返回 True=腾出名额 / False=预算耗尽。
    """
    import img_cb as _icb
    try:
        total = int(budget_s or 0)
    except (TypeError, ValueError):
        total = 1800
    t0 = time.time()
    while True:
        if job_id is not None:
            _check_cancelled(job_id, "⑨视频·在途窗口")
        try:
            _beat_job(job_id)
        except Exception:
            pass
        try:
            inflight = sum(1 for r in _icb.list_records(run_dir)
                           if str(r.get("kind") or "") == "视频"
                           and r.get("status") not in ("done", "failed"))
        except Exception:
            inflight = 0
        if inflight < limit:
            return True
        if time.time() - t0 >= total:
            return False
        try:
            _notify()
        except Exception:
            pass
        time.sleep(poll_every)


def _extract_tail_frame(frames_dir, seg_id, out_video):
    """P1-5：从已产出的段视频抽末帧 → frames/<seg>/tail-frame.png。

    稳健取法：ffprobe 拿时长 → 从（时长-0.1s）精确取 1 帧（≈末帧）；
    拿不到时长/无 ffprobe 时退回 ffmpeg `-sseof -0.1`。失败/无 ffmpeg/空文件
    静默回落返回 None，绝不阻断出片——尾帧只是下一段的「可选」首帧来源，
    抽不出就回落到场景图/关键帧首帧逻辑。
    """
    try:
        _p = Path(out_video)
        if not (_p.exists() and _p.stat().st_size > 0):
            return None
        _ffmpeg = _find_ffmpeg()
        if not _ffmpeg:
            return None
        _dst = Path(frames_dir) / seg_id / "tail-frame.png"
        _dst.parent.mkdir(parents=True, exist_ok=True)
        # 定位 ffprobe（grade_concat 现成的解析器，比手搓路径可靠）
        _probe = _find_ffprobe()
        _ss = None
        if _probe:
            try:
                _dur = subprocess.run(
                    [_probe, "-v", "error", "-show_entries", "format=duration",
                     "-of", "default=nw=1:nk=1", str(_p)],
                    capture_output=True, text=True, timeout=30)
                if _dur.returncode == 0 and _dur.stdout.strip():
                    _ss = max(0.0, float(_dur.stdout.strip()) - 0.1)
            except Exception:
                _ss = None
        if _ss is not None:
            # -ss 放 -i 之后=精确定位（解码到该时刻取 1 帧，短视频也快）
            _r = subprocess.run(
                [_ffmpeg, "-y", "-i", str(_p), "-ss", "%.3f" % _ss,
                 "-frames:v", "1", str(_dst)],
                capture_output=True, text=True, timeout=120)
        else:
            _r = subprocess.run(
                [_ffmpeg, "-y", "-sseof", "-0.1", "-i", str(_p),
                 "-frames:v", "1", str(_dst)],
                capture_output=True, text=True, timeout=120)
        if _r.returncode == 0 and _dst.exists() and _dst.stat().st_size > 0:
            return str(_dst)
    except Exception:
        pass
    return None


def _recover_pending_async(run_dir):
    """把上一次进程留下、已提交上游但还没落盘的视频任务找回来。

    提交成功那一刻 img_cb 就把 `<run>/.img-async/<task_id>.json` 原子写到了磁盘
    （task_id + poll_url + dest），所以进程崩了、任务被取消、机器重启，都还能凭它继续等。
    重提的代价是双份：队满时大概率再失败一次，等于同一段钱花两遍（2026-12-18 现象）。

    只挑 kind=视频、且 dest 还不存在的记录；空文件也算没完成。
    """
    try:
        import img_cb
    except Exception:
        return []
    try:
        recs = img_cb.list_records(Path(run_dir))
    except Exception:
        return []
    out, seen = [], set()
    for r in recs:
        if str(r.get("kind") or "") != "视频":
            continue
        seg = str(r.get("asset_id") or "").strip()
        dest = str(r.get("dest") or "").strip()
        if not seg or not dest or seg in seen:
            continue
        try:
            p = Path(dest)
            if p.exists() and p.stat().st_size > 0:
                continue
        except OSError:
            pass
        seen.add(seg)
        out.append((seg, dest))
    return out


def _settle_video_async(frames_dir, pending, cfg, steps, _notify, job_id=None, grade_one=None,
                       tail_frame_on=False):
    """⑨ 视频异步收口：等网关回调把已提交的段写进 frames/<seg>.mp4。

    pending: [(seg_id, out_path)]，返回 (done, left_seg_ids)。

    为什么先提交完再统一等：每段一个子进程、提交只要几秒，真正的耗时在网关出片。
    旧做法是逐段「请求 + 轮询」，一条连接要挂 5~10 分钟，撞上我方段预算/看门狗
    就被切断，网关却还在出 —— 成品永远送不回来（2026-11-26 现象）。
    现在提交完立刻释放连接，等回调或 `img_cb.wait_pending` 的 poll_url 兜底。
    """
    try:
        import img_cb
    except Exception:
        return 0, [s for s, _ in pending]
    if not pending:
        return 0, []
    run_dir = Path(frames_dir).parent
    try:
        budget = int(cfg.get("video_async_budget") or 1800)
    except (TypeError, ValueError):
        budget = 1800

    step = {"name": "⑨视频异步等待", "status": "running",
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "stdout": "已提交 %d 段，等网关回调落盘（预算 %ds）" % (len(pending), budget)}
    steps.append(step)
    try:
        _notify()
    except Exception:
        pass

    def _tick(done, total, left):
        step["stdout"] = "视频异步：已完成 %d/%d，仍等 %d 段（%s）" % (
            done, total, len(left), "、".join(sorted(left)[:12]))

    def _stop():
        # 只抛不返回 True：取消要立刻冒泡成 _PipelineCancelled，
        # 而不是让 wait_pending 当成「正常结束」继续往下走。
        if job_id:
            _check_cancelled(job_id, "⑨视频异步等待")
        return False

    try:
        done, left = img_cb.wait_pending(run_dir, budget, on_tick=_tick,
                                         should_stop=_stop, kinds=("视频",))
    except _PipelineCancelled:
        step["status"] = "cancelled"
        step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            _notify()
        except Exception:
            pass
        raise
    except Exception as e:
        step["status"] = "warn"
        step["stderr"] = ("等待回调异常：%s" % str(e)[:200])
        step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            _notify()
        except Exception:
            pass
        return 0, [s for s, _ in pending]

    left_set = set(str(x) for x in (left or []))
    arrived = 0
    for seg_id, out in pending:
        _st = None
        for s in reversed(steps):
            if s.get("name") == "⑨视频-%s" % seg_id:
                _st = s
                break
        _p = Path(out)
        if _p.exists() and _p.stat().st_size > 0:
            arrived += 1
            if _st is not None:
                _st.pop("queued", None)
                _st["status"] = "ok"
                _st["stdout"] = ((_st.get("stdout") or "")
                                 + "\n（已由网关回调落盘：%s）" % _p.name)[:2000]
            if grade_one:
                grade_one(seg_id, out, "ok")
            # P1-5：异步段落盘后补抽尾帧（下一段可能拿它当首帧）
            if tail_frame_on:
                _extract_tail_frame(frames_dir, seg_id, out)
        else:
            if _st is not None:
                _st["status"] = "warn"
                _st["stderr"] = ("预算耗尽仍未回调落盘；网关可能仍在出片，"
                                 "稍后重跑本步（未落盘的段会重新提交）")[:2000]

    if left_set:
        step["status"] = "warn"
        step["stderr"] = ("预算耗尽，仍有 %d 段未落盘：%s\n"
                          "【怎么处理】网关任务仍在内存里时，重跑本步会再次提交；"
                          "也可先看 8799 的 /admin/async-tasks 确认状态"
                          % (len(left_set), "、".join(sorted(left_set)[:20])))
    else:
        step["status"] = "ok"
        step["stdout"] = "视频异步全部落盘（%d 段，经网关回调）" % arrived
    step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        _notify()
    except Exception:
        pass
    return arrived, sorted(left_set)


def _wait_keyframe_async(frames_dir, ep, budget_s, steps, _notify, job_id=None):
    """⑧ 本集异步收口：等网关回调把 202 的帧写进 frames/E##/，返回 (完成数, 剩余 key)。

    与 ④b 共用 img_cb.wait_pending（含 poll_url 兜底）。board 不能 import
    pipeline_steps（反向依赖），所以这里只做薄封装：步骤记账 + 取消检查。
    """
    try:
        import img_cb
    except Exception:
        return 0, []
    run_dir = Path(frames_dir).parent
    pref = "E%02d-" % int(ep)
    match = lambda rec, p=pref: str(rec.get("asset_id") or "").startswith(p)

    step = {"name": "⑧关键帧异步等待-E%02d" % int(ep), "status": "running",
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "stdout": "等待网关回调落盘（预算 %ds）" % budget_s}
    steps.append(step)
    try:
        _notify()
    except Exception:
        pass

    def _tick(done, total, left):
        step["stdout"] = "关键帧异步：已完成 %d/%d，仍等 %d 帧（%s）" % (
            done, total, len(left), "、".join(sorted(left)[:10]))

    try:
        done, left = img_cb.wait_pending(run_dir, budget_s, on_tick=_tick,
                                         kinds=("关键帧",), match=match)
    except Exception as e:
        step["status"] = "warn"
        step["stderr"] = str(e)[:200]
        step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            _notify()
        except Exception:
            pass
        return 0, []

    if left:
        step["status"] = "warn"
        step["stderr"] = ("预算耗尽，仍有 %d 帧未回调落盘：%s\n"
                          "【怎么处理】可稍后单步重跑本集关键帧（已出的帧会跳过）"
                          % (len(left), "、".join(sorted(left))))
    else:
        step["status"] = "ok"
        step["stdout"] = "本集关键帧异步全部落盘（%d 帧）" % done
    step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    try:
        _notify()
    except Exception:
        pass
    return done, left


