#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跨进程的上游故障流水账（append-only JSONL）。

为什么需要它：
  P68/P70 的熔断器都在**进程内**记账。③ 出图的闸跑在主进程，看得见；但 ⑨ 视频
  「一段一个子进程」、④b 出图也在子进程里，它们在里面撞了多少次、有没有停手，
  父进程一无所知 —— 父进程只看到一个退出码。P71 的健康表因此只能反映一半。

做法（照 usage_ledger 的先例，那个也是跨进程 append-only）：
  1) 父进程把 <run>/.circuit.jsonl 的路径经 env SHUOHAO_CIRCUIT_JOURNAL 注入；
  2) 子进程每撞一次同因失败、每开一次闸、每被拦一次，追加一行 JSON；
  3) 父进程渲染健康表时读这个文件，把子进程的记录并成额外的行。

只用标准库；任何一步失败都是 no-op —— 记账绝不能把出图/出视频搞挂。
本模块同时负责"读"与"合并"，避免读写两侧各写一套 schema 然后漂移。

行格式（字段少是刻意的：这份文件随 run 落盘，也可能被贴出去）：
  {"ts": "2026-12-23 16:00:00", "pid": 1234, "scope": "⑨视频",
   "fp": "HTTP 503 · api.agnes.ai", "host": "api.agnes.ai",
   "count": 1, "skipped": 0, "opened": false, "note": ""}
