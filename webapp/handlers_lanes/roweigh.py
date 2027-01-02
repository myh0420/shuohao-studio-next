"""handlers_lanes/roweigh.py — 行列权重样本 / 引擎探针（P191 从 handlers_lanes.py 拆出）。

来源：webapp/handlers_lanes.py 原 L2461–L2791，逐字搬运。唯一改动是把 server 侧的裸名
（jobs / jobs_lock / PROJECT_ROOT / load_config / _json_safe / publish / _jr / _detaicache）
写成 `_deps.xxx`——测试打桩只有 deps 一处落点，拆包不会出现「各持一份副本」。
`tests/_src.py` 的 src_norm() 会把 `_deps.` 前缀剥掉再比，所以按原字面写的静态断言照旧成立。

⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，读切前快照；重跑会覆盖此后新增的业务。
"""

from pathlib import Path
import json
import time
from .costbook import ROWEIGHT_KEEP, _AT_FMT


def _roweight_path():
    return Path(__file__).resolve().parents[2] / "logs" / "roweight.json"


def roweight_doc(lane="", path=None):
    """某一路的骨架该多高：最近几次采样的众数与次众数。

    `mode` 是第一档、`second` 是第二档（与 mode 差 ≥8px 的才认，免得 89/91 这种
    量测抖动被当成两档）；`rows` 是最近一次采样的行数，页面按它决定交替几次。
    """
    p = Path(path) if path else _roweight_path()
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        d = None
    lanes = (d or {}).get("lanes") if isinstance(d, dict) else None
    if not isinstance(lanes, dict) or not lanes:
        return {"has": False, "lane": str(lane or ""), "lanes": [], "mode": 0,
                "second": 0, "rows": 0, "at": "", "first_at": "", "all_n": 0,
                "hist": {},
                "samples": 0, "heights": [], "brief": []}
    out = {"has": True, "lanes": sorted(lanes.keys())}
    b = lanes.get(str(lane or ""))
    if not isinstance(b, dict):
        out.update({"lane": str(lane or ""), "mode": 0, "second": 0, "rows": 0,
                    "at": "", "first_at": "", "all_n": 0, "hist": {}, "samples": 0,
                    "heights": [], "brief": []})
        return out
    samples = [s for s in (b.get("samples") or []) if isinstance(s, dict)]
    # 众数/次众数只看**最近一次**采样：这一路"现在多高"要跟得上最近一次画出来的样子。
    # 把 6 次采样合并算众数的话，账会越攒越旧——今天行变高了，骨架还是按上周的高度铺。
    # `hist` 仍给全部采样的合并直方图（那是"这一路一共有几种高度"，只作参考）。
    hist = {}
    for s in samples:
        for h in (s.get("heights") or []):
            try:
                hv = int(round(float(h)))
            except Exception:                    # noqa: BLE001
                continue
            if hv <= 0:
                continue
            hist[str(hv)] = hist.get(str(hv), 0) + 1
    last = samples[-1] if samples else {}
    now = {}
    hs_last = []
    for h in (last.get("heights") or []):
        try:
            hv = int(round(float(h)))
        except Exception:                        # noqa: BLE001
            continue
        if hv > 0:
            now[str(hv)] = now.get(str(hv), 0) + 1
            hs_last.append(hv)
    rows = sum(now.values())
    order = sorted(now.items(), key=lambda kv: (-kv[1], int(kv[0])))
    mode = int(order[0][0]) if order else 0
    second = 0
    for k, _n in order[1:]:
        if abs(int(k) - mode) >= 8:
            second = int(k)
            break
    out.update({"lane": str(lane or ""), "mode": mode, "second": second,
                "rows": rows, "at": str(b.get("at") or ""),
                # P145：摊开那一层只列最近 6 次，但这一路一共量过几次、最早那次是什么时候
                # 必须一起给——否则人看着六行会以为"这一路只量过六回"。
                # `samples` 是账里还留着几条明细，`n_all` 是累计量过几次（只增不减）；
                # 老账没有 n_all 这个字段，就退成"明细条数"，不编一个更大的数。
                "first_at": (str(b.get("first_at") or "")
                             or (str((samples[0] or {}).get("at") or "") if samples else "")),
                "all_n": int(b.get("n_all") or 0) or len(samples),
                "hist": hist,
                "samples": len(samples), "heights": hs_last,
                "brief": _roweight_brief(samples)})
    return out


