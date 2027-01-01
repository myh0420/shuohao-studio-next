"""同因熔断：同一个原因连续失败 N 次，就停手。

一次全链跑的现实是：5 个角色 × 每个 5 次重试，全部撞在同一个「连不上主机」上，
44 分钟烧完 0 张图。失败本身不稀奇，稀奇的是**同一件事反复失败而没人认出来**。

这里只做一件事：把失败摘要归一成一个指纹（异常类型 + 主机），同一指纹连续出现 n 次
就打开闸门，调用方据此跳过后续同类调用，把"这个接口现在就是连不上"写成结论，
而不是继续用 4 分钟一次的超时去撞墙。

三条刻意的设计：

1. **认不出原因就不熔断**。指纹抽不出来（比如一段没头没尾的 traceback）时一律不计，
   宁可多试几次，也不能因为"看不出为什么失败"就把整条链停掉。
2. **不同原因会重置计数**。A 失败两次、B 失败一次、A 再失败一次，不算"连续三次 A"。
   熔断针对的是同一个根因，不是"运气不好"。
3. **带时间窗**。半小时前失败三次、现在又失败三次，不该合并成六次——中间可能修过东西。

纯标准库、无 IO、无全局状态，可直接单测。
"""

import re
import threading
import time

# 指纹的"类型"部分：只认这几种有明确语义的失败
_PATTERNS = (
    (re.compile(r"WinError\s+(\d+)"), lambda m: "WinError %s" % m.group(1)),
    (re.compile(r"\[Errno\s+(-?\d+)\]"), lambda m: "errno %s" % m.group(1)),
    (re.compile(r"\bHTTP\s*(\d{3})\b"), lambda m: "HTTP %s" % m.group(1)),
    (re.compile(r"\b(ECONNREFUSED|ECONNRESET|ETIMEDOUT|ENOTFOUND|EHOSTUNREACH)\b"),
     lambda m: m.group(1)),
    (re.compile(r"(?:timed out|\btimeout\b|TimeoutError|ReadTimeout|ConnectTimeout)", re.I),
     lambda m: "timeout"),
    (re.compile(r"(?:urlopen error|URLError)"), lambda m: "URLError"),
    (re.compile(r"(?:CERTIFICATE_VERIFY_FAILED|SSLError|SSL: )"), lambda m: "SSL"),
    (re.compile(r"(?:queue is full|image queue)"), lambda m: "queue full"),
)

_HOST_RE = re.compile(r"https?://([^/\s:\"'\\)]+)")


def fingerprint(text):
    """把一段失败文本压成"类型 · 主机"。

    抽不出类型就返回 ""（调用方据此跳过熔断统计）。
    主机取文本里第一个出现的 http(s) 地址；没有主机时只留类型。
    """
    if not text:
        return ""
    kind = ""
    for pat, fmt in _PATTERNS:
        m = pat.search(text)
        if m:
            kind = fmt(m)
            break
    if not kind:
        return ""
    m = _HOST_RE.search(text)
    host = (m.group(1) or "").lower() if m else ""
    # 端口号对"是不是同一个服务"没意义，去掉
    host = host.split(":")[0] if host.startswith("127.") else host
    return ("%s · %s" % (kind, host)) if host else kind


