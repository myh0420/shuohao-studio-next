#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""支路 codev（代码视频）：C1 剪辑表 → C2 场景 → C4 逐帧 → C3 接触表 → C5 配乐 → C6 合成质检。

P89 是四步（C1/C2/C4/C6），P90 补了两步：
  * **C3 接触表**（渲后门）：每镜收尾帧拼一张图，20 秒看完 30 镜；它的位置在 C4
    之后是事实决定的——没有帧拼不出来。编号沿用方案里的 C3。
  * **C5 配乐**：按镜边界用 numpy 合成底乐（卡点 + 长音 pad + 侧链），换掉 P89 的
    anullsrc 静音占位。`codev_music=0` 仍可回落静音做对照实验，报告会写明是 silence。

和 talk 的关系：复用 ctx / Step / Runner / publish / 逐帧器（scene_render_pw.js），
**不复用**图板语言与音频主轴——codev 的时间轴来自剪辑表，不来自语音。

零模型、零素材、零网络：整条支路只有 Python + Canvas + ffmpeg（配乐用 numpy 现场算）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import codev_plan
import codev_render
import publish
from pipeline import Step

SCRIPTS_DIR = Path(__file__).resolve().parent.parent.parent / "scripts"

# 改表最多给门续期几次（P95）。门是一段"人不在场就不会过去"的时间，改表说明
# 人在场——但"人在场"不能变成"门永不关门"：续期有上限，账上有次数。
CODEV_RENEW_MAX = 3
# 采样表留档保留几份（P99）。留 6 份：够"现在 / 上一版 / 上上版 / 上上上版"，
# 再多就只是把没人翻的旧图堆在产出目录里。
CODEV_SAMPLE_KEEP = 6
# 结构度低于这个值的帧，dHash 算两次都可能不同（P102）。实测本项目片子里正常画帧
# 1.8–6.5、几乎纯色 0.5，所以 0.8 只抓"基本没有可比结构"的那一类。
CODEV_PROBE_GRAD_MIN = 0.8

# gate.json 的读—改—写锁（P95）：改表线程与等门线程会同时写这份账。
_GATE_LOCK = threading.RLock()


def _cfg(ctx, key, default=None):
    v = (getattr(ctx, "cfg", None) or {}).get(key)
    return default if v in (None, "") else v


def _flag(ctx, key, default=True):
    v = str(_cfg(ctx, key, "1" if default else "0")).strip().lower()
    return v not in ("0", "false", "off", "no")


def _scale_of(ctx):
    """P123：输出倍率。1 = 原档（1080 系），2 = 4K 档。

    只认 1/2：3 倍以上是 3240×5760，逐帧截图与 x264 veryfast 都会退化成"等一夜"，
    而这条支路的定位是"当天交片"。认不出的值一律回 1，并让 C1 账里照实写。
    """
    try:
        sc = int(float(_cfg(ctx, "codev_scale", 1) or 1))
    except (TypeError, ValueError):
        sc = 1
    return sc if sc in (1, 2) else 1


def _denoise_of(ctx):
    """P129：4K 档的去噪档位。`light`（默认）/ `off`。

    为什么要给开关：P128 起 4K 档（放大倍率 ≥2）自动加 hqdn3d，账上写了降 82%、SSIM 差
    0.0012——那是"插值振铃"材质的结论。但素材是实拍纹理（石材、布料、纸张扫描）时，
    轻降噪也会把纹理抹平一点，这时候该关。**默认开着**：绝大多数片子是版面 + 字，噪点
    是放大带出来的假东西，去掉不吃亏。
    只认两个值，认不出的（拼错、空）一律回 light，账里照实写最终生效的是哪一档。
    """
    v = str(_cfg(ctx, "codev_denoise", "light") or "light").strip().lower()
    return "off" if v in ("off", "0", "false", "no", "关", "不降噪") else "light"


def _edit_raw(ctx):
    """剪辑表从哪来：`codev_edit` 优先，其次落到 ctx.text（续跑时两者都可能空）。"""
    raw = _cfg(ctx, "codev_edit", "")
    if not str(raw).strip():
        raw = getattr(ctx, "text", "") or ""
    return raw


# ── 确认门的账（P94）──────────────────────────────────────────────────
# 门是一段"人不在场就不会过去"的时间，它必须有账：几点开的、中间改过几次表、
# 谁把它推过去的、等了多久。只知道"最终 ok"等于把这段等待当成不存在。
#
# 账落在产出目录的 `gate.json`（跟着 run 走、跟着任务删），不写进 .beat.jsonl：
# 心跳账是逐秒的流水，门是一段有始有终的状态机，两者的读法不一样。
def _gate_log(out_dir, ev, **kw):
    """往 gate.json 里追加一条门的事件。读不到就新建；写不进去不该拦主链。

    P95：这里必须加锁。写这份账的有两条腿——改表的那条（HTTP 线程）和等门的那条
    （管线线程），P95 真机连改六次时撞上了：两边各自"读—改—写"，后写的把先写的
    整段盖掉，`opened_at` 变成空、事件只剩最近几条。这不是"少记一条"，
    是**门的账在关键时刻自己消失**——P93 的 `.beat.jsonl` 撕裂是同一种错误的另一面。
    """
    with _GATE_LOCK:
        p = Path(out_dir) / "gate.json"
        doc = {}
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(doc, dict):
                doc = {}
        except Exception:
            doc = {}
        doc.setdefault("v", 1)
        doc.setdefault("events", [])
        one = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "ev": ev}
        one.update(kw)
        doc["events"].append(one)
        # reopen 的累计次数要落在顶层：gate_rotate 换了新账之后，事件里只剩这一轮，
        # 累计值只能靠这个键接着数（P97-1c）。
        if ev == "reopen" and kw.get("reopens_total") is not None:
            try:
                doc["reopens_total"] = int(kw["reopens_total"])
            except Exception:
                pass
        if not doc.get("opened_at") and ev == "open":
            doc["opened_at"] = one["at"]
        if ev in ("confirm", "timeout", "cancel"):
            doc["closed_at"] = one["at"]
            doc["exit"] = ev
            if "waited" in kw:
                doc["waited"] = kw["waited"]
            # P99：把"一共等了多久"也落到顶层。只写在事件里的话，
            # 后面再追加一条 render 事件，取"最后一条事件的 waited_total"就落空了——
            # 第 7/8 轮的账里"一共 0 秒"就是这么来的。
            if kw.get("waited_total") is not None:
                doc["waited_total"] = kw["waited_total"]
        try:
            publish.atomic_write_json(p, doc)
        except Exception:
            pass
        return doc


def gate_open(out_dir):
    """门是不是"开着却没人等"：gate.json 有 opened_at、没有 exit。

    P97 用它判断"这条任务的门是半路断的"——服务重启会把等门的线程带走，
    盘上的账却停在一半：既没有 confirm 也没有 timeout。这种门点确认也不会继续，
    页面必须直说，并给出"重开门"这条路。
    """
    try:
        doc = json.loads((Path(out_dir) / "gate.json").read_text(encoding="utf-8"))
    except Exception:
        return False
    return bool(doc.get("opened_at")) and not doc.get("exit")


def _gate_by(jid, default="ui"):
    """这次点确认/改表是谁按的：`ui`（页面按钮）/ `api`（脚本或接口）/ 调用方自带的名字。

    P98：账里只写"详情页按钮"等于没写——同一台机器上既有页面、也有取证脚本，
    事后要能分清"是人点的"还是"脚本推的"。
    """
    try:
        import job_runtime as _jrb
        v = _jrb._job_gate_by(jid)
        if v:
            return str(v)[:24]
    except Exception:
        pass
    return default


def patch_min_shot(out_dir):
    """这一轮改过表的最早一镜（1 起）；没改过返回 0。

    P98 续渲要它：改第 3 镜就只需要从第 3 镜的第一帧往后渲。
    P99 起它退成**兜底**：真正的起点按 `frames.json` 里存的逐镜指纹比出来
    （见 `render_plan`）。记账只在"盘上还没有指纹"时用，比如老任务第一次续渲。
    """
    try:
        doc = json.loads((Path(out_dir) / "gate.json").read_text(encoding="utf-8"))
    except Exception:
        return 0
    shots = []
    for e in (doc.get("events") or []):
        if e.get("ev") != "patch":
            continue
        try:
            s = int(e.get("shot") or 0)
        except Exception:
            s = 0
        if s > 0:
            shots.append(s)
    return min(shots) if shots else 0


def _log_migrations(out, mig):
    """把这次迁移记进独立账（P101）。

    C1 的步骤文本每轮都会被下一轮的文本覆盖，问"这张表历史上被改过几次、具体改了什么"
    就永远只有一个答案。独立账跨轮累积，只留最近 40 次——迁移是异常路径，攒到几十次
    说明表本身该重写了。
    """
    try:
        out = Path(out)
        mp = out / "migrations.json"
        try:
            mj = json.loads(mp.read_text(encoding="utf-8")) or {}
        except Exception:
            mj = {}
        items = list(mj.get("items") or [])
        try:
            rnd = int((json.loads((out / "gate.json").read_text(encoding="utf-8"))
                       or {}).get("round") or 0)
        except Exception:
            rnd = 0
        items.append({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "round": rnd,
                      "n": len(mig), "notes": list(mig)[:12]})
        publish.atomic_write_json(mp, {"v": 1, "items": items[-40:]})
        # P102：迁移这件事也要进门的账。两份账各记一份，等于同一件事有两个出处，
        # 导出的那一份永远少一条——P98 的白名单漏键就是这么来的。
        try:
            _gate_log(out, "migrate", n=len(mig), notes=list(mig)[:4],
                      why="dur/text/v", note="源表越界值写回")
        except Exception:
            pass
        return items[-40:]
    except Exception:
        return []


def prefix_missing(frames, start, ext="jpg"):
    """续渲起点之前缺了哪几帧（P99）。

    续渲靠"前缀帧还在盘上"这个前提。前提破了不会报错，只会做出开头空一段的片——
    这种错最难查：片能播、时长对、账上还写着成功。所以渲之前必须点数。
    """
    frames = Path(frames)
    miss = []
    for i in range(0, max(0, int(start))):
        if not ((frames / ("%05d.%s" % (i, ext))).is_file()
                or (frames / ("%05d.jpg" % i)).is_file()
                or (frames / ("%05d.png" % i)).is_file()):
            miss.append(i)
    return miss


