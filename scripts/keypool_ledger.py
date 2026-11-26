#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""失败感知 key 账本（P1：把多 key 池从「纯随机盲挑」升级为状态机）。

目的：坏 key（401/403 凭据失效、429 配额耗尽、持续 5xx）自动进入冷却，
`KeyPool.pick()` 不再盲撞它；成功后立即清零。减少「撞到坏 key → 退避白等
→ 换一张图/一段视频还是同一个坏 key」的白等成本，⑨ 视频尤其值钱。

被两个进程共用同一份实现（避免两份逻辑漂移）：
  * scripts/provider_gen.py —— ⑧关键帧 / ⑨视频 / ④b场景图子进程；落盘账本
    由 env SHUOHAO_KEYPOOL_STATE 指定，实现「⑨ 每段一个子进程」的跨进程记忆。
  * webapp/app_state.py::KeyPool —— ①②④⑦ LLM 调用的 key 池；webapp 单进程、
    调用时无 run 上下文，用进程内账本（不落盘）。

六条硬规矩（都是踩坑后的约束，改动前先读）：
  1. **绝不落明文 key**：账本只存 sha256(key)[:16] 哈希。
  2. **零外部依赖**：纯标准库，两边可独立 import；webapp 侧 import 失败会退化
     为旧随机行为，绝不让记账拖垮主流程。
  3. **单 key / 空池 / 免 key 占位行为逐字不变**：单 key 坏了也没得换，仍返回它，
     **绝不返回空串**（项目踩过「返回一个空 key → 整段跳过、产出全丢」的坑）。
  4. **只记直连、经网关不记**：占位 key（local / __keyless__ / __local_gateway__）
     一律忽略；本地 8798/ComfyUI 网关自带冷却，池层不重复惩罚。
  5. **落盘可选且原子写**：给 state_path 才跨进程共享；tmp(带 pid) + os.replace；
     读容错（文件坏/并发读 → 当空账本）；落盘失败不影响出图，进程内账本仍有效。
  6. **只对明确证据立即冷却**：401/403→3600s、429→retry_after 或 1800s；
     5xx/网络/未知走连败阈值，成功即清零，避免网络抖动误伤好 key。

冷却规则（秒）：
  auth(401/403)         → 3600（立即）
  quota(429)            → retry_after（服务端给值，封顶 7200）或默认 1800
  server(5xx)           → 30，且连败 >= 2 次
  network(超时/网络)     → 60，且连败 >= 3 次
  unknown(其他 4xx)      → 60，且连败 >= 3 次