class CircuitBreaker:
    """同因熔断器。feed() 喂结果，opened 决定要不要继续。"""

    def __init__(self, n=3, window=900.0, now=None):
        self.n = max(1, int(n or 1))
        self.window = float(window if window is not None else 0)
        self._now = now or time.monotonic
        self._fp = ""
        self._count = 0
        self._first = 0.0
        self.opened = False
        self.reason = ""
        self.tripped_at = 0.0
        self.skipped = 0        # 开闸后被调用方拦下的调用次数（"省掉了多少次"）
        self.fingerprint = ""   # 最后一次计入的指纹，便于报告展示

    @property
    def count(self):
        return self._count

    def feed(self, ok, text="", ts=None):
        """喂一次结果。

        ok=True 清零；ok=False 时抽指纹累加。返回 True 表示"就是这一次把闸门打开的"，
        调用方可以据此只报一次警，不必每轮都检查 opened。
        """
        t = self._now() if ts is None else float(ts)
        if ok:
            self._fp = ""
            self._count = 0
            return False
        fp = fingerprint(text or "")
        if not fp:
            return False        # 认不出原因 → 不统计（宁可多试，不可误杀）
        fresh = (fp != self._fp) or (self.window > 0 and (t - self._first) > self.window)
        if fresh:
            self._fp = fp
            self.fingerprint = fp
            self._count = 1
            self._first = t
        else:
            self._count += 1
        # 打开判定放在分支之外：n=1（"一次就停"）也必须能在这里开，
        # 否则 fresh 分支直接 return False，n=1 永远开不了。
        if not self.opened and self._count >= self.n:
            self.opened = True
            self.tripped_at = t
            self.reason = "同因连续失败 %d 次：%s" % (self._count, fp)
            return True
        return False

    def block(self, k=1):
        """调用方在闸门打开后跳过一次调用时调它，用来累计省下的次数。"""
        self.skipped += max(0, int(k))
        return None

    def summary(self):
        """一行给报告/台账用的说明。"""
        if not self.opened:
            return "未熔断（当前同因计数 %d/%d）" % (self._count, self.n)
        return "%s；已跳过 %d 次同类调用" % (self.reason, self.skipped)