def _roweight_brief(samples, keep=6):
    """P144：骨架那句点开要看的"这一路是怎么量出来的"。

    只给最近 keep 次的摘要（时刻 + 行数 + 这次的两档是谁），不给原始行高——
    原始行高一次就是二三十个数，六次铺下来人能读的只有前三行。
    两档按同一条口径算（众数 / 差 ≥8px 的次众数），与 `mode` / `second` 同源。
    """
    rows = []
    for s in list(samples or [])[-max(1, int(keep)):]:
        if not isinstance(s, dict):
            continue
        cnt = {}
        for h in (s.get("heights") or []):
            try:
                hv = int(round(float(h)))
            except Exception:                    # noqa: BLE001
                continue
            if hv > 0:
                cnt[str(hv)] = cnt.get(str(hv), 0) + 1
        order = sorted(cnt.items(), key=lambda kv: (-kv[1], int(kv[0])))
        top = int(order[0][0]) if order else 0
        second = 0
        for k, _n in order[1:]:
            if abs(int(k) - top) >= 8:
                second = int(k)
                break
        n1 = cnt.get(str(top), 0) if top else 0
        n2 = cnt.get(str(second), 0) if second else 0
        rows.append({"at": str(s.get("at") or ""), "rows": sum(cnt.values()),
                     "mode": top, "second": second, "n_mode": n1, "n_second": n2,
                     "heights": len(s.get("heights") or [])})
    return rows


def roweight_record(lane, heights, path=None, keep=ROWEIGHT_KEEP):
    """记一次采样。页面画完列表顺手上报，只留最近 keep 次。写不进去也不抛。"""
    ln = str(lane or "").strip().lower()
    hs = []
    for h in (heights or []):
        try:
            hv = int(round(float(h)))
        except Exception:                        # noqa: BLE001
            continue
        if hv > 0:
            hs.append(hv)
    if not ln or not hs:
        return {"ok": False, "why": "没有支路或没有行高"}
    p = Path(path) if path else _roweight_path()
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        d = {"v": 1, "lanes": {}}
    if not isinstance(d, dict):
        d = {"v": 1, "lanes": {}}
    lanes = d.get("lanes")
    if not isinstance(lanes, dict):
        lanes = d["lanes"] = {}
    slot = lanes.get(ln)
    if not isinstance(slot, dict):
        slot = lanes[ln] = {"samples": []}
    samples = [s for s in (slot.get("samples") or []) if isinstance(s, dict)]
    # P145：`samples` 只留最近 keep 次，所以"这一路一共量过几次"这个数在账里
    # 是会被裁没的——摊开层列六行，人会以为总共就量过六回。这里单记一个只增
    # 不减的累计数 `n_all` 与"第一次量"的时刻 `first_at`：裁的是明细，不是次数。
    _now = time.strftime("%Y-%m-%d %H:%M:%S")
    slot["n_all"] = int(slot.get("n_all") or 0) + 1
    if not slot.get("first_at"):
        slot["first_at"] = _now
    samples.append({"at": _now, "heights": hs[:200]})
    slot["samples"] = samples[-max(1, int(keep)):]
    slot["at"] = _now
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:                            # noqa: BLE001
        return {"ok": False, "why": "账写不进去"}
    doc = roweight_doc(lane=ln, path=path)
    # P143：回执带上采样时刻。页面把它写在骨架上方（"这一列按 12-29 10:12 那次实测"），
    # 不然人不知道按的是刚才那一屏，还是上周的旧账。
    return {"ok": True, "lane": ln, "mode": doc.get("mode"),
            "second": doc.get("second"), "rows": doc.get("rows"),
            "samples": doc.get("samples"), "at": doc.get("at") or "",
            "heights": doc.get("heights") or []}