不写路径、不写 key、不写请求体。
"""
import json
import os
import socket
import time
from pathlib import Path

ENV_PATH = "SHUOHAO_CIRCUIT_JOURNAL"
# 与 usage 台账同目录的约定名：父进程没显式注入时，从 SHUOHAO_USAGE_STATE 推
FILE_NAME = ".circuit.jsonl"
_USAGE_ENV = "SHUOHAO_USAGE_STATE"

# 写太多次会把这文件撑大：单个 run 超过这个行数就停写（熔断已经够了，账不用无限记）
MAX_LINES = 2000

# 跨 run 的开闸记忆（P74）：流水账随 run 落盘，一次 run 结束就没人看了；但"某个上游
# 五分钟前刚被撞开"这件事对下一次 run 同样成立，重跑时不该再白撞三次。
ENV_MEMORY = "SHUOHAO_UPSTREAM_MEMORY"
MEMORY_NAME = "upstream_state.json"
MEMORY_TTL = 6 * 3600.0     # 默认记 6 小时：够覆盖"当天反复重跑"，又不会把隔夜的旧账当现状


def path_for(state_path=None):
    """流水账路径：显式参数 > env > 从 usage 台账同目录推 > 空（=不记账）。"""
    if state_path:
        return Path(state_path)
    p = os.environ.get(ENV_PATH) or ""
    if p:
        return Path(p)
    u = os.environ.get(_USAGE_ENV) or ""
    if u:
        return Path(u).parent / FILE_NAME
    return None


def _tail_line(p, back=8192):
    """读文件尾部，返回最后一个非空行（debug 用；判定走 `_tail_has`）。"""
    try:
        size = p.stat().st_size
        with p.open("rb") as f:
            f.seek(max(0, size - back))
            tail = f.read().decode("utf-8", "replace")
        lines = [x for x in tail.splitlines() if x.strip()]
        return lines[-1] if lines else ""
    except Exception:
        return ""


def _line_is_mine(line, rec):
    """那行是不是我刚写的那条：pid + ts + fp 三项对上就算（够区分并发写）。"""
    try:
        got = json.loads(line)
    except Exception:
        return False
    return (int(got.get("pid") or 0) == int(rec.get("pid") or 0)
            and str(got.get("ts") or "") == str(rec.get("ts") or "")
            and str(got.get("fp") or "") == str(rec.get("fp") or "")
            and str(got.get("scope") or "") == str(rec.get("scope") or ""))


def _tail_has(p, rec, back=16384):
    """尾部窗口里有没有我这条。**只看最后一行会误判**：并发时我刚写完，另一个进程立刻
    又追加一行，最后一行就不是我的了 —— 那样会白白重写一遍，把次数算多。所以要扫整窗。"""
    try:
        size = p.stat().st_size
        with p.open("rb") as f:
            f.seek(max(0, size - back))
            tail = f.read().decode("utf-8", "replace")
        return any(_line_is_mine(x, rec) for x in tail.splitlines() if x.strip())
    except Exception:
        return False


def _append_line(p, line):
    """往 p 追加一行，**带跨进程互斥**。返回 True/False，绝不抛。

    为什么不能直接 `open(p, "a").write(...)`：Windows 的 CRT 把 `O_APPEND` 实现成
    "先 seek 到末尾、再写"，两个进程同时 seek 到同一个末尾再各自写，后写的会把先写的
    整行盖掉 —— 实测 6 进程 × 3 条并发时，10 轮里有 2–5 轮少行，而文件里**没有一行是
    残缺的**（少的是整行），这正是"覆盖"而不是"交错"。所以这里用字节锁把追加串行化：
    锁 0 号字节 → 追加 → 解锁。进程崩了锁随句柄释放，不会留下死锁。
    """
    try:
        fd = os.open(str(p), os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_BINARY", 0))
    except Exception:
        return False
    locked = False
    try:
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX)
            locked = True
        except Exception:
            locked = False          # 锁拿不到就退回裸追加：宁可偶尔重复，不能整行不写
        data = line.encode("utf-8")
        off = 0
        while off < len(data):
            off += os.write(fd, data[off:])
        return True
    except Exception:
        return False
    finally:
        try:
            if locked:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except Exception:
            pass
        try:
            os.close(fd)
        except Exception:
            pass


def note(scope, fp="", host="", count=1, skipped=0, opened=False, note="", path=None, ts=None,
         verify=True):
    """追加一行。返回 True 表示写进去了；路径不存在/写失败一律 False（绝不抛）。

    P74：两件事一起改。
    1) 追加前先拿字节锁（见 `_append_line`）——Windows 的 O_APPEND 不是原子追加，
       并发时整行会被覆盖掉，这是 P73 回归里"跨进程 6 条少 1 条"的真正原因；
    2) 写完读回校验（扫尾部整窗，不只看最后一行）。锁没拿到时的裸追加仍可能丢，
       读回兜住它：宁可重复，不许静默丢 —— 丢一行会让闸门误判"没撞过"，
       于是下一个 run 重新起子进程再撞一遍。
    """
    try:
        p = path_for(path)
        if p is None:
            return False
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            if p.stat().st_size and sum(1 for _ in p.open("rb")) >= MAX_LINES:
                return False
        except OSError:
            pass
        rec = {
            "ts": ts or time.strftime("%Y-%m-%d %H:%M:%S"),
            "pid": os.getpid(),
            "scope": str(scope or ""),
            "fp": str(fp or "")[:160],
            "host": str(host or "")[:120],
            "count": max(0, int(count or 0)),
            "skipped": max(0, int(skipped or 0)),
            "opened": bool(opened),
        }
        if note:
            rec["note"] = str(note)[:200]
        line = json.dumps(rec, ensure_ascii=False) + "\n"
        for _attempt in range(2):
            if _append_line(p, line) and (not verify or _tail_has(p, rec)):
                return True
        return False
    except Exception:
        return False


def _age_sec(ts, now=None):
    """记录时间 → 距今秒数；解析不了返回 None（当作"很久以前"）。"""
    try:
        t = time.mktime(time.strptime(str(ts), "%Y-%m-%d %H:%M:%S"))
    except Exception:
        return None
    return (now if now is not None else time.time()) - t


def opened_recent(scope, path=None, window=900.0, now=None):
    """这一域在 window 秒内有没有"仍然有效"的开闸记录。

    返回 {"open", "fp", "age", "pids"}；没有/过期就是 open=False。
    为什么按时间而不是按"当前进程状态"：闸活在子进程里，子进程一退就没了，
    父进程唯一能判断的依据就是这条流水账的时间戳。
    """
    out = {"open": False, "fp": "", "host": "", "age": None, "pids": 0}
    freshest = None
    last_open_i = -1
    last_ok_i = -1
    pids = set()
    for i, r in enumerate(read(path)):
        if str(r.get("scope") or "") != str(scope):
            continue
        age = _age_sec(r.get("ts"), now)
        if age is None or age < 0 or age > float(window):
            continue
        pids.add(r.get("pid"))
        # P75：成功记录也能关闸 —— 闸只该拦"还没有一段成功过"的窗口。以前成功不落账，
        # 于是"撞开一次"要等窗口自然过期才解，中途明明恢复了也照拦。
        # 先后用**文件里的行序**判，不用时间戳：时间戳只精确到秒，开闸和成功常落在同
        # 一秒里，比大小会得出"同一时刻"，把"成功在后面"这件事漏掉。
        if r.get("kind") == "ok":
            last_ok_i = i
            continue
        # 同一指纹"后来的不成功"不等于闸关了：只认 opened=True 的记录。
        if r.get("opened"):
            last_open_i = i
            if freshest is None or age < freshest["age"]:
                freshest = {"fp": str(r.get("fp") or ""),
                            "host": str(r.get("host") or ""),
                            "age": round(age, 1), "pids": 0}
    if freshest is not None and last_ok_i > last_open_i:
        # 开闸之后又成功过：闸自动解开，但把过程留在返回值里，便于步骤行说清楚
        return {"open": False, "closed_by": "ok", "fp": freshest["fp"],
                "host": freshest["host"], "age": None, "pids": 0}
    if freshest:
        freshest["pids"] = len({p for p in pids if p})
        freshest["open"] = True
        return freshest
    return out


def note_ok(scope, fp="", host="", path=None, ts=None):
    """记一条"这一域这段成功出片了"。返回 True 表示写进去了。

    为什么要写成功：闸门是"最近一次开闸之后有没有成功过"来判断的。只拦不解，
    上游五分钟就恢复了也得等满窗口 —— 那是把闸门做成了单向阀。
    """
    try:
        p = path_for(path)
        if p is None:
            return False
        p.parent.mkdir(parents=True, exist_ok=True)
        rec = {"ts": ts or time.strftime("%Y-%m-%d %H:%M:%S"),
               "pid": os.getpid(), "scope": str(scope or ""),
               "fp": str(fp or "")[:160], "host": str(host or "")[:120],
               "kind": "ok", "count": 0, "skipped": 0, "opened": False}
        line = json.dumps(rec, ensure_ascii=False) + "\n"
        for _attempt in range(2):
            if _append_line(p, line) and _tail_has(p, rec):
                return True
        return False
    except Exception:
        return False


def memory_path(explicit=None):
    """跨 run 记忆文件的位置：显式参数 > env > 项目内 webapp/.jobs/upstream_state.json。"""
    if explicit:
        return Path(explicit)
    p = os.environ.get(ENV_MEMORY) or ""
    if p:
        return Path(p)
    try:
        return Path(__file__).resolve().parents[1] / "webapp" / ".jobs" / MEMORY_NAME
    except Exception:
        return None


def remember(scope, fp, host="", path=None, at=None, ok=False):
    """把"这个域的这个指纹刚被撞开"记到跨 run 记忆里。返回 True 表示落盘了。

    结构刻意压平成一层的 {"scope": {"fp": {...}}}：读的人是闸门，只关心
    "这一域有没有一个还没过期的开闸指纹"，不需要历史。

    P75：`ok=True` 记的是反过来的事实 —— 这一域后来又正常出片了。同一条 key 上
    后写的覆盖前写的，闸门看到"最后一次是成功"就不再拦。这比等 TTL 过期更贴近
    现实：上游五分钟就恢复了，没必要还拦满六小时。
    """
    try:
        p = memory_path(path)
        if p is None:
            return False
        p.parent.mkdir(parents=True, exist_ok=True)
        doc = {}
        try:
            doc = json.loads(p.read_text(encoding="utf-8")) or {}
        except Exception:
            doc = {}
        if not isinstance(doc, dict):
            doc = {}
        slot = doc.setdefault(str(scope or ""), {})
        if not isinstance(slot, dict):
            slot = doc[str(scope)] = {}
        key = str(fp or "?")
        prev = slot.get(key) if isinstance(slot.get(key), dict) else {}
        rec = {"at": at or time.strftime("%Y-%m-%d %H:%M:%S"),
               "host": str(host or prev.get("host") or "")[:120],
               "hits": int(prev.get("hits") or 0) + (0 if ok else 1),
               "pid": os.getpid()}
        if ok:
            rec["ok"] = True
        slot[key] = rec
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
        return True
    except Exception:
        return False


def forget(scope, fp=None, path=None):
    """把某域（或某域里的某个指纹）从记忆里抹掉，返回抹掉了几条。

    用途是"已经确认上游恢复"：与其等 TTL 到期，不如当场清账，让后面的段落
    正常排队 —— 记忆只该拦"还没恢复"的东西。
    """
    try:
        p = memory_path(path)
        if p is None or not p.is_file():
            return 0
        doc = json.loads(p.read_text(encoding="utf-8")) or {}
        if not isinstance(doc, dict):
            return 0
        slot = doc.get(str(scope or ""))
        if not isinstance(slot, dict):
            return 0
        if fp:
            n = 1 if slot.pop(str(fp), None) is not None else 0
        else:
            n = len(slot)
            slot.clear()
        if not slot:
            doc.pop(str(scope), None)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)
        return n
    except Exception:
        return 0


def probe_host(host, timeout=2.0, default_port=443):
    """粗探一个上游还活着没：只做 TCP 连接，不发请求、不带 key、不花钱。

    返回 {"host","port","reachable","ms","why"}。`host` 形如 "api.x.com:8443"
    或 "api.x.com"（后者按 443 试）。

    为什么只探 TCP 就够：这一步的作用不是"确认 API 已经好了"，而是"确认上游不是
    整片不可达"。探通了就把跳过段重新排队，让**第一段自己去试**——它才是真探针；
    再撞同一个必返错，闸门会立刻重新关上，剩下一段都不试。探不通就别白排。
    """
    out = {"host": str(host or ""), "port": 0, "reachable": False, "ms": None,
           "why": ""}
    if not host:
        out["why"] = "没有主机名"
        return out
    h, _, pstr = str(host).partition(":")
    port = default_port
    if pstr:
        try:
            port = int(pstr)
        except Exception:
            port = default_port
    out["port"] = port
    try:
        t0 = time.time()
        s = socket.create_connection((h, port), timeout=float(timeout))
        out["ms"] = round((time.time() - t0) * 1000.0, 1)
        try:
            s.close()
        except Exception:
            pass
        out["reachable"] = True
        return out
    except Exception as e:
        out["why"] = "%s" % (e,)
        return out


def recall(scope, path=None, ttl=MEMORY_TTL, now=None):
    """跨 run 记忆里这一域最"新"的一个开闸指纹；没有/过期返回 None。

    只回一个：闸门要的是"要不要跳过"，不是"历史上撞过几次"。
    """
    try:
        p = memory_path(path)
        if p is None or not p.is_file():
            return None
        doc = json.loads(p.read_text(encoding="utf-8")) or {}
        slot = doc.get(str(scope or "")) if isinstance(doc, dict) else None
        if not isinstance(slot, dict):
            return None
        best = None
        for fp, it in slot.items():
            if not isinstance(it, dict):
                continue
            age = _age_sec(it.get("at"), now)
            if age is None or age < 0 or age > float(ttl):
                continue
            if best is None or age < best["age"]:
                best = {"fp": str(fp), "host": str(it.get("host") or ""),
                        "age": round(age, 1), "hits": int(it.get("hits") or 0),
                        "ok": bool(it.get("ok"))}
        return best
    except Exception:
        return None


def gate_decision(scope, path=None, window=900.0, now=None, enabled=True,
                  memory=None, memory_ttl=0.0):
    """⑨ 派发前要不要跳过：把"看得见"变成"拦得住"。

    只做一件事的判断，单独成函数是为了能单测 —— 跳过判据一旦太激进，
    一次抖动就能把后面九段全判死，所以这里的规则写死为：
      · 关闭时永不跳过；
      · 先看本 run 流水账：必须有 opened=True 且在 window 内的记录；
      · 本 run 没账时再看跨 run 记忆（memory_ttl>0 才看），理由里说清是"上一次 run"；
      · 返回的 reason 一定要能贴到步骤行上，让人知道为什么跳过、什么时候撞的。
    """
    if not enabled:
        return {"skip": False, "reason": "跳过规则已关闭（video_circuit_skip=off）"}
    st = opened_recent(scope, path=path, window=window, now=now)
    if st.get("open"):
        return {"skip": True, "source": "run", "fp": st.get("fp") or "",
                "host": st.get("host") or "",
                "reason": "同因开闸中：%s（%.0fs 前由 %d 个进程撞开，窗口 %.0fs）"
                          % (st.get("fp") or "?", st.get("age") or 0, st.get("pids") or 1, window)}
    if memory_ttl and memory_ttl > 0:
        m = recall(scope, path=memory, ttl=memory_ttl, now=now)
        # P75：记忆里最后一条是"这一域又出片成功了"就不拦。成功记录和失败记录是
        # 同一条 key，后写的赢 —— 所以这里只需要看 ok 位。
        if m and not m.get("ok"):
            return {"skip": True, "source": "memory", "fp": m.get("fp") or "",
                    "host": m.get("host") or "",
                    "reason": "同因开闸中：%s（上一次 run 在 %.1f 小时前撞开过，"
                              "记忆窗口 %.1f 小时，本次不再起子进程）"
                              % (m.get("fp") or "?", (m.get("age") or 0) / 3600.0,
                                 memory_ttl / 3600.0)}
        if m and m.get("ok"):
            return {"skip": False, "source": "memory-ok", "fp": m.get("fp") or "",
                    "host": m.get("host") or "",
                    "reason": "记忆里上一次 run 最后是出片成功的（%.1f 小时前），不拦"
                              % ((m.get("age") or 0) / 3600.0)}
    return {"skip": False, "reason": ""}


def read(path=None):
    """读回所有记录（坏行跳过）；没有文件返回 []。"""
    try:
        p = path_for(path)
        if p is None or not p.is_file():
            return []
        out = []
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if isinstance(rec, dict) and rec.get("scope"):
                out.append(rec)
        return out
    except Exception:
        return []


def merge_into(snapshot, path=None):
    """把流水账并进健康表快照（原地改并返回）。

    并法是**加行、不动原有行**：父进程自己的桶保持原样（那是权威的进程内状态），
    子进程的记录按「域 · 指纹」聚合成额外几行，带 `from: "child"` 和涉及进程数。
    这样看表的人一眼就知道"这行不是我这个进程算出来的"。
    """
    if not isinstance(snapshot, dict):
        return snapshot
    recs = read(path)
    if not recs:
        snapshot.setdefault("child_records", 0)
        return snapshot
    by_scope = {}
    ok_records = 0
    for r in recs:
        # P75：成功记录（kind=ok）不是故障，别在故障表里加一行 count=0 的空行；
        # 只单独计数，让人知道"这次也成功过"。
        if r.get("kind") == "ok":
            ok_records += 1
            continue
        key = (str(r.get("scope") or ""), str(r.get("fp") or ""))
        agg = by_scope.setdefault(key, {
            "fp": key[1], "host": str(r.get("host") or ""),
            "count": 0, "skipped": 0, "opened": False, "pids": set(),
            "kind": (key[1].split("·")[0].strip() if "·" in key[1] else key[1]),
            "from": "child",
        })
        agg["count"] += int(r.get("count") or 0)
        agg["skipped"] += int(r.get("skipped") or 0)
        agg["opened"] = agg["opened"] or bool(r.get("opened"))
        if r.get("host"):
            agg["host"] = str(r["host"])
        try:
            agg["pids"].add(int(r.get("pid") or 0))
        except Exception:
            pass
    scopes = snapshot.get("scopes")
    if not isinstance(scopes, list):
        scopes = snapshot["scopes"] = []
    # 已有同名域的，行追加到那个域里；没有就补一个域（只为展示，n/window 标成未知）
    index = {str(s.get("scope")): s for s in scopes if isinstance(s, dict)}
    for (scope, _fp), agg in sorted(by_scope.items()):
        row = dict(agg)
        row["pids"] = len({p for p in row["pids"] if p})
        target = index.get(scope)
        if target is None:
            target = {"scope": scope, "enabled": True, "n": None, "window": None,
                      "buckets": 0, "opened": 0, "skipped": 0, "items": [],
                      "from": "child", "note": "仅子进程上报（父进程无同名熔断器）"}
            scopes.append(target)
            index[scope] = target
        items = target.setdefault("items", [])
        items.append(row)
        target["buckets"] = len(items)
        target["opened"] = sum(1 for it in items if it.get("opened"))
        target["skipped"] = sum(int(it.get("skipped") or 0) for it in items)
        # 开闸的排前面，其余按次数降序
        items.sort(key=lambda it: (not it.get("opened"), -int(it.get("count") or 0)))
    snapshot["buckets_total"] = sum(int(s.get("buckets") or 0) for s in scopes)
    snapshot["opened_total"] = sum(int(s.get("opened") or 0) for s in scopes)
    snapshot["skipped_total"] = sum(int(s.get("skipped") or 0) for s in scopes)
    snapshot["child_records"] = len(recs)
    if ok_records:
        snapshot["child_oks"] = ok_records
    snapshot["journal"] = str(FILE_NAME)
    return snapshot