class BreakerSet:
    """按指纹分桶的一组熔断器：不同主机各算各的，互不淹没。

    为什么单个 `CircuitBreaker` 不够（这是 P70 才看清的）：
    故障转移链里 A 主机超时、B 主机 403 是**交替**出现的。单个熔断器一遇到
    "指纹变了"就重置计数，于是 A、B 互相清零，谁都开不了闸——现象就是
    "每个模型都只失败两次、整链一直慢慢烧"。

    分桶之后：每个 `类型 · 主机` 各有独立计数器，任一到 n 就只关那一台主机；
    其它主机照常试（不能因为 agnes 403 就把还能通的本地网关一起封掉）。

    额外给了一个**粗糙的半开**：闸门开了以后超过 `window` 秒，自动复位并放一次
    探针——成了就继续用，又失败就重新数 n 次。这不是真正的半开状态机，但足以
    避免"修好了 key 还要等重启服务"。

    线程安全：LLM 是并发调用（逐集 parallel_map），计数与开闸都在锁内。
    """

    def __init__(self, n=3, window=900.0, enabled=True, now=None):
        self.n = max(1, int(n or 1))
        self.window = float(window if window is not None else 0)
        self.enabled = bool(enabled)
        self._now = now or time.monotonic
        self._buckets = {}      # fp -> CircuitBreaker
        self._lock = threading.Lock()
        self.skipped = 0        # 开闸后被拦下的调用总数
        self.tripped = []       # 开过闸的指纹（按时间顺序，重复开闸只记一次）

    def now(self):
        return self._now()

    def configure(self, n=None, window=None, enabled=None):
        """运行期改阈值/窗口/开关。关掉时清空既有桶，不留"上一轮开着的闸"。"""
        with self._lock:
            if n is not None:
                self.n = max(1, int(n))
                for b in self._buckets.values():
                    b.n = self.n
            if window is not None:
                self.window = float(window)
            if enabled is not None:
                self.enabled = bool(enabled)
                if not self.enabled:
                    self._buckets.clear()
                    self.tripped = []
        return self

    @staticmethod
    def norm_host(host):
        """归一主机：去协议、去路径、小写，**保留端口**。

        保留端口是有意的：本机的 8797（对话网关）和 8798（另一个网关）是两台完全
        不同的服务，其中一台没起不该把另一台也关掉。指纹里的主机默认会去掉
        127.x 的端口（那是给"同一台出图服务"用的），所以 LLM 这侧显式传 host。
        """
        h = str(host or "").strip().lower()
        if "//" in h:
            h = h.split("//", 1)[1]
        h = h.split("/", 1)[0]
        return h

    @staticmethod
    def host_of(fp):
        """从指纹里取主机部分（没有主机时返回 ""）。"""
        if not fp:
            return ""
        parts = [p.strip() for p in str(fp).split("·")]
        return parts[-1].lower() if len(parts) > 1 else ""

    def feed(self, ok, text="", ts=None, host=""):
        """喂一次结果。

        返回"就是这一次把闸门打开的指纹"（或 ""），调用方据此只报一次警。
        ok=True 时清空该主机下的所有桶；未给 host 则清空全部（调用方只知道成功）。

        host 参数用于**显式指定分桶用的主机**：urllib 的 "HTTP Error 403: Forbidden"
        和 "urlopen error [WinError 10060] ..." 都不带 URL，只靠指纹抽不出主机，
        会退化成所有主机共用一个桶。给了 host 就用 host 拼 key（端口保留）。
        """
        if not self.enabled:
            return ""
        t = self.now() if ts is None else float(ts)
        if ok:
            with self._lock:
                if not host:
                    self._buckets.clear()
                else:
                    h = self.norm_host(host)
                    for fp in [k for k in self._buckets if self.host_of(k) == h]:
                        self._buckets.pop(fp, None)
            return ""
        fp = fingerprint(text or "")
        if not fp:
            return ""       # 认不出原因 → 不统计（同 CircuitBreaker 的第一条设计）
        if host:
            kind = fp.split("·")[0].strip()
            fp = "%s · %s" % (kind, self.norm_host(host))
        with self._lock:
            b = self._buckets.get(fp)
            if b is None:
                # 桶内 window=0：窗口交给桶的"开闸过期"处理，不要在计数阶段把同因切碎
                b = CircuitBreaker(n=self.n, window=0, now=self._now)
                self._buckets[fp] = b
            b.n = self.n
            just = b.feed(False, text, t)
            if just:
                if fp not in self.tripped:
                    self.tripped.append(fp)
                return fp
        return ""

    def is_open(self, fp_or_text):
        """这个指纹（或能从文本里抽出指纹的一段文本）现在是不是关着的。"""
        if not self.enabled:
            return False
        s = str(fp_or_text or "")
        fp = s if "·" in s else fingerprint(s)
        if not fp:
            return False
        with self._lock:
            b = self._buckets.get(fp)
            if b is None or not b.opened:
                return False
            # 超窗口自动复位：放一次探针（粗糙半开）
            if self.window > 0 and (self.now() - b.tripped_at) > self.window:
                b.opened = False
                b._count = 0
                b.reason = ""
                return False
            return True

    def is_host_open(self, host):
        """这台主机上有没有已经开闸的指纹（主机含端口，本机多网关才分得开）。"""
        if not self.enabled:
            return False
        h = self.norm_host(host)
        if not h:
            return False
        with self._lock:
            fps = list(self._buckets.keys())
        return any(self.host_of(fp) == h and self.is_open(fp) for fp in fps)

    def block(self, fp=None, k=1):
        """累计"被拦下"的次数：给了 fp 记到那个桶，否则只记总数。"""
        k = max(0, int(k))
        self.skipped += k
        if fp:
            with self._lock:
                b = self._buckets.get(fp)
            if b is not None:
                b.block(k)
        return None

    def open_fps(self):
        with self._lock:
            fps = list(self._buckets.keys())
        return [fp for fp in fps if self.is_open(fp)]

    def summary(self):
        """一行给报告用：开着的桶 + 各自原因与省下的次数。"""
        if not self.enabled:
            return "熔断已关闭"
        opened = self.open_fps()
        if not opened:
            return "未熔断（%d 个指纹在计）" % len(self._buckets)
        bits = []
        for fp in opened:
            with self._lock:
                b = self._buckets.get(fp)
            bits.append("%s（同因 %d 次，跳过 %d 次）"
                        % (fp, b.count if b else 0, b.skipped if b else 0))
        return "；".join(bits)

    def reset(self):
        with self._lock:
            self._buckets.clear()
            self.tripped = []
            self.skipped = 0
        return None

    def snapshot(self):
        """结构化快照（给报告/详情页用）。
        只写「类型 · 主机」和计数，**不写路径、不写 key**：这份东西会落盘进 run 目录、
        也会被接口吐给前端，任何一个绝对路径漏进去都是脱敏事故。
        """
        with self._lock:
            items = list(self._buckets.items())
        buckets = []
        for fp, b in items:
            buckets.append({
                "fp": fp,
                "kind": fp.split("·")[0].strip() if "·" in fp else fp,
                "host": self.host_of(fp),
                "count": b.count,
                "skipped": b.skipped,
                "opened": self.is_open(fp),
            })
        buckets.sort(key=lambda x: (not x["opened"], -x["count"], x["fp"]))
        opened = [x for x in buckets if x["opened"]]
        return {
            "enabled": self.enabled,
            "n": self.n,
            "window": self.window,
            "buckets": len(buckets),
            "opened": len(opened),
            "skipped": self.skipped,
            "items": buckets,
        }