def _probe_log_path():
    return Path(__file__).resolve().parents[2] / "logs" / "voice-probe.json"

def _probe_note(rec, path=None, keep=50):
    """P139：把一次探活结果记进账（最多留最近 50 条）。写不进去也不吭声。

    为什么值得记：这台机器对语音引擎是"时通时不通"——同一个按钮，早上失败、
    下午成功，只在回执里说一句"再点一次"，攒不出任何规律。记下来才能回答
    "是不是每次隔一会儿就好"、"是不是某个时段全断"。
    只记时刻、通不通、断在哪一段、多久、一行为什么——不记音色、不记片子。
    """
    p = Path(path) if path else _probe_log_path()
    rec = rec if isinstance(rec, dict) else {}
    row = {"at": time.strftime(_AT_FMT), "ok": bool(rec.get("ok")),
           "stage": str(rec.get("stage") or ""), "ms": rec.get("ms"),
           "why": str(rec.get("why") or "")[:80]}
    try:
        hist = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(hist, list):
            hist = []
    except Exception:
        hist = []
    hist.append(row)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(hist[-max(1, int(keep)):], ensure_ascii=False, indent=1),
                     encoding="utf-8")
    except Exception:
        return {}
    return row


def _probe_verdict(rows):
    """P140：这台机器对语音引擎"到底怎么个不通法"——一句话结论 + 下一步。

    为什么不能只报次数：P139 那句"最近 3 次探活里 3 次不通（tls 段 3 次）"已经
    把段位说出来了，但段位是黑话。`tls` 段不通和 `tcp` 段不通是两件完全不同的事：
    前者是"机器在、中间那一层把加密握手掐了"，改音色、改参数都没用；后者是
    "本机根本没连上"，先看网络或代理。人看到"3 次不通"只会以为是音色填错了。
    """
    if not rows:
        return {"verdict": "", "advice": "", "tone": "none", "streak": 0,
                "streak_stage": "", "last_ok_at": ""}
    last = rows[-1]
    last_ok_at = ""
    for r in reversed(rows):
        if r.get("ok"):
            last_ok_at = str(r.get("at") or "")
            break
    if last.get("ok"):
        return {"verdict": "刚探过是通的（%s 段 %s 毫秒）"
                           % (str(last.get("stage") or "tls"), int(last.get("ms") or 0)),
                "advice": "现在能合成。同一趟再失败就先看音色，别先怀疑网络",
                "tone": "ok", "streak": 0, "streak_stage": "", "last_ok_at": last_ok_at}
    streak, stg = 0, set()
    for r in reversed(rows):
        if r.get("ok"):
            break
        streak += 1
        stg.add(str(r.get("stage") or "?"))
    stg_txt = " / ".join(sorted(stg))
    if stg == {"tls"}:
        v = ("连得上那台机器，加密这一步被掐了（最近 %d 次都断在 tls 段）" % streak)
        a = ("这不是音色填错：等一会儿再探一次；不通的那段时间提交会直接失败，"
             "别反复点——每点一次都要先把段缓存搬走再搬回来")
        tone = "bad" if streak >= 2 else "warn"
    elif stg <= {"tcp"}:
        v = "本机连不上那台机器（最近 %d 次都断在 tcp 段）" % streak
        a = ("先看本机网络或代理——TCP 都没连上，改音色、改参数都没用。"
             "局域网能上网但这条路不通时，多半是代理没覆盖那个域名")
        tone = "bad"
    else:
        v = "时通时不通：最近 %d 次断了，断在 %s 段" % (streak, stg_txt)
        a = ("隔一会儿再试一次；连着两次不通就先别提交，等它自己恢复比反复试快")
        tone = "warn"
    return {"verdict": v, "advice": a, "tone": tone, "streak": streak,
            "streak_stage": stg_txt, "last_ok_at": last_ok_at}