def render_plan(out_dir, edit, frames, ext="jpg", scene=None, detail=None):
    """这一趟从第几帧起渲，以及为什么（P99 / P100）。

    返回 `(start, from_shot, why, note)`：
    - `start = 0`：整段渲（第一次跑、内容全变了、没有可复用的前缀）
    - `start = None`：一帧都不用渲（每一镜的指纹和上一趟一样，帧也在，绘制内核也没变）
    - `why`：`full` / `hash` / `patch` / `none` / `prefix` / `scene` / `stale`

    `detail`（P103）：传一个空字典进来，函数会写进去这一趟「比过哪几个点、哪几个帧
    判不了」——结构化清单，而不是只在说明里写一句话。页面要能一条条摆出来。
    """
    out = Path(out_dir)
    frames = Path(frames)
    total = int(edit.get("frames") or 0)
    if total <= 0:
        return 0, 0, "full", ""
    prev = {}
    try:
        prev = json.loads((frames / "frames.json").read_text(encoding="utf-8")) or {}
    except Exception:
        prev = {}
    # P100：先比绘制内核。表一个字没改、但画帧的 JS 改了，也必须整段重造——
    # 否则新代码画的画面永远出不来，而账上还写着"按指纹比对、省 100%"。
    # `scene=None` = 调用方没算，自己算；`scene=""` = 调用方算不出来，这一项不比。
    try:
        cur_scene = scene if scene is not None else codev_render.scene_sig()
    except Exception:
        cur_scene = ""
    prev_scene = prev.get("scene_sig")
    if cur_scene and prev_scene and cur_scene != prev_scene:
        return (0, 0, "scene",
                "画帧内核变了（%s → %s）→ 整段重造" % (prev_scene, cur_scene))
    prev_sigs = prev.get("shot_sigs")
    sigs = codev_plan.shot_sigs(edit)
    # 盘上有没有帧？一张都没有就没有"前缀"可言。
    have = len([x for x in frames.glob("[0-9]*.*")
                if x.suffix.lower() in (".jpg", ".png")]) if frames.is_dir() else 0
    if have <= 0:
        return 0, 0, "full", "盘上还没有帧"
    if isinstance(prev_sigs, list) and len(prev_sigs) == len(sigs):
        changed = codev_plan.first_changed_shot(edit, prev_sigs)
        if not changed:
            if have >= total:
                return None, 0, "none", "每一镜都和上一趟一样，帧也齐"
            return 0, 0, "full", "内容没变但帧不齐（盘上 %d/%d）" % (have, total)
        start = codev_plan.frame_of_shot(edit, changed)
        why = "hash"
        from_shot = changed
    else:
        # 老任务：frames.json 里没有逐镜指纹。退回 P98 的记账法，并说明这是兜底。
        from_shot = patch_min_shot(out)
        if not from_shot:
            return 0, 0, "full", "没有逐镜指纹、这一轮也没改表"
        start = codev_plan.frame_of_shot(edit, from_shot)
        why = "patch"
    if start <= 0 or start >= total:
        return 0, 0, "full", "起点算出来是 %s（整段才 %d 帧）" % (start, total)
    miss = prefix_missing(frames, start, ext)
    if miss:
        return (0, 0, "prefix",
                "前缀缺 %d 帧（最早缺第 %d 帧）→ 退回整段，省不了" % (len(miss), miss[0]))
    # P101：文件在、内核也没变，还不算数——前缀末帧的内容也得是那一版画出来的。
    # 换过编码参数、手工替过帧、上一版画法留下的帧，文件名全都对得上。
    # P102：只看起点前一帧，中间某帧被换就漏了。改成按前缀长度取三个点
    # （末尾 / 3/4 / 1/2，外加 1/4），每点都比一次；并且每点还看结构度，
    # 太素的帧 dHash 本身就不可信，标"判不了"，不假装查过。
    # 代价：多的几个点是毫秒级；比整段重造四十秒便宜三个数量级。
    _plan_probe_note = ""
    try:
        probes = [p for p in (prev.get("probe_sigs") or []) if isinstance(p, dict)]
        if not probes:
            # 老账没有镜内抽点，退回 P101 的每镜末帧
            probes = [dict(t) for t in (prev.get("tail_sigs") or []) if isinstance(t, dict)]
        if probes:
            picked, unclear, checked = [], [], []
            for want in sorted({start - 1, start - start // 4, start - start // 2,
                                start - start * 3 // 4} - {0}):
                if want <= 0:
                    continue
                near = None
                for p in probes:
                    try:
                        i = int(p.get("idx"))
                    except Exception:
                        continue
                    if i >= start:
                        continue
                    if near is None or abs(i - want) < abs(int(near.get("idx")) - want):
                        near = p
                if near is not None and near not in picked:
                    picked.append(near)
            for p in picked:
                idx = int(p.get("idx") or 0)
                now = codev_render.frame_probe(frames, idx, ext)
                was = str(p.get("dhash") or "")
                grad = min(float(p.get("grad") or 0), float((now or {}).get("grad") or 0))
                if not now or not was:
                    continue
                if grad < CODEV_PROBE_GRAD_MIN:
                    # 判不了就说判不了：这帧基本都是同色，指纹算两次都可能不同。
                    unclear.append(idx)
                    if detail is not None:
                        detail.setdefault("unclear", []).append(
                            {"idx": idx, "grad": round(grad, 2),
                             "why": "结构度低于 %.1f，同色区域太多，指纹不可信" % CODEV_PROBE_GRAD_MIN})
                        detail.setdefault("checked", []).append(
                            {"idx": idx, "grad": round(grad, 2), "ok": None})
                    continue
                if now.get("dhash") != was:
                    if detail is not None:
                        detail.setdefault("checked", []).append(
                            {"idx": idx, "grad": round(grad, 2), "ok": False,
                             "old": was, "new": now.get("dhash")})
                        detail["stale_at"] = idx
                    return (0, 0, "stale",
                            "前缀第 %d 帧内容对不上（检查点 %d/%d，%s → %s）→ 退回整段"
                            % (idx, picked.index(p) + 1, len(picked), was,
                               now.get("dhash")))
                if detail is not None:
                    detail.setdefault("checked", []).append(
                        {"idx": idx, "grad": round(grad, 2), "ok": True})
            _plan_probe_note = ""
            if picked:
                _plan_probe_note = "前缀比过 %d 个点" % len(picked)
                if unclear:
                    _plan_probe_note += "（其中 %d 个帧太素、判不了：第 %s 帧）" % (
                        len(unclear), "、".join(str(x) for x in unclear[:3]))
            if detail is not None:
                detail["checked_count"] = len(picked)
                detail["unclear_count"] = len(unclear)
    except Exception:
        _plan_probe_note = ""
    return start, from_shot, why, _plan_probe_note


def versions_any(out_dir):
    """找出"版本帧最多"的那一镜，返回 (镜号, 版本列表)（P98）。

    为什么要扫目录而不是信"最后一次改表是哪一镜"：P97 真机撞到过——重开门之后
    改表记录被清了，详情就去问第 1 镜要版本，可版本在第 3 镜，于是"看全部 N 版"
    明明有文件却空着。问题的根子是"问错了镜"，不是"文件没了"。
    """
    d = Path(out_dir) / "frames" / "sample_prev"
    if not d.is_dir():
        return 0, []
    best = {}
    for p in sorted(d.glob("*_p*_v*.jpg")):
        name = p.name
        try:
            shot_no = int(name.split("_p", 1)[0])
            ver = int(name.rsplit("_v", 1)[1].split(".")[0])
        except Exception:
            continue
        best.setdefault(shot_no, []).append({"ver": ver, "file": name})
    if not best:
        return 0, []
    shot_no = max(best, key=lambda k: (len(best[k]), k))
    return shot_no, sorted(best[shot_no], key=lambda x: x["ver"])


def gate_rounds(out_dir):
    """把每一个门的账（这一轮 + 各 gate.prev<n>.json）读成一段一段（P98）。

    返回按轮次升序的列表，每轮带：档名、轮次、开门/关账时间、出口、改表次数、
    等了多少秒、重开累计。给"门的总览图"和 `ledger.json` 用。
    """
    out = Path(out_dir)
    files = []
    cur = out / "gate.json"
    if cur.is_file():
        files.append(cur)
    for p in sorted(out.glob("gate.prev*.json")):
        files.append(p)
    rounds = []
    for p in files:
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        evs = doc.get("events") or []
        patches = [e for e in evs if e.get("ev") == "patch"]
        # 同一镜改了两处，镜号只该出现一次——"改 3 处（第 3、3、3 镜）"读起来像三个镜。
        _shots = []
        for e in patches:
            if e.get("shot") is not None and e.get("shot") not in _shots:
                _shots.append(e.get("shot"))
        rounds.append({
            "file": p.name,
            "round": int(doc.get("round") or 1),
            "opened_at": doc.get("opened_at") or "",
            "closed_at": doc.get("closed_at") or "",
            "exit": doc.get("exit") or "",
            "patches": len(patches),
            "patch_shots": _shots,
            "waited": doc.get("waited"),
            "reopens_total": doc.get("reopens_total"),
        })
    rounds.sort(key=lambda r: (r.get("round") or 1, r.get("opened_at") or ""))
    return rounds


def versions(out_dir, shot_no):
    """这一镜留下的每一版帧（按第几次改排序）。给"看全部 N 版"用。"""
    d = Path(out_dir) / "frames" / "sample_prev"
    if not d.is_dir():
        return []
    pre = "%05d_p" % int(shot_no)
    out = []
    for p in sorted(d.glob(pre + "*_v*.jpg")):
        try:
            ver = int(p.name.rsplit("_v", 1)[1].split(".")[0])
        except Exception:
            continue
        out.append({"ver": ver, "file": p.name})
    return out


def reopen_count(out_dir):
    """这条任务重开过几次门（累计值，跨轮次）。"""
    try:
        doc = json.loads((Path(out_dir) / "gate.json").read_text(encoding="utf-8"))
    except Exception:
        return 0
    # 换过账的（有 reopens_total）用累计值；没换过账的（P96 的老任务）数事件。
    t = doc.get("reopens_total")
    if t is not None:
        try:
            return int(t)
        except Exception:
            pass
    return sum(1 for e in (doc.get("events") or []) if e.get("ev") == "reopen")


def gate_prev(out_dir):
    """当前这份门账是第几轮、上一轮的账收到了哪个文件名（P97-1c）。"""
    try:
        doc = json.loads((Path(out_dir) / "gate.json").read_text(encoding="utf-8"))
    except Exception:
        return {}
    out = {}
    try:
        out["round"] = int(doc.get("round") or 1)
    except Exception:
        out["round"] = 1
    if doc.get("prev"):
        out["prev"] = str(doc["prev"])
    return out


def gate_rotate(out_dir):
    """重开门之前，把上一轮的门账收起来，另起一份新账（P97-1c）。

    真机撞出来的：门票（`.jobs/<jid>.gate`）被 `gate_reset` 收走了，可门的账
    （产出目录里的 `gate.json`）还留在原地，新一轮的 `open` 直接追加进去。于是
    "重开门"之后导出的账里，上一轮的"确认放行"和这一轮的"开门"混在同一份，
    开门时间还是上一轮的——人看不出哪一轮是哪一轮，这份账等于白记。

    做法：旧账改名成 `gate.prev<n>.json`（运行期不裸删，安全守卫也这么要求），
    写一份新账，只带 `round` / `reopens_total`（累计次数，新账里只剩这一轮，次数
    得靠它接上）/ `prev`（上一轮的档名）/ 空的 `events`。返回这份新账。
    """
    with _GATE_LOCK:
        out = Path(out_dir)
        p = out / "gate.json"
        old = {}
        try:
            old = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(old, dict):
                old = {}
        except Exception:
            old = {}
        try:
            total = int(old.get("reopens_total") or 0)
        except Exception:
            total = 0
        if not total:
            total = sum(1 for e in (old.get("events") or []) if e.get("ev") == "reopen")
        prev_name = ""
        has_old = bool(old.get("opened_at") or old.get("events"))
        if has_old:
            n = 1
            while (out / ("gate.prev%d.json" % n)).exists():
                n += 1
            prev_name = "gate.prev%d.json" % n
            try:
                p.replace(out / prev_name)
            except Exception:
                prev_name = ""
        doc = {"v": 1, "round": (int(old.get("round") or 1) + 1) if old else 1,
               "reopens_total": total, "events": []}
        # P99：跨轮累计等待要接上。换账之后"这一轮等了多久"是新账在算，
        # 但"这条任务为了这部片一共等了多久"得跨轮相加，否则导出永远写着 0。
        # P100：接的必须是上一轮的**墙钟总数** `waited_total`，不是
        # `waited_before + waited`——后者里的 `waited` 只算"最后一次续期之后"，
        # 一轮里续期过一次，续期之前那几十秒就被吃了。第 13 轮真机就是这么丢的
        # 25.8 秒（104.3+9.9=114.2，而那一轮实际是 140.0）。老账没有
        # `waited_total` 时才退回那个近似算法。
        try:
            _tot = old.get("waited_total")
            if _tot is None:
                _tot = float(old.get("waited_before") or 0) + float(old.get("waited") or 0)
            _carry = float(_tot)
        except Exception:
            _carry = 0.0
        doc["waited_before"] = round(_carry, 1)
        if prev_name:
            doc["prev"] = prev_name
        try:
            publish.atomic_write_json(p, doc)
        except Exception:
            pass
        return doc


def edit_shots(out_dir):
    try:
        e = json.loads((Path(out_dir) / "edit.json").read_text(encoding="utf-8"))
        return list(e.get("shots") or [])
    except Exception:
        return []


def _short_table(edit):
    """要不要因为"表太短"跳过采样？这一批的答案是：不跳，只把数摆出来。

    P93 的报告里留过一条"短表采样不划算"。真去算这笔账：合法表的下限是
    `TOTAL_MIN=15 秒`，30fps 就是 450 帧；本机实测整段渲染 0.34 秒/帧 → 至少
    153 秒。而采样一镜一帧总开销 14～53 秒（含起浏览器）。省下来的仍是 100 秒以上，
    **没有哪张合法表便宜到不值得采样**。
    所以不加"自动跳过"的开关：那个开关只会在某些表上悄悄把门拆掉，而它省下的
    从来不是大头。这里改成把两个数一起交给页面（见 `_c3s_sample` 的 `cost`）。
    """
    return False


# ── C1 剪辑表 ─────────────────────────────────────────────────────────────
def _nosplit_block(out):
    """P117：这一片被"不收"掉的自动补词（片本地，一个 run 一份）。

    为什么会需要：P116 让词表自己扫本片文字补词，补得对不对没人能预先保证。
    出现"某个词收进来反而把一行断坏"的时候，唯一办法是改源码删——那就等于
    每一片都要人守着。这里给一个本地黑名单：页面上一颗「不收」写进
    `nosplit_block.json`，下次渲染场景就跳过它。
    """
    p = Path(out) / "nosplit_block.json"
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return []
    words = doc.get("words") if isinstance(doc, dict) else doc
    if not isinstance(words, list):
        return []
    return [str(w) for w in words if str(w or "").strip()]


def _c1_edit(ctx):
    out = ctx.output_path
    sheets = out / "edit_src.json"
    raw = _edit_raw(ctx)
    if str(raw).strip():
        publish.atomic_write_text(sheets, str(raw))
    elif not sheets.is_file():
        ctx.errors.append("C1 剪辑表: 没有剪辑表（codev_edit 为空，目录里也没有 edit_src.json）")
        return
    ar = str(_cfg(ctx, "aspect_ratio", "9:16"))
    fps = _cfg(ctx, "codev_fps", 30)
    style = _cfg(ctx, "codev_style", codev_plan.STYLE_DEFAULT)
    # P91 试片：`codev_preview` 是"只渲前几秒"。0/空 = 渲整段。
    # 越界的值一律夹到 1–6，不因为一个手抖的 300 把人拖进一条 300 秒的试片。
    try:
        pv = float(_cfg(ctx, "codev_preview", 0) or 0)
    except (TypeError, ValueError):
        pv = 0.0
    if pv > 0:
        pv = min(codev_plan.PREVIEW_MAX, max(codev_plan.PREVIEW_MIN, pv))
    else:
        pv = 0.0
    # P100：历史源表里可能还躺着被旧逻辑夹过的越界柱子值。先显式迁移（并记账），
    # 再交给 build。不迁移的话这批老任务在 P100 之后会直接跑不动。
    _mig = []
    try:
        _raw_doc = json.loads(sheets.read_text(encoding="utf-8"))
        _raw_doc2, _mig = codev_plan.migrate_src(_raw_doc)
        if _mig:
            publish.atomic_write_json(sheets, _raw_doc2)
    except Exception:
        _mig = []
    if _mig:
        _log_migrations(out, _mig)
    try:
        edit = codev_plan.build(sheets.read_text(encoding="utf-8"), ar=ar, fps=fps,
                                style=style, preview=pv,
                                hud_h=_cfg(ctx, "codev_hud_h_mode", "auto"),
                                scale=_scale_of(ctx))
    except codev_plan.EditError as e:
        for p in e.problems[:12]:
            ctx.errors.append("C1 剪辑表: " + p)
        return
    est = codev_plan.estimate(edit)
    edit["estimate"] = est
    # P117：这一片"不收"掉的补词。只影响场景里自动补词那一步，不改时间轴，
    # 所以放在 build 之后塞进去最省事——build 不用知道这件事。
    _blk = _nosplit_block(out)
    if _blk:
        edit["nosplit_block"] = _blk
    publish.atomic_write_json(out / "edit.json", edit)
    if ctx.steps:
        ctx.steps[-1]["stdout"] = ("%d 镜 / %.2fs / %dx%d / %d fps / 风格 %s / %s"
                                   % (len(edit["shots"]), edit["total_sec"], edit["w"],
                                      edit["h"], edit["fps"], edit["style"], est["est_text"])
                                   + ("（试片：整段 %.2fs 截到 %.2fs）"
                                      % (edit.get("preview_of") or 0, edit["total_sec"])
                                      if edit.get("preview_sec") else "")
                                   # P100：迁移过就说，别让人以后看到"表里的 64 怎么变 1.0 了"
                                   + ("（迁移越界柱子值 %d 处：%s）"
                                      % (len(_mig), "、".join(_mig[:3]))
                                      if _mig else ""))
    ctx.notify()


# ── C2 场景 ───────────────────────────────────────────────────────────────
def _c2_scene(ctx):
    out = ctx.output_path
    if not (out / "edit.json").is_file():
        ctx.errors.append("C2 场景: 缺 edit.json（C1 没跑成）")
        return
    edit = json.loads((out / "edit.json").read_text(encoding="utf-8"))
    html = codev_render.build_html(edit, out)
    if ctx.steps:
        ctx.steps[-1]["stdout"] = ("scene.html（%.1f KB，%d 镜，%d 帧待渲；页面自包含）"
                                   % (html.stat().st_size / 1024.0, len(edit["shots"]),
                                      edit.get("frames") or 0))
    ctx.notify()


# ── C4 逐帧 ───────────────────────────────────────────────────────────────
def _park_versions(frames):
    """把 `frames/sample_prev` 临时挪到 `frames` 旁边（P97-1f，P98 已澄清原因）。

    **注意（P98 自查纠正）**：逐帧器清理只删输出目录**顶层**的图片，不递归，
    所以 `sample_prev` 里的文件本来不会丢。这里挪一下是防御（万一清理口径变化），
    不是"整段渲会清空子目录"的根因修法；根因见 `versions_any`（取错镜）。
    挪到 `<out>/versions_park`，渲完再挪回来（同名合并，不覆盖）。
    """
    frames = Path(frames)
    src = frames / "sample_prev"
    if not src.is_dir():
        return None
    dst = frames.parent / "versions_park"
    try:
        if dst.exists():
            for p in list(dst.glob("*")):
                try:
                    p.replace(src / p.name)
                except Exception:
                    pass
        dst.mkdir(parents=True, exist_ok=True)
        src.replace(dst / "sample_prev")
        return dst / "sample_prev"
    except Exception:
        return None


def _unpark_versions(frames, parked):
    """渲完把版本帧挪回 `frames/sample_prev`（合并：原有同名的不动）。"""
    if parked is None:
        return
    frames = Path(frames)
    dst = frames / "sample_prev"
    try:
        dst.mkdir(parents=True, exist_ok=True)
        for p in list(Path(parked).glob("*")):
            tgt = dst / p.name
            if not tgt.exists():
                try:
                    p.replace(tgt)
                except Exception:
                    pass
    except Exception:
        pass


def _render_hi_mixed(ctx, edit, frames, out, hi, shot, reuse, max_copy):
    """P126：按镜 4K 的渲染段。

    顺序不能反：低清整段先渲（它是"缺帧兜底"的唯一来源），再点名几镜按 4K 补渲，
    最后其余帧放大到 4K 画幅。反过来做的话，4K 帧会被低清渲的"清目录"删掉。
    """
    import codev_hi
    lo = dict(edit)
    # 低清那一遍固定折半（4K → 1080，1080 → 540）。只为"有个底子可放大"，
    # 不追求好看：这些帧最终不会进成片，会被放大后覆盖。
    lo["w"] = max(2, int(edit["w"]) // 2)
    lo["h"] = max(2, int(edit["h"]) // 2)
    lo_dir = out / "frames_lo"
    codev_render.render(lo, lo_dir, reuse=reuse, max_copy=max_copy, ext=shot)
    # 上一轮留在 frames 里的帧必须清掉：这一档每次整段重造，旧帧留着会混尺寸、混镜内容，
    # 编码器按第一帧的尺寸读整个序列，剩下的帧会被硬拉——出来是糊的，还查不出原因。
    for p in frames.glob("*.*"):
        if p.suffix.lower() in (".jpg", ".jpeg", ".png"):
            try:
                p.unlink()
            except Exception:                     # noqa: BLE001
                pass
    doc = codev_hi.promote(edit, hi, lo_dir, frames, ext=shot,
                           reuse=reuse, max_copy=max_copy)
    codev_hi.write_note(out, doc)
    return doc


def _c4_frames(ctx):
    out = ctx.output_path
    ep = out / "edit.json"
    if not ep.is_file():
        ctx.errors.append("C4 逐帧: 缺 edit.json（C1 没跑成）")
        return
    # P93：门没过就一帧都不该渲——这正是"把门挪到采样之前"的全部意义。
    if _aborted(ctx):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "跳过（确认门没通过：整段一帧都没渲）"
        ctx.notify()
        return
    edit = json.loads(ep.read_text(encoding="utf-8"))
    frames = out / "frames"
    reuse = _flag(ctx, "codev_reuse", True)
    try:
        max_copy = int(_cfg(ctx, "codev_max_copy", 6))
    except (TypeError, ValueError):
        max_copy = 6
    shot = str(_cfg(ctx, "codev_shot", "jpg")).strip().lower()
    if shot not in ("jpg", "png"):
        shot = "jpg"
    # P104：抽点总量上限。镜头多的时候"每秒一个点"会把成本推起来，
    # 上限按配置来（默认 40），压到每镜 2 点为下限就停。
    try:
        codev_render.set_probe_max(int(_cfg(ctx, "codev_probe_max", 40)))
    except Exception:
        pass
    # P105：上限守不住时，每镜最少留几个点。默认 2；给 1 是显式选择"稀疏但守住上限"。
    try:
        codev_render.set_probe_floor(int(_cfg(ctx, "codev_probe_floor", 2)))
    except Exception:
        pass
    t0 = time.time()
    # P98：改过表就只从"最早改动那一镜的第一帧"往后渲。
    # P99：起点不再只认"这一轮改了哪一镜"，而是**逐镜比对指纹**——
    # 上一轮改了却没渲（门超时、任务被停）的情况，按记账走会把旧内容留在片子里。
    # 顺带解决两件事：根本没改就不渲（0 秒出片），前缀帧缺了就退回整段。
    # P100：还要比"画帧内核"（scenes/*.js）。表没变、代码变了，也得整段重造。
    _scene = ""
    try:
        _scene = codev_render.scene_sig()
    except Exception:
        _scene = ""
    _probe_detail = {}
    _start, _from_shot, _why, _plan_note = render_plan(out, edit, frames, shot,
                                                       scene=_scene, detail=_probe_detail)
    _skip = (_start is None)
    if _skip:
        _start = 0
    # P126：按镜 4K。整片 4K 是 2.53 倍时间，而 4K 真正值钱的只有"字"——所以这一档
    # 只点名几镜按 4K 真渲，其余帧放大到同一画幅。成片仍是统一 4K，差别写进 frames/hi.json。
    # 这一档不吃续渲：低清整段重渲是它的前提，跟"只渲改动那一镜"是两套省法，混用会出错。
    _hi = []
    _hi_spec = str(_cfg(ctx, "codev_hi_shots", "") or "").strip()
    if _hi_spec:
        try:
            import codev_hi as _ch
            _hi = _ch.clean_shots(edit, _hi_spec)
        except Exception as e:                    # noqa: BLE001
            ctx.warnings.append("按镜 4K：看不懂「%s」（%s），本条按原档渲"
                                % (_hi_spec, str(e)[:80]))
            _hi = []
    if _hi:
        # P126：点名镜几乎盖满全片时，混渲的代价（低清整段先渲一遍）就白花了。
        # 实测 18 秒 5 镜表 auto 挑 4 镜 = 450/540 帧，按镜 4K 跑 300.0 秒，
        # 而整片 4K 只要 198.7 秒 —— 这种情形直接退回整片 4K，并在警告里写明白，
        # 否则用户只会看到"开了按镜反而更慢"，却不知道为什么。
        try:
            import codev_hi as _chx
            _hit = sum((_chx.shot_span(edit, _n)[1] for _n in _hi), 0)
            _allf = int(edit.get("frames") or 0) or 1
            if _hit >= _allf * _chx.HI_GIVEUP_SHARE:
                ctx.warnings.append(
                    "按镜 4K：点名的 %d 镜覆盖了 %d/%d 帧（≥八成），混渲反而更慢，本条按整片 4K 渲"
                    % (len(_hi), _hit, _allf))
                _hi = []
        except Exception:                        # noqa: BLE001
            pass
    if _hi:
        _skip = False
        _start = 0
    _parked = _park_versions(frames)
    try:
        if _skip:
            try:
                _prev = json.loads((frames / "frames.json").read_text(encoding="utf-8")) or {}
            except Exception:
                _prev = {}
            ext = str(_prev.get("ext") or shot)
            static = (_prev.get("codev") or {}).get("static") or {}
            log = ""
        elif _hi:
            _hi_doc = _render_hi_mixed(ctx, edit, frames, out, _hi, shot, reuse, max_copy)
            ext = "png" if shot == "png" else "jpg"
            static = {"rendered": _hi_doc.get("hi_frames") or 0,
                      "copied": _hi_doc.get("up_frames") or 0,
                      "hi": _hi_doc}
            log = ""
        else:
            ext, static, log = codev_render.render(edit, frames, reuse=reuse,
                                                   max_copy=max_copy, ext=shot,
                                                   start=_start)
    finally:
        _unpark_versions(frames, _parked)
    # P126：按镜 4K 的账（没有这一档就是 None）。下面两处都要用，所以在这里取一次。
    _hd = (static or {}).get("hi") if isinstance(static, dict) else None
    # P113：压条自检。版面是 JS 里量的（每个内容块都过 vAnchor），Python 侧只能读回来。
    # 竖屏底边这一批切到短边 20% 之后，这条警告就是"切了值但版式没跟上"的报警器。
    _g = (static or {}).get("geom") or {}
    if _g:
        _on = int(_g.get("overlap_n") or 0)
        if _on > 0:
            ctx.warnings.append(
                "有内容压到进度条上：%d 次（最多越过 %s px，首次在第 %s 秒）——"
                "竖屏底边已切到 %s，标题要改短或字号调小"
                % (_on, _g.get("overlap_worst"), _g.get("overlap_first_t"),
                   _g.get("safe_bottom")))
    # 逐镜指纹落盘（P99）：下一次渲之前靠它判断"哪几镜还作数"。
    sigs = codev_plan.shot_sigs(edit)
    if _skip:
        doc = {}
        try:
            doc = json.loads((frames / "frames.json").read_text(encoding="utf-8")) or {}
        except Exception:
            doc = {}
        doc["shot_sigs"] = sigs
        # P100：一帧不渲的时候也要把内核指纹写回去，否则下一次比较永远是"内核变了"。
        if _scene:
            doc["scene_sig"] = _scene
        # P101：尾帧指纹同理，续渲前要靠它验"前缀帧还是那一版"。
        try:
            doc["tail_sigs"] = codev_render.tail_sigs(edit, frames, ext)
        except Exception:
            pass
        # P102：镜内每 30 帧一个指纹，续渲前按几个点比，中间被换也能抓到。
        try:
            doc["probe_sigs"] = codev_render.probe_sigs(edit, frames, ext)
        except Exception:
            pass
        doc.setdefault("v", 1)
        doc["frames"] = codev_render.frame_stats(frames, ext)
        doc["expect"] = int(edit.get("frames") or 0)
        try:
            publish.atomic_write_json(frames / "frames.json", doc)
        except Exception:
            pass
    else:
        doc = codev_render.write_ledgers(edit, frames, static, ext,
                                        int((time.time() - t0) * 1000), reuse, max_copy,
                                        start=_start, why=_why, sigs=sigs, scene=_scene)
    # P108：出片后给每个比点帧补一份 v00。第一次出片时它就等于"当时"，
    # 后面改表重采只加 vNN、不动 v00，并排图才一直有左边那张。
    try:
        _e2 = "jpg"
        try:
            _e2 = str((json.loads((frames / "frames.json").read_text(encoding="utf-8"))
                       or {}).get("ext") or "jpg")
        except Exception:
            _e2 = "jpg"
        _save_v00(out, edit, _e2)
    except Exception:
        pass    # 列表缩略图：不取第 0 帧（那一帧只有底和 HUD，题头还没淡入，看着像"什么都没画"），
    # 取第一镜动画走完那一下（0.55s 处）——门脸要能看出这是条什么片子。
    try:
        fps0 = int(edit.get("fps") or 30)
        idx = int(min(max(0, (doc.get("frames") or 1) - 1), round(fps0 * 0.55)))
        first = frames / ("%05d.%s" % (idx, ext))
        if first.is_file():
            import shutil as _sh
            _sh.copyfile(str(first), str(out / "poster.jpg"))
    except Exception:
        pass
    if doc["frames"] != doc["expect"]:
        ctx.errors.append("C4 逐帧: 帧数对不上（盘上 %d / 账上 %d）"
                          % (doc["frames"], doc["expect"]))
    _tail = ""
    if _skip:
        _tail = "　· 一帧没渲（%s）" % (_plan_note or "内容没变")
    elif _start > 0:
        _tail = "　· 续渲自第 %d 帧（省 %d 帧）" % (
            _start, max(0, int(doc.get("expect") or 0) - _start))
    elif _plan_note:
        _tail = "　· %s" % _plan_note
        # P101：这条最容易引起误会——"我只改了一行注释，怎么整段重造了"。
        if _why == "scene":
            _tail += "（只有注释级改动也会走这条：内核按文件内容算指纹，不猜改的是什么）"
    if ctx.steps:
        # P126：按镜 4K 这一档必须自己说一句"哪几镜是真 4K"。不说的话，成片看起来
        # 跟整片 4K 一模一样，人只会觉得"这次怎么快了"——省在哪里、哪几镜还是放大的，
        # 只有行上这句话能交代。
        _hi_txt = ""
        if _hi and isinstance(_hd, dict):
            _hi_txt = "　· 按镜 4K：%d 镜真渲（%s）/ %d 帧放大 / %.1fs" % (
                len([x for x in (_hd.get("hi") or []) if x.get("ok")]),
                ",".join("第%d镜" % int(x.get("shot") or 0)
                         for x in (_hd.get("hi") or []) if x.get("ok")) or "无",
                _hd.get("up_frames") or 0, (_hd.get("ms") or 0) / 1000.0)
        ctx.steps[-1]["stdout"] = ("%d/%d 帧（%s）· 真渲 %s · 复制 %s · %.1fs%s%s"
                                   % (doc["frames"], doc["expect"], ext,
                                      (static or {}).get("rendered"),
                                      (static or {}).get("copied"),
                                      time.time() - t0, _tail, _hi_txt))
    # P98：续渲的省账写进门账——"这次只渲了 300/450 帧，省了 33%"要能查到，
    # 否则下次有人问"改一镜到底省没省"，只能靠感觉。
    # P99：一帧没渲、被前缀点数打回整段，也要落一条，别让"这一轮为什么还是 41 秒"没交代。
    try:
        _n = int(doc.get("expect") or 0) or 0
        _ev = {}
        if _skip:
            _ev = {"start_frames": _n, "total_frames": _n, "saved_pct": 100.0,
                   "from_shot": 0, "why": "none"}
        elif _start > 0:
            # P102：续渲成功也要把"前缀比过几个点、有几个帧判不了"带出来。
            # 不带的话页面上永远是空白，人以为没查过。
            _ev = {"start_frames": _start, "total_frames": _n,
                   "saved_pct": (round(100.0 * _start / _n, 1) if _n else None),
                   "from_shot": _from_shot, "why": _why, "note": _plan_note}
        # P100：`scene` 跟 `prefix` 一样要落一条——两种都是"整段重造、一秒没省"，
        # 但理由完全不同（代码变了 vs 帧缺了）。不落的话详情页读出来是空，
        # 人只看到"又是 61 秒"，问不出为什么。第 14 轮真机就是这么漏的。
        # P102：`full`（起点算出来就是第 0 帧、盘上帧不齐、没有指纹）同样是
        # "整段重造"，也一样必须落——第 28 轮真机就是这个缺口：改了第 1 镜，
        # 465 帧整段重造，门账里一条 render 都没有，页面上理由是空的。
        elif _why and _why != "none":
            _ev = {"start_frames": 0, "total_frames": _n, "saved_pct": 0.0,
                   "from_shot": 0, "why": _why, "note": _plan_note}
        if _ev:
            # P103：把「比过哪几个点、哪几帧判不了」当作结构化清单落账，
            # 不只留一句说明。页面上要能一条条摆出来，而不是读一段话。
            if _probe_detail:
                _ev["checked"] = _probe_detail.get("checked") or []
                if _probe_detail.get("unclear"):
                    _ev["unclear"] = _probe_detail.get("unclear")
                if _probe_detail.get("checked_count"):
                    _ev["checked_count"] = _probe_detail.get("checked_count")
                if _probe_detail.get("unclear_count"):
                    _ev["unclear_count"] = _probe_detail.get("unclear_count")
                if _probe_detail.get("stale_at") is not None:
                    _ev["stale_at"] = _probe_detail.get("stale_at")
            _gate_log(out, "render", ms=int((time.time() - t0) * 1000), **_ev)
        # P126：按镜 4K 的账单独落一条，不和续渲账混。两类省法完全不同：
        # 续渲省的是"这一轮渲几帧"，按镜 4K 省的是"每帧按多大渲"。
        if _hi and isinstance(_hd, dict):
            _gate_log(out, "hi4k",
                      ms=int(_hd.get("ms") or 0),
                      shots=[int(x.get("shot") or 0) for x in (_hd.get("hi") or [])
                              if x.get("ok")],
                      hi_frames=_hd.get("hi_frames") or 0,
                      up_frames=_hd.get("up_frames") or 0,
                      size=[_hd.get("w"), _hd.get("h")],
                      miss_n=_hd.get("miss_n") or 0,
                      why=_hd.get("why") or "")
    except Exception:
        pass
    ctx.notify()
    return doc


# ── C3 接触表（渲后门）────────────────────────────────────────────────────
def _c3_contact(ctx):
    """P90：每镜收尾帧拼一张接触表。

    位置说明：它排在 C4 之后，却叫 C3——因为它**用帧**，不用表。编号沿用方案里
    的 C3"接触表门"，但真正能拼的前提是盘上有帧。名字里带"渲后门"三个字，
    免得下次有人以为顺序错了。
    """
    name = "C3 接触表"
    out = ctx.output_path
    ep = out / "edit.json"
    if not ep.is_file():
        ctx.errors.append("C3 接触表: 缺 edit.json（C1 没跑成）")
        return
    if _aborted(ctx):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "跳过（确认门没通过，没整段帧可拼）"
        ctx.notify()
        return
    if not _flag(ctx, "codev_contact", True):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "跳过（codev_contact=0）"
        ctx.notify()
        return
    edit = json.loads(ep.read_text(encoding="utf-8"))
    import codev_contact
    try:
        info = codev_contact.build(edit, out / "frames", out / "contact.jpg")
    except Exception as e:
        # 接触表是"给人看"的门，它坏了不该拦出片：报一声，C6 照跑
        ctx.errors.append("C3 接触表: 拼图失败（%s）" % str(e)[:120])
        return
    publish.atomic_write_json(out / "contact.json", info)
    if info.get("missing"):
        ctx.errors.append("C3 接触表: %d 格取不到帧（%s）"
                          % (len(info["missing"]),
                             "、".join("第%d格" % x["i"] for x in info["missing"][:6])))
    if ctx.steps:
        ctx.steps[-1]["stdout"] = ("%d 镜 → %d×%d 格 · %d KB · 相邻镜最小差 %s"
                                   % (info["shots"], info["cols"], info["rows"],
                                      info["bytes"] // 1024,
                                      info.get("min_dist") if info.get("min_dist") is not None else "—")
                                   + (" · %d 对相邻镜几乎一样" % len(info["dupes"])
                                      if info.get("dupes") else ""))
    ctx.notify()
    return info


# ── C3s 采样表（P93）─────────────────────────────────────────────────────
def _c3s_sample(ctx):
    """渲每镜那一帧、拼一张"样片表"，用来当门看的东西（P93）。

    P92 的门站在整段渲完之后：它拦住的是合成，不拦渲帧。这一批把它往前挪——
    只渲每镜收尾前那 1 帧（6 镜就是 6 帧，含起浏览器约 8 秒），表先出来，
    人点头了才渲 756 帧。

    取帧位置必须与 `codev_contact._pick_frame` 一致（`round(t1*fps)-2`）：
    门的表与整段的表如果是两套取法，就等于"点头的是 A、渲出来的是 B"。
    """
    name = "C3s 采样表"
    out = ctx.output_path
    if not _flag(ctx, "codev_gate", False):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "跳过（门没开：不采样，直接渲整段）"
        ctx.notify()
        return
    if _aborted(ctx):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "跳过（确认门没通过）"
        ctx.notify()
        return
    ep = out / "edit.json"
    if not ep.is_file():
        ctx.errors.append("C3s 采样表: 缺 edit.json（C1 没跑成）")
        return
    edit = json.loads(ep.read_text(encoding="utf-8"))
    # P106：抽点上限/下限要先设好再算计划。原来只有 C4 才设，C3s 算出来的计划
    # 会退回默认 40/2——同一个任务前后两处报不同口径。
    try:
        codev_render.set_probe_max(int(_cfg(ctx, "codev_probe_max", 40)))
        codev_render.set_probe_floor(int(_cfg(ctx, "codev_probe_floor", 2)))
    except Exception:
        pass
    sample_dir = out / "frames" / "sample"
    t0 = time.time()
    # P96：第一次采样顺手测"这一类型的动画到底几秒走完"（只在缓存里没有该类型时才测）。
    # 每镜多渲两帧，测完记住；下次挑帧就用实测值，而不是场景代码里读出来的经验值。
    probe = []
    try:
        probe = codev_render.probe_times(edit)
    except Exception:
        probe = []
    try:
        try:
            rinfo = codev_render.sample(edit, sample_dir, extra_times=probe)
        except TypeError:
            # 执行器不认 extra_times（测试替身、或换了实现）时退回原调用：
            # 探针只是"顺手多测一帧"，不该因此把整张表打死（P96 回归撞到过）。
            probe = []
            rinfo = codev_render.sample(edit, sample_dir)
    except Exception as e:
        # 采样失败不该把整条任务打死：门退化成"没有表可看"，交回给 C3b 自己说清
        ctx.errors.append("C3s 采样表: 采样失败（%s）" % str(e)[:160])
        if ctx.steps:
            ctx.steps[-1]["status"] = "fail"
        ctx.notify()
        return
    import codev_contact
    try:
        info = codev_contact.build(edit, sample_dir, out / "contact.sample.jpg")
    except Exception as e:
        ctx.errors.append("C3s 采样表: 拼图失败（%s）" % str(e)[:160])
        return
    info["sample"] = rinfo
    info["sample_ms"] = int((time.time() - t0) * 1000)
    # P106：抽点计划只依赖剪辑表，门阶段就该算好并落盘。
    # 不落的话，新任务第一次到门时「每镜抽几个点、到没到每镜 1 点」全空——
    # 而「每镜 1 点」的代价提示恰恰要在人点头之前看见（点头之后才渲整段）。
    try:
        info["probe_plan"] = codev_render.probe_plan(edit)
        info["probe_cap"] = codev_render.probe_cap(edit)
    except Exception as _pe:
        info["probe_plan"] = []
        info["probe_cap"] = {"error": str(_pe)[:120]}
    # P96：实测停留的结论也落盘——"表里取的这一帧是不是动画已经走完的那一帧"，
    # 是这张表可信度的前提，不能只留在日志里。
    try:
        info["settle"] = codev_render.measure_settle(edit, sample_dir)
    except Exception as e:
        info["settle"] = {"error": str(e)[:120]}
    # P94：采样到底值不值得，把两个数摆在一起，而不是加一个"自动跳过"的开关。
    # 页面上看到"采样 14.3s / 整段预计 237s（6%）"，这个问题自己就答了。
    est = edit.get("estimate") or codev_plan.estimate(edit)
    info["cost"] = {"sample_ms": info["sample_ms"],
                    "est_full_sec": int(est.get("est_sec") or 0),
                    "frames": int(edit.get("frames") or 0),
                    "pct": (round(100.0 * info["sample_ms"] / 1000.0 / float(est["est_sec"]), 1)
                            if est.get("est_sec") else None)}
    publish.atomic_write_json(out / "contact.sample.json", info)
    # P98：每轮的采样表留一份档名（contact.sample.r<轮次>.jpg）。
    # 采样表是"这一轮看上去什么节奏"的唯一凭据，覆盖掉就再也比不出来了。
    try:
        _rnd = int((gate_prev(out) or {}).get("round") or 1)
        _arch = out / ("contact.sample.r%d.jpg" % _rnd)
        if (out / "contact.sample.jpg").is_file():
            import shutil as _sh2
            _sh2.copyfile(str(out / "contact.sample.jpg"), str(_arch))
            info["round"] = _rnd
            info["archive"] = _arch.name
            publish.atomic_write_json(out / "contact.sample.json", info)
            # P99：留档只留最近 CODEV_SAMPLE_KEEP 份。每份 40 KB 上下，
            # 一条任务重开几十轮就会堆出一堆没人看的旧表；但删之前得想清楚
            # 「还要不要跟上一版比」——留 6 份够比到"上上上版"。
            _old = []
            for _p in out.glob("contact.sample.r*.jpg"):
                try:
                    _old.append((int(_p.stem.split(".r")[-1]), _p))
                except Exception:
                    continue
            _old.sort()
            # P100：上限进配置（2–20）。只有一条任务重开几十轮时才看得出来这个数合不合适，
            # 写死成常量就得改代码再重启。
            try:
                _keep = int(_cfg(ctx, "codev_sample_keep", CODEV_SAMPLE_KEEP) or CODEV_SAMPLE_KEEP)
            except (TypeError, ValueError):
                _keep = CODEV_SAMPLE_KEEP
            _keep = max(2, min(20, _keep))
            if len(_old) > _keep:
                from runlock import _safe_unlink as _rm
                for _r, _p in _old[:-_keep]:
                    # 运行期不裸删：安全守卫会用 SystemExit 表达"需要确认"，
                    # 那会把这个线程直接带走（见 runlock._safe_unlink 的注释）。
                    _rm(str(_p))
    except Exception:
        pass
    if info.get("missing"):
        ctx.errors.append("C3s 采样表: %d 格取不到帧（%s）"
                          % (len(info["missing"]),
                             "、".join("第%d格" % x["i"] for x in info["missing"][:6])))
    if ctx.steps:
        ctx.steps[-1]["stdout"] = ("采样 %s 帧 / %.1fs → 表 %d×%d 格 · %d KB"
                                   % (rinfo.get("got"), time.time() - t0,
                                      info["cols"], info["rows"], info["bytes"] // 1024))
    ctx.notify()
    return info


# ── 就地改一镜（P94）────────────────────────────────────────────────────
def _same_field(a, b):
    """页面把"这一镜现在是什么"原样提回来，不能算改。

    前端那张改表每个格子都填着现值，点"改这一镜"会把关键文字和时长一起提上来；
    不先滤掉没变的，页面上就会出现"改好了（dur、title）"——其实只改了 title，
    重采范围也会被 dur 这个假改动带着走。数字按容差比（"4.8" 与 4.8 是同一件事）。
    """
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) < 1e-6
    if isinstance(a, str) and isinstance(b, (int, float)):
        try:
            return abs(float(a) - float(b)) < 1e-6
        except (TypeError, ValueError):
            return False
    if isinstance(a, (int, float)) and isinstance(b, str):
        return _same_field(b, a)
    if isinstance(a, (list, dict)) or isinstance(b, (list, dict)):
        return a == b
    return str(a if a is not None else "") == str(b if b is not None else "")


def _item_same(x, y):
    """两根柱算不算同一根（P106）：标签一样、值一样，就算没动。

    值的写法不统一（0.42 / "0.42" / "42%"），所以数字按容差比，其余按字面比。
    """
    if not isinstance(x, dict) or not isinstance(y, dict):
        return x == y

    def _v(d):
        for k in ("v", "value", "pct"):
            v = d.get(k)
            if v is not None and v != "":
                try:
                    s = str(v).rstrip("%").strip()
                    return ("n", float(s))
                except (TypeError, ValueError):
                    return ("s", str(v))
        return ("n", 0.0)

    def _lab(d):
        for k in ("k", "label", "name", "text"):
            if d.get(k) not in (None, ""):
                return str(d.get(k))
        return ""

    if _lab(x) != _lab(y):
        return False
    a, b = _v(x), _v(y)
    if a[0] == "n" and b[0] == "n":
        return abs(a[1] - b[1]) < 1e-6
    return a == b


def _changed_items(old_shot, new_shot):
    """这一改动的是第几根柱（P106，1 起）。

    为什么记这个：字段一级只能回答"在调 items"，落到柱号才能回答
    "22 次里 18 次都在磨第 3 根"——那说明那一镜的取景没定，不是数值手抖。
    柱数变了（多加/少一根）时，多出来或少掉的位置也算"动了"。
    """
    a = (old_shot or {}).get("items") or []
    b = (new_shot or {}).get("items") or []
    out = []
    for i in range(max(len(a), len(b))):
        x = a[i] if i < len(a) else None
        y = b[i] if i < len(b) else None
        if x is None or y is None:
            if not (x is None and y is None):
                out.append(i + 1)
            continue
        if not _item_same(x, y):
            out.append(i + 1)
    return out


def _item_val(d):
    """一根柱的值（P107）：数字优先，取不到就原样留着字面。

    `_item_same` 里那段是"比",这里是"报"——账上要写 0.42 → 0.44，
    所以能转数字就转，转不了就把原字面写进账，不编一个 0。
    """
    if not isinstance(d, dict):
        return None
    for k in ("v", "value", "pct"):
        v = d.get(k)
        if v is None or v == "":
            continue
        try:
            return round(float(str(v).rstrip("%").strip()), 3)
        except (TypeError, ValueError):
            return str(v)
    return None


def _item_label(d):
    if not isinstance(d, dict):
        return ""
    for k in ("k", "label", "name", "text"):
        if d.get(k) not in (None, ""):
            return str(d.get(k))[:12]
    return ""


def _item_deltas(old_shot, new_shot):
    """这一改把第几根柱从多少改到了多少（P107）。

    P106 只记"动了第 3 根"，事后想知道"那根试过哪些值"还得翻 `edit_src.json`。
    账里带上改前改后，一条时间线就能读出"这根柱一路 0.42 → 0.44 → 0.51"。
    多一根/少一根时缺的那侧写 None，页面上显示成「—」。
    """
    a = (old_shot or {}).get("items") or []
    b = (new_shot or {}).get("items") or []
    out = []
    for i in range(max(len(a), len(b))):
        x = a[i] if i < len(a) else None
        y = b[i] if i < len(b) else None
        if x is None and y is None:
            continue
        if x is not None and y is not None and _item_same(x, y):
            continue
        out.append({"i": i + 1,
                    "k": _item_label(y if y is not None else x),
                    "from": _item_val(x),
                    "to": _item_val(y)})
    return out


def _v00_targets(edit):
    """这条表里"要比的"帧号：每镜按抽点计划取的几个点（P108）。

    跟渲染判定用的是同一套取法（`codev_render.probe_plan` + `_pick`），
    否则会出现"存了 v00 的那一帧"和"门上说判不了的那一帧"不是同一帧。
    """
    out = []
    try:
        plan = codev_render.probe_plan(edit)
    except Exception:
        return out
    for i, r in enumerate(plan or []):
        if not isinstance(r, dict):
            continue
        try:
            f0 = int(r.get("f0") or 0)
            f1 = int(r.get("f1") or 0)
            want = int(r.get("want") or 0)
            # 直接用计划算好的步长——`_pick` 返回的 (步长, 点数) 不是帧号，
            # `count` 又是"补过末帧之后的点数"，拿它当 want 重算步长会得到另一批帧
            # （90 帧 / 4 点 → 步长 22 → 0,22,44,…，全是新帧，v00 就存错了地方）。
            step = int(r.get("step") or 0)
        except (TypeError, ValueError):
            continue
        if want <= 0 or f1 <= f0 or step < 1:
            continue
        idxs = list(range(f0, max(f0 + 1, f1), step))
        if want > 1 and (f1 - 1) >= f0:
            idxs.append(f1 - 1)
        for x in sorted(set(idxs)):
            try:
                out.append((i + 1, int(x)))
            except (TypeError, ValueError):
                continue
    return out


def _frames_ext(out_dir, default="jpg"):
    """这段帧的实际扩展名（P108）。`edit.json` 里没有 ext 这个键，
    照它猜会把 .png 的帧当 .jpg 去找，v00 一个都存不下来。
    """
    try:
        d = json.loads((Path(out_dir) / "frames" / "frames.json").read_text(encoding="utf-8"))
        return str((d or {}).get("ext") or default)
    except Exception:
        return default


def _save_v00(out_dir, edit, ext="jpg"):
    """给每个比点帧存一份"原始版"v00（P108）。

    为什么要有 v00：`sample_prev` 里原来的 v01/v02 只存**被改表重采的那一帧**，
    而历史判不了的点多数是别的帧，于是「当时 vs 现在」永远缺左边那张。
    v00 的意思是"这一帧第一次渲出来长什么样"：只在第一次存，之后任何改表都不覆盖。
    存的位置和 vNN 同一目录、同一命名规则（`<镜>_p<帧>_v00.jpg`），
    `_cover_compare` 取最早一份当"当时"，正好取到它。
    """
    out = Path(out_dir)
    frames = out / "frames"
    prev = frames / "sample_prev"
    if not frames.is_dir():
        return 0
    n = 0
    for shot_no, idx in _v00_targets(edit):
        src = frames / ("%05d.%s" % (idx, ext))
        if not src.is_file():
            continue
        try:
            prev.mkdir(parents=True, exist_ok=True)
        except Exception:
            return n
        dst = prev / ("%05d_p%05d_v00.jpg" % (shot_no, idx))
        if dst.is_file():
            continue
        try:
            dst.write_bytes(src.read_bytes())
            n += 1
        except Exception:
            continue
    return n


def _log_edit(out_dir, entry, keep=50):
    """P128：改动日志（`edit_log.json`）。改了哪一镜、哪个字段、旧的是什么、什么时候。

    为什么要单立这份账：`edit.json` 只有 mtime，它能回答"改过没有"，回答不了
    "改了哪一镜的哪个字"。而后者才是重渲前要确认的（改了第 5 镜就不必重渲前 4 镜），
    以及隔几天回看"这条片子为什么少了一个数字"时唯一能查的东西。
    只留最近 `keep` 条：这是"最近的改动"，不是全量审计。
    """
    p = Path(out_dir) / "edit_log.json"
    rows = []
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        rows = list(d.get("items") or [])
    except Exception:
        rows = []
    rows.append(entry)
    rows = rows[-max(1, int(keep)):]
    try:
        publish.atomic_write_json(p, {"v": 1, "items": rows})
    except Exception:
        try:
            p.write_text(json.dumps({"v": 1, "items": rows}, ensure_ascii=False),
                         encoding="utf-8")
        except Exception:
            return []
    return rows


def read_edit_log(out_dir, limit=20):
    """读最近几条改动（详情页回溯用）。读不到回空表，不抛。"""
    try:
        d = json.loads((Path(out_dir) / "edit_log.json").read_text(encoding="utf-8"))
        items = list(d.get("items") or [])
        return items[-max(1, int(limit)):][::-1]
    except Exception:
        return []


def apply_patch(out_dir, jid, shot_no, fields, by="api", cfg=None):
    """门还停着的时候，改源表里的一镜，然后只重采"受影响的那几镜"。

    什么叫受影响：镜头在时间轴上首尾相接，改了第 3 镜的时长，第 4 镜往后的
    `t0/t1` 全都会移；而第 1、2 镜的绝对时间没动，它们那一帧就是同一帧。
    所以规则只有一条——**改动位之前的镜复用，改动位及之后的镜重采**。

    为什么改的是 `edit_src.json` 而不是 `edit.json`：后者是算出来的（t0/t1、
    帧数、points 归一化都在里面），改它等于手工拼时间轴，校验器就被绕过去了。
    """
    out = Path(out_dir)
    src_p = out / "edit_src.json"
    old_p = out / "edit.json"
    if not old_p.is_file():
        return {"ok": False, "problems": ["缺 edit.json（C1 没跑成），没有可改的表"]}
    if not src_p.is_file():
        return {"ok": False, "problems": ["缺 edit_src.json（源表没落盘），不改动"]}
    old = json.loads(old_p.read_text(encoding="utf-8"))
    try:
        doc = json.loads(src_p.read_text(encoding="utf-8"))
    except Exception as e:
        return {"ok": False, "problems": ["源表不是合法 JSON（%s）" % str(e)[:80]]}
    # 先把"原样提回来"的字段滤掉：只留真的变了的，重采范围才不会被假改动带着走。
    try:
        n = int(shot_no)
    except (TypeError, ValueError):
        return {"ok": False, "problems": ["shot 要写镜号（从 1 开始）"]}
    shots_now = list(doc.get("shots") or [])
    cur = shots_now[n - 1] if 1 <= n <= len(shots_now) else None
    fields = dict(fields or {})
    if isinstance(cur, dict):
        fields = {k: v for k, v in fields.items() if not _same_field(cur.get(k), v)}
    if not fields:
        # 一个字都没改：不重采、不重拼、不动门。回一句实话比假装改了一下好。
        try:
            total_sec = old.get("total_sec")
            frames = old.get("frames")
        except Exception:
            total_sec, frames = None, None
        return {"ok": True, "noop": True, "problems": [], "applied": {},
                "shot": n, "resampled": [], "reused": len(shots_now), "ms": 0,
                "total_sec": total_sec, "frames": frames}
    doc2, applied, problems = codev_plan.patch_source(doc, shot_no, fields)
    if doc2 is None:
        return {"ok": False, "problems": problems}
    # 重建用旧表自己的画幅/帧率/风格/试片长度：改一个字不该顺手把整条片子的
    # 画幅换掉。试片长度按"已经截出来的那条有多长"给，重截一次结果一样。
    try:
        pv = float(old.get("preview_sec") or 0)
    except (TypeError, ValueError):
        pv = 0.0
    try:
        edit = codev_plan.build(json.dumps(doc2, ensure_ascii=False),
                                ar=old.get("ar") or "9:16", fps=old.get("fps") or 30,
                                style=old.get("style"), preview=pv,
                                hud_h=old.get("hud_h_mode"),
                                # P123：改表重建必须继承倍率，否则 4K 片改一个字
                                # 会掉回 1080 基座——帧尺寸与已渲帧不一致，重渲必花屏。
                                scale=old.get("scale") or 1)
    except codev_plan.EditError as e:
        # 改完不成立：把校验器的话原样带回去，一个字都不改口径
        return {"ok": False, "problems": list(e.problems)}
    edit["estimate"] = codev_plan.estimate(edit)
    # P117：改表重建同样要带上这一片的"不收"名单，否则改一个字之后补词又回来了。
    _blk = _nosplit_block(out)
    if _blk:
        edit["nosplit_block"] = _blk
    publish.atomic_write_json(src_p, doc2)
    publish.atomic_write_json(old_p, edit)
    # P128：改动落账（改了哪一镜、哪个字段、旧→新）。写在重建成功之后、重采之前，
    # 这样即使后面重采失败，账上也留住"人到底改了什么"。
    try:
        _log_edit(out, {
            "at": time.strftime("%Y-%m-%d %H:%M:%S"), "by": by or "api",
            "shot": n, "patch": len(patches) + 1,
            "fields": {k: {"old": (cur.get(k) if isinstance(cur, dict) else None),
                           "new": v} for k, v in (applied or {}).items()},
            "total_sec": edit.get("total_sec"), "frames": edit.get("frames"),
        })
    except Exception:
        pass
    try:
        codev_render.build_html(edit, out)      # 场景页面跟着新表走，别留一张旧脸
    except Exception:
        pass
    # 门还停着 = 整段一帧都没渲、也没有成片：所以这里不存在"旧产物冒充新片"
    # 的问题，改动只影响采样表。改动位之前复用，改动位及之后重采。
    only = list(range(n - 1, len(edit.get("shots") or [])))
    sample_dir = out / "frames" / "sample"
    # P96：改这一镜会连带动几镜，要能当场说出来——"越靠前越贵"这件事，
    # 不写出来人只能靠猜，而猜错的代价是几十秒重采。
    imp = codev_plan.impact(edit, n)
    try:
        prev = json.loads((out / "contact.sample.json").read_text(encoding="utf-8"))
    except Exception:
        prev = {}
    patches = list(prev.get("patches") or [])
    patch_no = len(patches) + 1
    # P95：重采之前先把"改之前那一帧"另存一份。重采常常就落在同一个帧号上，
    # 覆盖完再想并排，得到的就是两张一模一样的图——那样的"对比"比没有更误导。
    # P96：这份另存的帧按"第几次改"编号（v01、v02…），这样"第一版 / 上一版 / 现在"
    # 才有三版可比；只留一份的话，改到第三版就只剩"上一版"了。
    old_shots = list(old.get("shots") or [])
    prev_copy = None
    prev_idx = None
    if 1 <= n <= len(old_shots):
        try:
            prev_idx = codev_plan.pick_index(old_shots[n - 1], old.get("fps") or 30)
        except Exception:
            prev_idx = None
    if prev_idx is not None:
        src_frame = sample_dir / ("%05d.jpg" % prev_idx)
        if src_frame.is_file():
            prev_dir = out / "frames" / "sample_prev"
            prev_dir.mkdir(parents=True, exist_ok=True)
            prev_copy = prev_dir / ("%05d_p%05d_v%02d.jpg" % (n, prev_idx, patch_no))
            try:
                shutil.copyfile(src_frame, prev_copy)
            except Exception:
                prev_copy = None
    # P108：顺手给**每个比点帧**补一份 v00。此刻 `frames/` 里还是改表前那一版，
    # 复制下来的就是真正的"当时"——晚了就被下面的重采覆盖掉了。
    try:
        _v00_n = _save_v00(out, old, _frames_ext(out))
    except Exception:
        _v00_n = 0
    t0 = time.time()
    try:
        # 必须 keep=True：逐帧器默认清空输出目录，不清就会把"没重采的那几镜"删掉，
        # 门上的表立刻出现"缺帧"——P94 真机第一次就撞上了（第 1、2 格凭空消失）。
        rinfo = codev_render.sample(edit, sample_dir, only=only, keep=True)
    except Exception as e:
        return {"ok": False, "problems": ["改表成功但重采失败（%s）" % str(e)[:160]],
                "applied": applied, "edit": edit}
    try:
        import codev_contact
        info = codev_contact.build(edit, sample_dir, out / "contact.sample.jpg")
    except Exception as e:
        return {"ok": False, "problems": ["改表成功但拼表失败（%s）" % str(e)[:160]],
                "applied": applied, "edit": edit}
    ms = int((time.time() - t0) * 1000)
    # 采样账与改动账都要留下：`sample_ms` 是"这一次重采花了多久"，
    # `sample_total_ms` 是"这条任务在门上累计花了多久"，`patches` 是改过的每一处。
    info["sample"] = rinfo
    info["sample_ms"] = ms
    # P106：改表可能改镜长/镜数，抽点计划要跟着重算——沿用上一版的计划就是
    # 拿旧镜长算出来的点数，去说"这一版抽几个点"。cfg 由接口层传进来，
    # 不传就按默认 40/2（与 C4 的默认值同一口径）。
    try:
        _pg = cfg or {}
        codev_render.set_probe_max(int(_pg.get("codev_probe_max") or 40))
        codev_render.set_probe_floor(int(_pg.get("codev_probe_floor") or 2))
    except Exception:
        pass
    try:
        info["probe_plan"] = codev_render.probe_plan(edit)
        info["probe_cap"] = codev_render.probe_cap(edit)
    except Exception as _pe:
        info["probe_plan"] = []
        info["probe_cap"] = {"error": str(_pe)[:120]}
    # P96：改表重拼的是采样表，不是"实测停留"这件事。把上次的实测结论带过来，
    # 否则第一次改表之后，"取帧位置有没有真的在动画走完处"的证据就没了。
    if prev.get("settle") is not None:
        info["settle"] = prev.get("settle")
    # P98：改表会把整张 json 重拼一遍，上一轮采样表留的档名（round/archive）得跟着带过来，
    # 否则门一改表，"和上一轮的采样表比一比"就断了——而那正是改完最想比的时候。
    for _k in ("round", "archive"):
        if prev.get(_k) not in (None, ""):
            info[_k] = prev.get(_k)
    info["sample_total_ms"] = int(prev.get("sample_total_ms")
                                  or prev.get("sample_ms") or 0) + ms
    est = edit.get("estimate") or codev_plan.estimate(edit)
    cost = {"sample_ms": info["sample_total_ms"],
            "est_full_sec": int(est.get("est_sec") or 0),
            "frames": int(edit.get("frames") or 0),
            "pct": (round(100.0 * info["sample_total_ms"] / 1000.0 / float(est["est_sec"]), 1)
                    if est.get("est_sec") else None)}
    # P95：改到第三、第四次，采样花掉的时间可能已经超过"整段预估"的四成。
    # 到这个数还不说，人就会一直改下去——而那时候"再改一镜"已经不省钱了。
    # 只提示，不替人按：有些片子就是要一镜一镜抠，那是他的判断。
    hint = ""
    if cost["pct"] is not None and cost["pct"] >= 40:
        cost["warn"] = True
        hint = ("采样已累计 %.1f 秒，占整段预估 %s%%（过了 40%%）：再改就不划算了，"
                "建议直接点确认让它烧整段" % (cost["sample_ms"] / 1000.0, cost["pct"]))
    info["cost"] = cost
    # P95：改完当场跟左右镜比一遍主文字。重复只提示、不拒改——排比是人的判断，
    # 工具只负责在点头之前把"这两镜画出来会像同一句"说出来。
    # P96：比对范围从"隔一镜"扩到"隔两镜"，并分两级：相邻的写"会像卡带"，
    # 隔一镜的写"有点像"。不分级的话，两类提示混在一起，人就开始无视它。
    try:
        # P97：窗口不再固定 2，而是"这一镜前面到底有几镜"决定——
        # 改第 1 镜没有"前面"可重，改第 3 镜最多比到第 1 镜。窗口开大了会报
        # 一堆"隔三镜同句"的噪音，开小了会漏掉真正像卡带的那一对。
        d_win = max(1, min(2, n - 1))
        dupes = codev_plan.text_dupes(edit, n, window=d_win)
    except Exception:
        dupes = []
    # P95：并排一张"改之前 / 改之后"。改完的采样表里只有"改之后"，
    # 人要在脑子里记住上一版才能判断这一改是变好还是变坏——这张图替人记住。
    # P96：改到第二次之后，人真正想比的是"最早那一版、上一版、现在"，出三格。
    cmp_info = None
    try:
        import codev_contact
        new_idx = codev_plan.pick_index((edit.get("shots") or [])[n - 1],
                                        edit.get("fps") or 30)
        new_frame = sample_dir / ("%05d.jpg" % new_idx)
        guarded = sorted(prev_dir.glob("%05d_p*_v*.jpg" % n)) if prev_dir.is_dir() else []
        items = []
        if guarded and guarded[0] != prev_copy:
            items.append(("第 1 版", guarded[0]))
        if prev_copy is not None:
            items.append(("上一版" if items else "改之前", prev_copy))
        items.append(("现在" if len(items) >= 1 and items[0][0] == "第 1 版" else "改之后",
                      new_frame))
        if prev_copy is not None and new_frame.is_file():
            cmp_info = codev_contact.build_compare_multi(
                items,
                out / ("patch_compare_%d_%d.jpg" % (n, patch_no)),
                title=("第 %d 镜：三版对照" % n) if len(items) > 2
                      else ("第 %d 镜：改之前 / 改之后" % n),
                # P97：这句话会被写进图片本身，出片之后再翻出来看就是"反话"。
                # 图只记事实（改了什么、重采哪几镜、几秒），门的状态交给页面去说。
                meta="改：%s · 重采第 %s 镜（共 %d 镜） · %.1f 秒"
                     % ("、".join(sorted(applied)),
                        "、".join(str(x + 1) for x in only), (imp or {}).get("total") or 0,
                        ms / 1000.0))
    except Exception:
        cmp_info = None
    patches.append({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "shot": n,
                    "fields": sorted(applied), "resampled": [x + 1 for x in only],
                    "ms": ms, "total_sec": edit.get("total_sec"),
                    "by": by,
                    "cmp": (cmp_info or {}).get("file") or "",
                    "cmp_panels": (cmp_info or {}).get("panels") or 0,
                    "dupes": [d["shot"] for d in dupes],
                    "impact": imp,
                    "cost_pct": cost.get("pct")})
    info["patches"] = patches
    publish.atomic_write_json(out / "contact.sample.json", info)

    # 让停在门上的那条线程知道"表变了"：它下一次轮询会刷新页面上的那句话。
    try:
        import job_runtime as _jr
        _jr._bump_gate_rev(jid, "改第 %d 镜（%s）" % (n, "、".join(sorted(applied))))
    except Exception:
        pass
    _gate_log(out, "patch", shot=n, fields=sorted(applied),
              resampled=[x + 1 for x in only], ms=ms,
              total_sec=edit.get("total_sec"), frames=edit.get("frames"),
              cmp=(cmp_info or {}).get("file") or "",
              dupes=[d["shot"] for d in dupes], cost_pct=cost.get("pct"),
              # P106：落到"第几根柱"。只写 items 的话，22 次改表看不出在磨哪一根。
              # P107：再带上改前改后（第几根 · 0.42→0.44），账上一眼能读出这一根试过什么。
              item_idx=_changed_items(
                  (old_shots[n - 1] if 1 <= n <= len(old_shots) else None),
                  ((edit.get("shots") or [])[n - 1]
                   if 1 <= n <= len(edit.get("shots") or []) else None)),
              item_delta=_item_deltas(
                  (old_shots[n - 1] if 1 <= n <= len(old_shots) else None),
                  ((edit.get("shots") or [])[n - 1]
                   if 1 <= n <= len(edit.get("shots") or []) else None)),
              # P99：账里带一句"改成了什么"。只写"镜 2 · 字段 items"的话，
              # 事后想知道当时改了啥还得去翻 edit_src.json——账就没法独立读懂。
              digest=codev_plan.patch_digest(applied, (edit.get("shots") or [])[n - 1], n,
                                             old=cur),
              by=by)
    try:
        from lanes import heartbeat as _hbk
        _hbk.mark_stage(out, "C3s 采样表", ev="note", patch="第%d镜" % n,
                        fields="、".join(sorted(applied)),
                        resampled="、".join(str(x + 1) for x in only), ms=ms)
    except Exception:
        pass
    return {"ok": True, "problems": problems, "applied": applied, "shot": n,
            "resampled": [x + 1 for x in only], "reused": n - 1, "ms": ms,
            "total_sec": edit.get("total_sec"), "frames": edit.get("frames"),
            "compare": cmp_info, "dupes": dupes, "cost": cost, "hint": hint,
            "patch_no": patch_no, "impact": imp, "edit": edit}


# ── C3b 确认门（P92）─────────────────────────────────────────────────────
def _aborted(ctx):
    """确认门没过 → 后面的合成不该继续烧。"""
    return bool(getattr(ctx, "_gate_abort", False))


def _c3b_gate(ctx):
    """把"先看表、再烧整段"做成一道**会停下来的门**。

    P91 的试片是"我主动先看 3 秒"；这一批是"管线自己停在接触表上等你点头"。
    两者的区别不是省多少，而是**谁来发起**：试片要人记得点，门不需要人记得。

    三个出口，一个都不许含糊：
      * 确认 → 继续烧；门票是一份磁盘文件（`webapp/.jobs/<jid>.gate`），
        所以等确认期间重启服务，点过的头不会白点。
      * 取消 → 抛 `_PipelineCancelled`，走主链统一的取消收尾（不是"失败"）。
      * 超时 → 写清"等了多少秒、没人确认"，并把后面两步跳过。
        **不能**默认放行：一道默认放行的门等于没有门，只是多花了等待时间。
    """
    name = "C3b 确认门"
    out = ctx.output_path
    if not _flag(ctx, "codev_gate", False):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "跳过（codev_gate=0：渲完直接合成）"
        ctx.notify()
        return
    # P93：门看的是**采样表**（每镜 1 帧），不是整段接触表——整段还没渲。
    # 兼容旧路径：万一 C3s 没跑成（采样失败），退回看整段接触表（P92 的行为）。
    sample = (out / "contact.sample.json")
    if sample.is_file():
        which = "采样表（每镜 1 帧，整段还没渲）"
    elif (out / "contact.json").is_file():
        which = "整段接触表（没采样到，退回渲后门）"
    else:
        # 没有表就没有"看什么"，门只能放行——但要说清为什么放行
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "放行（没有 contact.sample.json / contact.json，没东西可看）"
        ctx.notify()
        return
    try:
        wait = float(_cfg(ctx, "codev_gate_wait", 900))
    except (TypeError, ValueError):
        wait = 900.0
    wait = min(1800.0, max(5.0, wait))
    jid = str(getattr(ctx, "job_id", "") or "")
    import job_runtime as _jr
    if _jr._job_gate_ok(jid):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "已确认过（门票在），直接烧整段"
        ctx.notify()
        return
    _jr._set_gate_state(jid, "waiting")
    t0 = time.time()
    open_t0 = t0
    deadline = t0 + wait
    renewals = 0
    # P99：前面几轮等的时间一起算进来（换账时记在 waited_before）。
    # "这条片一共让我等了两分半"才是人想知道的数；"这一轮 17 秒"只是其中一段。
    _carry = 0.0
    try:
        _carry = float((json.loads((out / "gate.json").read_text(encoding="utf-8")) or {})
                       .get("waited_before") or 0)
    except Exception:
        _carry = 0.0
    if ctx.steps:
        ctx.steps[-1]["stdout"] = ("等确认：看一眼%s，最多等 %d 秒" % (which, int(wait)))
    # P94：开门的这一刻就落账。等着急的人、事后复盘的人，都要能查到
    # "几点开的门 / 中间改了几处 / 谁把它推过去 / 一共等了多久"。
    _sj = {}
    try:
        _sj = json.loads((out / "contact.sample.json").read_text(encoding="utf-8"))
    except Exception:
        _sj = {}
    _gate_log(out, "open", sheet=("sample" if sample.is_file() else "full"),
              wait_sec=int(wait), shots=len(edit_shots(out)),
              sample_ms=_sj.get("sample_ms"), sample_total_ms=_sj.get("sample_total_ms"),
              cost=_sj.get("cost"))
    ctx.notify()
    is_cancelled = getattr(ctx, "is_cancelled", None)
    last_notify = 0.0
    rev_seen = 0
    try:
        rev_seen = _jr._job_gate_rev(jid)
    except Exception:
        rev_seen = 0
    while time.time() < deadline:
        if _jr._job_gate_ok(jid):
            _jr._set_gate_state(jid, "confirmed")
            waited = time.time() - t0
            _gate_log(out, "confirm", waited=round(waited, 1),
                      waited_total=round(_carry + time.time() - open_t0, 1), renewals=renewals,
                      by=_gate_by(jid, "ui"))
            if ctx.steps:
                ctx.steps[-1]["stdout"] = ("确认了（等了 %.1f 秒%s）→ 继续烧整段"
                                           % (waited,
                                              "，续期 %d 次" % renewals if renewals else ""))
            ctx.notify()
            return
        # P94：门还停着的时候，人可能就地改了某一镜。改完要立刻在这句话里说出来——
        # 否则屏幕上还是"等确认"，人以为自己那一下没生效，又点一遍或干脆取消。
        # P95：改表同时给这一轮续一次期。理由很直白：人正在动手的时候，那 600 秒
        # 不是"没人理"，而是"有人在改"——按原来的截止时间把他掐掉，等于惩罚认真。
        # 但续期有上限（`CODEV_RENEW_MAX`）：一直改下去的门不是门，是个开着的窗口。
        try:
            rev_now = _jr._job_gate_rev(jid)
        except Exception:
            rev_now = rev_seen
        if rev_now != rev_seen:
            rev_seen = rev_now
            note = _jr._job_gate_rev_note(jid)
            if renewals < CODEV_RENEW_MAX:
                renewals += 1
                t0 = time.time()
                deadline = t0 + wait
                _gate_log(out, "renew", renewals=renewals, wait_sec=int(wait),
                          waited_total=round(_carry + t0 - open_t0, 1))
                if ctx.steps:
                    ctx.steps[-1]["stdout"] = (
                        "表改过了（%s）→ 重采完了，门再给 %d 秒（第 %d 次续期，最多 %d 次）"
                        % (note or "一镜", int(wait), renewals, CODEV_RENEW_MAX))
            else:
                _gate_log(out, "renew_denied", renewals=renewals,
                          left_sec=round(max(0.0, deadline - time.time()), 1))
                if ctx.steps:
                    ctx.steps[-1]["stdout"] = (
                        "表改过了（%s）→ 已经续期 %d 次，门不再延长（这一轮还剩 %.0f 秒）"
                        % (note or "一镜", renewals, max(0.0, deadline - time.time())))
            ctx.notify()
        if callable(is_cancelled) and is_cancelled():
            _jr._set_gate_state(jid, "cancelled")
            _gate_log(out, "cancel", waited=round(time.time() - t0, 1),
                      waited_total=round(_carry + time.time() - open_t0, 1), renewals=renewals)
            raise _jr._PipelineCancelled("确认门被取消")
        # 每 2 秒刷一次进度：页面上要能看见"还在等"，而不是一个不动的 running
        if time.time() - last_notify > 2.0:
            last_notify = time.time()
            if ctx.steps:
                ctx.steps[-1]["stdout"] = ("等确认 %.0f / %d 秒（看一眼%s）"
                                           % (time.time() - t0, int(wait), which))
            ctx.notify()
        time.sleep(0.5)
    _jr._set_gate_state(jid, "timeout")
    ctx._gate_abort = True
    waited = time.time() - t0
    _gate_log(out, "timeout", waited=round(waited, 1), wait_sec=int(wait),
              waited_total=round(_carry + time.time() - open_t0, 1), renewals=renewals)
    # 台账上那句 verdict 由主链按"没抛异常就是 ok"给，跟"门没过"是两回事。
    # 这里补一行自己的 note：谁翻 .beat.jsonl，都得看见"没人确认"，而不是一个干净的 ok。
    try:
        from lanes import heartbeat as _hbk
        _hbk.mark_stage(out, name, ev="note", gate="timeout",
                        waited=round(waited, 1), wait_sec=int(wait))
    except Exception:
        pass
    msg = ("C3b 确认门: 等了 %.0f 秒没人确认（这一轮上限 %d 秒，续期 %d 次，"
           "从开门算一共 %.0f 秒）→ 不烧整段。"
           "确认按钮在详情页；要关掉这道门就把 codev_gate 设 0。"
           % (waited, int(wait), renewals, time.time() - open_t0))
    ctx.errors.append(msg)
    if ctx.steps:
        ctx.steps[-1]["status"] = "fail"
        ctx.steps[-1]["stderr"] = msg
    ctx.notify()


# ── C5 配乐（P90）─────────────────────────────────────────────────────────
def _c5_music(ctx):
    """按镜边界生成底乐：每镜一次卡点、长音 pad、卡点处侧链压 pad。

    P89 的静音占位（anullsrc）不是"错"，但它把"画面切了、耳朵没提示"这件事
    藏起来了。这一批换成真配乐；`codev_music=0` 时仍回落到静音占位（对照实验
    要能跑得起来），并在报告里把 audio 写成 silence，不冒充"有配乐"。
    """
    out = ctx.output_path
    ep = out / "edit.json"
    if not ep.is_file():
        ctx.errors.append("C5 配乐: 缺 edit.json（C1 没跑成）")
        return
    if _aborted(ctx):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "跳过（确认门没通过，不烧整段）"
        ctx.notify()
        return
    if not _flag(ctx, "codev_music", True):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "跳过（codev_music=0 → C6 用静音占位）"
        ctx.notify()
        return
    edit = json.loads(ep.read_text(encoding="utf-8"))
    import codev_music
    try:
        seed = int(_cfg(ctx, "codev_music_seed", codev_music.SEED))
    except (TypeError, ValueError):
        seed = codev_music.SEED
    # P91：卡点强度 0–1。越界夹回默认，不因为一个手抖的 5 把整条音轨顶爆。
    try:
        inten = float(_cfg(ctx, "codev_music_intensity", codev_music.DEFAULT_INTENSITY))
    except (TypeError, ValueError):
        inten = codev_music.DEFAULT_INTENSITY
    if not (0.0 <= inten <= 1.0):
        inten = codev_music.DEFAULT_INTENSITY
    # P120：铺底。认不出的值回退 pad（并在账里写出实际用的是哪个）。
    # P121：`auto` 也要放行——它在 C5 里由 pick_bed 翻成具体一档，不是"认不出的值"。
    bed = codev_music.norm_bed(_cfg(ctx, "codev_music_bed", codev_music.BED_DEFAULT))
    try:
        info = codev_music.render(edit, out / "audio" / "music.wav",
                                  style=edit.get("style"), seed=seed, intensity=inten,
                                  bed=bed)
    except Exception as e:
        ctx.errors.append("C5 配乐: 生成失败（%s）" % str(e)[:120])
        return
    publish.atomic_write_json(out / "audio" / "music.json", info)
    if ctx.steps:
        _why = info.get("bed_why") or ""
        ctx.steps[-1]["stdout"] = ("%d 次卡点 / %.2fs / RMS %s dBFS · 峰值 %s · 强度 %.2f（卡点 ×%.2f、侧链 %s dB）"
                                   " · 铺底 %s（zc %.3f / 300Hz 以上 %s dB）· %.1f MB · %dms%s"
                                   % (info["hits"], info["sec"], info["rms_db"],
                                      info["peak_db"], info.get("intensity") or 0,
                                      info.get("hit_gain") or 1, info.get("duck_db"),
                                      info.get("bed") or "pad", info.get("zc") or 0,
                                      info.get("hp300_db"), info["bytes"] / 1048576.0,
                                      info["gen_ms"],
                                      ("　｜　自动挑的：" + _why) if _why else ""))
    ctx.notify()
    return info


# ── C6 合成 + 质检 ────────────────────────────────────────────────────────
def _probe_dur(path):
    import subprocess
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=nw=1:nk=1", str(path)],
                           capture_output=True, text=True, timeout=120)
        return float((r.stdout or "0").strip() or 0)
    except Exception:
        return 0.0


def _ssim_of(a, b, timeout=600):
    """两条成片之间的全片 SSIM（0–1，1 = 看不出差别）。

    P132：口径与长片基线的 `--ssim-pair` 完全一致——都取 ffmpeg `ssim` 滤镜那行
    里的 `All:` 数，不按镜取平均、不做缩放对齐。两处各留一份实现是故意的：
    长片基线那个脚本要能被单独拷走跑，少一个 import 就少一次"跑不起来"。
    """
    import re as _re
    import subprocess
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(a), "-i", str(b),
                            "-lavfi", "ssim", "-f", "null", "-"],
                           capture_output=True, text=True, timeout=timeout)
    except Exception:
        return None
    m = _re.search(r"All:([0-9.]+)", (r.stderr or "") + (r.stdout or ""))
    return float(m.group(1)) if m else None


def _ssim_by_shot(new_mp4, prev_mp4, shots, max_shots=None, timeout=120):
    """逐镜 SSIM：整片掉 0.4% 到底掉在哪一镜？这是把问号换成镜号的那一步。

    P133：整片那个数只回答"掉了没有"，不回答"改哪一镜改坏的"。剪辑表里每一镜都有
    `dur`，按累计起止把两版各切一段出来单独比，就能指到镜号。切段用同一条时间轴，
    两版同一位置各切一刀——所以它比的是"这一镜的画面"而不是"整片重排”。

    P134：`max_shots` 默认改成 **None = 全部镜**。P133 只比前六镜，理由是"诊断不必
    全量"；但真机上 8 镜的长片一旦掉在后半段，那条结论就变成"整片掉了 0.4%，逐镜
    都很好"——比不答更误导。

    P135：全镜放开的代价这一批才量。真账里 3 镜用掉 1.2 秒上下，按每镜 0.4 秒线性推，
    12 镜就是 5 秒——**这点代价值得付，不该设上限**。所以这一版把 `_ssim_by_shot_timed`
    的预算默认给到 90 秒，只防"片子特别长 + 机器特别忙"那种极端情形；
    真触发时账里照实写"比到第 k 镜就停"，不糊成"逐镜都好"。
    这个函数保留旧签名（返回 list），单测与老调用点都不用改。
    """
    return _ssim_by_shot_timed(new_mp4, prev_mp4, shots, max_shots=max_shots,
                               timeout=timeout, budget_sec=None)["rows"]


# P135：逐镜比这一段的预算。90 秒对 12 镜（约 5 秒）是十几倍余量，
# 只有在"片子 12 镜 + 机器被别的活占满"时才会碰到；碰到就停手并记账。
SSIM_BUDGET_SEC_DEFAULT = 90.0


def _ssim_by_shot_timed(new_mp4, prev_mp4, shots, max_shots=None, timeout=120,
                        budget_sec=SSIM_BUDGET_SEC_DEFAULT):
    """逐镜 SSIM + 用时账。返回 `{rows, ms, n, shots, degraded, why}`。

    为什么要"用时"这一格：P134 把上限放开以后，页面只说"逐镜 8 镜全比"，
    却没人知道这 8 镜花了多久。这一批真量了一次（3 镜 1.2 秒、每镜约 0.4 秒），
    于是才敢说"12 镜约 5 秒，值得付"。没有这个数就只能猜，猜的结果通常是
    "为了保险把上限调回 6"——那又把 P134 修掉的误导带回来。

    预算超了就停手：`degraded=True`，`why` 里写"比到第几镜用掉多少秒"。
    停手不是失败，是"这一格只能给到这儿"，账里必须说出来。
    """
    t_start = time.time()
    rows = []
    t0 = 0.0
    _all = list(shots or [])
    try:
        _cap = len(_all) if max_shots in (None, "", 0) else max(1, int(max_shots))
    except (TypeError, ValueError):
        _cap = len(_all)
    lst = _all[:_cap]
    degraded, why = False, ""
    budget = None
    try:
        if budget_sec not in (None, "", 0):
            budget = float(budget_sec)
    except (TypeError, ValueError):
        budget = None
    for i, s in enumerate(lst):
        if budget is not None and (time.time() - t_start) > budget:
            degraded = True
            why = ("逐镜比到第 %d 镜已用 %.1f 秒，超过预算 %g 秒，剩下 %d 镜没比"
                   % (len(rows), time.time() - t_start, budget, len(lst) - len(rows)))
            break
        try:
            d = float((s or {}).get("dur") or 0)
        except (TypeError, ValueError):
            d = 0.0
        if d <= 0.1:
            t0 += max(0.0, d)
            continue
        one = None
        try:
            r = subprocess.run(
                ["ffmpeg", "-hide_banner",
                 "-ss", "%.3f" % t0, "-t", "%.3f" % d, "-i", str(new_mp4),
                 "-ss", "%.3f" % t0, "-t", "%.3f" % d, "-i", str(prev_mp4),
                 "-lavfi", "ssim", "-f", "null", "-"],
                capture_output=True, text=True, timeout=timeout)
            m = re.search(r"All:([0-9.]+)", (r.stderr or "") + (r.stdout or ""))
            one = float(m.group(1)) if m else None
        except Exception:
            one = None
        rows.append({"i": i + 1, "t0": round(t0, 2), "dur": round(d, 2), "ssim": one})
        t0 += d
    return {"rows": rows, "ms": int(round((time.time() - t_start) * 1000)),
            "n": len(rows), "shots": len(lst), "degraded": degraded, "why": why}


def _sibling_prev(job_dir, mp4_name, now=None, max_age_sec=86400.0):
    """在**同一个输出目录**下找别的任务留下的最近一份成片，用来当"上一版"。

    P132 现场：真机连提两次同一个 output_dir，两次都报"第一次出片"——因为每次
    `/api/run` 都新建一个任务目录，上一版成片留在**上一个**任务目录里，不是本条
    final/prev/ 里。照原判据，"出片后自动比上一版"对支路永远是死代码。
    这里退一步按"同一条片子=同一个输出目录"认人：只要 24 小时内、目录名不是自己、
    且 `final/<同名>` 还在，就把最近那份**复制**过来当 prev（复制不是挪：别人的产物
    不能因为我要比一次就消失）。
    """
    base = Path(job_dir).parent          # 任务目录的父 = 这次提交的输出目录
    best = None
    t_now = time.time() if now is None else float(now)
    try:
        me = Path(job_dir).resolve()
        for d in base.iterdir():
            if not d.is_dir():
                continue
            try:
                if d.resolve() == me:
                    continue
            except Exception:
                continue
            p = d / "final" / mp4_name
            try:
                if not p.is_file() or p.stat().st_size <= 0:
                    continue
                mt = p.stat().st_mtime
            except Exception:
                continue
            if (t_now - mt) > float(max_age_sec):
                continue
            if best is None or mt > best[1]:
                best = (p, mt, d.name)
    except Exception:
        return None
    return best


# P133：prev 留多久，交给表单定，不再写死在代码里。
# 三个口径都有人要：`off` 是"我只要片子，别占我一份体积"；`1h` 是 P132 的旧默认，
# 够同一天改两版时对着看；`manual` 是"这一版我要留着当参照，别给我清掉"。
# 天数给 30 天不是"永久"——成片会越攒越多，一个不封顶的留档迟早把盘吃满。
PREV_KEEP_MODES = {"off": 0.0, "1h": 3600.0, "manual": 86400.0 * 30}
PREV_KEEP_DEFAULT = "1h"


def prev_keep_sec(mode, fallback=3600.0):
    """口径 → 秒。认不出的口径按 fallback（表单一格填错不该让出片失败）。"""
    m = str(mode or "").strip().lower()
    if m in PREV_KEEP_MODES:
        return PREV_KEEP_MODES[m]
    try:
        return float(fallback)
    except (TypeError, ValueError):
        return 3600.0


def _prev_clean(final_dir):
    """把 final/prev/ 里的 mp4 清掉（空目录也一起收掉）。

    P135：钉住的那些不清——`off` 是"以后的版本别留"，钉是"这一份我要留着"。
    两者撞上时听钉的，返回 False 让调用方知道"没清干净"，别报成清完了。
    """
    pdir = Path(final_dir) / "prev"
    _pinned = _pinned_names(final_dir)
    _left = 0
    try:
        if pdir.is_dir():
            for p in pdir.glob("*.mp4"):
                if p.name in _pinned:
                    _left += 1
                    continue
                try:
                    p.unlink()
                except Exception:
                    _left += 1
            if not _left:
                try:
                    pdir.rmdir()
                except Exception:
                    pass
        return _left == 0
    except Exception:
        return False


# P134：prev 目录到底占多少体积，以及"最多留几份"。
# 先说清一个事实：这条目录**堆不出十几份**——同一名字（E01.mp4 / preview.mp4）是
# 覆盖写，真机上最多同时存在两份（试片一份 + 整片一份）。所以这里的上限是兜底，
# 不是主戏：防的是"以后多出别的成片名（比如按集号命名）"那一天把盘吃满。
# 真正需要的是把体积报出来——一份 4K 整片 6 MB 级，两份就是 12 MB，
# 而页面上原来只写"留 30 天"，没人知道它占了多少。
PREV_KEEP_FILES = 3


# P135：prev 里可以「钉住这一版」。
# 起因是个真需求：改完一镜想留一版当参照图，可口径只有 off / 1h / manual 三档——
# 1h 太短（明天再开页面就没了），manual 是 30 天（为了留一版把整条口径拉到 30 天，
# 顺便把所有 prev 都留 30 天，盘上白占）。钉住是"点名留这一份"，与口径分层：
# 口径管"默认留多久"，钉只管"这一份到哪天"。
# 30 天是照 manual 的口径取的默认值，允许填 1–365。
PREV_PIN_DEFAULT_DAYS = 30
PREV_PIN_MAX_DAYS = 365


def _pin_path(final_dir):
    return Path(final_dir) / "prev" / "pin.json"


def prev_pin_read(final_dir):
    """读 prev/pin.json。返回 `{until, until_ts, at, names, expired, days_left}`。

    没有钉就返回 None（不是空壳：页面要能分清"没钉"与"钉了但过期"）。
    过期不删文件、不删 pin.json——过期只是"不再保护"，页面照实写"已过期"，
    别让人以为钉还在。算不出时间戳就按过期处理（宁可少保护一份，不可乱保护）。
    """
    p = _pin_path(final_dir)
    try:
        if not p.is_file():
            return None
        doc = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or doc.get("off"):
            return None
        ts = doc.get("until_ts")
        try:
            ts = float(ts) if ts is not None else None
        except (TypeError, ValueError):
            ts = None
        now = time.time()
        left = int((ts - now) // 86400) + (1 if ts and ts > now else 0) if ts else 0
        names = doc.get("names")
        return {"until": str(doc.get("until") or ""),
                "until_ts": ts, "at": str(doc.get("at") or ""),
                "names": [str(x) for x in (names if isinstance(names, list) else [])],
                "expired": bool(ts is None or ts <= now),
                "days_left": max(0, left)}
    except Exception:
        return None


def prev_pin_write(final_dir, days=None, off=False):
    """钉住 prev 里的这一版 / 解钉。

    `off=True` 或 `days<=0`：解钉（删 pin.json），返回 `{ok, pin: None}`。
    否则写 `{"until": "YYYY-MM-DD", "until_ts": …, "at": …, "names": [prev 里现存文件名]}`。
    `names` 一起记下来：钉的是"这一份"，不是"这个目录"——目录里以后进了新片子，
    不该顺手也被保护。
    """
    pdir = Path(final_dir) / "prev"
    p = _pin_path(final_dir)
    if off or (days is not None and float(days or 0) <= 0):
        try:
            if p.is_file():
                p.unlink()
            return {"ok": True, "off": True, "pin": None}
        except Exception as e:
            return {"ok": False, "why": "解钉没成：%s" % str(e)[:100]}
    try:
        d = float(days if days is not None else PREV_PIN_DEFAULT_DAYS)
    except (TypeError, ValueError):
        d = float(PREV_PIN_DEFAULT_DAYS)
    d = max(1.0, min(float(PREV_PIN_MAX_DAYS), d))
    try:
        names = []
        if pdir.is_dir():
            names = sorted(x.name for x in pdir.glob("*.mp4") if x.is_file())
        if not names:
            return {"ok": False, "why": "prev 里还没有成片，没得钉"}
        ts = time.time() + d * 86400.0
        doc = {"until": time.strftime("%Y-%m-%d", time.localtime(ts)),
               "until_ts": ts,
               "at": time.strftime("%Y-%m-%d %H:%M:%S"),
               "names": names, "days": d}
        pdir.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        return {"ok": True, "off": False, "pin": prev_pin_read(final_dir)}
    except Exception as e:
        return {"ok": False, "why": "钉没写进盘：%s" % str(e)[:100]}


def _pinned_names(final_dir):
    """现在仍受保护的 prev 文件名集合。过期就不算（过期后不再挡清理）。"""
    doc = prev_pin_read(final_dir)
    if not doc or doc.get("expired"):
        return set()
    return set(doc.get("names") or [])


def prev_dir_stat(final_dir):
    """prev 目录的样子：几份、多少字节、各自什么时候。算不出来返回空壳（不编数）。"""
    pdir = Path(final_dir) / "prev"
    out = {"n": 0, "bytes": 0, "files": [], "cap": PREV_KEEP_FILES}
    try:
        if not pdir.is_dir():
            return out
        rows = []
        for p in pdir.glob("*"):
            try:
                # P135：pin.json 是钉的标记，不是一份成片。把它算进"N 份"里，
                # 页面上就会出现"1 份 / 最多留 3 份"却看不见任何片子的怪相。
                if p.name == "pin.json":
                    continue
                if not p.is_file():
                    continue
                st = p.stat()
            except Exception:
                continue
            rows.append({"name": p.name, "bytes": int(st.st_size),
                         "at": time.strftime("%Y-%m-%d %H:%M:%S",
                                             time.localtime(st.st_mtime)),
                         "_mt": st.st_mtime})
        rows.sort(key=lambda r: r["_mt"], reverse=True)
        for r in rows:
            r.pop("_mt", None)
        out["n"] = len(rows)
        out["bytes"] = sum(int(r["bytes"]) for r in rows)
        out["files"] = rows
        # P135：这一格一起带上钉的状态——页面那句「prev 现占 1.9 MB（1 份 / 最多留 3 份）」
        # 旁边要能直接看见「已钉到 2027-01-27」，否则"钉住了"只活在 pin.json 里。
        _pin = prev_pin_read(final_dir)
        out["pin"] = _pin
        out["pinned"] = sorted(_pinned_names(final_dir)) if _pin else []
    except Exception:
        pass
    return out


def _prev_trim(final_dir, keep=None):
    """prev 目录只留最近 `keep` 份（默认 3）。返回被删掉的名字列表。

    按 mtime 从新到旧留前 N 份；删不掉就记名字继续（盘上被别的程序占着不算错误）。
    清完如果目录空了就顺手收掉目录——留一个空 prev/ 会让人以为"留了东西"。

    P135：受钉保护的文件名排在"必留"里，不占 cap、也不被删。所以盘上可能是
    "3 份常规 + 1 份钉住"共 4 份。`pin.json` 不是 mp4，别把它当一份片子数。
    """
    try:
        cap = int(keep if keep is not None else PREV_KEEP_FILES)
    except (TypeError, ValueError):
        cap = PREV_KEEP_FILES
    pdir = Path(final_dir) / "prev"
    _pinned = _pinned_names(final_dir)
    gone = []
    try:
        if not pdir.is_dir():
            return gone
        rows = []
        for p in pdir.glob("*"):
            try:
                # P135：pin.json 是钉的标记，不是一份成片。它进了候选就会在某次
                # 清理里被当成"最旧的那份"删掉——钉就无声地失效了（prev 里只剩
                # 一份片子时尤其容易撞上）。跳过它。
                if p.name == "pin.json":
                    continue
                if p.is_file():
                    rows.append((p, p.stat().st_mtime))
            except Exception:
                continue
        rows.sort(key=lambda r: r[1], reverse=True)
        _free = [r for r in rows if r[0].name not in _pinned]
        for p, _mt in _free[cap:]:
            try:
                p.unlink()
                gone.append(p.name)
            except Exception:
                pass
        try:
            if not any(pdir.iterdir()):
                pdir.rmdir()
        except Exception:
            pass
    except Exception:
        pass
    return gone


def stash_prev(final_dir, mp4_name, keep_sec=3600.0, now=None, job_dir=None, mode="1h"):
    """把上一版成片挪到 `final/prev/`，只为「这一版 vs 上一版」留一个 mp4 来源。

    P132 为什么要它：P131 的「并排画质」只能读长片基线那趟账——那是全局最近一次，
    不是这一条片自己的数。要按条比，就得让两版成片同时存在一小会儿。
    代价是一份 mp4 的体积，所以只留一版：prev 里的东西超过 keep_sec
    就当过期整目录清掉，下一次出片再放新的进去。挪动用同盘 `os.replace`（原子改名，
    不会出现"半个 mp4"）；挪不动就照实记一句，不许影响出片。

    P133：`mode` 是表单那条口径（off / 1h / manual）。`off` 时**连挪都不挪**——
    先清掉旧 prev 再照实说"口径是不留"，而不是"搬不过来"。人填了 off 却还在
    盘上看见一份对照片，会以为设置没生效；反之填了 manual 却一小时就被清掉，
    下次想翻参照图时会以为片子没出过。
    """
    cur = Path(final_dir) / mp4_name
    t_now = time.time() if now is None else float(now)
    _keep = prev_keep_sec(mode, keep_sec)
    _m = str(mode or "").strip().lower() or PREV_KEEP_DEFAULT
    if _keep <= 0:
        _cl = _prev_clean(final_dir)
        _why = "口径 off（出片即删）：这一版不留对照片"
        if not _cl:
            _why = "口径 off，但 prev 里有钉住的成片，按钉留下"
        return {"stashed": False, "why": _why,
                "keep_sec": 0.0, "keep_mode": "off", "cleaned": _cl,
                "pinned_left": sorted(_pinned_names(final_dir))}
    try:
        if not cur.is_file() or cur.stat().st_size <= 0:
            # P132 补：本条目录里没有旧片，就去同一个输出目录下找上一次出片（见
            # _sibling_prev）。找到就复制过来，账里写明是哪条任务、哪一刻，页面
            # 那行也跟着改成"vs 上一次出片"，不含糊成"上一版"。
            sib = _sibling_prev(job_dir, mp4_name, now=t_now) if job_dir else None
            if sib is None:
                return {"stashed": False, "why": "这条目录里还没有成片（第一次出片）"}
            src, mt, jid = sib
            pdir = Path(final_dir) / "prev"
            try:
                pdir.mkdir(parents=True, exist_ok=True)
                dst = pdir / mp4_name
                if dst.is_file():
                    dst.unlink()
                shutil.copy2(str(src), str(dst))
                # P134：放进去之后整一下目录、量一下体积。账里要能答"prev 现在占多少"，
                # 否则"留 30 天"这句话在页面上永远只是一个口径，不是一个数。
                _trim = _prev_trim(final_dir)
                return {"stashed": True, "name": mp4_name, "bytes": dst.stat().st_size,
                        "keep_sec": _keep, "keep_mode": _m, "why": "",
                        "from_job": jid, "same_run": False,
                        "dir": prev_dir_stat(final_dir), "trimmed": _trim,
                        "from_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mt))}
            except Exception as e:
                return {"stashed": False, "why": "上一次出片搬不过来：%s" % str(e)[:100]}
    except Exception as e:
        return {"stashed": False, "why": "看不了上一版：%s" % str(e)[:80]}
    pdir = Path(final_dir) / "prev"
    _pinned = _pinned_names(final_dir)
    try:
        if pdir.is_dir():
            olds = [p for p in pdir.glob("*.mp4") if p.is_file() and p.name not in _pinned]
            newest = max((p.stat().st_mtime for p in olds), default=None)
            if newest is None or (t_now - newest) > _keep:
                for p in olds:
                    try:
                        p.unlink()
                    except Exception:
                        pass
                try:
                    if not any(pdir.iterdir()):
                        pdir.rmdir()
                except Exception:
                    pass
    except Exception:
        pass
    try:
        pdir.mkdir(parents=True, exist_ok=True)
        dst = pdir / mp4_name
        if dst.is_file():
            dst.unlink()
        sz = cur.stat().st_size
        os.replace(str(cur), str(dst))
        _trim = _prev_trim(final_dir)
        return {"stashed": True, "name": mp4_name, "bytes": sz,
                "keep_sec": _keep, "keep_mode": _m, "why": "",
                "dir": prev_dir_stat(final_dir), "trimmed": _trim}
    except Exception as e:
        return {"stashed": False, "why": "上一版挪不动：%s" % str(e)[:100]}


_COST_KEEP = 10


def _cost_path():
    return Path(__file__).resolve().parent.parent.parent / "logs" / "codev-cost.json"


# P133：整片与试片分不分得开，全看这条线。代码视频的剪辑表有硬约束
# 总时长 15–60 秒，试片是表头那一小段（`preview_sec`，常见 1–3 秒）。
# 3.5 秒这条线两边都不会误伤：最短的整片是 15 秒，最长的试片也不过 6 秒。
_TRY_SEC = 3.5


def cost_bucket(size, dn_mode, dur=None):
    """成本桶的键：清晰度档 + 降噪档（+ 整片/试片），形如 `4K|light|full`。

    P132：以前这份成本只活在浏览器 localStorage 里，换浏览器、清缓存就没了；
    落到服务端后按桶分开记——1080 与 4K 的"每秒多少 MB"不是一个量级，
    混成一个数会让下次填表时看见一个既不像 1080 也不像 4K 的鬼数。

    P133：再分一层「整片 / 试片」。真机账里 5 条 `1080|na` 躺着一条 1 秒的试片
    和三条 15 秒整片——秒数与体积差一个量级，算出来的"每秒多少 MB"谁都不像。
    不传 `dur` 就还是两段老形状（调用方没给时长时不该凭空猜），这样老的调用点
    与老的账都不会因为多一段而错位。
    """
    h = 0
    try:
        if isinstance(size, (list, tuple)) and len(size) > 1:
            h = int(float(size[1]))
        else:
            h = int(float(size))
    except (TypeError, ValueError):
        h = 0
    key = ("4K" if h >= 2000 else "1080") + "|" + (str(dn_mode or "off") or "off")
    if dur is None:
        return key
    try:
        d = float(dur)
    except (TypeError, ValueError):
        return key
    return key + ("|try" if d <= _TRY_SEC else "|full")


def cost_kind(dur):
    """这一条算整片还是试片（与 cost_bucket 第三段同一把尺子）。"""
    try:
        return "try" if float(dur) <= _TRY_SEC else "full"
    except (TypeError, ValueError):
        return "full"


# P135：两段旧键（`1080|na`）合并进三段新键（`1080|na|full` / `1080|na|try`）。
# 为什么要这个：P133 加了第三段之后，老账里那 10 条两段键还在——页面上"1080 档
# 上次出片 15 秒"读的是新键，老键那 10 条真账就再也读不到了；而直接删又不行，
# 那是真跑出来的数。合并是"按同一把尺子重新分桶"，不是"重新猜"。
# 默认 dry-run：账是唯一的历史，手滑一次就没了。必须 body 里写 `confirm: true` 才真改。
def cost_merge_plan(path=None, keep=_COST_KEEP):
    """算出"旧键里的每一条该并到哪个新键"，不动盘。返回 `(doc, buckets, plan)`。"""
    p = Path(path) if path else _cost_path()
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    buckets = doc.get("buckets") if isinstance(doc.get("buckets"), dict) else {}
    buckets = {str(k): list(v) for k, v in buckets.items() if isinstance(v, list)}
    plan = []
    for k, rows in buckets.items():
        parts = k.split("|")
        if len(parts) != 2:
            continue
        moved = {"full": 0, "try": 0}
        for r in rows:
            if not isinstance(r, dict):
                continue
            moved[cost_kind(r.get("sec"))] += 1
        plan.append({"from": k, "n": len(rows), "moved": moved,
                     "to": ["%s|full" % k, "%s|try" % k]})
    return doc, buckets, plan


def cost_merge_apply(confirm=False, path=None, keep=_COST_KEEP):
    """把两段旧键并进三段新键。`confirm=False` 只预览。

    返回 `{ok, dry_run, plan, need_confirm, backup, audit, at, buckets_after}`。
    合并是幂等的：目标键里已有同 `at` + 同 `job` 的一条就不再重复放。
    """
    p = Path(path) if path else _cost_path()
    doc, buckets, plan = cost_merge_plan(p, keep)
    out = {"ok": True, "dry_run": not bool(confirm), "plan": plan,
           "need_confirm": bool(plan) and not bool(confirm), "backup": "",
           "audit": "", "at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "buckets_after": {}}
    if not plan:
        out["why"] = "账里没有两段旧键，不用并"
        return out
    new = {k: list(v) for k, v in buckets.items()}
    for item in plan:
        k = item["from"]
        rows = new.pop(k, [])
        for r in rows:
            if not isinstance(r, dict):
                continue
            to = "%s|%s" % (k, cost_kind(r.get("sec")))
            arr = new.get(to) if isinstance(new.get(to), list) else []
            dup = any((str(x.get("at") or "") == str(r.get("at") or "")
                       and str(x.get("job") or "") == str(r.get("job") or ""))
                      for x in arr if isinstance(x, dict))
            if not dup:
                arr.append(r)
            new[to] = sorted(arr, key=lambda x: str(x.get("at") or ""))[-max(1, int(keep)):]
    if not confirm:
        out["buckets_after"] = {k: len(v) for k, v in new.items()}
        return out
    try:
        base = p.parent
        base.mkdir(parents=True, exist_ok=True)
        bak = base / ("codev-cost.bak-%s.json" % time.strftime("%Y%m%d-%H%M%S"))
        if p.is_file():
            shutil.copy2(str(p), str(bak))
            out["backup"] = bak.name
        payload = {"v": 1, "buckets": new,
                   "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                   "merged_from": [x["from"] for x in plan]}
        tmp = p.with_name(p.name + ".part")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(str(tmp), str(p))
    except Exception as e:
        out["ok"] = False
        out["why"] = "写账失败：%s" % str(e)[:120]
        return out
    # 审计：谁在什么时候把哪几个键并掉了、每条进了哪个桶。留一份，以后看见桶里
    # 突然多了几条"来路不明"的账，能翻到这一行。
    try:
        ap = p.parent / "codev-cost-merge.json"
        hist = []
        try:
            hist = json.loads(ap.read_text(encoding="utf-8")) or []
        except Exception:
            hist = []
        if not isinstance(hist, list):
            hist = []
        hist.append({"at": out["at"], "dry": False, "backup": out["backup"],
                     "plan": plan})
        ap.write_text(json.dumps(hist[-40:], ensure_ascii=False, indent=1),
                      encoding="utf-8")
        out["audit"] = ap.name
    except Exception:
        pass
    out["buckets_after"] = {k: len(v) for k, v in new.items()}
    return out


def cost_merge_undo(backup, path=None, dry=False):
    """P136：把账从某份备份恢复回来（撤掉刚刚那一次合并）。

    调用方给的是**文件名**（`codev-cost.bak-20261228-171500.json`），不是路径——
    只认 `logs/` 下、以 `codev-cost.bak-` 开头、以 `.json` 结尾的那一种，
    别的一概不接（这条口是给"手滑"用的，不是通用文件恢复口）。
    恢复前先把当前账再存一份 `.undo-` 备份：撤销本身也可能点错。

    P137：`dry=True` 只报"会用哪份备份、覆盖几条"——撤销动的也是唯一那份账，
    点下去之前得先让人看见将被覆盖的是几条。`delta` 是"备份比现账多几条"，
    负数表示现账比备份多（撤销会丢掉现账多出来的那些）。
    """
    p = Path(path) if path else _cost_path()
    name = Path(str(backup or "")).name
    if not (name.startswith("codev-cost.bak-") and name.endswith(".json")):
        return {"ok": False, "why": "只认 codev-cost.bak-*.json 这种备份"}
    src = p.parent / name
    if not src.is_file():
        return {"ok": False, "why": "备份不在了：%s" % name}

    def _n_rows(q):
        try:
            d = json.loads(q.read_text(encoding="utf-8"))
            b = d.get("buckets") if isinstance(d, dict) else {}
            return {str(k): len(v) for k, v in (b or {}).items() if isinstance(v, list)}
        except Exception:
            return {}

    back_rows, now_rows = _n_rows(src), _n_rows(p)
    out = {"ok": True, "from": name, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "kept": "", "audit": "", "dry_run": bool(dry),
           "rows_backup": back_rows, "rows_now": now_rows,
           "delta": sum(back_rows.values()) - sum(now_rows.values())}
    if dry:
        return out
    try:
        if p.is_file():
            keep = p.parent / ("codev-cost.undo-%s.json" % time.strftime("%Y%m%d-%H%M%S"))
            shutil.copy2(str(p), str(keep))
            out["kept"] = keep.name
        tmp = p.with_name(p.name + ".part")
        shutil.copy2(str(src), str(tmp))
        os.replace(str(tmp), str(p))
    except Exception as e:
        out["ok"] = False
        out["why"] = "恢复失败：%s" % str(e)[:120]
        return out
    try:
        ap = p.parent / "codev-cost-merge.json"
        hist = []
        try:
            hist = json.loads(ap.read_text(encoding="utf-8")) or []
        except Exception:
            hist = []
        if not isinstance(hist, list):
            hist = []
        hist.append({"at": out["at"], "dry": False, "undo": name,
                     "kept": out["kept"]})
        ap.write_text(json.dumps(hist[-40:], ensure_ascii=False, indent=1),
                      encoding="utf-8")
        out["audit"] = ap.name
    except Exception:
        pass
    return out


def remix_voice_only(out_dir, voice=None, rate=None, loud=None, keep_prev=True):
    """只重合成旁白、重混一条音轨，画面原样拷贝（P137）。

    为什么要有这条：旁白掉了（音色填错 / 引擎连不上）之后，人要改的就一件事——
    把那一条轨重新做出来。可整条片子重跑要重渲全部帧（三镜十五秒约七十秒，
    八镜四十秒更长），而画面一个像素都没变。这条口只做三件事：重合成旁白、
    重混、把新音轨和旧视频流装回同一个 mp4（`-c:v copy`，不重编码画面）。

    两个容易踩的点，都在这条口里挡掉：
      * `audio/voice/sNN.mp3` 是"同句同音色不重合成"的缓存。换音色时它还在，
        build 会直接拿旧段拼轨——听起来就是"换了音色却没变"。所以先把它搬走。
      * 上一版成片要先挪进 `final/prev/`（与 C6 同一套口径），否则重混写回时
        旧片已经被盖掉，"没声的那一版"就再也找不回来了。
    """
    out = Path(out_dir)
    ed_p = out / "edit.json"
    if not ed_p.is_file():
        return {"ok": False, "why": "缺 edit.json，这条片子没有可念的表"}
    try:
        edit = json.loads(ed_p.read_text(encoding="utf-8"))
    except Exception as e:                       # noqa: BLE001
        return {"ok": False, "why": "edit.json 读不动：%s" % str(e)[:80]}
    total = float(edit.get("total_sec") or 0)
    if total <= 0:
        return {"ok": False, "why": "表上没写总时长"}
    final_dir = out / "final"
    mp4 = None
    for nm in ("E01.mp4", "preview.mp4"):
        # 1 KB 这条线只用来排掉"0 字节 / 半个文件"，不是"片子够不够大"——
        # 真片至少几百 KB，但试片/单测片可以小到几 KB，阈值定高了就成了"明明有片却说没有"。
        if (final_dir / nm).is_file() and (final_dir / nm).stat().st_size > 1024:
            mp4 = final_dir / nm
            break
    if mp4 is None:
        return {"ok": False, "why": "final/ 里没有成片，无从重混"}
    audio = out / "audio"
    bed = audio / "bed.wav"
    music = bed if (bed.is_file() and bed.stat().st_size > 44100) else (audio / "music.wav")
    if not (music.is_file() and music.stat().st_size > 44100):
        music = None
    t0 = time.time()
    seg = audio / "voice"
    moved = ""
    if seg.is_dir():
        moved = "voice_old-%s" % time.strftime("%Y%m%d-%H%M%S")
        try:
            seg.rename(audio / moved)
        except OSError:
            moved = ""
    import codev_voice as _cv
    vname = str(voice or _cv.VOICE_DEFAULT)
    vrate = str(rate or _cv.RATE_DEFAULT)
    try:
        vj = _cv.build(edit, audio, voice=vname, rate=vrate, fit=True)
    except Exception as e:                       # noqa: BLE001
        # 失败也要把旧缓存搬回来：不然下一次"只重合成"会把这段失败也缓存下来
        if moved:
            try:
                (audio / moved).rename(seg)
            except OSError:
                pass
        return {"ok": False, "why": "重合成失败：%s" % str(e)[:160],
                "voice": vname, "moved": moved}
    vwav = audio / "voice.wav"
    if not (vwav.is_file() and vwav.stat().st_size > 44100):
        return {"ok": False, "why": ((vj or {}).get("skipped") or "合成没出音（voice.wav 是空的）"),
                "voice": vname, "moved": moved}
    _farg, fc = _cv.mix_args(str(music) if music else None, str(vwav), total, loud)
    tmp = mp4.with_name(mp4.stem + ".remix.part.mp4")
    argv = ["-y", "-hide_banner", "-loglevel", "error", "-i", str(mp4)]
    if music is not None:
        argv += ["-i", str(music)]
    argv += ["-i", str(vwav), "-map", "0:v", "-c:v", "copy",
             _farg, fc, "-map", "[aout]", "-t", "%.3f" % max(total, 0.1),
             "-ar", str(_cv.RATE), "-ac", "2", "-movflags", "+faststart", str(tmp)]
    r = subprocess.run(["ffmpeg"] + argv, capture_output=True, text=True, timeout=900)
    if r.returncode != 0 or not tmp.is_file() or tmp.stat().st_size < 1024:
        try:
            tmp.unlink()
        except OSError:
            pass
        return {"ok": False, "why": "重混没成：%s" % ((r.stderr or "").strip()[-200:] or "ffmpeg 退出 %s" % r.returncode),
                "voice": vname, "moved": moved}
    bytes_before = mp4.stat().st_size
    kept = ""
    if keep_prev:
        try:
            _pk = "manual"
            st = stash_prev(final_dir, mp4.name, keep_sec=prev_keep_sec(_pk),
                            job_dir=out, mode=_pk)
            kept = (st or {}).get("name") or ""
        except Exception:
            kept = ""
    try:
        os.replace(str(tmp), str(mp4))
    except OSError as e:
        return {"ok": False, "why": "写回成片失败：%s" % str(e)[:120], "voice": vname}
    doc = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "voice": vname, "rate": vrate,
           "mp4": mp4.name, "bytes_before": bytes_before, "bytes_after": mp4.stat().st_size,
           "lines_n": (vj or {}).get("n"), "speech_sec": (vj or {}).get("speech_sec"),
           "music": (music.name if music else ""), "moved_cache": moved, "kept_prev": kept,
           "ms": int((time.time() - t0) * 1000)}
    try:
        publish.atomic_write_json(audio / "voice_remix.json", doc)
    except Exception:
        pass
    doc["ok"] = True
    return doc


def cost_append(bucket, sec, mb, job="", at=None, keep=_COST_KEEP, path=None, bs=None):
    """把这一档「多少秒 / 多少 MB」记进服务端账，每桶只留最近 keep 次。

    写失败返回 False 而不是抛：记账是收尾动作，不能因为它写不进去就让出好的片报错。

    P136：顺带记下这条片「逐镜比」用掉多少毫秒、比了几镜（`bms` / `bn` / `ball`）。
    下一批要给表单那句「留空还是填多少」一个依据，而依据只能从真跑出来的数里取——
    让用户自己从 90 猜，等于把这个旋钮变成了盲填。老条目没有这三格，读的时候按缺省跳过。

    P137：**没有工作号的出片不进这本账**。真账里 22 条有 18 条是 `25.2 秒 / 0.002 兆`，
    它们一个工作号都没有——是离线跑、试片脚本、单测留下的账，成片只有个空壳（2 KB）。
    混在真账里，这一档的中位数就成了 0.002 兆，「这一档一般多少」整句话是假的。
    这些账不丢，另存 `logs/codev-cost-test.json`（同样按桶留 10 条），查得到、不算进这一档。
    返回 `True`（写成了）与 `{"anon": True, "to": ...}` 互不冲突：前者是旧契约，
    C6 现在读后者的 `anon` 往 warnings 里补一句，免得人以为"没记账"。
    """
    anon = not str(job or "").strip()
    p = Path(path) if path else _cost_path()
    if anon:
        p = p.parent / "codev-cost-test.json"
    doc = {}
    try:
        doc = json.loads(p.read_text(encoding="utf-8")) or {}
    except Exception:
        doc = {}
    if not isinstance(doc, dict):
        doc = {}
    buckets = doc.get("buckets") if isinstance(doc.get("buckets"), dict) else {}
    arr = buckets.get(bucket) if isinstance(buckets.get(bucket), list) else []
    try:
        rec = {"at": at or time.strftime("%Y-%m-%d %H:%M:%S"),
               "job": str(job or ""),
               "sec": round(float(sec), 1), "mb": round(float(mb), 3),
               "kind": cost_kind(sec)}
    except (TypeError, ValueError):
        return False
    if isinstance(bs, dict) and bs.get("ms") is not None:
        try:
            rec["bms"] = int(bs.get("ms") or 0)
            rec["bn"] = int(bs.get("n") or 0)
            rec["ball"] = int(bs.get("all") or 0)
        except (TypeError, ValueError):
            pass
    arr.append(rec)
    buckets[str(bucket)] = arr[-max(1, int(keep)):]
    out = {"v": 1, "buckets": buckets, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".part")
        tmp.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
    except Exception:
        return False
    return {"anon": bool(anon), "to": ("codev-cost-test.json" if anon else p.name)}


def _c6_final(ctx):
    name = "C6 合成质检"
    out = ctx.output_path
    if _aborted(ctx):
        if ctx.steps:
            ctx.steps[-1]["stdout"] = "跳过（确认门没通过，不烧整段）"
        ctx.notify()
        return
    # P129：C1 的表不合格时（比如总时长越界），C1 只往 errors 里塞一句话，步骤仍是 ok；
    # 结果 C6 在这里拿 FileNotFoundError 崩掉，任务 error 字段却是空的 —— 用户看到
    # "失败了"但没有任何原因。前后两步都该在这里明说缺什么。
    if not (out / "edit.json").is_file():
        ctx.errors.append("C6 合成质检: 缺 edit.json（C1 剪辑表没通过，先看上面那一步的报错）")
        return
    if not (out / "frames" / "frames.json").is_file():
        ctx.errors.append("C6 合成质检: 缺 frames/frames.json（C4 逐帧没渲成）")
        return
    edit = json.loads((out / "edit.json").read_text(encoding="utf-8"))
    frames = out / "frames"
    fmeta = json.loads((frames / "frames.json").read_text(encoding="utf-8"))
    ext = fmeta.get("ext") or "jpg"
    total = float(edit["total_sec"])
    final_dir = out / "final"
    final_dir.mkdir(parents=True, exist_ok=True)
    # 试片（P91）单独一个文件名：同一条目录里先渲试片、再渲整段时，
    # 两者不能互相覆盖——"我看过的那 3 秒"和"最终那条 25 秒"是两份产物。
    pv = float(edit.get("preview_sec") or 0)
    mp4_name = "preview.mp4" if pv > 0 else "E01.mp4"
    mp4 = final_dir / mp4_name
    # P132：出片前先把上一版成片挪进 final/prev/。挪在这一步是因为下面 ctx.run 一开
    # 就会覆盖 final/<name>——挪晚一步，旧片已经被新片盖掉，所谓"上一版"就没了。
    # P133：留不留、留多久由表单的 `codev_prev_keep` 定（off / 1h / manual），
    # 账里写生效口径——填了 off 却还看见一份对照片，人只会以为设置没生效。
    try:
        _pkm = str(_cfg(ctx, "codev_prev_keep", PREV_KEEP_DEFAULT) or PREV_KEEP_DEFAULT)
    except Exception:
        _pkm = PREV_KEEP_DEFAULT
    _prev = stash_prev(final_dir, mp4_name, keep_sec=prev_keep_sec(_pkm),
                       job_dir=out, mode=_pkm)
    # 音轨：C5 生成了 audio/music.wav 就用它；没有就回落静音占位（anullsrc）。
    # 两条路都给一条"有音轨"的输出——下游把无音轨当成坏文件这件事，P89 已经踩过。
    music = out / "audio" / "music.wav"
    mj = {}
    try:
        mj = json.loads((out / "audio" / "music.json").read_text(encoding="utf-8"))
    except Exception:
        mj = {}
    has_music = music.is_file() and music.stat().st_size > 44100
    if not has_music:
        music = None
    # P123 音效层：进场 / 数字落定 / 收尾三个动作音，先叠进底乐再交给 C6。
    # 为什么并进 music 而不是单开一路输入：上面的混音链（voice 在场时走
    # mix_args 的 filter_complex、不在场时走 -af loudnorm）是两条互斥分支，
    # 再塞第三个输入就得同时改这两条 + 响度 + "缺输入"回落三处。并轨以后
    # C6 看到的仍是一条 music，判据一处不动。
    sfxj = {}
    if _flag(ctx, "codev_sfx", True) and music is not None:
        try:
            import codev_sfx as _sx
            try:
                _sgain = float(_cfg(ctx, "codev_sfx_gain", 1.0))
            except (TypeError, ValueError):
                _sgain = 1.0
            # 越界不拒，夹回 0–2：这是个"手感"旋钮，填错不该让整条片子交不出来。
            _sgain = max(0.0, min(2.0, _sgain))
            # P124：套子（中性/数据/文字）。auto 交给 codev_sfx 按镜型投票，
            # 投票结果与理由一并落进 sfx.json，页面和账上都能复核。
            _skit = str(_cfg(ctx, "codev_sfx_kit", "auto")).strip().lower() or "auto"
            sfxj = _sx.build(edit, out / "audio", gain=_sgain, kit=_skit)
            if sfxj.get("n"):
                _mx = _sx.mix_bed(music, out / "audio" / "sfx.wav",
                                  out / "audio" / "bed.wav", sfx_gain=1.0)
                sfxj.update(_mx)
                music = out / "audio" / "bed.wav"
            else:
                sfxj["note"] = sfxj.get("skipped") or "这张表没有可落音效的动作"
            publish.atomic_write_json(out / "audio" / "sfx.json", sfxj)
        except Exception as e:              # noqa: BLE001 - 音效是加分项，不该拖垮成片
            sfxj = {"error": str(e)[:160]}
            ctx.warnings.append("C6 音效: 叠轨失败（%s），本条按纯配乐出片" % str(e)[:120])
    # P119 C7：旁白。表里每一镜本来就写着"这一镜说什么"（title/sub、points、quote 原文），
    # 但成片一直只有一层和弦长音——过零率 0.0216，人声缺席，听感就是一片嗡。
    # 这里把表上的字念出来、按镜起点铺轨，再和底乐混。没字 / 合成失败就回落纯配乐，
    # 原因写进账（报告里那一行 audio 会照实说"只有配乐"，不冒充有人声）。
    voice = out / "audio" / "voice.wav"
    vj = {}
    voice_why = ""
    if _flag(ctx, "codev_voice", True):
        try:
            import codev_voice as _cv
            try:
                _vgap = int(float(_cfg(ctx, "codev_voice_gap_ms", _cv.GAP_MS_DEFAULT)))
            except (TypeError, ValueError):
                _vgap = _cv.GAP_MS_DEFAULT
            vj = _cv.build(edit, out / "audio",
                           voice=str(_cfg(ctx, "codev_voice_name", _cv.VOICE_DEFAULT)
                                     or _cv.VOICE_DEFAULT),
                           rate=str(_cfg(ctx, "codev_voice_rate", _cv.RATE_DEFAULT)
                                    or _cv.RATE_DEFAULT),
                           fit=_flag(ctx, "codev_voice_fit", True),
                           gap_ms=_vgap)
            publish.atomic_write_json(out / "audio" / "voice.json", vj)
            voice_why = vj.get("skipped") or ""
        except Exception as e:
            vj = {"error": str(e)[:200]}
            voice_why = "合成失败：%s" % str(e)[:120]
    else:
        voice_why = "codev_voice=0（关掉了）"
    has_voice = voice.is_file() and voice.stat().st_size > 44100
    if not has_voice:
        voice = None
    # P136：这次有没有"本来该有、结果没有"的旁白。两条不算：表里没字可念、
    # 人自己把 codev_voice 关了——那两种是"本来就不要人声"，不是掉了。
    _voice_lost = ""
    if not has_voice:
        _vwtxt = str(voice_why or "")
        if _vwtxt and ("没有可念的字" not in _vwtxt) and ("关掉了" not in _vwtxt):
            _voice_lost = _vwtxt[:160]
    # P114：响度目标，就在合成这一步钉。
    # 为什么在这儿而不是 C5：C5 的底乐按 **RMS −18 dBFS** 归一（它自己账上写的是
    # "近似 −16 LUFS，未做 BS.1770 门限"）。RMS 与真 LUFS 差的正是 K 加权与门限——
    # 安静段被门限剔掉以后读数会往上走，于是"RMS −18"落到真 LUFS 上是 −17.06，
    # 比声称的低 1 LU。这不是量错，是两把尺子。既然 C6 末尾已经用 probe_loudness
    # 按真 LUFS 量成片，那就让"改"和"量"共用同一个数：合成时 loudnorm 拉到目标，
    # 量的时候拿同一个目标算偏差。传 0 表示不做（老行为，静音占位也不受影响）。
    try:
        _lufs = float(_cfg(ctx, "codev_loud_target", -15.0))
    except (TypeError, ValueError):
        _lufs = -15.0
    if _lufs > -6.0:          # 0 / 正数 / 明显不合理的值都当"关掉"，不能拉成 0 LUFS
        _lufs = 0.0
    # P133：混音链在进长编码之前先自己空跑一遍。
    # 这一批的病根就是"一串拼错的 filter 要等整片编码完才炸"，而耳朵听到的是
    # "没声音 / 一直嗡嗡"。用两三个 anullsrc 假输入跑 0.2 秒，滤镜图合不合法当场知道
    # （0.3–1 秒的代价，换掉一次八九十秒白跑）。不合法就回落纯配乐——宁可交一条
    # 只有配乐的片子，也不要交一条"报错但看起来像成品"的空音轨。
    _mix_ok, _mix_msg = True, ""
    if voice is not None:
        try:
            import codev_voice as _cv0
            _fk, _fc = _cv0.mix_args(str(music) if music else None, str(voice),
                                     total, _lufs or None)
            _mix_ok, _mix_msg = _cv0.validate_mix(_fc, 3 if music is not None else 2)
        except Exception as e:                    # noqa: BLE001 - 验不了就不拦
            ctx.warnings.append("C6 混音链自检没跑成：%s" % str(e)[:120])
        if not _mix_ok:
            ctx.warnings.append("C6 旁白混音链不合法（%s），本条按纯配乐出片" % _mix_msg)
            voice_why = "混音链自检没过，已回落纯配乐：%s" % _mix_msg
            voice = None
            has_voice = False
            _voice_lost = voice_why
    args = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-framerate", str(int(edit["fps"])),
            "-i", str(frames / ("%05d." + ext))]
    if music is not None:
        # -stream_loop -1：配乐比成片短一点点（欠 1 帧级别）时不至于音轨先断
        args += ["-stream_loop", "-1", "-i", str(music)]
    if voice is not None:
        args += ["-i", str(voice)]
    if music is None and voice is None:
        args += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo"]
    args += ["-map", "0:v:0"]
    if voice is not None:
        import codev_voice as _cv
        # 有人声时不接 -af：混音已经写在 filter_complex 里，loudnorm 也挂在链尾，
        # 再叠一个 -af 会因为"已存在滤镜链"直接报错。
        args += list(_cv.mix_args(str(music) if music else None, str(voice), total,
                                  _lufs or None))
        args += ["-map", "[aout]"]
    else:
        args += ["-map", "1:a:0"]
    # P128：4K 档轻降噪。离线压测（docs/P128/volume.json）同一批放大帧：
    # crf20 直编 9.43 MB/120 帧，加 hqdn3d=1.5:1.5:3:3 后 1.70 MB（降 82%），
    # SSIM 0.9886 对 0.9898（差 0.0012，肉眼不可辨）；真渲段 1.33→0.80 MB 也不掉。
    # 吃码率的是"低清经 LANCZOS 放大上来的插值振铃"，那本来就不该有——
    # 所以这不是拿画质换体积，是把噪点去了。只对 4K 档开，1080 档少一个变量。
    # P129：给开关。实拍纹理素材（石材 / 布料 / 纸纹扫描）被抹平一点就不划算，
    # 那种片子把 `codev_denoise` 填 off；默认 light，账里写最终生效的那一档。
    _dn, _dn_mode = "", "na"
    try:
        if int(_scale_of(ctx) or 1) >= 2:
            _dn_mode = _denoise_of(ctx)
            if _dn_mode == "light":
                _dn = ",hqdn3d=1.5:1.5:3:3"
    except Exception:                       # noqa: BLE001 - 认不出档位就别动画面
        _dn, _dn_mode = "", "na"
    args += ["-t", "%.3f" % total,
             "-vf", "fps=%d,format=yuv420p%s" % (int(edit["fps"]), _dn)]
    if _lufs and voice is None:
        # 单遍 loudnorm：不做第一遍测量（那要多解码一次整条音轨）。TP −1.5 给 AAC
        # 编码留余量——这一条在 P112 扫的十条成片里已经验过，AAC 后真峰几乎不动。
        args += ["-af", "loudnorm=I=%.1f:TP=-1.5:LRA=11" % _lufs]
    args += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
             "-c:a", "aac", "-b:a", "160k", "-ar", "44100",
             "-movflags", "+faststart", str(mp4)]
    _sfx_tag = ""
    if sfxj.get("n"):
        _sfx_tag = " · 音效 %d 个（%.2fs 叠轨，%s套%s）" % (
            sfxj["n"], sfxj.get("sec") or 0,
            {"pad": "中性", "data": "数据", "soft": "文字"}.get(sfxj.get("kit") or "", "中性"),
            "，出口限幅" if sfxj.get("clipped") else "")
    _note = (("旁白 %d 句 + 配乐 %d 卡点" % (vj.get("n") or 0, mj.get("hits") or 0))
             if (has_voice and has_music) else
             (("旁白 %d 句（配乐缺席）" % (vj.get("n") or 0)) if has_voice else
              (("配乐 %d 次卡点 · RMS %s dBFS" % (mj.get("hits") or 0, mj.get("rms_db")))
               if has_music else "静音占位（codev_music=0 且没有旁白）")))
    ctx.run(name, args, timeout=1800, cwd=str(out),
            beat={"stage": "编码 %dx%d · %d 帧" % (edit["w"], edit["h"], fmeta.get("frames") or 0),
                  "note": _note + _sfx_tag})
    st = ctx.steps[-1] if ctx.steps else None

    # 不信 exit code：按"成片时长对不对"验。半成品必须删掉，别留在 final/ 冒充成品。
    dur = _probe_dur(mp4)
    ok = mp4.is_file() and dur >= total - 0.35
    if not ok:
        try:
            if mp4.is_file():
                mp4.unlink()
        except Exception:
            pass
        if st is not None and st.get("status") in ("ok", "warn"):
            st["status"] = "fail"
            st["stderr"] = "成片不完整：探到 %.2fs / 应为 %.2fs（已删半成品）" % (dur, total)
        ctx.errors.append("C6 合成: 成片不完整（%.2fs / 应 %.2fs）" % (dur, total))
        ctx.notify()
        return

    # P132：这条片自己的「上一版 vs 这一版」。算不出来就照实写为什么——
    # 不许把"没有旧片"糊成 1.0000，也不许把长片基线那趟的数借过来冒充自己的。
    _prev_ssim, _prev_why = None, ""
    _by_shot, _worst, _bs_td = [], None, {}
    if _prev.get("stashed"):
        _pm = final_dir / "prev" / mp4_name
        _prev_ssim = _ssim_of(mp4, _pm)
        if _prev_ssim is None:
            _prev_why = "ffmpeg 没报出 All: 数（两版尺寸/帧率对不上时也会这样）"
        else:
            # P133：整片那个数只说"掉了没有"。再按镜切段比一遍，回答"掉在哪一镜"。
            # P135：顺带把这一段用掉的时间记下来——"放开到全镜值不值"这个问题
            # 只能用真数回答，不然下次有人会凭手感把上限调回 6。
            try:
                _bs_bud = float(_cfg(ctx, "codev_ssim_budget_sec", SSIM_BUDGET_SEC_DEFAULT))
            except (TypeError, ValueError):
                _bs_bud = SSIM_BUDGET_SEC_DEFAULT
            _bs_td = _ssim_by_shot_timed(mp4, _pm, edit.get("shots") or [],
                                        budget_sec=_bs_bud)
            _by_shot = _bs_td.get("rows") or []
            _ok = [r for r in _by_shot if r.get("ssim") is not None]
            if _ok:
                _worst = min(_ok, key=lambda r: float(r["ssim"]))
            if _bs_td.get("degraded"):
                ctx.warnings.append("C6 逐镜比超预算：%s" % _bs_td.get("why"))
    else:
        _prev_why = _prev.get("why") or "没有上一版可留"

    cj = {}
    try:
        cj = json.loads((out / "contact.json").read_text(encoding="utf-8"))
    except Exception:
        cj = {}
    # 音轨这一行要能一眼看出"有没有人说话"。只写 music 的卡点数，会让人以为
    # 一条只有和弦的片子是"有配乐"的正常成品。
    if has_voice and has_music:
        _audio_desc = ("人声 %d 句 / %.2fs（超长截断 %d 处） + 配乐 %d 卡点 · RMS %s dBFS"
                       % (vj.get("n") or 0, vj.get("speech_sec") or 0,
                          vj.get("over_n") or 0, mj.get("hits") or 0, mj.get("rms_db")))
    elif has_voice:
        _audio_desc = ("人声 %d 句 / %.2fs（超长截断 %d 处） · 配乐缺席"
                       % (vj.get("n") or 0, vj.get("speech_sec") or 0, vj.get("over_n") or 0))
    elif has_music:
        _audio_desc = ("music（%d 次卡点 · RMS %s dBFS · 强度 %s · 近似 −16 LUFS 未做门限）"
                       % (mj.get("hits") or 0, mj.get("rms_db"),
                          mj.get("intensity") if mj.get("intensity") is not None else "—"))
    else:
        _audio_desc = "silence（codev_music=0 且没有旁白）"
    # P123：音效是"叠在配乐上"的一层，不是第四条音轨——账号里跟在后面写，
    # 免得有人把"有音效"读成"有独立音轨"。
    if sfxj.get("n"):
        _audio_desc += " ＋ 音效 %d 个（%s）" % (
            sfxj["n"], " / ".join("%s×%d" % (k, v) for k, v in sorted((sfxj.get("by_kind") or {}).items())))
    # P132：成本落一份到服务端账（logs/codev-cost.json），按"清晰度档|降噪档"分桶。
    # 页面表单的「比上次提交」原来只读浏览器 localStorage，换浏览器就丢——现在两份都读，
    # 服务端有同档记录就优先用它，没有才退回本机记忆。
    # P133：桶键再带「整片 / 试片」。1 秒试片与 15 秒整片挤在一个桶里，"比上次多几秒"
    # 就成了拿两种东西相减。`dur` 是探出来的真实成片时长，不是表上的 total。
    _cost_key = cost_bucket([edit["w"], edit["h"]], _dn_mode, dur)
    report = {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ok": True, "problems": [], "warnings": [],
        "info": {"lane": "codev", "shots": len(edit["shots"]),
                 "total_sec": total, "fps": edit["fps"],
                 "size": [edit["w"], edit["h"]],
                 "frames": fmeta.get("frames"),
                 "rendered": (fmeta.get("codev") or {}).get("static", {}).get("rendered"),
                 "copied": (fmeta.get("codev") or {}).get("static", {}).get("copied"),
                 "style": edit.get("style"),
                 # P128：4K 档编码时到底加没加降噪。体积是一个数，原因是另一个数——
                 # 只记体积的话，下次看见 81MB 又会以为是管线坏了。
                 # P129：`denoise_mode` 是"这一档选的是什么"（light / off），
                 # `denoise` 是"实际加进去的滤镜串"——1080 档两者分别是 off / None。
                 "denoise": (_dn.lstrip(",") or None),
                 "denoise_mode": _dn_mode,
                 # P91：试片要留两个数——这条多长、整段本来多长。
                 # 只写"3.0s"的话，日后看报告会以为表就值 3 秒。
                 "preview_sec": pv or None,
                 "preview_of": edit.get("preview_of"),
                 "final": mp4_name,
                 "audio": _audio_desc,
                 "voice": ({"n": vj.get("n"), "sec": vj.get("sec"),
                            "speech_sec": vj.get("speech_sec"),
                            "over_n": vj.get("over_n") or 0,
                            "trim_n": vj.get("trim_n") or 0,
                            "engine": vj.get("engine"), "name": vj.get("voice"),
                            "gen_ms": vj.get("gen_ms"),
                            "lines": [{"i": x.get("i"), "t0": x.get("t0"),
                                       "voice_sec": x.get("voice_sec"),
                                       "overrun_ms": x.get("overrun_ms"),
                                       "text": x.get("text")}
                                      for x in (vj.get("lines") or [])]}
                           if has_voice else None),
                 "voice_why": (None if has_voice else (voice_why or "没有可念的字")),
                 # P134：混音链自检的结论也进账。以前它只在 ctx.warnings 里留一句，
                 # 而警告是按时间排的、跟具体哪条片不绑定——列表行没法据此说
                 # "这条掉了旁白"。ok=False 时前端挂「纯配乐」胶囊，msg 进 title。
                 # P136：自检过了、旁白却没来，也是"纯配乐"的一种。P134 只把
                 # `ok=False` 当信号，于是"音色填错 / 引擎连不上 → 合成失败"这条路
                 # 在列表上一点痕迹都没有：片子看着正常，只是没人说话。
                 # 两件事分开记：`voice_lost` 只在"本该有人声却没成"时才非空。
                 "mix": {"ok": bool(_mix_ok), "msg": _mix_msg or "",
                         "voice_lost": _voice_lost},
                 "music": ({k: mj.get(k) for k in ("hits", "sec", "rms_db", "peak_db",
                                                   "bytes", "gen_ms", "root_hz", "seed",
                                                   "intensity", "hit_gain", "duck_db")}
                           if has_music else None),
                 "contact": ({"shots": cj.get("shots"), "cols": cj.get("cols"),
                              "rows": cj.get("rows"), "min_dist": cj.get("min_dist"),
                              "dupes": len(cj.get("dupes") or [])}
                             if cj else None)},
        "metrics": {"mp4_sec": round(dur, 3), "mp4_bytes": mp4.stat().st_size,
                    "final": mp4_name,
                    "cost_key": _cost_key,
                    # P132：这条片自己的上一版比对。stashed=False 时 why 说清为什么没得比；
                    # ssim=None 时 ssim_why 说清算没算成——两栏都不许留空冒充。
                    "prev": {"stashed": bool(_prev.get("stashed")),
                             "why": _prev.get("why") or "",
                             "bytes": _prev.get("bytes"),
                             "keep_sec": _prev.get("keep_sec"),
                             # P133：留档口径（off / 1h / manual）照实写。人填了 off 却还
                             # 在盘上看见一份对照片，那才是"设置了没生效"。
                             "keep_mode": _prev.get("keep_mode") or _pkm,
                             "ssim": _prev_ssim,
                             "ssim_why": _prev_why,
                             # P133：逐镜比。整片只说"掉了没有"，这一格说"掉在哪一镜"。
                             # 比不出来的镜 ssim 为 null，不拿整片那个数往下填。
                             "by_shot": _by_shot,
                             # P135：逐镜这一段用掉多少毫秒、比了几镜、全场几镜、
                             # 有没有因超预算提前停手。四格缺一，页面上那句话就说不全。
                             "by_shot_ms": _bs_td.get("ms"),
                             "by_shot_n": _bs_td.get("n"),
                             "by_shot_all": _bs_td.get("shots"),
                             "by_shot_degraded": bool(_bs_td.get("degraded")),
                             "by_shot_why": _bs_td.get("why") or "",
                             "worst": ({"i": _worst.get("i"), "ssim": _worst.get("ssim"),
                                        "t0": _worst.get("t0")} if _worst else None),
                             # P132 补：从别的任务目录复制过来的，得写清是哪条、什么时候，
                             # 这样"比的是同一条片子的上一次"和"比我自己的上一版"能分开看。
                             "from_job": _prev.get("from_job"),
                             "from_at": _prev.get("from_at"),
                             "same_run": _prev.get("same_run", True),
                             # P134：prev 这一格花掉多少盘。口径（留 30 天）说不了体积，
                             # 一份 4K 整片就是 6 MB 级——报出来，人才知道值不值。
                             "dir": (_prev.get("dir") or prev_dir_stat(final_dir)),
                             "trimmed": _prev.get("trimmed") or []}},
    }
    # P113：进度条是不是真的在动——C6 以前只验"时长对不对"，画面上没人管。
    # 代码生成支路的条不贴底、也不从第 0 列起（实测离底 53px、从第 92 列起），
    # 所以必须带 bar_zone 先定位再量；不定位的话结论是"底部没有进度条"（片子明明在动）。
    try:
        import check_talk
        _hm = check_talk.probe_hud_motion(mp4, total=dur, w=int(edit["w"]),
                                          h=int(edit["h"]), bar_zone=check_talk.HUD_ZONE_RATIO)
        _hp, _hw = check_talk.judge_hud(_hm)
        report["metrics"]["hud"] = {k: _hm.get(k) for k in
                                    ("verdict", "samples", "fps", "stride", "step_px",
                                     "width_first", "width_max", "width_last",
                                     "bar_full_px", "fill_pct", "rate_ratio",
                                     "max_jump_px", "max_jump_steps", "frozen",
                                     "frozen_pct", "frozen_cmp", "freeze_window",
                                     "frozen_max_pct", "frozen_thr_px",
                                     "quant_px", "back_steps", "params_line",
                                     "probe_widths", "bar_off", "bar_h", "bar_left",
                                     "bg", "hi", "thr", "contrast", "error", "sub_note")}
        # P114：面积法在这条片子上站不住时会自带一句"退回整数尺子"。它是尺子的说明，
        # 不是片子的毛病，所以只进 warnings，不进 problems。
        if _hm.get("sub_note"):
            _hw = list(_hw or []) + [_hm["sub_note"]]
        report["metrics"]["hud"]["problems"] = _hp
        report["metrics"]["hud"]["warnings"] = _hw
        report["problems"] += _hp
        report["warnings"] += _hw
        # 条判死（跳变/冻帧/没条）就是把"画面没在动"翻成未通过；旧片子不受影响——
        # 只有这一次跑到这里的产物才会带这个结论。
        report["ok"] = not report["problems"]
    except Exception as e:
        report["warnings"].append("进度条检测没跑成：%s" % e)
    # P113：响度也进 C6。以前只有口播支路量响度，代码生成的片子有配乐却没人量——
    # 一条 −20 LUFS 的片子照样算合格，直到人拿手机放出来才发现听不见。
    # 静音占位（anullsrc）时 loudnorm 报 -inf，probe_loudness 会落 None，不误报。
    try:
        import check_talk as _ct2
        _ld = _ct2.probe_loudness(mp4, target=(_lufs or -14.0), lo=-16.0, hi=-12.0)
        # P114：量完不对就当场回正。loudnorm 单遍是"边看边调"，实测会留 0.5–1 LU 的偏差
        # （这条拉到 I=−15 量出来是 −15.67，离合格下限只剩 0.33）。既然只差一个小数，
        # 就不重编码画面：`-c:v copy` + 一条 `volume` 增益，几秒钟的事，画质一分不掉。
        # 上限两道：不允许把真峰顶过 −1.5 dBTP，也不允许一次补超过 4 dB（差这么多说明
        # 素材本身有问题，硬拉只会把底噪一起抬起来，留给人看）。
        if _lufs and _ld.get("lufs") is not None:
            _now = float(_ld["lufs"])
            _tp0 = _ld.get("tp")
            _delta = _lufs - _now
            _dir = "up"
            if _delta >= 0:
                # 偏轻：往上补。两道闸：不许把真峰顶过 −1.5 dBTP，也不许一次补超过 4 dB
                # （差这么多说明素材本身有问题，硬拉只会把底噪一起抬起来，留给人看）。
                if isinstance(_tp0, (int, float)):
                    _delta = min(_delta, -1.5 - float(_tp0))
                _delta = min(_delta, 4.0)
            else:
                # P115：偏高就对称地压回来。以前这条路只补不压，超上限的片子只能报
                # 「偏响」交给人——可差 1–2 LU 明明能自己按回去。
                # 压的时候峰只会更低，不用再夹 TP；但一次最多压 3 dB：
                # 压得更狠说明素材录得太满，那是前面几步的事，不该在这一步硬按，
                # 否则底噪和房间感会一起翻上来。
                _dir = "down"
                _delta = max(_delta, -3.0)
            if abs(_delta) >= 0.3:
                _tmp = mp4.with_name(mp4.stem + ".fix" + mp4.suffix)
                _a2 = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                       "-i", str(mp4), "-map", "0:v:0", "-map", "0:a:0?",
                       "-c:v", "copy", "-af", "volume=%.2fdB" % _delta,
                       "-c:a", "aac", "-b:a", "160k", "-ar", "44100",
                       "-movflags", "+faststart", str(_tmp)]
                try:
                    ctx.run("C6 响度" + ("回正" if _dir == "up" else "回压"),
                            _a2, timeout=600, cwd=str(out))
                    if _tmp.is_file() and _tmp.stat().st_size > 10_000:
                        # 同目录 os.replace 是原子的；别先 unlink 再 replace（P96 踩过）
                        _tmp.replace(mp4)
                        _ld2 = _ct2.probe_loudness(mp4, target=_lufs,
                                                   lo=-16.0, hi=-12.0)
                        if _ld2 and _ld2.get("lufs") is not None:
                            _ld2["gain_db"] = round(_delta, 2)
                            _ld2["before"] = {"lufs": _now, "tp": _tp0}
                            _ld = _ld2
                            _fixd = {"gain_db": round(_delta, 2),
                                     "before_lufs": _now, "dir": _dir}
                            if _dir == "down":
                                _fixd["press_db"] = round(-_delta, 2)
                            report["metrics"]["loud_fix"] = _fixd
                    else:
                        report["warnings"].append(
                            "响度%s没产出可用文件（%.1f LU 偏差留着）"
                            % ("回正" if _dir == "up" else "回压", _delta))
                except Exception as e:
                    report["warnings"].append(
                        "响度%s失败：%s" % ("回正" if _dir == "up" else "回压",
                                           str(e)[:120]))
        if _ld:
            report["metrics"]["loud"] = _ld
            # 真峰单独一条：区间内的"响度合适"不代表没削波，平台二次压缩还会再顶一次。
            _tp = _ld.get("tp")
            if isinstance(_tp, (int, float)) and _tp > -1.0:
                report["warnings"].append(
                    "真峰 %.2f dBTP，超过 −1.0：上传平台二次压缩后容易削波，"
                    "配乐可以再降 1 dB" % _tp)
            if _ld.get("verdict") in ("quiet", "loud") and _ld.get("hint"):
                report["warnings"].append(_ld["hint"])
            report["ok"] = not report["problems"]
    except Exception as e:
        report["warnings"].append("响度没量成：%s" % e)
    # P159：成片体检——黑帧 / 静音段 / 音画时长差 / 低频长音。
    # 上面那一段响度只回答「够不够响」；这三件事回答「有没有画面、有没有声、
    # 声音是不是一直在嗡」。最后一条是用户原话报过的（「一直嗡嗡的」），
    # 判据是过零率而不是响度：一段和弦长音 RMS 够、起伏为零，只看响度永远合格。
    try:
        import mediacheck as _mc
        # P161：门限按片型取。试片（只渲前几秒）走 short 档——全片十来秒，
        # 用整片那把尺量它，静音 3 秒就等于占了三分之一，会天天报红。
        _mprof = "short" if edit.get("preview_sec") else "codev"
        _md = _mc.probe(mp4, with_hum=True)
        # P160：单镜过短从表上判（这一趟真渲的那张表），不是从帧数推
        try:
            _md["shots"] = _mc.probe_shots(edit.get("shots"), profile=_mprof)
        except Exception:
            pass
        _mcfg = _mc.load_cfg(profile=_mprof)
        _mv = _mc.judge(_md, want_voice=bool(has_voice), cfg=_mcfg, profile=_mprof)
        report["metrics"]["media"] = _md
        # 体检单开一份账（final_checks.json），可被"重新体检"单独刷新
        _mc.write_record(out, _md, _mv, _mcfg, profile=_mprof)
        for _x in _mv["problems"]:
            if _x not in report["problems"]:
                report["problems"].append(_x)
        for _x in _mv["warnings"]:
            if _x not in report["warnings"]:
                report["warnings"].append(_x)
        report["ok"] = not report["problems"]
    except Exception as e:          # noqa: BLE001 - 体检是收尾项，不该让出好的片报错
        report["warnings"].append("成片体检没跑成：%s" % str(e)[:120])
    publish.atomic_write_json(out / "codev_report.json", report)
    # P132：出片成功才记成本——失败的那趟没有"这一档多少秒"可言，记进去只会把
    # 平均值拉歪。写失败吞掉：记账不该让出好的片报错。
    try:
        _cr = cost_append(_cost_key, dur, mp4.stat().st_size / 1048576.0,
                          job=getattr(ctx, "job_id", "") or "",
                          # P136：逐镜比那一段的用时一起记，下一批的"建议值"就从这里取。
                          bs={"ms": _bs_td.get("ms"), "n": _bs_td.get("n"),
                              "all": _bs_td.get("shots")})
        # P137：没工作号的出片（离线 / 试片 / 测试跑）账被分到另一本去了。
        # 这件事必须说出来——不说，人下次看"这一档一般多少"变准了也不知道为什么，
        # 反过来某天发现"我刚出片怎么账里没这条"也会以为记账坏了。
        if isinstance(_cr, dict) and _cr.get("anon"):
            report["warnings"].append(
                "这一趟没有工作号（离线 / 试片 / 测试跑）：成本记进 logs/%s，"
                "没算进「这一档一般多少」" % (_cr.get("to") or "codev-cost-test.json"))
            publish.atomic_write_json(out / "codev_report.json", report)
    except Exception:
        pass
    # P116：这一趟跑完就把自己记进警告账，不再靠人记得去跑一遍脚本。
    # 失败一律吞掉——记账是收尾动作，不能因为它写不进去就让出好的片报错。
    try:
        import warn_history
        warn_history.append(None, out / "codev_report.json")
    except Exception:
        pass
    # P103：顺手落一份 CODEV.md 分层索引（卡片 / 概览 / 时间线 / 每镜）。
    # 失败不影响出片——索引是给人看的，片子才是产物。
    try:
        import codev_md
        # P113：附表行数按这条任务的配置设一次，再拼附表。不设的话附表永远按默认 6 行，
        # 表单里填的 10 就成了"填了没生效"——那正是 P89 在 codev_style 上踩过的坑。
        try:
            codev_md.set_sheet_rows(_cfg(ctx, "codev_sheet_rows", 6))
        except Exception:
            pass
        _body, _card = codev_md.build(out, edit)
        _p = out / "CODEV.md"
        _tmp = out / "CODEV.md.part"
        _tmp.write_text(_body, encoding="utf-8")
        _tmp.replace(_p)
        publish.atomic_write_json(out / "codev_md.json", {"card": _card, "file": "CODEV.md",
                                                          "bytes": len(_body.encode("utf-8"))})
    except Exception as e:
        ctx.warnings.append("C6 索引没生成：%s" % e)
    if st is not None and st.get("status") == "ok":
        st["stdout"] = ("%s（%.1f MB / %.2fs / %d 帧 / %s）%s"
                        % (mp4_name, mp4.stat().st_size / 1048576.0, dur,
                           fmeta.get("frames") or 0,
                           ("配乐 %d 卡点" % (mj.get("hits") or 0)) if has_music else "静音占位",
                           (" · 试片（整段 %.2fs）" % (edit.get("preview_of") or 0)) if pv else ""))
    ctx.notify()


CODEV_PIPELINE = [
    Step("C1 剪辑表", _c1_edit),
    Step("C2 场景", _c2_scene),
    # P93：门往前挪一层——先采样（每镜 1 帧）拼表，人点头了才渲整段。
    # 门没开时这两步都是空转，顺序上等价于 P92 的 C1→C2→C4→C3→C5→C6。
    Step("C3s 采样表", _c3s_sample),
    Step("C3b 确认门", _c3b_gate),
    Step("C4 逐帧", _c4_frames),
    Step("C3 接触表", _c3_contact),
    Step("C5 配乐", _c5_music),
    Step("C6 合成质检", _c6_final),
]


def checks_codev(steps, output_path, include_delivery=False):
    """交付自检（复用 drama/talk 的那套形状：只补一行，不重复失败原因）。"""
    out = Path(output_path)
    if any(s.get("status") in ("cancelled", "timeout") for s in (steps or [])):
        steps.append({"name": "交付自检(代码视频)", "status": "skip",
                      "stderr": "任务已取消，不判交付完整度"})
        return
    if any(s.get("status") == "fail" for s in (steps or [])):
        # 上游已经失败：再报"缺成片"是复读，不提供任何信息
        return
    rep = None
    try:
        rep = json.loads((out / "codev_report.json").read_text(encoding="utf-8"))
    except Exception:
        rep = None
    if not rep:
        steps.append({"name": "交付自检(代码视频)", "status": "warn",
                      "stderr": "缺 codev_report.json（C6 没跑完）"})
        return
    info = rep.get("info") or {}
    # P91：试片的成片叫 preview.mp4，整段叫 E01.mp4。报告里记的只是**文件名**，
    # 落盘位置永远在 final/ 下——自检要把这两段拼起来找，否则每条试片都会挂
    # 一条"缺产物：preview.mp4"（盘上有，找的地方不对）。
    fin = "final/" + (info.get("final") or "E01.mp4")
    pv = float(info.get("preview_sec") or 0)
    need = ["edit.json", "frames/frames.json", fin]
    miss = [p for p in need if not (out / p).is_file()]
    if miss:
        steps.append({"name": "交付自检(代码视频)", "status": "warn",
                      "stderr": "缺产物：%s" % "、".join(miss)})
        return
    # 只报"该有却没有"的：报告里写了 music 账却找不到 wav，或写了接触表却找不到图。
    # 不开这两个门（codev_music=0 / codev_contact=0）时报告里是 null，不会误报。
    lost = []
    if info.get("music") and not (out / "audio" / "music.wav").is_file():
        lost.append("audio/music.wav")
    if info.get("contact") and not (out / "contact.jpg").is_file():
        lost.append("contact.jpg")
    if lost:
        steps.append({"name": "交付自检(代码视频)", "status": "warn",
                      "stderr": "账上有、盘上没有：%s" % "、".join(lost)})
        return
    extra = "，含接触表与配乐" if (info.get("contact") and info.get("music")) else ""
    if pv:
        extra += "，这是 %.2fs 试片（整段 %.2fs，还没渲）" % (pv, float(info.get("preview_of") or 0))
    steps.append({"name": "交付自检(代码视频)", "status": "ok",
                  "stdout": "edit.json + 帧序列 + %s 齐全（%d 镜 / %.2fs）%s"
                            % (fin, info.get("shots") or 0, info.get("total_sec") or 0, extra)})