# ── run 级「上游健康表」──────────────────────────────────────────────
# 出图与对话各有一个熔断器，各自记账。真要看"这次 run 有哪些上游被关过闸"，
# 得把它们并成一张表 —— 否则排障时只能翻两个模块的日志去拼时间线。
# 注册是显式的（register_scope），不在 import 时自动挂：熔断器是懒建的，
# 谁建谁登记，避免"为了登记而提前创建"。
_SCOPES = {}
_SCOPES_LOCK = threading.Lock()


def register_scope(name, breaker_set):
    """把一个 BreakerSet 登记进全局视图（同名覆盖，便于测试重置）。"""
    if breaker_set is None:
        return None
    with _SCOPES_LOCK:
        _SCOPES[str(name)] = breaker_set
    return breaker_set


class SingleBreakerView:
    """把单个 CircuitBreaker 适配成 BreakerSet 的接口，只为进「上游健康表」。

    出图侧历史上用单桶（就一台出图主机，没有分桶需求）。不为了"统一视图"
    去改它的判定行为——这里只做**只读适配**：snapshot() 把当前这一个指纹
    摊成一行，开闸与否、省了几次都照实说。
    """

    def __init__(self, breaker, enabled=True):
        self.b = breaker
        self.enabled = bool(enabled)

    def snapshot(self):
        b = self.b
        fp = b.fingerprint or ""
        items = []
        if fp:
            items.append({
                "fp": fp,
                "kind": fp.split("·")[0].strip() if "·" in fp else fp,
                "host": BreakerSet.host_of(fp),
                "count": b.count,
                "skipped": b.skipped,
                "opened": bool(b.opened),
            })
        return {
            "enabled": self.enabled,
            "n": b.n,
            "window": b.window,
            "buckets": len(items),
            "opened": 1 if (items and items[0]["opened"]) else 0,
            "skipped": b.skipped,
            "items": items,
        }


def health_snapshot():
    """所有已登记熔断域的快照 + 汇总（要落盘的那一份）。"""
    with _SCOPES_LOCK:
        scopes = list(_SCOPES.items())
    out = []
    for name, bs in scopes:
        try:
            snap = bs.snapshot()
        except Exception as e:      # 快照失败不能拖垮报告渲染
            snap = {"enabled": False, "error": str(e)[:120], "items": [],
                    "buckets": 0, "opened": 0, "skipped": 0}
        snap["scope"] = name
        out.append(snap)
    return {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "scopes": out,
        "opened_total": sum(s.get("opened", 0) for s in out) if out else 0,
        "skipped_total": sum(s.get("skipped", 0) for s in out) if out else 0,
        "buckets_total": sum(s.get("buckets", 0) for s in out) if out else 0,
    }


def reset_scopes():
    """清空登记表（测试用；不动熔断器内部状态）。"""
    with _SCOPES_LOCK:
        _SCOPES.clear()
    return None