def voice_probe_doc(limit=50, path=None):
    """探活账的读法：总次数、通几次、断在哪一段最多、最近一次。

    `ok_n / bad_n` 是"这台机器有多不稳"，`last` 是"刚才那次怎么样"。
    一句话能说清的话就别让人去翻 JSON。

    P140：再加 `verdict / advice / tone`（`_probe_verdict`）——次数只说了"多不稳"，
    没说"这是哪种不通、我该做什么"。这两个字段就是那句话。
    """
    p = Path(path) if path else _probe_log_path()
    try:
        hist = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        hist = None
    if not isinstance(hist, list) or not hist:
        return {"has": False, "n": 0, "ok_n": 0, "bad_n": 0, "last": None,
                "stages": {}, "recent": [], "file": p.name,
                "verdict": "", "advice": "", "tone": "none", "streak": 0,
                "streak_stage": "", "last_ok_at": ""}
    rows = [r for r in hist if isinstance(r, dict)]
    ok_n = sum(1 for r in rows if r.get("ok"))
    stages = {}
    for r in rows:
        if r.get("ok"):
            continue
        st = str(r.get("stage") or "?")
        stages[st] = stages.get(st, 0) + 1
    v = _probe_verdict(rows)
    out = {"has": True, "n": len(rows), "ok_n": ok_n, "bad_n": len(rows) - ok_n,
           "last": rows[-1], "stages": stages,
           "recent": rows[-max(1, int(limit)):], "file": p.name}
    out.update(v)
    return out


# P138：语音引擎那台机器的门牌。合成之前先敲一下——不是"多此一举"：
# 真机上这个域名连不上的时候，重混会先把段缓存搬走、再失败、再搬回来，
# 中间二十秒里页面只写一句"正在重合成"，人以为卡住了。先敲三秒，不通就当场说清。
VOICE_ENGINE_HOST = "speech.platform.bing.com"
VOICE_ENGINE_PORT = 443


def voice_engine_probe(timeout=3.0, host=None, port=None, note=None):
    """探一下语音引擎的门。返 `{"ok","stage","ms","why","host","port"}`，从不抛。

    为什么探到 TLS 为止、而不是连上 443 就算通：本机的故障正是"TCP 很痛快地连上了、
    TLS 被中间那一层掐掉"（真机回执：`Cannot connect to host … ssl:<SSLContext> [指定的
    网络名不再可用。]`）。只测 TCP 会得出"引擎好好的"，然后照旧搬走段缓存、跑二十秒、
    失败、再搬回来——那正是要避免的那二十秒。
    """
    import socket
    import ssl
    h = str(host or VOICE_ENGINE_HOST)
    pt = int(port or VOICE_ENGINE_PORT)
    # P139：探一次就记一笔（`logs/voice-probe.json`，最近 50 条）。
    # 默认只对"真目标"记账——单测会拿本机端口来探，那些不该进真账（P137 的教训）。
    _note = (host is None) if note is None else bool(note)

    def _ret(rec):
        if _note:
            try:
                _probe_note(rec)
            except Exception:
                pass
        return rec

    t0 = time.time()
    raw = None
    try:
        raw = socket.create_connection((h, pt), timeout=float(timeout))
    except Exception as e:                       # noqa: BLE001
        return _ret({"ok": False, "stage": "tcp", "ms": int((time.time() - t0) * 1000),
                     "why": str(e)[:120], "host": h, "port": pt})
    try:
        ctx = ssl.create_default_context()
        s = ctx.wrap_socket(raw, server_hostname=h)
        try:
            s.close()
        except Exception:
            pass
    except Exception as e:                       # noqa: BLE001
        try:
            raw.close()
        except Exception:
            pass
        return _ret({"ok": False, "stage": "tls", "ms": int((time.time() - t0) * 1000),
                     "why": str(e)[:120], "host": h, "port": pt})
    return _ret({"ok": True, "stage": "tls", "ms": int((time.time() - t0) * 1000),
                 "why": "", "host": h, "port": pt})