全池冷却兜底：返回「最早到期」的那个 key，绝不返回空串让整批卡死。
"""
import hashlib
import json
import os
import threading
import time
from pathlib import Path

# 免 key / 本地网关 / 测试占位串：这些不是真实上游账号，不记失败账。
# 与 provider_gen.KEYLESS_PLACEHOLDER、webapp.PLACEHOLDER_KEYS 语义对齐。
_PLACEHOLDER = {
    "", "local", "test", "sk-test123", "fal-test",
    "__keyless__", "__local_gateway__", "keyless", "none",
}

COOLDOWN_AUTH = 3600
COOLDOWN_QUOTA = 1800
COOLDOWN_SERVER = 30
COOLDOWN_NETWORK = 60
COOLDOWN_UNKNOWN = 60
SERVER_FAIL_THRESHOLD = 2
NETWORK_FAIL_THRESHOLD = 3
UNKNOWN_FAIL_THRESHOLD = 3
MAX_COOLDOWN = 7200  # 服务端 retry_after 的封顶，防止误把上游异常长的冷却写死


def keyhash(key):
    """key 的稳定哈希（16 hex）。账本里只出现这个，绝不落明文。"""
    return hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:16]


def is_placeholder(key):
    return str(key).strip().lower() in _PLACEHOLDER


def key_from_headers(headers):
    """从请求头反推真实上游 key；无 Authorization 或占位串一律返回空。

    provider_gen 的 `_http` 是全部上游请求的唯一出口，真 key 请求都带
    `Authorization: Bearer <key>` 或 `Key <key>`；免 key 网关（media-gateway /
    ComfyUI）不带该头 → 自然不记账，等价于「只记直连、经网关不记」，
    不必在 20 处调用点逐个透传 key。
    """
    if not isinstance(headers, dict):
        return ""
    auth = ""
    for k, v in headers.items():
        if str(k).lower() == "authorization":
            auth = str(v or "").strip()
            break
    if not auth:
        return ""
    # 按空白切 scheme + token：不能先 strip 再判 "Bearer " 前缀——
    # 空 token 的 "Bearer " 会被 strip 成 "Bearer"，前缀匹配失败会误把它当 key。
    parts = auth.split()
    if len(parts) >= 2 and parts[0].lower() in ("bearer", "key"):
        auth = parts[1]
    elif len(parts) == 1 and parts[0].lower() in ("bearer", "key"):
        return ""  # 只有 scheme、没有 token
    else:
        auth = parts[0] if parts else ""
    if is_placeholder(auth):
        return ""
    return auth


def classify_http(code, etype="", retry_after=0):
    """把一次 HTTP 失败映射成 (kind, cooldown_sec)。

    只认明确证据：401/403/quota 立即；5xx/未知由 note_fail 内部按连败阈值判定。
    `code=None` 表示网络层异常（超时 / 连接失败）。
    """
    try:
        retry_after = int(retry_after or 0)
    except (TypeError, ValueError):
        retry_after = 0
    if code in (401, 403):
        return "auth", COOLDOWN_AUTH
    if code == 429:
        return "quota", (min(max(retry_after, 1), MAX_COOLDOWN)
                         if retry_after > 0 else COOLDOWN_QUOTA)
    if isinstance(code, int) and 500 <= code <= 599:
        return "server", COOLDOWN_SERVER
    if code is None or code == 408:
        return "network", COOLDOWN_NETWORK
    return "unknown", COOLDOWN_UNKNOWN


class FailureLedger:
    """按 key 哈希记账的失败账本。线程安全；落盘可选、原子写、读容错。

    存储结构：{hash16: {"fail": int, "until": float, "last": str}}
      fail  —— 连续失败次数（note_success 清零）
      until —— 冷却到期 unix 时间戳（<= now 表示未冷却）
      last  —— 最后一次失败分类（诊断用，不含明文）
    """

    def __init__(self, state_path=None):
        self._lock = threading.RLock()
        self._state = {}
        self._state_path = str(state_path) if state_path else None
        if self._state_path:
            self._load()

    # ── 落盘 ──────────────────────────────────────────
    def _load(self):
        try:
            p = Path(self._state_path)
            if p.exists():
                d = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(d, dict):
                    self._state = {
                        k: v for k, v in d.items()
                        if isinstance(v, dict) and isinstance(k, str) and len(k) == 16
                    }
        except Exception:
            # 文件被别的进程写坏 / 半截 / 权限问题 → 当空账本，绝不影响主流程
            self._state = {}

    def _save(self):
        if not self._state_path:
            return
        tmp = "%s.%d.tmp" % (self._state_path, os.getpid())
        try:
            p = Path(self._state_path)
            p.parent.mkdir(parents=True, exist_ok=True)
            # 落盘前丢掉「已恢复且无残留失败次数」的项，防止账本无限增长
            now = time.time()
            with self._lock:
                self._state = {
                    h: v for h, v in self._state.items()
                    if not (int(v.get("fail") or 0) == 0
                            and float(v.get("until") or 0) <= now)
                }
                payload = dict(self._state)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            os.replace(tmp, self._state_path)
        except Exception:
            # 落盘失败绝不影响出图主流程：进程内账本仍有效
            try:
                os.remove(tmp)
            except OSError:
                pass

    # ── 读 ────────────────────────────────────────────
    def _until(self, key):
        if is_placeholder(key):
            return 0.0
        with self._lock:
            return float((self._state.get(keyhash(key)) or {}).get("until") or 0)

    def cooling_keys(self, keys):
        """返回当前处于冷却中的 key 集合（供 KeyPool.pick 排除）。"""
        now = time.time()
        with self._lock:
            return {
                k for k in keys
                if not is_placeholder(k)
                and float((self._state.get(keyhash(k)) or {}).get("until") or 0) > now
            }

    def earliest_cooling(self, keys):
        """全池冷却兜底：返回最早到期的 key；全都不是真 key 时返回 None。"""
        now = time.time()
        best, best_until = None, float("inf")
        with self._lock:
            for k in keys:
                if is_placeholder(k):
                    continue
                u = float((self._state.get(keyhash(k)) or {}).get("until") or 0)
                if u > now and u < best_until:
                    best, best_until = k, u
        return best

    # ── 写 ────────────────────────────────────────────
    def note_fail(self, key, kind, cooldown=0, now=None):
        """记一次失败。返回是否真的记了（占位 key 返回 False）。"""
        if is_placeholder(key):
            return False
        now = time.time() if now is None else now
        with self._lock:
            it = self._state.setdefault(keyhash(key), {"fail": 0, "until": 0.0, "last": ""})
            it["fail"] = int(it.get("fail") or 0) + 1
            it["last"] = str(kind)[:40]
            fail = it["fail"]
            # 立即冷却：明确证据
            if kind == "auth":
                it["until"] = now + COOLDOWN_AUTH
            elif kind == "quota":
                cd = cooldown if cooldown and cooldown > 0 else COOLDOWN_QUOTA
                it["until"] = now + min(max(cd, 1), MAX_COOLDOWN)
            # 连败阈值：网络抖动 / 持续 5xx / 其他 4xx 才短冷却
            elif kind == "server" and fail >= SERVER_FAIL_THRESHOLD:
                it["until"] = now + COOLDOWN_SERVER
            elif kind == "network" and fail >= NETWORK_FAIL_THRESHOLD:
                it["until"] = now + COOLDOWN_NETWORK
            elif kind == "unknown" and fail >= UNKNOWN_FAIL_THRESHOLD:
                it["until"] = now + COOLDOWN_UNKNOWN
            self._save()
            return True

    def note_success(self, key):
        """成功即清除该 key 的全部失败记录（计数 + 冷却 + 连败史）。

        直接删条目而非置零：进程内账本（无 state_path）不触发 _save，若置零
        会永远留一个 fail=0/until=0 的僵尸条目。删条目让 snapshot 只保留
        「有失败史 / 冷却中」的 key，语义干净且内存不增长。返回是否清除了记录。
        """
        if is_placeholder(key):
            return False
        h = keyhash(key)
        with self._lock:
            had = self._state.pop(h, None) is not None
            self._save()
            return had

    # ── 诊断 / 测试 ───────────────────────────────────
    def snapshot(self):
        """返回不含明文 key 的统计快照（测试 / 日志用）。"""
        now = time.time()
        with self._lock:
            return {
                h: {"fail": int(v.get("fail") or 0),
                    "cooling": float(v.get("until") or 0) > now,
                    "last": v.get("last", "")}
                for h, v in self._state.items()
            }

    def clear(self):
        with self._lock:
            self._state = {}
            self._save()
