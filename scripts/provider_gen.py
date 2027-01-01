#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
provider_gen.py —— 统一的图片/视频生成层，支持多模型 profile + 多 key 随机分配。

设计要点：
  * 从 config/models.json 取 profile 的 api_base / endpoint / model_id；
  * 从 webapp/credentials.json 取该 profile 的多 key 池（enc: 密文自动解密）；
  * 每次「生成一张图 / 一个视频」都随机挑一个 key（KeyPool.pick()），
    因此同一批生成里每张图、每个视频可能用不同 key；
  * provider 适配：agnes(图+视频) / openai(图) / seedance(视频,fal) / minimax(视频) / comfyui(无key,本地)。

用法：
  # 图片：读 art.json 的场景/道具，逐个出图并把图片路径写回 image.sheetImage
  python3 provider_gen.py image --profile openai --art art.json --outdir scene-props

  # 视频：给定提示词文本生成视频
  python3 provider_gen.py video --profile seedance --prompt "..." --out video.mp4 --duration 6

  # 也可显式传参（绕过 profile）：
  python3 provider_gen.py image --api-base https://api.openai.com/v1 \
      --endpoint /v1/images/generations --model gpt-image-2 --api-key sk-xxx \
      --art art.json --outdir out

密文算法与服务端 server.py 完全一致（SHA-256-CTR，纯标准库）。
"""
import sys
import os
import json
import time
import copy
import re
import base64
import hashlib
import random
import threading
import argparse
import urllib.request
import urllib.error
import urllib.parse
from pathlib import Path

# ── 路径 ──────────────────────────────────────────────
HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
MODELS_FILE = PROJECT_ROOT / "config" / "models.json"
CREDENTIALS_FILE = PROJECT_ROOT / "webapp" / "credentials.json"

# ── 失败感知 key 账本（P1）────────────────────────────
# 与 webapp/app_state.py 共用同一份纯标准库实现，避免两份逻辑漂移。
# 落盘路径由 webapp 通过 env SHUOHAO_KEYPOOL_STATE 注入（=<run>/.keypool-state.json），
# 让「⑨ 每段视频一个子进程」之间也能记住哪个 key 坏了；未注入时退化为纯进程内账本
# （直接手动跑本脚本、或单 key / 免 key 场景，行为与旧版逐字一致）。
from keypool_ledger import (FailureLedger, classify_http, key_from_headers,
                            is_placeholder)
from model_manifest import (auth_header as _mf_auth_header, manifest_for as _mf_manifest_for,
                            cap_refs as _mf_cap_refs, put_refs as _mf_put_refs,
                            resolve_engine_family as _mf_resolve_engine)
_LEDGER = FailureLedger(os.environ.get("SHUOHAO_KEYPOOL_STATE") or None)

# ── usage 记账（P0-3）───────────────────────────────
# 落盘路径由 webapp 经 env SHUOHAO_USAGE_STATE 注入（=<run>/.usage.jsonl）。
# 未注入（CLI 直跑）或记账失败一律 no-op，绝不影响出图/视频。
try:
    from usage_ledger import note_usage as _note_usage
except Exception:                      # pragma: no cover - 极端环境兜底
    _note_usage = None

# ── P72 同因熔断 + 跨进程流水账 ────────────────────────
# 本脚本是 ⑨ 视频「一段一个进程」和 ④b 出图的真正发请求层。同一个必败原因
# （网关 503 / 连接被拒）在这里被重试 4 次，每段进程各重试一次；父进程只看得到
# 一个退出码。两件事一起做：
#   a) 进程内同因熔断：同一「类型 · 主机」撞够 N 次就停手，不再空等退避；
#   b) 把「撞了几次 / 开没开闸 / 拦了几次」追加进 <run>/.circuit.jsonl，
#      父进程渲染健康表时并进同一张表（P72 的可见性就是靠这条）。
# 两者都失败即 no-op：记账和熔断绝不能把出图/出视频搞挂。
try:
    _WEBAPP_DIR = str(PROJECT_ROOT / "webapp")
    if _WEBAPP_DIR not in sys.path:
        sys.path.append(_WEBAPP_DIR)
    from lanes.circuit import BreakerSet as _BreakerSet
    from lanes.circuit import fingerprint as _fingerprint
except Exception:                      # pragma: no cover
    _BreakerSet = None
    _fingerprint = None
try:
    import circuit_journal as _journal
except Exception:                      # pragma: no cover
    _journal = None

_CHILD_BREAKERS = {}


def _child_scope(url):
    return "⑨视频" if "/videos" in str(url) else "④b出图"


def _child_breaker(url):
    """按域拿本进程的熔断器（一段一个进程，所以它就是"这段的闸"）。"""
    if _BreakerSet is None:
        return None
    scope = _child_scope(url)
    bs = _CHILD_BREAKERS.get(scope)
    if bs is None:
        try:
            n = max(1, int(os.environ.get("SHUOHAO_CHILD_CIRCUIT_N") or 3))
        except Exception:
            n = 3
        try:
            window = float(os.environ.get("SHUOHAO_CHILD_CIRCUIT_WINDOW") or 600)
        except Exception:
            window = 600.0
        enabled = str(os.environ.get("SHUOHAO_CHILD_CIRCUIT", "on")).strip().lower() \
            not in ("0", "off", "false", "no")
        bs = _BreakerSet(n=n, window=window, enabled=enabled)
        _CHILD_BREAKERS[scope] = bs
    return bs


def _child_journal(scope, fp="", host="", count=0, skipped=0, opened=False, note=""):
    if _journal is None:
        return
    try:
        _journal.note(scope, fp=fp, host=host, count=count, skipped=skipped,
                      opened=opened, note=note)
    except Exception:
        pass


def _child_fp(text, host):
    """指纹（带主机）。lanes.circuit 不在时退回"类型未知"，也好过不记。"""
    try:
        fp = _fingerprint(text or "") if _fingerprint is not None else ""
    except Exception:
        fp = ""
    if not fp:
        return "未识别 · %s" % (host or "?")
    return fp if "·" in fp else "%s · %s" % (fp, host or "?")

# ── 密文(key 存储) ───────────────────────────────────
PLACEHOLDER_KEYS = {"", "test", "sk-test123", "fal-test"}
MASTER_KEY_ENV = "SHUOHAO_MASTER_KEY"

# 免 key 即可用的引擎（本地/内网服务，出图/出视频不依赖外部 key 池）。
# 这些 provider 的适配器根本不发送 Authorization 头，因此空 key 池（拟造一个非空占位池）
# 即可让其进入故障转移链并被真实调用。
KEYLESS_PROVIDERS = ("media-gateway", "comfyui_local")
KEYLESS_PLACEHOLDER = "__keyless__"

# ── 单次生成的总时限预算 ────────────────────────────────
# 历史上「网关队列重试 262s + 客户端 429 退避 150s + 异步轮询 800s」
# 全都串在一个 provider 里，而 server.py 每段只给 300s → 第一个模型就把
# 整段预算吃光，后面所有 fallback 从来没被走到，90 段视频全军覆没。
# 现在由 CLI --max-wait 设一个绝对 deadline，所有 provider 与等待共享，
# 超预算立即失败并让 fallback 有机会切换（server 的 timeout 只作兜底）。
_DEADLINE = None
NON_RETRYABLE_429 = {
    "insufficient_quota", "insufficient_user_quota", "quota_exhausted",
    "no_capacity", "billing_hard_limit_reached", "all_upstream_unavailable",
}


class QuotaExhausted(RuntimeError):
    """上游明确「配额耗尽 / 无可用上游」：重试无意义，应立即切下一个模型或熔断。"""


# 首帧回落的判据：只有「上游明确说这个入参不认」才允许丢掉首帧改文生视频。
# 任何临时故障（队列满 / 限流 / 5xx / 超时 / 预算耗尽 / 网络错误）都必须抛给上层，
# 否则关键帧被静默丢弃 → 出片人物场景全错（2026-11-28 实测 83 段事故）。
_REF_UNSUPPORTED_PATTERNS = (
    "unsupported parameter", "unknown parameter", "invalid parameter",
    "does not support image", "image not supported", "image_url not supported",
    "first_frame", "keyframe mode cannot", "reference image not supported",
    "不支持首帧", "不支持图片", "不支持参考图", "无效的首帧", "首帧参数",
    "不认识的参数", "未知参数",
)
_REF_TEMPORARY_PATTERNS = (
    "队列已满", "queue is full", "queue_full", "rate limit", "限流", "too many requests",
    "timeout", "timed out", "超时", "预算耗尽", "budget", "retry exhausted",
    "重试耗尽", "bad gateway", "service unavailable", "connection", "网络错误",
    "http 429", "http 500", "http 502", "http 503", "http 504", "quota", "配额",
)


def is_ref_unsupported_error(exc):
    """纯函数：这个异常是否「上游明确拒绝首帧入参」（而非临时故障）。

    临时故障优先判否 —— 宁可这次不回落、让整段失败交给上层重试，
    也不能把关键帧悄悄丢掉后出一部题材/人物全错的视频。
    """
    msg = str(exc or "").lower()
    if not msg:
        return False
    if any(p in msg for p in _REF_TEMPORARY_PATTERNS):
        return False
    if isinstance(exc, QuotaExhausted):
        return False
    return any(p in msg for p in _REF_UNSUPPORTED_PATTERNS)


# 鉴权失败（换 key 就能救）与「这条 key 没权限/已废」的判据。2026-12-16 实测：
# agnes 直连换成国内站 apihub.agnes-ai.cn 后，池里 3 把 key 有 1 把回 403，
# 旧代码一把 key 打到底 → 每段 1/3 概率整段失败，看着像「上游抽风」。
_AUTH_ERROR_PATTERNS = ("http 401", "http 403", "unauthorized", "forbidden",
                        "invalid api key", "invalid_api_key", "api key")


# 400 是否在说「网关不认识异步字段」。只有指向这些字段/未知参数时才摘字段重试；
# 上游业务 400（images 超限、参数不合法）必须原样上抛，不能被误诊。
_ASYNC_FIELD_400_PATTERNS = ("task_id", "sync_callback", "sync-callback", "async",
                             "unknown field", "unexpected keyword", "extra fields",
                             "additional properties", "not permitted")


def _is_async_field_400(msg):
    """纯函数：这个 400 的响应体是否指向异步字段/未知参数。"""
    m = str(msg or "").lower()
    return any(p in m for p in _ASYNC_FIELD_400_PATTERNS)


def is_auth_error(exc):
    """纯函数：这个异常是否「本次用的 key 被拒」（401/403），值得换池里另一把 key 重试。"""
    if isinstance(exc, QuotaExhausted):
        return False
    if isinstance(exc, urllib.error.HTTPError):
        # 直接拿状态码判，不看 reason 文案：503 的 reason 也可能写着 Forbidden。
        return exc.code in (401, 403)
    msg = str(exc or "").lower()
    if not msg:
        return False
    return any(p in msg for p in _AUTH_ERROR_PATTERNS)


def with_key_rotation(pool, fn, max_keys=3, tag="生成"):
    """用 key 池跑一次生成；只对 401/403（换 key 有意义）换下一把 key 重试。

    其它异常（队列满/限流/超时/入参被拒）原样抛出，绝不吞：旧版一把 key 打到底，
    池里混一把废 key 就会让整批产物按概率随机失败，日志只有一句 HTTP 403。
    """
    tried = []
    last = None
    while True:
        if not tried:
            key = pool.pick()
        else:
            key = pool.pick_excluding(tried)
            if not key:
                break
        tried.append(key)
        try:
            return fn(key)
        except Exception as e:
            last = e
            if not is_auth_error(e) or len(tried) >= max(1, max_keys):
                raise
            sys.stderr.write("  [warn] %s：key 被拒（%s），换池内下一把 key 重试\n"
                             % (tag, str(e)[:120]))
    if last is not None:
        raise last
    raise RuntimeError("%s 失败：key 池无可用 key" % tag)


def _remaining():
    if _DEADLINE is None:
        return float("inf")
    return _DEADLINE - time.time()


def _budget_sleep(sec):
    """轮询等待也要扣预算；不够等就直接失败，别把整段时间烧光。"""
    rem = _remaining()
    if rem <= sec:
        raise RuntimeError("生成预算耗尽（还需等待 %ds，仅剩 %.0fs）" % (sec, max(0, rem)))
    time.sleep(sec)


def _begin_poll_phase(sec=None):
    """已拿到任务号 → 进入「纯等出片」阶段，给一份独立于提交预算的收片预算。

    `--max-wait` 本来是防「在提交上把整段预算烧光、后面 fallback 全走不到」，
    但任务一旦被上游受理，成品就已经在路上了。此时再按提交预算掐断，等于
    网关出完、我们早已放弃：2026-12-10 事故——每段总预算 240s，而队列有积压时
    实测出片要 4~7 分钟，于是网关卡上一排「✓ 完成」，本地 0 个 mp4，全部记 △。

    调用点只放在「提交成功之后、轮询之前」，所以不会放宽提交阶段的快速失败：
    队满 503 依旧立刻抛错让上层重排/冷却，不在这里空睡。
    """
    global _DEADLINE
    try:
        n = int(sec if sec is not None else video_poll_wait())
    except (TypeError, ValueError):
        n = 0
    if n <= 0:
        return
    target = time.time() + n
    if _DEADLINE is None or _DEADLINE < target:
        _DEADLINE = target


def _keymaterial(master, salt, length):
    out = b""
    i = 0
    while len(out) < length:
        out += hashlib.sha256(master.encode("utf-8") + salt + i.to_bytes(4, "big")).digest()
        i += 1
    return out[:length]


def encrypt_secret(plaintext, master):
    import os as _os
    salt = _os.urandom(16)
    data = plaintext.encode("utf-8")
    ks = _keymaterial(master, salt, len(data))
    ct = bytes(a ^ b for a, b in zip(data, ks))
    return "enc:" + base64.b64encode(salt + ct).decode("ascii")


def decrypt_secret(token, master):
    blob = base64.b64decode(token[4:])
    salt, ct = blob[:16], blob[16:]
    ks = _keymaterial(master, salt, len(ct))
    return bytes(a ^ b for a, b in zip(ct, ks)).decode("utf-8")


def resolve_key(raw):
    if not raw:
        return ""
    if isinstance(raw, str) and raw.startswith("enc:"):
        master = os.environ.get(MASTER_KEY_ENV, "") or ""
        if not master:
            return ""
        try:
            return decrypt_secret(raw, master)
        except Exception:
            return ""
    return raw


class KeyPool:
    """多 key 随机池 + 失败感知冷却。

    行为逐字保持 backward-compatible 的部分：空池返回 ""、单 key 恒返回它自己
    （坏了也没得换）、免 key 占位串不参与记账。仅当池里有 >=2 个真 key 时才
    启用账本：pick 排除冷却中的 key；全池都冷却时返回最早到期者兜底，
    **绝不返回空串**（返回空 key 会让整段出图/出视频静默跳过）。
    """

    def __init__(self, keys):
        self._keys = [k for k in keys if k]
        self._trackable = len(self._keys) > 1 and any(
            not is_placeholder(k) for k in self._keys)

    def pick(self):
        if not self._keys:
            return ""
        if len(self._keys) == 1:
            return self._keys[0]
        if not self._trackable:
            return random.choice(self._keys)
        cooling = _LEDGER.cooling_keys(self._keys)
        avail = [k for k in self._keys if k not in cooling and not is_placeholder(k)]
        if avail:
            return random.choice(avail)
        # 全是占位串（免 key 网关）或全池冷却：占位串按旧版照常随机；
        # 真 key 全冷却则取最早到期的那个，绝不返回空串。
        placeholders = [k for k in self._keys if is_placeholder(k)]
        if placeholders:
            return random.choice(placeholders)
        return _LEDGER.earliest_cooling(self._keys) or random.choice(self._keys)

    def pick_excluding(self, tried):
        """挑一把没试过的 key；全试过返回 ""（调用方据此结束换 key 重试）。

        401/403 是「这把 key 不行」而非「这次请求不行」，换一把往往立刻成功。
        未冷却的优先；都冷却时按原顺序兜底，不返回已试过的 key。
        """
        tried = set(tried or ())
        cand = [k for k in self._keys if k not in tried]
        if not cand:
            return ""
        if len(cand) == 1:
            return cand[0]
        cooling = _LEDGER.cooling_keys(cand)
        fresh = [k for k in cand if k not in cooling]
        return random.choice(fresh or cand)

    @staticmethod
    def note_fail(key, kind, cooldown=0):
        """供 _http 回传失败；kind ∈ {auth,quota,server,network,unknown}。"""
        if not is_placeholder(key):
            _LEDGER.note_fail(key, kind, cooldown)

    @staticmethod
    def note_success(key):
        if not is_placeholder(key):
            _LEDGER.note_success(key)

    def __bool__(self):
        return bool(self._keys)

    def __len__(self):
        return len(self._keys)


# ── 异步出图（202 + 网关回调）────────────────────────
# 背景（2026-11-24）：④b 九张场景/道具图，网关一张 8~9 分钟，我方单请求 300s 先断、
# 总预算 1350s 又被看门狗 kill → 「网关出了很多张，我方只落一张」。
# 方案：同步优先 + 异步兜底。调用方（pipeline_steps ④b）传 --callback-base 时才启用，
# **不传则 payload 与行为 100% 不变**（⑧关键帧 / 单张重出继续走老路，零风险）。
_ASYNC_CFG = None      # {'callback_base','key','run_id','dir','mode','max_sync_seconds'}
class _ThreadLocalAsset:
    """「当前这张图」的登记，按线程隔离（dict 风格接口，调用方无需改）。

    ③十视图和⑧关键帧都用 ThreadPoolExecutor 并发：若用进程级 dict，
    A 线程 async_asset(格1) 后 B 线程 async_asset(格2) 会把 A 的 dest 覆盖掉，
    A 收到 202 时记录就写成格2 的路径 —— 回调会把格1 的图落到格2 上。
    线程局部后，登记 → 发请求 → 收 202 → 写记录全在同一 worker 线程，天然隔离。
    """

    def __init__(self):
        self._local = threading.local()

    def _d(self):
        d = getattr(self._local, "asset", None)
        if d is None:
            d = {"id": "", "kind": "", "dest": ""}
            self._local.asset = d
        return d

    def update(self, *args, **kw):
        self._d().update(*args, **kw)

    def get(self, key, default=None):
        return self._d().get(key, default)


_ASYNC_ASSET = _ThreadLocalAsset()


def configure_async(callback_base="", key="", run_id="", async_dir="", mode="auto",
                    max_sync_seconds=0):
    """供其它出图脚本（⑥ studio_tenview / ⑧ agnes_keyframes）复用的异步开关。

    **参数可全部省略，回落到环境变量**——这是关键：⑥ 的调用链是
    pipeline_steps → character-refs.mjs → studio_tenview.py，中间隔着 node，
    逐个透传 CLI 参数要改 mjs；而 env 是自然继承的，一行都不用碰 node 层：

        SHUOHAO_IMG_CB_URL   回调地址
        SHUOHAO_IMG_CB_KEY   签名密钥
        SHUOHAO_IMG_RUN_ID   run id（拼 task_id）
        SHUOHAO_IMG_ASYNC_DIR 异步记录目录

    参数不全时**不启用**并返回 False（payload 一字不改）；启用返回 True。
    """
    global _ASYNC_CFG
    cb = (callback_base or os.environ.get("SHUOHAO_IMG_CB_URL") or "").strip()
    rid = (run_id or os.environ.get("SHUOHAO_IMG_RUN_ID") or "").strip()
    k = (key or os.environ.get("SHUOHAO_IMG_CB_KEY") or "").strip()
    adir = (async_dir or os.environ.get("SHUOHAO_IMG_ASYNC_DIR") or "").strip()
    if not (cb and rid and k):
        _ASYNC_CFG = None
        return False
    _ASYNC_CFG = {
        "callback_base": cb, "key": k, "run_id": rid,
        "dir": adir, "mode": mode or "auto",
        "max_sync_seconds": int(max_sync_seconds or 0),
    }
    return True


def async_asset(asset_id, kind="", dest=""):
    """标出「当前这张图」的身份与最终落盘路径（回调据此直写目标文件）。

    dest 必须是**绝对路径**且在 run 目录内：回调端只做「写这个文件」，
    不再猜 scene-props/ —— 这样同一套回调能同时服务场景/道具、③十视图单格、⑧关键帧。
    """
    _ASYNC_ASSET.update({"id": str(asset_id or ""), "kind": str(kind or ""),
                         "dest": str(dest or "")})


def async_task_id():
    """当前图的幂等键 `<run_id>@<asset_id>`；未启用/未登记时返回空串。"""
    if not _ASYNC_CFG:
        return ""
    aid = (_ASYNC_ASSET.get("id") or "").strip()
    if not aid:
        return ""
    return "%s@%s" % (_ASYNC_CFG["run_id"], aid)


def video_post_timeout():
    """视频提交的 HTTP 超时（P11 §2.4 / §7：提交阶段会被上游排队拖长，建议 ≥300s）。

    客户端提前断开**不会**取消网关侧提交，但我们会拿不到 `id`、连异步记录都写不出来，
    结果只能空等回调。所以宁可多等：默认 300s，`SHUOHAO_VIDEO_POST_TIMEOUT` 可调。
    实际生效值还会被 `_http` 用 `_remaining()`（--max-wait 预算）夹住。
    """
    try:
        n = int(str(os.environ.get("SHUOHAO_VIDEO_POST_TIMEOUT") or "").strip())
        if n > 0:
            return n
    except Exception:
        pass
    return 300


def video_task_wait():
    """告诉 8799「这个任务我愿意等多久」(秒)，网关据此判定任务超时。

    网关全局 `task_max_wait_sec` 是 900s，而这里收片只轮询 100×8s ≈ 800s：网关比我们
    多等两分钟，等于出一段没人接的片子。给 780 让它略早收手 —— 失败由网关明确回报
    （status=failed + 原因），而不是我们这边先超时、把任务丢在网关后台。
    `SHUOHAO_VIDEO_TASK_WAIT` 可调；只对 8799 传，直连上游不认这个字段。
    """
    try:
        n = int(str(os.environ.get("SHUOHAO_VIDEO_TASK_WAIT") or "").strip())
        if n > 0:
            return n
    except Exception:
        pass
    return 780



def video_poll_wait():
    """已提交后的收片预算（秒）。默认 900，`SHUOHAO_VIDEO_POLL_WAIT` 可调。

    与网关 `task_max_wait_sec=900` 对齐：实测 agnes 视频在队列积压时排队 4~7 分钟
    才出片（2026-12-10），旧的 240s 总预算必然在半路掐断，成品白白丢在网关侧。
    """
    try:
        n = int(str(os.environ.get("SHUOHAO_VIDEO_POLL_WAIT") or "").strip())
        if n > 0:
            return n
    except Exception:
        pass
    return 900



class AsyncSubmitted(Exception):
    """网关回了 202：图还在排队，稍后由网关回调落盘。**不是失败**，
    不能被故障转移链当成「这个模型挂了」而切下一个模型。"""

    def __init__(self, task_id, poll_url="", eta=0, raw=None, gw_base=""):
        self.task_id = task_id
        self.poll_url = poll_url
        self.eta = eta
        self.raw = raw or {}
        # 网关基址：回调丢失时用 poll_url 兜底拉结果（契约 §2.5「GET /v1/tasks/<id>」）
        self.gw_base = gw_base
        super().__init__("已提交异步生成 task_id=%s eta=%ss" % (task_id, eta))


def _gw_base_of(url):
    """从出图 URL 反推网关基址：.../v1/images/generations → ...（契约的 poll_url 以 /v1/ 起头）。"""
    try:
        s = str(url or "")
        i = s.find("/v1/")
        if i > 0:
            return s[:i]
        from urllib.parse import urlsplit
        sp = urlsplit(s)
        return "%s://%s" % (sp.scheme, sp.netloc) if sp.scheme else ""
    except Exception:
        return ""


def _async_token(key, task_id):
    import hashlib as _hl
    import hmac as _hm
    return _hm.new(str(key).encode("utf-8"), str(task_id).encode("utf-8"),
                   _hl.sha256).hexdigest()


_P10_BASES = None


def _p10_gateway_bases():
    """允许接 P10 异步字段的基址：config/models.json 里 media-gateway 的出图入口。

    直连上游（apihub.agnes-ai.com / api.openai.com / ark）**不支持**回调契约：
    它们会忽略 task_id/sync_callback_url，永远不会 POST 回来。若只凭 URL 含
    "/images" 就加字段，⑥⑧ 的 failover 链切到直连 agnes 时会白写一条 submitted
    记录，收口阶段空等满预算。所以白名单只认配置里的本地媒体网关。
    """
    global _P10_BASES
    if _P10_BASES is not None:
        return _P10_BASES
    bases = set()
    try:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        m = json.load(open(os.path.join(root, "config", "models.json"), encoding="utf-8"))
        for name, pr in (m.get("profiles") or {}).items():
            if name == "media-gateway-image" or "media-gateway" in str(pr.get("provider") or ""):
                b = str(pr.get("api_base") or (pr.get("image") or {}).get("api_base") or "").rstrip("/")
                if b:
                    bases.add(b)
    except Exception:
        pass
    _P10_BASES = bases
    return bases


def async_allowed_for_url(url):
    """该 URL 是否走 P10 异步契约。未启用回调或直连上游 → False（payload 一字不改）。

    除配置白名单外也放行本机回环端口：网关可能改端口（自测就用临时端口），
    而所有直连上游都是公网域名，不会被这条误伤。

    2026-11-26 起同时覆盖视频：网关 8799 侧「收字段 + 终态推送」已就绪，
    视频改走「提交即释放、回调落盘」，不再用一条连接死等 5~10 分钟。
    直连 agnes/openai/ark 视频端点仍被白名单挡在外面（它们不支持回调契约）。
    """
    if not _ASYNC_CFG:
        return False
    u = str(url or "").rstrip("/")
    # ComfyUI /prompt、LLM /chat 等绝不能被误判
    if "/images" not in u and "/videos" not in u:
        return False
    if any(u == b or u.startswith(b + "/") for b in _p10_gateway_bases()):
        return True
    try:
        return (urllib.parse.urlsplit(u).hostname or "").lower() in ("127.0.0.1", "localhost", "::1")
    except Exception:
        return False


def _async_payload_fields(for_video=False):
    """给请求体补上异步契约字段；未启用异步时返回空 dict（payload 一字不改）。

    **视频不发 `mode`**：8799 的 `normalize_video_params()` 里 `mode` 是「上游视频模式」
    （text/keyframe/reference），与 P10 契约里 `mode`（auto/sync/async）**同名不同义**。
    而且那个函数只要看到显式 `mode` 就走「只设 mode、不搬运 image」的分支 —— 我们
    `MediaGatewayVideoProvider` 正是为此刻意不传 mode（靠 `image` 在场自动推断）。
    升级过的网关会先 `strip_fields` 把 mode 剥掉、侥幸不冲突；但网关一旦回滚/未升级，
    我们注入的 `mode: "async"` 会被归一化成 `text` → **首帧 image 被丢弃、图生视频
    静默退化成文生视频**（⑨ 用 QC 通过帧当首帧等于白做）。
    视频网关其实**完全不读** `cb["mode"]`（202 只由 `sync_budget_sec` 决定），
    所以这个字段对视频零收益、只有风险 —— 直接不发。
    """
    if not _ASYNC_CFG or _ASYNC_CFG.get("disabled"):
        return {}
    aid = (_ASYNC_ASSET.get("id") or "").strip()
    if not aid:
        return {}
    task_id = "%s@%s" % (_ASYNC_CFG["run_id"], aid)
    out = {
        "task_id": task_id,
        "sync_callback_url": _ASYNC_CFG["callback_base"],
        "sync_callback_token": _async_token(_ASYNC_CFG["key"], task_id),
    }
    if not for_video:
        out["mode"] = _ASYNC_CFG.get("mode") or "auto"
    else:
        # P11（网关 docs/P11-VIDEO-SYNC-ASYNC.md §3.1）：视频的投递模式**必须**走
        # `delivery`（auto/sync/async），`mode` 是生成模式（text/keyframe/reference）。
        # 老网关不认 delivery 时会忽略它，此时靠下面 payload 里的 `wait=1` 保底快速返回。
        _d = str(_ASYNC_CFG.get("mode") or "async").strip().lower()
        out["delivery"] = _d if _d in ("auto", "sync", "async") else "async"
    try:
        mss = int(_ASYNC_CFG.get("max_sync_seconds") or 0)
    except Exception:
        mss = 0
    if mss > 0:
        out["max_sync_seconds"] = mss
    return out


def _async_check(resp, gw_base=""):
    """识别网关的 202/queued 响应 → 抛 AsyncSubmitted 让上层登记后继续下一张。"""
    if not _ASYNC_CFG or not isinstance(resp, dict):
        return
    obj = str(resp.get("object") or "")
    poll = resp.get("poll_url") or ""
    st = str(resp.get("status") or "").lower()
    if poll or obj.endswith(".task") or (obj.startswith("image.task")):
        # task_id 必须用**我方生成**的 <run_id>@<asset_id>：网关回包里的 id 是它自己的
        # 内部编号（img_xxx/shot-042），拿它当 task_id 会让回调无法路由回本 run。
        aid = (_ASYNC_ASSET.get("id") or "").strip()
        tid = ("%s@%s" % (_ASYNC_CFG["run_id"], aid)) if aid else ""
        if not tid:
            tid = str(resp.get("task_id") or resp.get("id") or "").strip()
        raise AsyncSubmitted(tid, poll, resp.get("eta_seconds") or 0, resp, gw_base)
    if st in ("queued", "pending", "running") and "task" in obj:
        aid = (_ASYNC_ASSET.get("id") or "").strip()
        tid = ("%s@%s" % (_ASYNC_CFG["run_id"], aid)) if aid else str(resp.get("id") or "")
        raise AsyncSubmitted(tid, poll, resp.get("eta_seconds") or 0, resp, gw_base)


def _async_record_submitted(err):
    """把已提交的异步任务落一条记录，供 pipeline_steps 轮询、8765 回调改终态。"""
    import time as _t
    d = _ASYNC_CFG.get("dir") if _ASYNC_CFG else None
    if not d:
        return None
    aid = (_ASYNC_ASSET.get("id") or "").strip()
    rec = {
        "task_id": err.task_id,
        "run_id": _ASYNC_CFG["run_id"],
        "asset_id": aid,
        "kind": _ASYNC_ASSET.get("kind") or "",
        "dest": _ASYNC_ASSET.get("dest") or "",
        "status": "submitted",
        "submitted_at": _t.time(),
        "eta_seconds": err.eta,
        "poll_url": err.poll_url,
        # P11 §6/§7：`/v1/tasks/<task_id>` 按我方 id 索引，网关重启把 vt_xxx 弄丢
        # （原生 poll_url 404）时还能靠它把成品捞回来，24h 内有效。
        "task_url": str((err.raw or {}).get("task_url") or ""),
        "delivery": str((err.raw or {}).get("delivery") or ""),
        "gw_base": getattr(err, "gw_base", "") or "",
        "source": "provider_gen",
    }
    try:
        os.makedirs(d, exist_ok=True)
        safe = str(err.task_id).replace("/", "_").replace("\\", "_")
        p = os.path.join(d, "%s.json" % safe)
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, indent=2)
        os.replace(tmp, p)
        return p
    except Exception as e:
        sys.stderr.write("  [warn] 异步记录落盘失败：%s\n" % e)
        return None


# ── HTTP 工具 ────────────────────────────────────────
def _http(method, url, payload=None, headers=None, timeout=300, tries=4, queue_fail_fast=False):
    import ssl
    last = None
    # 异步契约：只在「启用了回调 + 图片端点」时给请求体补字段，其它路径零扰动。
    # 网关尚未升级到新契约时可能因多出的字段回 400 —— 下面 400 分支会自动摘字段重试，
    # 保证「网关没升级 = 退回纯同步」，绝不会因为这次改造把 ④b 弄挂。
    _payload_async = None
    if payload is not None and async_allowed_for_url(url):
        # 视频不发 mode：网关侧 mode 是上游模式（text/keyframe/reference），
        # 注入 "async" 会在网关切 mode 后把 image 丢掉（详见 _async_payload_fields）。
        _extra = _async_payload_fields(for_video=("/videos" in str(url)))
        if _extra:
            _payload_async = dict(payload)
            _payload_async.update(_extra)
    _async_on = _payload_async is not None
    _tid_conflicted = False          # 409 只换一次 id，避免无限重提
    # P1：从请求头反推本次请求用的真实上游 key。免 key 网关不带 Authorization →
    # 反推出空串 → 记账全部跳过（「只记直连、经网关不记」，零调用点改动）。
    _key = key_from_headers(headers)
    # P72：本进程这一域的闸。开着就直接失败，别再把 4 次退避空烧掉。
    _cbs = _child_breaker(url)
    _cscope = _child_scope(url)
    _chost = urllib.parse.urlparse(url).netloc
    for i in range(tries):
        if _cbs is not None and _cbs.is_host_open(_chost):
            _open_fps = [f for f in _cbs.open_fps() if _cbs.host_of(f) == _cbs.norm_host(_chost)]
            _cbs.block()
            _child_journal(_cscope, fp=(_open_fps[0] if _open_fps else ""), host=_chost,
                           count=0, skipped=1, opened=True, note="已开闸，直接失败不再重试")
            raise RuntimeError("同因熔断：%s 已开闸，本次不再发起请求（%s）"
                               % (_chost, (_open_fps[0] if _open_fps else "同因失败")))
        _eff_payload = _payload_async if _async_on else payload
        rem = _remaining()
        if rem <= 0:
            raise RuntimeError("生成预算耗尽（max-wait），停止重试")
        # 单次请求也受预算约束，避免 urlopen 自己挂满 300s 把 fallback 机会吃光
        req_timeout = max(1, min(timeout, rem))
        data = json.dumps(_eff_payload).encode("utf-8") if _eff_payload is not None else None
        req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                raw = resp.read()
                # 成功即清零该 key 的失败计数 / 冷却（网络抖动不误伤）
                if _key:
                    KeyPool.note_success(_key)
                # P72：成功就把这台主机上的闸复位（只复位这台，别的主机照旧）
                if _cbs is not None:
                    _cbs.feed(True, host=_chost)
                try:
                    parsed = json.loads(raw.decode("utf-8"))
                except Exception:
                    return {"_raw": raw}
                if async_allowed_for_url(url):
                    _async_check(parsed, _gw_base_of(url))   # 202/queued → 抛 AsyncSubmitted
                # P0-3 usage 记账：成功响应抽 token 数落账本。缺 usage/记账失败全静默。
                if _note_usage is not None and isinstance(parsed, dict):
                    try:
                        _kind = "video" if "/videos" in str(url) else "image"
                        _model = str((payload or {}).get("model") or "") if isinstance(payload, dict) else ""
                        _note_usage(parsed, model=_model, kind=_kind)
                    except Exception:
                        pass
                return parsed
        except AsyncSubmitted:
            # 202 是在 `with urlopen` 的 try 块里抛出来的，若不在这里先接管，
            # 会被下面的 `except Exception` 当成网络抖动 → 重试 4 次 → 「HTTP 重试耗尽」，
            # 异步受理就被彻底吞掉（selftest 实测过这条）。
            raise
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            last = "HTTP %s: %s" % (e.code, body[:300])
            etype = ""
            retry_after = 0
            try:
                err = json.loads(body).get("error") or {}
                etype = str(err.get("type") or "")
                retry_after = int(err.get("retry_after_sec") or 0)
            except Exception:
                pass
            # P1：先按 HTTP 状态记账（在退避/抛异常之前，保证每次失败都被看到）
            if _key:
                _kind, _cd = classify_http(e.code, etype, retry_after)
                KeyPool.note_fail(_key, _kind, _cd)
            # 网关在「配额耗尽 / 无可用上游」时返回的 429 是终态，退避重试只会白等；
            # 立即抛专用异常，让故障转移链切到下一个模型（或让上层熔断）。
            if e.code == 429 and etype in NON_RETRYABLE_429:
                raise QuotaExhausted(last)
            # 400 + 本次带了异步字段 → 极可能是网关还不认识这几个字段（契约未部署）。
            # 立刻摘字段原样重试一次，并全局关闭本次进程的异步（后续图直接走同步）：
            # 宁可退回旧行为，也不能让 ④b 因为「网关没升级」整批失败。
            # 【必须判 body】2026-12-17 实测：网关把上游 400（images 超 5 张）原样包成
            # `HTTP 400` 返回，旧逻辑只要「400 + 异步开」就摘字段重试并关掉整进程异步，
            # 把「参考图超限」误诊成「网关不认异步字段」，还多打一次必败的请求。
            if e.code == 400 and _async_on and _is_async_field_400(last):
                _async_on = False
                if _ASYNC_CFG is not None:
                    _ASYNC_CFG["disabled"] = True   # 本进程后续图全部改走纯同步
                sys.stderr.write("  [warn] 网关对异步字段回 400，已摘除 task_id/sync_callback_url "
                                 "等字段改走纯同步（本次进程不再启用异步兜底）：%s\n" % last[:200])
                continue
            # P11 §4.4：409 task_id_conflict = 同一个 task_id 换了参数。最常见场景是
            # 「改过分镜/提示词后，在**同一个 run** 里重跑 ⑨」——task_id 是
            # <run_id>@<segment>，没变，但 prompt 变了 → 网关拒绝。
            # 契约要求「换了输入就换 id」（§7），这里自动加一次性后缀重提；
            # token 必须按新 id 重签（token = HMAC(key, task_id)），否则回调会被 401。
            if (e.code == 409 and _async_on and "/videos" in str(url) and _payload_async
                    and not _tid_conflicted):
                _tid_conflicted = True
                _old = str(_payload_async.get("task_id") or "")
                _new = "%s~r%d" % (_old, int(time.time()) % 100000)
                _payload_async["task_id"] = _new
                if _ASYNC_CFG and _ASYNC_CFG.get("key"):
                    _payload_async["sync_callback_token"] = _async_token(_ASYNC_CFG["key"], _new)
                sys.stderr.write("  [warn] task_id 冲突（同 run 改过参数），改用 %s 重提\n" % _new)
                continue
            if e.code in (429, 503):
                # 调用方自己管「等队列」节奏时不在这里退避：AgnesVideoProvider 的
                # _submit_video 用独立预算反复重提，内部 4 次退避只是白烧 150s。
                if queue_fail_fast and ("video_queue_full" in body or "queue is full" in body):
                    raise RuntimeError("视频队列满(503)：%s" % last[:200])
                # 【视频异步：队满立刻失败，不在本地空等】
                # 8799 的 503 是「上游视频队列已满，N 秒后再试」，等待只会在本进程里
                # 白睡 30~150s × 10 段（正是旧 bug 的另一种形态）。异步模式下没有
                # 「已提交」可言，直接抛出带 retry_after 的错误，让 ⑨ 快速跳过本段，
                # 队列腾出空间后由用户/下一轮重跑补上。
                if _async_on and "/videos" in str(url):
                    raise RuntimeError("上游视频队列已满（建议 %ss 后重试）：%s"
                                       % (retry_after or 30, last[:160]))
                wait = min(15 * (i + 1), 150)
                # 网关会在 503 里给出精确的 key 冷却剩余（retry_after_sec）。
                # 服务端已明确说「1s 后再来」时别按 15s 退避下限硬等；
                # 说「冷却 120s」时也别 15s 就去撞墙。以服务端值为准，封顶 150s。
                if retry_after > 0:
                    wait = min(retry_after, 150)
                if wait >= _remaining():
                    raise RuntimeError("需等待 %ds 才能重试，预算仅剩 %.0fs，停止等待"
                                       % (wait, max(0, _remaining())))
                # P72：先喂闸再睡。同一台主机第 N 次同因失败 → 不睡了，直接失败，
                # 让上层切下一个模型 / 让父进程按段失败处理（这正是"省下来的那 45s"）。
                if _cbs is not None:
                    _tripped = _cbs.feed(False, last, host=_chost)
                    _child_journal(_cscope, fp=_child_fp(last, _chost), host=_chost,
                                   count=1, opened=bool(_tripped),
                                   note="HTTP %s 第 %d 次" % (e.code, i + 1))
                    if _tripped:
                        raise RuntimeError("同因熔断：%s 连续 %d 次 HTTP %s，本次不再重试"
                                           % (_chost, i + 1, e.code))
                sys.stderr.write("  限流 %s，%ds 后重试(%d/%d)\n" % (e.code, wait, i + 1, tries))
                time.sleep(wait)
                continue
            # 终态失败（4xx / 非重试类）：不重试，但要让父进程的健康表看见。
            _child_journal(_cscope, fp=_child_fp(last, _chost), host=_chost, count=1,
                           note="HTTP %s 终态，未重试" % e.code)
            raise
        except Exception as e:
            last = str(e)
            # P1：网络层异常（超时 / 连接失败）也记账，走连败阈值
            if _key and not isinstance(e, urllib.error.HTTPError):
                _kind, _cd = classify_http(None)
                KeyPool.note_fail(_key, _kind, _cd)
            w = 8 * (i + 1)
            if w >= _remaining():
                raise RuntimeError("网络错误后需等待 %ds，预算不足：%s" % (w, last))
            # P72：网络层同因失败也喂闸（"这台主机连不上"和"这台主机 503"是两件事，
            # 指纹不同，所以各自成桶）。
            if _cbs is not None:
                _tripped = _cbs.feed(False, last, host=_chost)
                _child_journal(_cscope, fp=_child_fp(last, _chost), host=_chost,
                               count=1, opened=bool(_tripped),
                               note="网络错误第 %d 次" % (i + 1))
                if _tripped:
                    raise RuntimeError("同因熔断：%s 连续 %d 次网络错误，本次不再重试：%s"
                                       % (_chost, i + 1, last[:160]))
            time.sleep(w)
    raise RuntimeError("HTTP 重试耗尽: %s" % last)


def _download(url, headers, timeout=600):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _extract_image_bytes(resp, headers):
    """从生成响应里取出图片字节，所有候选来源逐一兜底，任一失败不再直接抛错。

    8798 会把上游图片落盘，并同时返回 data[].url、saved[].local_path、
    saved[].local_url。旧版只试 data[0].url 一次就抛异常 —— 而网关拼 local_url
    时依赖 CFG['host']（comfyui 分支的默认值曾写成 ``127.0.0.`` 少一位），
    host 配错就会让整帧生成失败。现在按「内联 → 各 URL → 本地路径」逐项尝试：

      b64_json → data[].url → saved[].local_url → 顶层 url → saved[].local_path

    网关与本项目同机时 local_path 可直接读；跨机部署时它是相对网关 cwd 的路径，
    读不到也无妨（前面的 URL 已经成功）。直连 agnes / openai / ark 的响应没有
    saved 字段，成功路径与旧版逐字一致。
    """
    resp = resp or {}
    items = [x for x in (resp.get("data") or []) if isinstance(x, dict)]
    saved = [s for s in (resp.get("saved") or [])
             if isinstance(s, dict) and s.get("ok") is not False]
    errs = []

    for it in items:
        if it.get("b64_json"):
            return base64.b64decode(it["b64_json"])

    urls = []
    for it in items:
        if it.get("url"):
            urls.append(it["url"])
    for s in saved:
        if s.get("local_url") and s["local_url"] not in urls:
            urls.append(s["local_url"])
    if resp.get("url") and resp["url"] not in urls:
        urls.append(resp["url"])
    for u in urls:
        try:
            data = _download(u, headers)
            if data:
                return data
        except Exception as e:
            errs.append("%s -> %s" % (str(u)[:120], str(e)[:100]))

    for s in saved:
        lp = s.get("local_path")
        if not lp:
            continue
        try:
            fp = Path(lp)
            if fp.exists():
                data = fp.read_bytes()
                if data:
                    return data
        except Exception as e:
            errs.append("%s -> %s" % (str(lp)[:120], str(e)[:100]))

    raise RuntimeError("图片接口返回无图像%s: %s" % (
        ("（候选均失败：%s）" % "; ".join(errs[:3])) if errs else "",
        json.dumps(resp, ensure_ascii=False)[:300]))


# ── 网关响应缓存绕过（单项重出专用）────────────────────────────────
# 现象：关键帧「重出」点了没反应、网关监控无调用记录、图片不换。
# 根因：本地图片网关（8765 之外的 8798 enhanced-gateway）对 openai 请求按
#   sha256(model + prompt + temperature + top_p + n + size + ...) 做响应缓存，
#   命中即短路、不转发上游。重出时 prompt 一字不变 → 永远命中旧图。
#   （分镜里两个镜头若 frame/shot 完全相同，正常出图也会撞成同一张图。）
# 抓点：网关缓存 key 纳入 temperature，但网关组装上游 fwd 时**不透传** temperature
#   （image-gateway.py 的 fwd 只带 prompt/n/size/seed/img2img 等），因此给请求加一个
#   变化的 temperature 既能强制 cache miss，又不改变 agnes 实际收到的出图语义。
# 用法：调用方（agnes_keyframes.py 的 --force 重出）设置环境变量
#   SHUOHAO_IMG_CACHE_SALT 为一个随机串；本函数把它稳定映射成 (0.01,0.99) 的小数。
#   不设该变量时返回 None → payload 不变 → 正常出图继续吃缓存（省额度），零副作用。
def _gw_cache_buster_temperature():
    salt = os.environ.get("SHUOHAO_IMG_CACHE_SALT") or ""
    if not salt:
        return None
    import hashlib as _hl
    # 保留 6 位小数、避开 0/1 端点；不同 salt → 不同值 → 不同缓存 key
    return round(0.01 + (int(_hl.md5(salt.encode("utf-8")).hexdigest(), 16) % 980000) / 1000000.0, 6)


# ── provider 适配器 ──────────────────────────────────
# 【入站参考图硬上限】agnes-image-2.5-flash 的 /v1/images/generations 单次最多 6 张
# 输入图，超了整请求 400（`too many input images: N provided, at most 6 allowed`），
# 连「少喂几张也能画」的机会都没有。调用方（如 ⑧ 关键帧群戏镜头）可能算出 7-8 张，
# 这里兜最后一道，保证任何调用路径都不会把「超限」变成整帧失败。
# 只截尾部、不改顺序；调用方仍应自己按优先级选图，否则提示词里的「图N」编号会对不上。
MAX_AGNES_INPUT_IMAGES = 6

# 【视频入站参考图上限】与图片不是同一个预算：agnes /v1/videos 的 images 只收 5 张，
# 第 6 张直接整请求 400（`images cannot contain more than 5 items` / `images 数量不能超过 5`，
# 2026-12-17 实测，两个域名同口径）。此前沿用图片的 6 张预算 → 一段 6 图的关键帧
# 全部整段失败，且 400 被当成可重试错误在 key/域名之间轮询，白烧 1~3 分钟。
# 数字的唯一来源在 scripts/video_caps.py（模型媒体能力表），这里只做引用，别再另写一份。
try:
    from video_caps import MAX_VIDEO_REF_IMAGES as MAX_AGNES_VIDEO_IMAGES
except ImportError:  # 单文件复制出去用时的兜底
    MAX_AGNES_VIDEO_IMAGES = 5


def _cap_refs_for_model(refs, model_id):
    if not refs or "agnes" not in str(model_id or "").lower():
        return refs
    if len(refs) <= MAX_AGNES_INPUT_IMAGES:
        return refs
    sys.stderr.write("  [warn] 参考图 %d 张超过 %s 上限 %d 张，已截断尾部 %d 张\n"
                     % (len(refs), model_id, MAX_AGNES_INPUT_IMAGES,
                        len(refs) - MAX_AGNES_INPUT_IMAGES))
    return refs[:MAX_AGNES_INPUT_IMAGES]


def _cap_video_refs(refs, model_id, limit=None):
    """视频多图参考的硬上限裁剪：超限时**从头部开始丢**，保住尾部的人物+场景。

    ⑨ 的组图顺序是「（可选）关键帧 → 人物… → 场景」。2026-12-17 用户拍板的优先级：
    人物定妆与场景图是身份/陈设一致性的唯一来源，先占满预算；关键帧只锁起始构图，
    属于增量信息——人物+场景已经吃满上限就不加关键帧，绝不为了保关键帧去砍人物。
    因此超限时尾部（场景 + 尽可能多的人物）必须保留，丢掉的是队首的关键帧。

    这是**兜底**（正常路径由 webapp/board_video._assemble_ref_list 按角色预算组好），
    防止 CLI 单段重跑/旁路把 6 张塞进来整段 400。上限默认 agnes 视频 5 张
    （`MAX_AGNES_VIDEO_IMAGES`），非 agnes 引擎原样返回。
    """
    if not refs:
        return refs
    cap = int(limit or MAX_AGNES_VIDEO_IMAGES)
    if "agnes" not in str(model_id or "").lower():
        return refs
    if len(refs) <= cap:
        return refs
    keep = list(refs[-cap:])
    sys.stderr.write("  [warn] 视频参考图 %d 张超过 %s 上限 %d 张，已丢队首 %d 张"
                     "（人物+场景优先，关键帧让位）\n"
                     % (len(refs), model_id, cap, len(refs) - len(keep)))
    return keep


class ImageProvider:
    """图片生成基类。子类实现 _generate_with_key(prompt, neg, size) -> bytes。"""
    kind = "image"
    # 是否接收单独的「身份参考图」（IP-Adapter 只锁人脸，不能用场景图）。
    # 「是否支持参考图」由子类是否覆写 generate_with_refs 决定，不另设标记免得漂移。
    wants_id_ref = False

    def __init__(self, api_base, model_id, endpoint, pool, manifest=None):
        self.api_base = api_base.rstrip("/")
        self.model_id = model_id
        self.endpoint = endpoint
        self.pool = pool
        # 声明式合同（config/models.json profiles.*.manifest）。
        # 未注入时 _auth_headers 退回历史硬编码行为，逐字等价，老调用方零改动。
        self.manifest = manifest or {}

    def _auth_headers(self, key):
        """按 manifest.auth 生成鉴权头。无 manifest = bearer（旧行为）。

        媒体网关（8798/8799）声明 auth=none → 不带 Authorization（与旧版逐字一致）；
        fal.ai 声明 auth=key → `Key <key>`；其余 bearer → `Bearer <key>`。
        """
        h = {"Content-Type": "application/json"}
        h.update(_mf_auth_header(self.manifest, key))
        return h

    def generate(self, prompt, neg, size):
        return with_key_rotation(
            self.pool, lambda k: self._generate_with_key(k, prompt, neg, size), tag="出图")

    def generate_with_refs(self, prompt, neg, size, refs_b64):
        """安全兜底：⑧ 关键帧无条件调用本方法，以前基类没实现 → AttributeError
        被 failover 吞掉并把整个 provider 标 dead（comfyui_local 实测）。
        现在统一退化为纯文生图并写明日志，绝不让「不支持参考图」变成静默失败。"""
        if refs_b64:
            sys.stderr.write("  [warn] %s 不支持参考图协议，忽略 %d 张参考图，退化为纯文生图\n"
                             % (type(self).__name__, len(refs_b64)))
        return self.generate(prompt, neg, size)

    def _generate_with_key(self, key, prompt, neg, size):
        raise NotImplementedError


class AgnesImageProvider(ImageProvider):
    def _generate_with_key(self, key, prompt, neg, size):
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        full = prompt + ((" | Avoid: " + neg) if neg else "")
        # 不要强制 response_format=b64_json：agnes 图片接口在该模型上强制内联会返回
        # 空的 b64_json（同时也不给 url）。不传该字段时 agnes 会返回可用的 url，下面走 url 分支下载。
        payload = {"model": self.model_id, "prompt": full, "size": size, "n": 1}
        headers = self._auth_headers(key)
        resp = _http("POST", url, payload, headers, timeout=180)
        return _extract_image_bytes(resp, headers)

    def generate_with_refs(self, prompt, neg, size, refs_b64):
        """带参考图生成（关键帧用）。agnes 参考图走 extra_body.image；强制 b64_json 直接拿字节。"""
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        full = prompt + ((" | Avoid: " + neg) if neg else "")
        payload = {"model": self.model_id, "prompt": full, "size": size, "n": 1,
                   "response_format": "b64_json"}
        if refs_b64:
            payload["extra_body"] = {"image": _cap_refs_for_model(refs_b64, self.model_id)}

        def _go(key):
            headers = self._auth_headers(key)
            resp = _http("POST", url, payload, headers, timeout=180)
            return _extract_image_bytes(resp, headers)

        return with_key_rotation(self.pool, _go, tag="出图(参考图)")


class OpenAIImageProvider(ImageProvider):
    def _generate_with_key(self, key, prompt, neg, size):
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        full = prompt + ((" | Avoid: " + neg) if neg else "")
        payload = {"model": self.model_id, "prompt": full, "size": size, "n": 1, "response_format": "b64_json"}
        headers = self._auth_headers(key)
        resp = _http("POST", url, payload, headers, timeout=180)
        return _extract_image_bytes(resp, headers)

    def generate_with_refs(self, prompt, neg, size, refs_b64):
        """OpenAI 兼容：参考图放顶层 image（数组）。"""
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        full = prompt + ((" | Avoid: " + neg) if neg else "")
        payload = {"model": self.model_id, "prompt": full, "size": size, "n": 1, "response_format": "b64_json"}
        if refs_b64:
            payload["image"] = refs_b64

        def _go(key):
            headers = self._auth_headers(key)
            resp = _http("POST", url, payload, headers, timeout=180)
            return _extract_image_bytes(resp, headers)

        return with_key_rotation(self.pool, _go, tag="出图(参考图)")

class ArkImageProvider(ImageProvider):
    """火山方舟 豆包 Seedream 系列。图生图参考图放顶层 image（URL/base64 数组）；
    文生图用 size 字段（2K/1024x1024 等）。本适配器用于场景/道具出图（纯文生图，不带参考图）。"""
    def _generate_with_key(self, key, prompt, neg, size):
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        full = prompt + ((" | Avoid: " + neg) if neg else "")
        sz = size or "2K"
        if sz not in ("2K", "4K") and not sz.startswith("2048") and not sz.startswith("1024"):
            sz = "2K"
        payload = {"model": self.model_id, "prompt": full, "n": 1, "size": sz, "response_format": "url"}
        headers = self._auth_headers(key)
        resp = _http("POST", url, payload, headers, timeout=180)
        return _extract_image_bytes(resp, headers)

    def generate_with_refs(self, prompt, neg, size, refs_b64):
        """火山 Seedream：参考图放顶层 image（数组）。"""
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        full = prompt + ((" | Avoid: " + neg) if neg else "")
        sz = size or "2K"
        if sz not in ("2K", "4K") and not sz.startswith("2048") and not sz.startswith("1024"):
            sz = "2K"
        payload = {"model": self.model_id, "prompt": full, "n": 1, "size": sz, "response_format": "url"}
        if refs_b64:
            payload["image"] = refs_b64

        def _go(key):
            headers = self._auth_headers(key)
            resp = _http("POST", url, payload, headers, timeout=180)
            return _extract_image_bytes(resp, headers)

        return with_key_rotation(self.pool, _go, tag="出图(参考图)")


def _gw_ref_uri(ref):
    """把 ⑧ 的 refs_b64（裸 base64）规范成本地媒体网关接受的 dataURI。

    8798 入站契约是顶层 image / image_url，值可为 base64 字符串、URL 或本地绝对路径；
    ③ 十视图一直传 ``data:image/png;base64,...``，这里与它对齐，避免上游把一长串
    裸 base64 误判成本地路径。已是 dataURI / URL / 本地路径的原样返回，方便以后混用。
    """
    s = str(ref or "").strip()
    if not s:
        return ""
    low = s.lower()
    if low.startswith(("data:", "http://", "https://", "file://")):
        return s
    if (len(s) > 1 and s[1] == ":") or s.startswith(("/", "\\", "./", "../")):
        return s
    if low.endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif")):
        return s
    return "data:image/png;base64," + s


class MediaGatewayImageProvider(ImageProvider):
    """本地 media-gateway 图片服务（8798）。OpenAI/Agnes 兼容 /v1/images/generations。

    关键差异（与视频网关不同）：8798 **不读取入站 Authorization** —— 上游 key 一律取组内
    成员自己的凭证（image-gateway.py::handle_image 里 headers["Authorization"] 来自
    m["_key"]）。因此本适配器不发送 Authorization 头，避免把无意义的 key 混进请求；
    MediaGatewayVideoProvider 则需要一个非空占位 key，两者策略相反。
    （旧注释称网关会转发入站头、失效 key 会 401，与当前实现不符，已更正。）

    响应可能含：data[].url / data[].b64_json / saved[].local_path /
    saved[].local_url / 顶层 url，由 _extract_image_bytes 逐项兜底。
    """
    def _gateway_payload(self, prompt, neg, size):
        payload = {"model": self.model_id, "prompt": prompt, "size": size, "n": 1}
        # 单项重出：带 salt 时注入 temperature 让网关缓存 miss（不改出图语义，见上方说明）
        _temp = _gw_cache_buster_temperature()
        if _temp is not None:
            payload["temperature"] = _temp
        return payload

    def _generate_with_key(self, key, prompt, neg, size):
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        full = prompt + ((" | Avoid: " + neg) if neg else "")
        payload = self._gateway_payload(full, neg, size)
        # 关键：本地网关免 key，不带 Authorization 头，由网关自身上游 key 出图
        headers = {"Content-Type": "application/json"}
        resp = _http("POST", url, payload, headers, timeout=180)
        return _extract_image_bytes(resp, headers)

    def generate_with_refs(self, prompt, neg, size, refs_b64):
        """本地网关带参考图：8798 的**入站**契约是顶层 image / image_url 数组。

        image-config.json → agnes-image.img2img = {"field":"extra_body.image",
        "as_array":true, "collect_from":["image","image_url"]}：网关自己调用
        pack_img2img() 从顶层字段收集参考图，再翻译成上游 agnes 的
        extra_body.image。旧版这里直接塞入站 extra_body（那是 **agnes 直连**
        协议），而网关全文不读入站 extra_body → ⑧ 全部关键帧的「场景图 +
        角色定妆图」被静默丢弃，实际退化成纯文生图。直连 agnes 的
        AgnesImageProvider 仍走 extra_body.image，两者不能混用。
        """
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        full = prompt + ((" | Avoid: " + neg) if neg else "")
        # 不发 response_format：agnes-image 组 supports_response_format=false，
        # 网关组装上游 fwd 时会剥掉该字段；强制 b64_json 反而可能拿到空的 b64_json。
        # ③ 十视图传的是 "url"，这里索性不传，让网关/上游按默认返回可用 url。
        payload = self._gateway_payload(full, neg, size)
        if refs_b64:
            payload["image"] = [_gw_ref_uri(r)
                                for r in _cap_refs_for_model(refs_b64, self.model_id) if r]
        headers = {"Content-Type": "application/json"}
        resp = _http("POST", url, payload, headers, timeout=180)
        return _extract_image_bytes(resp, headers)


def is_reachable(base_url, timeout=3):
    """轻量连通性检查：网关挂了就不浪费每帧重试。返回 True/False。

    三个本地网关（8797/8798/8799）的官方健康检查都是 ``GET /healthz``，会返回
    ``{"ok": true, "service": ...}``；``/`` 只是端点索引页。纯 host 入参时优先探
    /healthz、失败再回退 /（兼容老版本/自建服务）。若调用方已经给了具体路径
    （如 ComfyUI 的 /system_stats、网关的 /status），则原样探测，绝不改写 URL。
    """
    base = (base_url or "").rstrip("/")
    if not base:
        return False
    has_path = bool(urllib.parse.urlsplit(base).path.strip("/"))
    candidates = [base] if has_path else [base + "/healthz", base + "/"]
    for u in candidates:
        try:
            req = urllib.request.Request(u, method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if getattr(resp, "status", 200) < 500:
                    return True
        except Exception:
            continue
    return False


# ── ComfyUI 动态 checkpoint / IP-Adapter 身份锁 ───────
# ComfyUI 是工作流引擎，没有「某个模型 id」的概念：用户在界面里加载的 checkpoint
# 才决定能出什么图。历史代码把 ckpt_name 写死成 your_image_model.safetensors /
# your_video_model.safetensors 占位符，导致 /prompt 必然 400 —— 本机实测 ComfyUI
# 真实加载的是 sd_xl_base_1.0.safetensors，换成它 POST 立刻 200。
# 运行时探测真实列表并缓存（每次 ④b/⑨ 都是新进程，不会读到过期状态）。
#
# IP-Adapter 是「事前」锁身份：给扩散模型加一条独立图像特征通路，把参考人的
# 身份向量注入每一步去噪；云端 API 的 image 参数只是语义参考，模型看一眼再重画。
# 本机 6GB 显存 + 8188 未启动 + 权重不在盘上，因此这里**只落接入骨架**：
#   * enabled=false → build_comfy_workflow 产出与旧版逐字一致的 7 节点图；
#   * enabled=true  → 上传身份参考图并追加 IP-Adapter 节点；
#   * 启用但插件/模型未就绪 → 明确抛错，绝不静默退化（避免「以为锁住了」）。
# 模型名、节点名全部放 config/models.json，代码不写死任何权重文件名。
_COMFY_CKPT_CACHE = {}
_COMFY_OBJ_CACHE = {}
_COMFY_NODES_CACHE = {}
_COMFY_IPA_OK_CACHE = {}

_COMFY_IPA_DEFAULTS = {
    "enabled": False, "faceid": False, "auto_pick": True,
    "ipadapter_file": "", "clip_vision": "",
    "weight": 0.8, "start_at": 0.0, "end_at": 1.0,
    "weight_faceidv2": 1.0, "weight_type": "standard",
    "insightface_provider": "CPU", "subfolder": "character-refs",
    "nodes": {
        "load_image": "LoadImage",
        "clip_vision_loader": "CLIPVisionLoader",
        "ipadapter_loader": "IPAdapterModelLoader",
        "apply": "IPAdapterApply",
        "insightface_loader": "InsightFaceLoader",
    },
}


def _read_models_cfg():
    """读 config/models.json；缺文件/坏 JSON 一律返回空 dict，不抛。"""
    try:
        return json.loads(MODELS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def comfy_ipa_config(models_cfg=None):
    """读 profiles.comfyui_local.image.ipadapter → 归一化配置（默认 enabled=False）。

    纯函数：不连服务、不写盘。models_cfg 可显式传入便于离线验证。
    """
    if models_cfg is None:
        models_cfg = _read_models_cfg()
    try:
        ipa = ((((models_cfg.get("profiles") or {}).get("comfyui_local") or {})
                .get("image") or {}).get("ipadapter") or {})
    except Exception:
        ipa = {}
    if not isinstance(ipa, dict):
        ipa = {}
    d = copy.deepcopy(_COMFY_IPA_DEFAULTS)
    for k, v in ipa.items():
        if k == "nodes" and isinstance(v, dict):
            d["nodes"].update({kk: vv for kk, vv in v.items() if vv})
        elif k in d and v is not None:
            d[k] = v
    for flag in ("enabled", "faceid", "auto_pick"):
        d[flag] = bool(d[flag])
    # FaceID 是另一套 apply 节点；用户没显式改写节点名时自动切过去
    if d["faceid"] and not (isinstance(ipa.get("nodes"), dict) and ipa["nodes"].get("apply")):
        d["nodes"]["apply"] = "IPAdapterApplyFaceID"
    return d


def _comfy_object_options(api_base, node_class, input_name, retries=3, timeout=20):
    """GET /object_info/<node_class> → 取 required[input_name] 的可选值列表。

    ComfyUI 在 SDXL 推理期间 /object_info 会明显变慢甚至超时（本机 6GB 卡实测），
    所以给 20s 超时 + 退避重试，避免「服务明明活着、只是忙」被误判成不可用。
    """
    base = (api_base or "").rstrip("/")
    ck = (base, node_class, input_name)
    if ck in _COMFY_OBJ_CACHE:
        return _COMFY_OBJ_CACHE[ck]
    last = None
    for attempt in range(max(1, retries)):
        try:
            req = urllib.request.Request(base + "/object_info/" + node_class, method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as r:
                d = json.load(r)
            node = (d.get(node_class) or {}).get("input") or {}
            opts = (node.get("required") or {}).get(input_name) or []
            vals = [c for c in (opts[0] if opts and isinstance(opts[0], list) else [])
                    if isinstance(c, str) and c.strip()]
            if not vals:
                raise RuntimeError("ComfyUI 节点 %s 的 %s 无可用选项" % (node_class, input_name))
            _COMFY_OBJ_CACHE[ck] = vals
            return vals
        except RuntimeError:
            raise
        except Exception as e:
            last = e
            if attempt < max(1, retries) - 1:
                time.sleep(2)
    raise RuntimeError("ComfyUI 未启动、未加载模型或正忙，无法读取 %s 的 %s（%s）"
                       % (node_class, input_name, str(last)[:160]))


def _comfy_nodes(api_base, timeout=20):
    """GET /object_info（全量）→ 已注册节点 class_type 集合；读不到返回 None。"""
    base = (api_base or "").rstrip("/")
    if base in _COMFY_NODES_CACHE:
        return _COMFY_NODES_CACHE[base]
    try:
        with urllib.request.urlopen(base + "/object_info", timeout=timeout) as r:
            d = json.load(r)
        names = set(k for k in (d or {}).keys() if isinstance(k, str))
        if not names:
            return None
        _COMFY_NODES_CACHE[base] = names
        return names
    except Exception:
        return None


def _comfy_ckpt(api_base):
    """返回 ComfyUI 当前已加载的第一个 checkpoint 名；未启动/未加载时抛可读错误。"""
    base = (api_base or "").rstrip("/")
    if base in _COMFY_CKPT_CACHE:
        return _COMFY_CKPT_CACHE[base]
    cps = _comfy_object_options(base, "CheckpointLoaderSimple", "ckpt_name", retries=3)
    pick = cps[0]
    sys.stderr.write("  [comfyui] 使用已加载 checkpoint: %s（共 %d 个）\n" % (pick, len(cps)))
    _COMFY_CKPT_CACHE[base] = pick
    return pick


def comfy_local_ready(models_cfg=None, timeout=3):
    """comfyui_local 通道可用性：8188 是否可达。返回 (ok, reason)。

    ⑥/⑧ 以前只凭「profile 名 == comfyui_local」就放行，8188 没起时白跑一整轮
    出图才失败；这里统一提供探针，供 pipeline_steps / agnes_keyframes 共用。
    """
    if models_cfg is None:
        models_cfg = _read_models_cfg()
    try:
        base = ((((models_cfg.get("profiles") or {}).get("comfyui_local") or {})
                 .get("api_base")) or "http://127.0.0.1:8188").rstrip("/")
    except Exception:
        base = "http://127.0.0.1:8188"
    ok = is_reachable(base + "/system_stats", timeout=timeout)
    return ok, ("" if ok else "ComfyUI %s 未启动或不可达" % base)


def comfy_ipa_resolve(api_base, ipa):
    """启用 IP-Adapter 前的就绪探测 + 模型名解析。返回 (resolved_ipa | None, reason)。

    * 未启用 → (None, 原因)，调用方据此走原 7 节点工作流（默认行为 100% 不变）
    * 启用但插件/模型不全 → (None, 具体缺什么)，调用方应抛错而非静默降级
    * 全部就绪 → (resolved, 'ok')，resolved 里 ipadapter_file / clip_vision 已填实
    成功结果按 (api_base, 配置签名) 缓存，批量出图时不重复打 /object_info。
    """
    if not ipa or not ipa.get("enabled"):
        return None, "IP-Adapter 未启用（走原纯文生图工作流）"
    base = (api_base or "").rstrip("/")
    sig = json.dumps(ipa, sort_keys=True, ensure_ascii=False)
    ck = (base, sig)
    if ck in _COMFY_IPA_OK_CACHE:
        return _COMFY_IPA_OK_CACHE[ck], "ok"
    if not is_reachable(base + "/system_stats", timeout=3):
        return None, "ComfyUI 8188 未启动或不可达（%s）" % (base or "<空 api_base>")
    nodes = _comfy_nodes(base)
    if nodes is None:
        return None, "ComfyUI /object_info 不可读（IP-Adapter 插件未装或服务正忙）"
    nd = ipa.get("nodes") or _COMFY_IPA_DEFAULTS["nodes"]
    required = [nd["load_image"], nd["clip_vision_loader"], nd["ipadapter_loader"], nd["apply"]]
    if ipa["faceid"]:
        required.append(nd["insightface_loader"])
    missing = [n for n in required if n not in nodes]
    if missing:
        return None, ("ComfyUI 缺少 IP-Adapter 节点（%s）；请装 comfyui_ipadapter_plus，"
                      "或在 models.json 的 ipadapter.nodes 里改成实际节点名" % ", ".join(missing))
    resolved = dict(ipa)
    for key, node, inp in (("ipadapter_file", nd["ipadapter_loader"], "ipadapter_file"),
                           ("clip_vision", nd["clip_vision_loader"], "clip_name")):
        want = str(resolved.get(key) or "").strip()
        try:
            opts = _comfy_object_options(base, node, inp, retries=1)
        except Exception as e:
            return None, "ComfyUI 无法读取 %s 的 %s：%s" % (node, inp, str(e)[:160])
        if want:
            if want not in opts:
                return None, ("models.json 里 ipadapter.%s=%s 不在 ComfyUI 可用列表（%s）"
                              % (key, want, ", ".join(opts[:4])))
        else:
            if not ipa["auto_pick"]:
                return None, "ipadapter.%s 未填且 auto_pick=false" % key
            want = opts[0]
            sys.stderr.write("  [comfyui] IP-Adapter 自动选用 %s=%s\n" % (key, want))
        resolved[key] = want
    _COMFY_IPA_OK_CACHE[ck] = resolved
    return resolved, "ok"


def _decode_b64_image(s):
    """兼容纯 base64（agnes_keyframes）与 data:image/...;base64,（board.py）两种格式。"""
    if not s:
        return b""
    txt = str(s)
    if txt.lstrip().lower().startswith("data:") and "," in txt:
        txt = txt.split(",", 1)[1]
    try:
        return base64.b64decode(txt)
    except Exception:
        return b""


def upload_comfy_image(api_base, image_bytes, filename="id-ref.png", subfolder="character-refs"):
    """POST /upload/image，返回 LoadImage 可用的名字（含 subfolder）。

    ComfyUI 的 input 目录全局共享，overwrite=true 时同名参考图会被另一个任务覆盖
    （各任务都有 ten-view.v1.png / mob-sheet.v1.png），于是 A 的工作流读到 B 的图
    —— 人物直接串台。沿用 models.mjs 的约定：用内容哈希做前缀。
    """
    if not image_bytes:
        raise RuntimeError("参考图为空，无法上传 ComfyUI")
    digest = hashlib.sha256(image_bytes).hexdigest()[:12]
    safe = re.sub(r"[^\w.\-]", "_", os.path.basename(filename or "id-ref.png")) or "id-ref.png"
    name = "%s_%s" % (digest, safe)
    boundary = "----shuohao" + hashlib.sha256(image_bytes + name.encode("utf-8")).hexdigest()[:16]
    def _field(k, v):
        return ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                % (boundary, k, v)).encode("utf-8")
    body = b"".join([
        _field("subfolder", subfolder),
        _field("type", "input"),
        _field("overwrite", "true"),
        ("--%s\r\nContent-Disposition: form-data; name=\"image\"; filename=\"%s\"\r\n"
         "Content-Type: image/png\r\n\r\n" % (boundary, name)).encode("utf-8"),
        image_bytes,
        ("\r\n--%s--\r\n" % boundary).encode("utf-8"),
    ])
    req = urllib.request.Request(
        (api_base or "").rstrip("/") + "/upload/image", data=body,
        headers={"Content-Type": "multipart/form-data; boundary=%s" % boundary}, method="POST")
    with urllib.request.urlopen(req, timeout=120) as r:
        up = json.loads(r.read().decode("utf-8"))
    got = up.get("name") or name
    sub = up.get("subfolder") or subfolder
    return ("%s/%s" % (sub, got)) if sub else got


def build_comfy_workflow(prompt, neg, w, h, ckpt, seed=None, *,
                         ref_filename=None, ipa=None, steps=20, cfg=7.0):
    """纯函数：构造 ComfyUI /prompt 工作流。

    ipa 为 None / enabled=False / 无 ref_filename 时，返回与旧版**逐字一致**的
    7 节点纯文生图工作流（3/5/6/7/10/11/12），保证默认零行为变化。
    启用时追加 20=LoadImage / 21=CLIPVisionLoader / 22=IPAdapterModelLoader /
    24=IPAdapterApply（FaceID 再加 23=InsightFaceLoader），并把 KSampler.model
    从 checkpoint 直连接改到 apply 节点输出 —— 身份向量由此进入每一步去噪。
    """
    if seed is None:
        seed = int(time.time()) % 1_000_000_000
    wf = {
        "3": {"class_type": "KSampler", "inputs": {"seed": seed, "steps": steps, "cfg": cfg,
              "sampler_name": "euler", "scheduler": "normal", "denoise": 1.0,
              "model": ["5", 0], "positive": ["6", 0], "negative": ["7", 0],
              "latent_image": ["10", 0]}},
        "5": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["5", 1]}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"text": neg or "worst quality, low quality", "clip": ["5", 1]}},
        "10": {"class_type": "EmptyLatentImage", "inputs": {"batch_size": 1, "height": int(h), "width": int(w)}},
        "11": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["5", 2]}},
        "12": {"class_type": "SaveImage", "inputs": {"images": ["11", 0]}},
    }
    if not (ipa and ipa.get("enabled") and ref_filename):
        return wf
    nd = ipa.get("nodes") or _COMFY_IPA_DEFAULTS["nodes"]
    wf["20"] = {"class_type": nd["load_image"], "inputs": {"image": ref_filename}}
    wf["21"] = {"class_type": nd["clip_vision_loader"], "inputs": {"clip_name": ipa.get("clip_vision", "")}}
    wf["22"] = {"class_type": nd["ipadapter_loader"], "inputs": {"ipadapter_file": ipa.get("ipadapter_file", "")}}
    ai = {
        "ipadapter": ["22", 0], "clip_vision": ["21", 0], "image": ["20", 0],
        "model": ["5", 0], "weight": float(ipa.get("weight", 0.8)),
        "start_at": float(ipa.get("start_at", 0.0)), "end_at": float(ipa.get("end_at", 1.0)),
        "weight_type": ipa.get("weight_type", "standard"),
    }
    if ipa.get("faceid"):
        wf["23"] = {"class_type": nd["insightface_loader"],
                    "inputs": {"provider": ipa.get("insightface_provider") or "CPU"}}
        ai["insightface"] = ["23", 0]
        ai["faceid_v2"] = True
        ai["weight_faceidv2"] = float(ipa.get("weight_faceidv2", 1.0))
    wf["24"] = {"class_type": nd["apply"], "inputs": ai}
    wf["3"]["inputs"]["model"] = ["24", 0]
    return wf


def comfy_submit_and_wait(api_base, workflow, retries=3, poll_limit=120):
    """提交 /prompt 并轮询 /history 取图。provider_gen 与 studio_tenview 共用一份，
    避免两处各写一遍轮询再次漂移（历史上正是这样留下占位 checkpoint 的）。"""
    base = (api_base or "").rstrip("/")
    last = None
    for attempt in range(max(1, retries)):
        try:
            resp = _http("POST", base + "/prompt", {"prompt": workflow}, {}, timeout=300)
            pid = resp.get("prompt_id")
            if not pid:
                raise RuntimeError("ComfyUI 无 prompt_id: %s" % json.dumps(resp)[:300])
            for _ in range(poll_limit):
                hist = _http("GET", base + "/history/" + pid, None, {}, timeout=30, tries=1)
                if pid in hist:
                    st = (hist[pid].get("status") or {})
                    if st.get("status_str") == "error":
                        raise RuntimeError("ComfyUI 执行出错: %s" % json.dumps(st.get("messages") or [])[:300])
                    for node in (hist[pid].get("outputs") or {}).values():
                        if "images" in node:
                            im = node["images"][0]
                            view = "%s/view?filename=%s&subfolder=%s&type=%s" % (
                                base, im.get("filename"), im.get("subfolder", ""), im.get("type", "output"))
                            return _download(view, {})
                _budget_sleep(3)
            raise RuntimeError("ComfyUI 轮询超时")
        except Exception as e:
            last = e
            if attempt < max(1, retries) - 1:
                time.sleep(5 * (attempt + 1))
                continue
            raise
    raise RuntimeError("ComfyUI 生成失败: %s" % last)


class ComfyUIImageProvider(ImageProvider):
    """ComfyUI 是本地工作流引擎，无 key。checkpoint 名运行时从 /object_info 探测。

    ref 语义与其他 provider 不同：云端把参考图塞进上下文「看一眼再重画」，
    这里启用 ipadapter 后会把**身份参考图**上传成 LoadImage 节点，走特征级条件。
    id_ref_b64 由 ⑧ 关键帧显式标注（场景图 / 群演成员表不算身份图）。
    """
    supports_refs = True
    wants_id_ref = True

    def _generate_with_key(self, key, prompt, neg, size):
        return self._comfy_run(prompt, neg, size)

    def generate_with_refs(self, prompt, neg, size, refs_b64, id_ref_b64=None):
        """带参考图出图。ipadapter.enabled=false 时明确记录「参考图被忽略」并走旧工作流；
        显式启用但插件/模型没就绪时**抛错**，不静默退化。"""
        ipa = comfy_ipa_config()
        resolved, why = comfy_ipa_resolve(self.api_base, ipa)
        if ipa["enabled"] and not resolved:
            raise RuntimeError("ComfyUI IP-Adapter 已启用但未就绪：%s" % why)
        ref_filename = None
        if resolved:
            raw = _decode_b64_image(id_ref_b64 or "")
            if not raw:
                # 空镜 / 纯群演帧没有单人脸可锁：跳过注入而不是拿场景图去锁脸
                sys.stderr.write("  [comfyui] IP-Adapter 已启用，但本帧无身份参考图"
                                 "（空镜或群演表），退回纯文生图\n")
            else:
                ref_filename = upload_comfy_image(self.api_base, raw, "id-ref.png",
                                                  resolved.get("subfolder") or "character-refs")
                sys.stderr.write("  [comfyui] IP-Adapter 注入身份参考图 %s\n" % ref_filename)
        elif refs_b64:
            sys.stderr.write("  [comfyui] IP-Adapter 未启用，忽略 %d 张参考图，退化为纯文生图\n"
                             % len(refs_b64))
        return self._comfy_run(prompt, neg, size, ref_filename=ref_filename, ipa=resolved)

    def _comfy_run(self, prompt, neg, size, ref_filename=None, ipa=None):
        # size 形如 "1280x720" = 宽x高。旧代码写成 h,w = split() 再 height=h/width=w，
        # 把宽当高、高当宽，场景图会变成 720x1280 竖版 —— 必须按 w,h 解。
        w, h = (str(size or "1024x1024").split("x") + ["1024", "1024"])[:2]
        ckpt = _comfy_ckpt(self.api_base)  # 占位符会 400；用界面里真实加载的模型
        workflow = build_comfy_workflow(prompt, neg, int(w), int(h), ckpt,
                                        ref_filename=ref_filename, ipa=ipa)
        return comfy_submit_and_wait(self.api_base, workflow)


class VideoProvider:
    kind = "video"

    # ── 参考图能力声明（2026-11-25）─────────────────────────────
    # 历史上 CLI 对每个 provider 都调 set_ref_image()，注释声称「不支持时自动回落」，
    # 但回落只在 _generate_with_key 抛异常时触发；minimax_h3 / fal seedance /
    # comfyui_local 的适配器压根不读 self.ref_image → 静默吞掉，日志与报告都显示
    # 「首帧已用」，实际是纯文生视频。这里把能力显式化：不支持的 provider 直接
    # 拒绝并打印告警，让 ⑨ 步骤 stderr 与报告能看见，不再假装生效。
    #   supports_ref_image: 该引擎是否接受首帧参考图
    #   ref_image_field:    仅供诊断/文档，真正拼 payload 的逻辑在各子类里
    #   ref_mode:           "single"（一张首帧）/ "multi"（多图对齐，暂未落地）
    supports_ref_image = False
    ref_image_field = None
    ref_mode = "none"

    def __init__(self, api_base, model_id, endpoint, pool, opts=None, manifest=None):
        self.api_base = api_base.rstrip("/")
        self.model_id = model_id
        self.endpoint = endpoint
        self.pool = pool
        self.manifest = manifest or {}
        # profile.video.ref_field 可覆盖默认参考图字段名（H3 各聚合网关字段名不一，
        # 留配置项让实际部署按上游契约填，不臆造）。未配置时退回类默认值。
        _opts = opts or {}
        self.opts = _opts
        self.ref_field = _opts.get("ref_field") or self.ref_image_field
        # profile.video.ref_mode 可显式切到 reference（多图参考，不锁首帧）；
        # ref_images_field 覆写 images 数组字段名（默认 images），便于网关适配。
        if str(_opts.get("ref_mode") or "").lower() in ("reference", "multi", "refs"):
            self.ref_mode = "reference"
        # 类级默认不支持、但 profile 显式配了 ref_field 时按「部署方已确证契约」放行。
        # 这样 H3 不用改代码就能在确认字段后启用，未配置时仍保持告警。
        if not self.supports_ref_image and self.ref_field:
            self.supports_ref_image = True
            if self.ref_mode == "none":
                self.ref_mode = "single"
        # 首帧参考图（data URL）。None = 纯文生视频。
        # 用途：把 ④b 出的场景图作为首帧，锁住同一场景在不同分镜里的空间与光比，
        # 否则「同一座演武台」在十段视频里会长出十种样子。
        self.ref_image = None
        # 本次是否因能力不足拒绝过参考图（CLI 汇总告警用）
        self.ref_rejected_reason = None
        # H3 多图对齐数据（CLI --ref-images 填入），单图链路不用
        self.ref_images_data = None

    def _auth_headers(self, key):
        """与 ImageProvider 同契约：manifest.auth 决定 bearer/key/none。"""
        h = {"Content-Type": "application/json"}
        h.update(_mf_auth_header(self.manifest, key))
        return h

    def capability(self):
        """给 ⑨ / 报告用的能力快照，避免调用方硬编码引擎名。
        必须是实例方法：profile.video.ref_field 会在实例级开启原本不支持的引擎，
        类方法读不到该覆盖（2026-11-25 踩过）。"""
        return {"supports_ref_image": bool(self.supports_ref_image),
                "ref_image_field": self.ref_field or self.ref_image_field,
                "ref_mode": self.ref_mode}

    def set_ref_image(self, path):
        """载入首帧参考图。不支持的引擎明确告警并返回 False（不再静默吞）。"""
        if not path:
            return False
        if not self.supports_ref_image:
            self.ref_rejected_reason = (
                "%s 不支持首帧/参考图（ref_mode=%s），已按纯文生视频生成；"
                "若要锁构图请改用 agnes/media-gateway-video 或方舟 seedance"
                % (type(self).__name__, self.ref_mode))
            print("[warn] " + self.ref_rejected_reason, file=sys.stderr)
            return False
        try:
            fp = Path(path)
            if not fp.exists() or not fp.is_file():
                return False
            ext = (fp.suffix.lower().lstrip(".") or "png")
            if ext == "jpg":
                ext = "jpeg"
            b64 = base64.b64encode(fp.read_bytes()).decode("ascii")
            self.ref_image = "data:image/%s;base64,%s" % (ext, b64)
            return True
        except Exception:
            self.ref_image = None
            return False

    def generate(self, prompt, duration, resolution, aspect):
        def _attempt(key):
            if self.ref_image:
                try:
                    return self._generate_with_key(key, prompt, duration, resolution, aspect)
                except QuotaExhausted:
                    # 配额耗尽是终态，换一种入参再打一次只会白烧预算
                    raise
                except Exception as e:
                    # 【不能无差别回落】2026-11-28 实测：上游 503「视频队列已满」被当成
                    # 「模型不支持首帧」→ 悄悄丢掉关键帧改文生视频 → 83 段里出片的 8 段
                    # 全部人物/场景对不上。只有「上游明确拒绝首帧这个入参」才允许回落；
                    # 队列满 / 限流 / 超时这类临时故障必须原样抛给上层重试，首帧必须保留。
                    if not is_ref_unsupported_error(e):
                        raise
                    print("[warn] 首帧入参被上游拒绝，回落文生视频：%s" % str(e)[:200],
                          file=sys.stderr)
                    self.ref_image = None
            return self._generate_with_key(key, prompt, duration, resolution, aspect)

        return with_key_rotation(self.pool, _attempt, tag="出视频")

    def _generate_with_key(self, key, prompt, duration, resolution, aspect):
        raise NotImplementedError


class AgnesVideoProvider(VideoProvider):
    supports_ref_image = True
    # Agnes 官方契约（agnes-video-2.5(-flash) §模式专用参数）：单图/首尾帧 = keyframe，
    # 首帧字段 first_frame（string，dataURI 或 URL 均可，网关实测 base64 首帧 200 出片）；
    # reference 是多图参考（images 数组），不是单张首帧。旧版写成 mode=reference + image
    # 会被上游归一成 keyframe，再撞「keyframe mode cannot set aspect_ratio」400。
    ref_image_field = "first_frame"
    ref_mode = "single"

    def _reference_payload(self, payload):
        """多图参考模式：文字提示词 + 人物/场景参考图数组，不锁第一帧。

        首帧模式让输出「续拍」输入图，人物一动就崩；reference 模式把图当风格/身份
        参考，画面按提示词重新生成，人物造型与场景一致性更好。契约取自 Agnes
        §模式专用参数：mode=reference + images（dataURI 数组）。
        images 字段名可用 profile.video.ref_images_field 覆盖，便于网关差异适配。
        """
        arr = list(getattr(self, "ref_images_data", None) or [])
        if not arr:
            return False
        # 兜底：/v1/videos 的 images 只收 5 张，6 张整段 400（2026-12-17 实测）。
        # 调用方（⑨）已按 video_ref_max 组图，这里防任何旁路（CLI/单段重跑）绕过。
        arr = _cap_video_refs(arr, self.model_id)
        field = str((self.opts.get("ref_images_field") if isinstance(getattr(self, "opts", None), dict) else None)
                    or "images")
        payload["mode"] = "reference"
        payload[field] = arr
        # reference 模式画幅由 aspect_ratio 决定（不像 keyframe 跟随输入图）。
        return True

    def _generate_with_key(self, key, prompt, duration, resolution, aspect):
        url = self.api_base + "/v1/videos"
        payload = {"model": self.model_id, "prompt": prompt, "mode": "text",
                   "seconds": str(max(4, min(12, duration))), "size": resolution}
        # 显式 reference 模式（profile.video.ref_mode=reference + --ref-images）优先于首帧：
        # 多图当身份/场景参考，不锁首帧。没有多图时回落下面的首帧/纯文逻辑。
        if getattr(self, "ref_mode", "") == "reference" and self._reference_payload(payload):
            pass
        elif getattr(self, "ref_image", None):
            # 首帧模式：输出画幅跟随输入图，**禁止传 aspect_ratio**（上游硬校验 400）。
            # 字段名允许 profile.video.ref_field 覆盖；默认 first_frame。
            payload["mode"] = "keyframe"
            payload[getattr(self, "ref_field", None) or "first_frame"] = self.ref_image
        else:
            # 纯文生视频才由 aspect_ratio 决定画幅。
            payload["aspect_ratio"] = aspect
        headers = self._auth_headers(key)
        resp = self._submit_video(url, payload, headers)
        vid = (resp.get("video_id") or resp.get("id") or (resp.get("data") or [{}])[0].get("id"))
        direct = (resp.get("url") or (resp.get("data") or [{}])[0].get("url"))
        if direct:
            return _download(direct, headers)
        if not vid:
            raise RuntimeError("agnes 视频无 video_id: %s" % json.dumps(resp)[:300])
        poll = self.api_base + "/agnesapi"
        _begin_poll_phase()
        for _ in range(60):
            q = urllib.parse.urlencode({"video_id": vid, "model_name": self.model_id})
            r2 = _http("GET", poll + "?" + q, None, headers, timeout=60)
            vurl = (r2.get("video_url") or r2.get("output_url") or r2.get("url"))
            if vurl:
                return _download(vurl, headers)
            if r2.get("status") == "failed":
                raise RuntimeError("agnes 视频失败: %s" % r2.get("error", ""))
            _budget_sleep(10)
        raise RuntimeError("agnes 视频轮询超时")

    @staticmethod
    def _submit_video(url, payload, headers, timeout=300):
        """提交视频；上游「队列满(503 video_queue_full)」在专属预算内反复重提。

        2026-12-16 实测：agnes 直连视频是免费队列，高峰期几乎一直满。旧版把 503
        当普通限流，_http 内部 4 次退避（约 150s）后就抛「重试耗尽」，整段作废；
        实际等 3~8 分钟队列就会腾出空位。这里把「等队列」与「等出片」分开预算：
        提交阶段最多等 SHUOHAO_VIDEO_QUEUE_WAIT 秒（默认 1200），期间按 15s 递增
        到 90s 的节奏重提，日志逐次可见；超出预算才真正失败。
        """
        budget = float(os.environ.get("SHUOHAO_VIDEO_QUEUE_WAIT", "1200") or 1200)
        end = time.time() + max(60.0, budget)
        attempt = 0
        while True:
            try:
                return _http("POST", url, payload, headers, timeout=timeout,
                             queue_fail_fast=True)
            except Exception as e:  # noqa: BLE001
                msg = str(e or "")
                full = ("video_queue_full" in msg or "queue is full" in msg
                        or "队列已满" in msg)
                if not full:
                    raise
                attempt += 1
                wait = min(15 * attempt, 90)
                # 2026-12-18：队满最多等 2 轮（15+30=45s）。旧版靠 `_remaining()` 夹，
                # 会在队满上先耗掉 150s 再放弃，把同段 fallback 通道的提交预算饿死
                # （竖屏试跑 E01-02：模型1 队满耗 150s → 本地网关只剩 <8s → 整段 warn）。
                # 队列满说明这条路当下不可用，快速交给下一条通道才有意义。
                if attempt > 2 or time.time() + wait >= end or wait >= _remaining():
                    sys.stderr.write("  [warn] 视频队列持续满（已等 %d 轮），放弃本次提交\n"
                                     % attempt)
                    raise
                sys.stderr.write("  视频队列满，%ds 后重提（第 %d 轮）\n" % (wait, attempt))
                time.sleep(wait)


class SeedanceVideoProvider(VideoProvider):
    """fal.ai Seedance。auth: Key <key>；异步队列：POST 返回 status_url 后轮询。

    2026-11-25 补参考图：fal 的 seedance 入站接受 image_url（单图 URL/data URI）。
    字段名可用 profile.video.ref_field 覆盖；默认 image_url。
    """
    supports_ref_image = True
    ref_image_field = "image_url"
    ref_mode = "single"

    def _generate_with_key(self, key, prompt, duration, resolution, aspect):
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        payload = {"prompt": prompt, "duration": max(4, min(12, duration)), "resolution": resolution}
        if getattr(self, "ref_image", None):
            payload[self.ref_field or "image_url"] = self.ref_image
        headers = self._auth_headers(key)
        resp = _http("POST", url, payload, headers, timeout=300)
        # fal：可能直接给 video.url，或给 status_url 轮询
        if isinstance(resp, dict):
            if resp.get("video") and resp["video"].get("url"):
                return _download(resp["video"]["url"], headers)
            if resp.get("url"):
                return _download(resp["url"], headers)
            status_url = resp.get("status_url") or (resp.get("request_id") and (self.api_base + "/requests/" + resp["request_id"] + "/status"))
            if status_url:
                _begin_poll_phase()
                for _ in range(60):
                    r2 = _http("GET", status_url, None, headers, timeout=60)
                    out = (r2.get("output") or r2)
                    if isinstance(out, dict) and out.get("video") and out["video"].get("url"):
                        return _download(out["video"]["url"], headers)
                    if r2.get("status") in ("COMPLETED",) and r2.get("output", {}).get("video", {}).get("url"):
                        return _download(r2["output"]["video"]["url"], headers)
                    if r2.get("status") == "FAILED":
                        raise RuntimeError("seedance 失败: %s" % json.dumps(r2)[:300])
                    _budget_sleep(10)
                raise RuntimeError("seedance 轮询超时")
        raise RuntimeError("seedance 返回无法解析: %s" % json.dumps(resp, ensure_ascii=False)[:300])


class MinimaxVideoProvider(VideoProvider):
    """MiniMax H3。auth: Bearer <key>；POST 拿 task_id 后 retrieve 轮询。

    参考图字段各家聚合网关不一致（image_urls / reference_images / refers[] /
    content[].role / first_frame_image 都见过），本项目直连 api.minimaxi.com
    没有可确证的契约，因此默认 ref_field=None = 声明不支持并告警。
    部署方若确认了自家端点字段，在 config/models.json 的 profile.video 里写
    `"ref_field": "first_frame_image"`（或实际字段名）即可启用单图首帧。
    多图对齐（h3Prompt 的 <Picture k>）暂时没有可靠字段，不做臆造实现。
    """
    supports_ref_image = False
    ref_image_field = None
    ref_mode = "none"

    def _generate_with_key(self, key, prompt, duration, resolution, aspect):
        url = self.api_base + "/" + self.endpoint.lstrip("/")
        payload = {"model": self.model_id, "prompt": prompt, "duration": max(4, min(12, duration))}
        # 仅在部署方显式配置了 ref_field 时才带参考图；字段值形态按 H3 常见的
        # 「字符串数组」传（image_urls / reference_images 都接受数组）。
        # h3Prompt 的 <Picture k> 对应 ref_images_data[0..]，同段 cut 顺序由 board.py 给。
        if getattr(self, "ref_field", None):
            _multi = getattr(self, "ref_images_data", None)
            if _multi:
                payload[self.ref_field] = _multi
            elif getattr(self, "ref_image", None):
                payload[self.ref_field] = [self.ref_image]
        headers = self._auth_headers(key)
        resp = _http("POST", url, payload, headers, timeout=300)
        task_id = (resp.get("task_id") or resp.get("id") or (resp.get("data") or {}).get("task_id"))
        if not task_id:
            # 某些实现直接返回 url
            if resp.get("video_url") or resp.get("url"):
                return _download(resp.get("video_url") or resp.get("url"), headers)
            raise RuntimeError("minimax 无 task_id: %s" % json.dumps(resp)[:300])
        # 轮询
        _begin_poll_phase()
        for _ in range(60):
            q = urllib.parse.urlencode({"task_id": task_id})
            r2 = _http("GET", self.api_base.rstrip("/") + "/v1/video/generation/retrieve?" + q, None, headers, timeout=60)
            status = (r2.get("status") or (r2.get("data") or {}).get("status"))
            if status == "SUCCEEDED" or status == "completed":
                vurl = ((r2.get("video_url") or r2.get("url")) or (r2.get("data") or {}).get("video_url"))
                if vurl:
                    return _download(vurl, headers)
            if status == "FAILED":
                raise RuntimeError("minimax 失败: %s" % json.dumps(r2)[:300])
            _budget_sleep(10)
        raise RuntimeError("minimax 轮询超时")


class MediaGatewayVideoProvider(VideoProvider):
    """本地 media-gateway 视频服务（8799）。OpenAI 兼容 /v1/videos：
    异步提交立即拿 id，再 GET /v1/videos/<id> 轮询结果（网关也支持 ?wait= 同步模式兜底）。
    key 不校验，传任意非空串即可。结果含 local_url / url / local_path。"""
    supports_ref_image = True
    ref_image_field = "image"
    ref_mode = "single"

    def _generate_with_key(self, key, prompt, duration, resolution, aspect):
        base = self.api_base.rstrip("/")
        url = base + "/v1/videos"
        payload = {
            "model": self.model_id,
            "prompt": prompt,
            "seconds": str(max(4, min(12, duration))),
            "size": resolution or "720P",
            "aspect_ratio": aspect or "16:9",
        }
        _multi_field = str((self.opts or {}).get("ref_images_field") or "").strip()
        if getattr(self, "ref_images_data", None) and _multi_field:
            # 8799 的多图字段要按「上游厂商」填，且必须显式声明：实测 agnes 上游对
            # reference_images 直接 400「not an allowed request field」，网关又不转发
            # images，所以不给默认值——只有 profile.video.ref_images_field 明确配置
            # 了某个厂商真吃的字段时才发，避免把一段视频变成纯文生视频还不知道。
            payload[_multi_field] = list(self.ref_images_data)
        elif getattr(self, "ref_images_data", None) and not getattr(self, "ref_image", None):
            # 不能静默降级成纯文生视频：用户开 video_ref_mode=reference 就是为了锁人物/场景，
            # 悄悄丢图出片正是 2026-12-16「13 段 refs 全空、人物全换脸」的事故形态。
            # 直接抛错，让故障转移链跳到下一家能吃图的 profile；全链都不行就明确失败。
            raise RuntimeError(
                "8799 网关不支持多图参考（profile.video.ref_images_field 未配置，"
                "上游 agnes 也拒绝 reference_images）；请改用直连 agnes-reference，"
                "或关掉 video_ref_mode 走首帧模式")
        if getattr(self, "ref_image", None):
            # 8799 入站契约：image / image_url 是 **string**（文档「常用参数速查」）。
            # 刻意**不传 mode**：normalize_video_params() 只在未显式指定 mode 时
            # 才走 elif 自动推断 reference 并把 image 一并写进上游 payload；
            # 显式传 mode 会走另一分支、反而把 image 丢掉。
            payload["image"] = self.ref_image
        headers = self._auth_headers(key)
        # 【提交要快，但不用再怕队满】wait=1 现在只表示「提交成功后别替我干等到出片」：
        # 网关拿到上游受理就回 202，真正的等待由我们的轮询/回调承担。队满等待自
        # 2026-12-07 起由网关 queue_full_budget_sec 单独控制，不再受 wait 约束，
        # 所以这里给 1 不会再把队满重试压成一次。
        _async_on = async_allowed_for_url(url)
        if _async_on and "wait" not in payload:
            # 老网关（还不认 delivery）靠这个 1s 预算快速回 202；P11 网关在
            # delivery=async 时**忽略 wait**（§3.1），所以两种网关下都安全。
            payload["wait"] = 1
        if _async_on:
            # 网关侧收片上限，写进任务的 timeout_sec。我们这边轮询约 800s，给 780
            # 让它略早判失败，避免「网关还在出、我们早就不要了」。
            payload.setdefault("max_wait_sec", video_task_wait())
        # P11 §2.4/§7：提交阶段可能被上游排队拖长（queue_full_retry 3×30s、
        # submit_timeout_sec 240s），POST 超时必须给足，否则拿不到 id。
        # 提交失败的重试现在**安全**：网关以 task_id 做 24h 幂等键，同参数重提只会
        # 返回既有任务（§4.3），不会再像以前那样造出重复任务/僵尸任务。
        submit = _http("POST", url, payload, headers,
                       timeout=(video_post_timeout() if _async_on else 300),
                       tries=(2 if _async_on else 3))
        # 同步快路：网关已经把成品给了（命中缓存 / 上游同步返回），照旧直接拿字节
        if isinstance(submit, dict) and (submit.get("local_url") or submit.get("local_path")
                                         or submit.get("url")):
            return self._to_bytes(submit, headers)
        vid = (submit or {}).get("id") or (submit or {}).get("video_id") \
              or ((submit or {}).get("data") or [{}])[0].get("id")
        if not vid:
            # 退化：同步等待模式（一次调用拿最终结果）。
            # 必须摘掉上面为「快速失败」加的 wait=1，否则这里只会等 1 秒就拿不到成品。
            _sync_payload = {k: v for k, v in payload.items() if k != "wait"}
            sync = _http("POST", url + "?wait=600", _sync_payload, headers, timeout=600, tries=1)
            return self._to_bytes(sync, headers)
        # 【视频异步】提交已成功，别再用一条连接死等 5~10 分钟。
        # 旧行为：轮询 100×8s，而调用方预算只给 240s → 进程被杀，网关却还在出，
        # 成品永远回不来（2026-11-26「视频已生成、这边超时断开」）。
        # 新行为：登记 dest 后抛 AsyncSubmitted，网关出完 POST 回调直写那个 mp4。
        # 未启用异步 / 未登记 dest 时 async_task_id() 为空 → 原样走轮询，零行为变化。
        if async_allowed_for_url(url):
            _tid = async_task_id()
            if _tid:
                # task_id 用网关回显的（409 自动换 id 后与本地拼的不一致时以网关为准）
                _tid = str((submit or {}).get("task_id") or _tid)
                # 主兜底用原生 poll_url（顶层字段，形态已验）；`task_url`
                # （/v1/tasks/<task_id>，按我方 id 索引、带 push.state）由
                # _async_record_submitted 单独存，网关重启导致 vt_xxx 404 时用它救。
                raise AsyncSubmitted(_tid, "%s/v1/videos/%s" % (base, vid), 0, submit, base)
        # 轮询直到完成
        _begin_poll_phase()
        final = None
        for _ in range(100):
            try:
                r = _http("GET", "%s/v1/videos/%s" % (base, vid), None, headers, timeout=30, tries=1)
            except Exception:
                r = None
            if r:
                st = str(r.get("status") or "").lower()
                if st in ("completed", "success", "succeeded"):
                    final = r
                    break
                if st in ("failed",):
                    raise RuntimeError("媒体网关视频失败: %s" % r.get("error", ""))
            _budget_sleep(8)
        if not final:
            raise RuntimeError("媒体网关视频轮询超时: %s" % vid)
        return self._to_bytes(final, headers)

    def _to_bytes(self, resp, headers):
        if not resp:
            raise RuntimeError("媒体网关视频无响应")
        vurl = (resp.get("local_url") or resp.get("url") or resp.get("local_path"))
        if not vurl:
            raise RuntimeError("媒体网关视频无结果: %s" % json.dumps(resp, ensure_ascii=False)[:300])
        if str(vurl).startswith("http"):
            return _download(vurl, headers)
        fp = Path(vurl)
        if fp.exists():
            return fp.read_bytes()
        raise RuntimeError("媒体网关视频结果不可达: %s" % str(vurl)[:200])


class ComfyUIVideoProvider(VideoProvider):
    def _generate_with_key(self, key, prompt, duration, resolution, aspect):
        url = self.api_base.rstrip("/") + "/prompt"
        h, w = 544, 960
        if resolution == "720P":
            h, w = 720, 1280
        ckpt = _comfy_ckpt(self.api_base)  # 同上：占位符必然 400
        workflow = {
            "3": {"class_type": "KSampler", "inputs": {"seed": int(time.time()) % 1_000_000_000, "steps": 20, "cfg": 2.5, "sampler_name": "euler", "scheduler": "normal", "denoise": 1.0, "model": ["5", 0], "positive": ["6", 0], "negative": ["7", 0], "latent_image": ["10", 0]}},
            "5": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": ckpt}},
            "6": {"class_type": "CLIPTextEncode", "inputs": {"text": prompt, "clip": ["5", 1]}},
            "7": {"class_type": "CLIPTextEncode", "inputs": {"text": "worst quality, low quality", "clip": ["5", 1]}},
            "10": {"class_type": "EmptySDVideoLatentImage", "inputs": {"batch_size": 1, "height": h, "width": w, "frames": duration * 8}},
            "11": {"class_type": "VAEDecode", "inputs": {"samples": ["3", 0], "vae": ["5", 2]}},
            "12": {"class_type": "SaveVideo", "inputs": {"frames": ["11", 0], "filename_prefix": "shuohao"}},
        }
        resp = _http("POST", url, {"prompt": workflow}, {}, timeout=300)
        pid = resp.get("prompt_id")
        if not pid:
            raise RuntimeError("ComfyUI 无 prompt_id")
        _begin_poll_phase()
        for _ in range(60):
            hist = _http("GET", self.api_base.rstrip("/") + "/history/" + pid, None, {}, timeout=30)
            if pid in hist:
                for node in hist[pid].get("outputs", {}).values():
                    if "videos" in node:
                        v = node["videos"][0]
                        view = "%s/view?filename=%s&subfolder=%s&type=%s" % (
                            self.api_base.rstrip("/"), v.get("filename"), v.get("subfolder", ""), v.get("type", "output"))
                        return _download(view, {})
            _budget_sleep(5)
        raise RuntimeError("ComfyUI 视频轮询超时")


class ArkVideoProvider(VideoProvider):
    """火山方舟 豆包 Seedance 视频。走 /content/generation（异步 task 制）：
    POST 建任务拿 task_id，再轮询 /content/tasks/{task_id} 直到 COMPLETED 取 video.url。"""
    supports_ref_image = True
    ref_image_field = "image_url"
    ref_mode = "single"

    def _generate_with_key(self, key, prompt, duration, resolution, aspect):
        base = self.api_base.rstrip("/")
        create_url = base + "/" + (self.endpoint or "content/generation").lstrip("/")
        content = [{"type": "text", "text": prompt}]
        if getattr(self, "ref_image", None):
            content.append({"type": "image_url", "image_url": {"url": self.ref_image}})
        payload = {
            "model": self.model_id,
            "content": content,
            "duration": str(max(4, min(12, duration))),
            "resolution": resolution or "720P",
        }
        headers = self._auth_headers(key)
        resp = _http("POST", create_url, payload, headers, timeout=300)
        task = (resp.get("task") or resp)
        task_id = task.get("task_id") or task.get("id") or resp.get("task_id") or resp.get("id")
        if not task_id:
            raise RuntimeError("ark 视频无 task_id: %s" % json.dumps(resp, ensure_ascii=False)[:300])
        poll = base + "/content/tasks/" + task_id
        for _ in range(120):
            r2 = _http("GET", poll, None, headers, timeout=60)
            t2 = (r2.get("task") or r2)
            status = (t2.get("status") or "").upper()
            if status in ("COMPLETED", "SUCCEEDED", "SUCCESS"):
                out = t2.get("content") or t2.get("output") or {}
                vurl = out.get("video_url") or out.get("url") or (out.get("video") or {}).get("url")
                if not vurl:
                    raise RuntimeError("ark 视频完成但无 url: %s" % json.dumps(r2, ensure_ascii=False)[:300])
                return _download(vurl, headers)
            if status in ("FAILED", "ERROR"):
                raise RuntimeError("ark 视频失败: %s" % json.dumps(r2, ensure_ascii=False)[:300])
            _budget_sleep(10)
        raise RuntimeError("ark 视频轮询超时")


# ── provider 工厂 ────────────────────────────────────
def build_provider(profile_name, model_type, models_cfg, pool, explicit=None):
    """根据 profile + 类型构造 provider。explicit 为显式覆盖字典。"""
    vopts = None
    if explicit:
        base = explicit["api_base"]
        ep = explicit["endpoint"]
        mid = explicit["model_id"]
        prov = explicit.get("provider", profile_name)
        _manifest = {}   # CLI 显式传参：无 profile 可查，逐字等价老行为
    else:
        profiles = models_cfg.get("profiles", {})
        if profile_name not in profiles:
            raise RuntimeError("profile 不存在: %s" % profile_name)
        p = profiles[profile_name]
        mc = p.get(model_type)
        if not mc:
            raise RuntimeError("profile %s 不支持 %s" % (profile_name, model_type))
        base = p.get("api_base", "")
        ep = mc.get("endpoint", "")
        mid = mc.get("model_id", "")
        # profile.video 的完整配置传给 provider：目前用于 ref_field（H3 等引擎的
        # 参考图字段名由部署方按实际上游确证后填入），不影响既有字段读取。
        vopts = mc
        # 引擎族判定与 ⑨ 提示词协议共用同一口径（model_manifest.resolve_engine_family）：
        # 显式 provider > profile 名 > model_id/api_base 关键词。老配置逐字等价旧行为，
        # 自定义名（如 my-h3）不会再「提示词用 H3、引擎却回落到 agnes」。
        prov = _mf_resolve_engine(profile_name, models_cfg, kind=model_type)
        # 声明式合同：把 manifest 编译进 provider。explicit 分支（CLI 显式传参）
        # 没有 profile 可查，manifest 保持空 → 逐字等价老行为。
        _manifest = _mf_manifest_for(models_cfg, profile_name, model_type)
    if model_type == "image":
        mapping = {
            "agnes": AgnesImageProvider,
            "openai": OpenAIImageProvider,
            "ark": ArkImageProvider,
            "volc": ArkImageProvider,
            "comfyui_local": ComfyUIImageProvider,
            "media-gateway": MediaGatewayImageProvider,
        }
        cls = mapping.get(prov, AgnesImageProvider)
        return cls(base, mid, ep, pool, manifest=_manifest)
    else:
        mapping = {
            "agnes": AgnesVideoProvider,
            "seedance": SeedanceVideoProvider,
            "minimax_h3": MinimaxVideoProvider,
            "ark": ArkVideoProvider,
            "volc": ArkVideoProvider,
            "media-gateway": MediaGatewayVideoProvider,
            "comfyui_local": ComfyUIVideoProvider,
        }
        cls = mapping.get(prov, AgnesVideoProvider)
        try:
            return cls(base, mid, ep, pool, opts=vopts, manifest=_manifest)
        except TypeError:
            # 自定义/外挂 provider 子类若还没接 manifest 参数，退回旧签名，保持可用
            return cls(base, mid, ep, pool, opts=vopts)


def load_pool_for_profile(profile, models_cfg=None, model_type="video"):
    """读 key 池。profile 的 model_type 段可配 key_profile 复用另一个 profile 的
    key（如 agnes-reference 复用 agnes），避免同一把 key 在多处维护/加密。"""
    creds = {}
    if CREDENTIALS_FILE.exists():
        try:
            creds = json.loads(CREDENTIALS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    key_owner = profile
    try:
        _p = ((models_cfg or {}).get("profiles") or {}).get(profile) or {}
        _mc = _p.get(model_type) or {}
        if isinstance(_mc, dict) and str(_mc.get("key_profile") or "").strip():
            key_owner = str(_mc["key_profile"]).strip()
    except Exception:
        pass
    raw = creds.get(key_owner)
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        raw = []
    keys = []
    for r in raw:
        k = resolve_key(r)
        if k and k not in PLACEHOLDER_KEYS:
            keys.append(k)
    return KeyPool(keys)


# ── 图片：art.json 场景/道具出图（移植自 agnes_sceneprops 的遍历逻辑）──
def _is_image_path(v):
    """旧版把出图路径写进 image.sheet，这里识别出来好迁移到 image.sheetImage。"""
    import re
    return bool(re.search(r"\.(png|jpe?g|webp|gif|bmp)(\?.*)?$", str(v or "").strip(), re.I))


def gen_images_from_art(gen_func, art_file, outdir, scene_size="1280x720", prop_size="1024x1024",
                        only_ids=None):
    """gen_func(prompt, neg, size) -> bytes（内部已含故障转移：主模型失败自动切下一个）。

    早期版本这里直接吃一个 provider；改为吃生成函数，便于在调用方做多模型故障转移。
    only_ids：非空时只出这些 id（补图用），避免把已成功的图整批重出、白烧配额。

    异步兜底（2026-11-24）：gen_func 可能抛 AsyncSubmitted（网关 202 已受理）。
    这类条目**不算失败**：落一条 `.img-async/<task_id>.json` 后继续下一张，
    等网关回调把 png 写到 scene-props/ 即可。同步/异步混跑时本轮会把
    能同步出完的全部出完，剩下的交给回调——不再因为「最慢的一张」整批卡死。
    """
    art = json.load(open(art_file, encoding="utf-8"))
    os.makedirs(outdir, exist_ok=True)
    failed = []       # [(kind, sid, 原因)]
    succeeded = []
    submitted = []    # [(kind, sid, task_id)]
    consecutive_fail = 0
    aborted = False
    _only = set(str(x).strip() for x in (only_ids or []) if str(x).strip())

    # 进度行协议：父进程（pipeline.run_checked）只扫 stdout 的 `[done/total]`，
    # 逐张回报才能让前端进度条/ETA 动起来。此前 ④b 只在步骤表里挂一行「运行中」，
    # 一张图几十秒，界面看着像卡死（2026-12-16 报障）。stderr 的「使用模型[1/3]」
    # 不进进度解析，不会把计数搅乱。
    _total_img = 0
    for _g in ("scenes", "props"):
        for _it in art.get(_g) or []:
            if _only and _it.get("id") not in _only:
                continue
            if (((_it.get("image") or {}).get("prompt")) or "").strip():
                _total_img += 1
    _done_img = 0
    if _total_img:
        print("[0/%d] 待出图 %d 张" % (_total_img, _total_img), flush=True)

    def _tick(kind, sid, state):
        nonlocal _done_img
        _done_img += 1
        print("[%d/%d] %s %s %s" % (_done_img, _total_img, kind, sid, state), flush=True)

    def walk(group, kind, size):
        nonlocal consecutive_fail, aborted
        for item in art.get(group, []):
            if aborted:
                break
            sid = item.get("id")
            if _only and sid not in _only:
                continue
            img = item.get("image", {})
            prompt = (img.get("prompt") or "").strip()
            if not prompt:
                sys.stderr.write("%s %s 无提示词，跳过\n" % (kind, sid))
                continue
            out = os.path.join(outdir, "%s.png" % sid)
            print("→ %s %s (%s) ..." % (kind, sid, item.get("name", "")), flush=True)
            async_asset(sid, kind, os.path.abspath(out))
            try:
                png = gen_func(prompt, img.get("negativePrompt", "").strip(), size)
                with open(out, "wb") as f:
                    f.write(png)
                rel = os.path.relpath(out, os.path.dirname(os.path.abspath(art_file)))
                # image.sheet 是「设定图版面指令」（英文提示词），不是图片路径。
                # 旧版把出图结果路径直接写进去，把提示词整段覆盖 → novel-art 的
                # 「道具白底可抠」「尺度短语写进提示词」两道门必定挂，报告里
                # 「设定图提示词」也变成一行 ../scene-props/P01.png。
                # 图片路径单独放 image.sheetImage，两个语义互不侵占。
                if _is_image_path(img.get("sheet")):
                    img.setdefault("sheetImage", img["sheet"])
                    img["sheet"] = ""
                img["sheetImage"] = rel.replace("\\", "/")
                succeeded.append(sid)
                consecutive_fail = 0     # 中途成功 → 说明只是偶发抖动，继续出完
                print("  ✓ %s -> %s (%d bytes)\n" % (sid, img["sheetImage"], len(png)), flush=True)
                _tick(kind, sid, "完成")
            except AsyncSubmitted as a:
                # 已受理，不是失败：不写 png、不计连续失败、继续下一张
                submitted.append((kind, sid, a.task_id))
                _async_record_submitted(a)
                consecutive_fail = 0
                print("  ⏳ %s 已提交异步生成（task_id=%s, eta=%ss），继续下一张\n"
                      % (sid, a.task_id, a.eta), flush=True)
                _tick(kind, sid, "已提交异步")
            except Exception as e:
                # 单张失败不中断整批：以前 S01 一挂，后面 9 张一张都不试（全或无）。
                failed.append((kind, sid, str(e)[:200]))
                consecutive_fail += 1
                sys.stderr.write("  ✗ %s %s 失败：%s\n" % (kind, sid, str(e)[:200]))
                print("  ✗ %s 失败，继续下一张\n" % sid, flush=True)
                _tick(kind, sid, "失败")
                if consecutive_fail >= 2:
                    # 整条 fallback 链都挂（429/401/400 全灭）时别再空转 10×3 次请求。
                    aborted = True
                    sys.stderr.write("  连续 %d 张全链失败，判定出图服务整体不可用，提前止损\n"
                                     % consecutive_fail)

    walk("scenes", "场景", scene_size)
    walk("props", "道具", prop_size)
    async_asset("", "", "")
    # 部分成功也要回填 image.sheetImage，别让已出的图白费（image.sheet 保持英文版面指令）
    json.dump(art, open(art_file, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("=== 出图结束：成功 %d 张，异步排队 %d 张，失败 %d 张，已回填 image.sheetImage 到 %s ===\n"
          % (len(succeeded), len(submitted), len(failed), art_file), flush=True)
    if submitted:
        print("异步任务清单：%s\n" % "；".join("%s/%s:%s" % (k, s, t) for k, s, t in submitted),
              flush=True)
    if failed:
        sys.stderr.write("出图失败清单：%s\n" % "；".join("%s/%s: %s" % f for f in failed))
        if not succeeded and not submitted:
            raise RuntimeError("全部 %d 张出图失败：%s" % (len(failed), failed[0][2]))


# ── CLI ──────────────────────────────────────────────
def main():
    global _DEADLINE
    ap = argparse.ArgumentParser(description="统一图片/视频生成层（多 profile + 多 key 随机）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    pi = sub.add_parser("image", help="图片生成（读 art.json）")
    pi.add_argument("--profile", help="models.json 中的 profile 名")
    pi.add_argument("--art", required=True, help="art seed JSON")
    pi.add_argument("--outdir", required=True)
    pi.add_argument("--scene-size", default="1280x720")
    pi.add_argument("--prop-size", default="1024x1024")
    pi.add_argument("--only", default="",
                    help="只出指定 id（逗号分隔，如 S01 或 S01,P02）；补图用，避免整批重出")
    # 显式覆盖
    pi.add_argument("--api-base")
    pi.add_argument("--endpoint")
    pi.add_argument("--model")
    pi.add_argument("--api-key", help="单 key（绕过 credentials 池）")
    pi.add_argument("--fallback-profiles", default="",
                    help="故障转移：逗号分隔的备用 profile 名；主模型超时/503/排队时按序自动切换")
    pi.add_argument("--max-wait", type=int, default=0,
                    help="总时限秒数（0=不限）；图片是一次进程批量出多张，默认不设预算")
    # 异步兜底（可选，不传则行为与旧版 100% 一致）
    pi.add_argument("--callback-base", default="",
                    help="启用异步兜底：给出我方回调地址（如 http://127.0.0.1:8765/api/image-callback）；"
                         "不传则纯同步，payload 不变")
    pi.add_argument("--callback-key", default="",
                    help="回调签名密钥（HMAC-SHA256）；也可用环境变量 SHUOHAO_IMG_CB_KEY")
    pi.add_argument("--run-id", default="", help="本任务 run id（拼 task_id 用，如 run-1795507923-17ec6f00）")
    pi.add_argument("--async-dir", default="", help="异步记录落盘目录（默认 <outdir 上级>/.img-async）")
    pi.add_argument("--async-mode", default="auto", choices=["auto", "sync", "async"],
                    help="auto=能同步就同步、超预算则 202（默认）；sync=强制同步；async=直接排队")
    pi.add_argument("--max-sync-seconds", type=int, default=0,
                    help="覆盖网关的同步等待预算（秒）；0=不传，用网关默认")

    pv = sub.add_parser("video", help="视频生成（给定提示词）")
    pv.add_argument("--profile", help="models.json 中的 profile 名")
    pv.add_argument("--prompt", required=True)
    pv.add_argument("--out", required=True)
    pv.add_argument("--duration", type=int, default=6)
    pv.add_argument("--resolution", default="720P")
    pv.add_argument("--aspect", default="16:9")
    pv.add_argument("--api-base")
    pv.add_argument("--endpoint")
    pv.add_argument("--model")
    pv.add_argument("--api-key", help="单 key（绕过 credentials 池）")
    pv.add_argument("--fallback-profiles", default="",
                    help="故障转移：逗号分隔的备用 profile 名；主模型超时/503/排队时按序自动切换")
    pv.add_argument("--max-wait", type=int, default=0,
                    help="单段视频总时限秒数（0=不限）：网关重试/429 退避/轮询/备用模型共享")
    pv.add_argument("--ref-image", default=None,
                    help="首帧参考图路径（④b 场景图或 ⑧ 关键帧 PNG）；⑩ QC 通过的帧由 board.py 传入。模型不支持时自动回落文生视频")
    pv.add_argument("--ref-images", default=None,
                    help="多图对齐参考（逗号分隔路径），用于 H3 h3Prompt 的 <Picture k> 对齐；需 profile.video.ref_field 已配置")
    pv.add_argument("--ref-field", default=None,
                    help="覆盖 profile.video.ref_field：参考图在请求体里的字段名（如 first_frame_image / reference_images）")
    # 视频异步回调（与图片同一套 P10 契约；不传则纯同步，行为与旧版逐字一致）
    pv.add_argument("--callback-base", default="",
                    help="启用异步回调：我方回调地址（http://127.0.0.1:8765/api/image-callback）；"
                         "不传则提交后原地轮询，payload 不变")
    pv.add_argument("--callback-key", default="",
                    help="回调签名密钥（HMAC-SHA256）；也可用环境变量 SHUOHAO_VID_CB_KEY")
    pv.add_argument("--run-id", default="", help="本任务 run id（拼 task_id 用）")
    pv.add_argument("--async-dir", default="", help="异步记录落盘目录（默认 <out 上级>/.img-async，与图片共用）")
    pv.add_argument("--async-mode", default="async", choices=["auto", "sync", "async"],
                    help="视频默认 async=提交即释放；sync=老行为（原地轮询到出片）")
    pv.add_argument("--max-sync-seconds", type=int, default=0,
                    help="覆盖网关同步等待预算（秒）；0=不传，用网关默认")

    args = ap.parse_args()

    # 异步兜底：仅在显式给了回调地址 + 有 run id + 有 key 时启用。
    # 三者缺一律不启用 → _ASYNC_CFG 保持 None → payload/行为与旧版逐字一致。
    # 2026-11-26 起 image / video 共用同一套契约（视频走「提交即释放 + 回调落盘」），
    # 投递模式按网关 P11 用 `delivery`（图片仍走 `mode`，图片没有自己的生成模式）。
    _ask_async = args.cmd in ("image", "video") and \
        bool((getattr(args, "callback_base", "") or "").strip())
    # 视频 `--async-mode sync` = 要老行为（原地轮询到出片）→ 干脆不启用异步：
    # 否则照样注入回调字段，202 一来自进程就退 3，调用方反而拿不到成品。
    if _ask_async and args.cmd == "video" and \
            (getattr(args, "async_mode", "") or "async") == "sync":
        sys.stderr.write("  按 --async-mode sync 走纯同步（原样轮询到出片）\n")
        _ask_async = False
    if _ask_async:
        _out_dir = getattr(args, "outdir", "") or os.path.dirname(os.path.abspath(args.out))
        _adir = (getattr(args, "async_dir", "") or "").strip() or \
            os.path.join(os.path.dirname(os.path.abspath(_out_dir)), ".img-async")
        # 视频默认 async（提交就释放）；图片保持 auto（能同步就同步）
        _amode = getattr(args, "async_mode", None) or ("auto" if args.cmd == "image" else "async")
        # 视频的回调密钥允许走独立环境变量，避免和图片那套混用
        _ckey = (getattr(args, "callback_key", "") or "").strip()
        if not _ckey and args.cmd == "video":
            _ckey = (os.environ.get("SHUOHAO_VID_CB_KEY") or "").strip()
        if configure_async(args.callback_base, _ckey,
                           getattr(args, "run_id", ""), _adir, _amode,
                           getattr(args, "max_sync_seconds", 0)):
            sys.stderr.write("  异步兜底已启用：mode=%s callback=%s run=%s dir=%s\n"
                             % (_ASYNC_CFG["mode"], _ASYNC_CFG["callback_base"],
                                _ASYNC_CFG["run_id"], _adir))
            if args.cmd == "video":
                # 视频必须登记「这一段的成品该落到哪个 mp4」，回调据此直写
                async_asset(Path(args.out).stem, "视频", os.path.abspath(args.out))
        else:
            sys.stderr.write("  [warn] 异步兜底参数不全（需 callback-base + run-id + key），"
                             "本次走纯同步\n")

    # 总预算：server.py 每段只给 timeout 秒（默认 300s），这里主动留 60s 余量，
    # 让进程能在硬 kill 之前自行收尾、并把机会让给后面的备用模型。
    # 0 表示不设预算（图片是单进程批量出多张，不能按「单张」给预算）。
    _mw = int(getattr(args, "max_wait", 0) or 0)
    if _mw > 0:
        _max_wait = max(30, _mw)
        _DEADLINE = time.time() + _max_wait
        sys.stderr.write("  生成预算 %ds（含全部重试与备用模型）\n" % _max_wait)
    else:
        _DEADLINE = None

    # 显式 key 池
    if getattr(args, "api_key", None):
        pool = KeyPool([args.api_key])
        explicit = None
        if args.api_base and args.endpoint and args.model:
            explicit = {"api_base": args.api_base, "endpoint": args.endpoint, "model_id": args.model, "provider": args.profile or "agnes"}
        else:
            if not args.profile:
                sys.stderr.write("错误：需 --profile 或 --api-base/--endpoint/--model\n")
                sys.exit(2)
    else:
        if not args.profile:
            sys.stderr.write("错误：需 --profile 或 --api-key\n")
            sys.exit(2)
        explicit = None

    models_cfg = {}
    if MODELS_FILE.exists():
        try:
            models_cfg = json.loads(MODELS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass

    if not getattr(args, "api_key", None):
        pool = load_pool_for_profile(args.profile, models_cfg,
                                     "video" if args.cmd == "video" else "image")

    # 免 key 引擎（本地网关/ComfyUI 等）无需外部 key：用占位池通过空池校验，
    # 适配器内部不发 Authorization 头，直接调用本地/内网服务。
    if not args.api_key:
        _pcfg = models_cfg.get("profiles", {}).get(args.profile or "", {})
        _prov = _pcfg.get("provider") or (args.profile or "")
        if (not pool) and _prov in KEYLESS_PROVIDERS:
            pool = KeyPool([KEYLESS_PLACEHOLDER])

    if not pool:
        sys.stderr.write("错误：profile %s 无可用 key（请在 credentials.json 配置或传 --api-key）\n" % args.profile)
        sys.exit(2)

    mtype = "image" if args.cmd == "image" else "video"
    # 故障转移链：主 profile（或显式覆盖）在前，--fallback-profiles 里的备用在后。
    fb_list = [p.strip() for p in (args.fallback_profiles or "").split(",") if p.strip()]
    # 构造 provider 列表：第一个用显式覆盖或主 profile，其余用 fallback 名
    providers = []
    if explicit:
        providers.append(build_provider(None, mtype, models_cfg, pool, explicit))
    else:
        try:
            providers.append(build_provider(args.profile, mtype, models_cfg, pool, None))
        except Exception as e:
            sys.stderr.write("主 profile %s 不可用：%s\n" % (args.profile, e))
    for fp in fb_list:
        if fp == (args.profile if not explicit else explicit.get("provider")):
            continue
        try:
            _fp_cfg = models_cfg.get("profiles", {}).get(fp, {})
            _fp_prov = _fp_cfg.get("provider") or fp
            if not explicit and _fp_prov in KEYLESS_PROVIDERS:
                fb_pool = KeyPool([KEYLESS_PLACEHOLDER])  # 免 key 引擎（本地网关/ComfyUI）直接可用
            else:
                fb_pool = load_pool_for_profile(fp) if not explicit else pool
            if not fb_pool:
                sys.stderr.write("  [fallback] 跳过 %s（无可用 key）\n" % fp)
                continue
            providers.append(build_provider(fp, mtype, models_cfg, fb_pool, None))
        except Exception as e:
            sys.stderr.write("  [fallback] 跳过 %s（%s）\n" % (fp, e))

    if not providers:
        sys.stderr.write("错误：没有任何可用模型（主模型或备用模型均不可用）\n")
        sys.exit(2)

    # CLI --ref-field 覆盖所有 provider 的字段名（便于 H3 首次接通时试字段，
    # 不必改 config/models.json）。只覆盖显式传了的，避免扰动既有链路。
    _cli_ref_field = str(getattr(args, "ref_field", "") or "").strip()
    if _cli_ref_field:
        for _p in providers:
            _p.ref_field = _cli_ref_field
            if not _p.supports_ref_image:
                _p.supports_ref_image = True
                _p.ref_mode = "single"

    def _gen_with_fallback(gen_fn, *gen_args):
        """对 providers 逐个尝试；主模型失败（超时/503/队列）自动切下一个，不干等。

        所有模型共享 _DEADLINE：第一个模型若把预算吃满，后面就不再空转，
        直接抛出带预算信息的错误，让上层能区分「模型全挂」和「上游配额耗尽」。
        全部失败时抛「汇总错误」（列出每个模型的失败原因），而不是只抛最后一个 —
        否则 ④b 日志只剩 HTTP 400，前面的 429 配额耗尽 / 401 凭据失效全被吞掉，
        用户根本不知道要去配哪个 key。
        """
        last = None
        failures = []
        for idx, prov in enumerate(providers):
            rem = _remaining()
            if rem <= 5:
                raise RuntimeError("生成预算耗尽（剩 %.0fs），未再尝试余下 %d 个备用模型"
                                   % (max(0, rem), len(providers) - idx))
            label = prov.model_id or ("<无model_id:%s>" % type(prov).__name__)
            try:
                sys.stderr.write("  使用模型[%d/%d]: %s (%s)\n"
                                 % (idx + 1, len(providers), label, type(prov).__name__))
                return gen_fn(prov, *gen_args)
            except AsyncSubmitted:
                # 202 是「已受理」不是「这个模型挂了」：必须原样上抛，
                # 绝不能落到下面的 except Exception 里去切下一个模型。
                raise
            except Exception as e:
                last = e
                why = "上游配额耗尽" if isinstance(e, QuotaExhausted) else "失败"
                msg = str(e)[:160]
                failures.append("%s %s：%s" % (label, why, msg))
                sys.stderr.write("  [fallback] 模型 %s %s：%s；尝试下一个\n" % (label, why, msg))
        if failures:
            raise RuntimeError("所有出图模型均失败（%d/%d）｜ " % (len(failures), len(providers))
                               + " ｜ ".join(failures)) from last
        raise RuntimeError("没有可用出图模型")

    try:
        if args.cmd == "image":
            def _img_gen(prompt, neg, size):
                return _gen_with_fallback(lambda p: p.generate(prompt, neg, size))
            _only_ids = [x.strip() for x in (getattr(args, "only", "") or "").split(",") if x.strip()]
            gen_images_from_art(_img_gen, args.art, args.outdir, args.scene_size, args.prop_size,
                                only_ids=_only_ids)
        else:
            # 视频：首帧参考图 / 多图对齐。provider 内部按 capability() 决定接受或告警，
            # 不再无条件 set_ref_image 然后静默吞（2026-11-25）。
            ref = getattr(args, "ref_image", None)
            refs_multi = [x.strip() for x in (getattr(args, "ref_images", "") or "").split(",") if x.strip()]

            def _vid_gen(prompt, duration, resolution, aspect):
                def _call(p):
                    if ref:
                        try:
                            p.set_ref_image(ref)
                        except Exception:
                            pass
                    if refs_multi and getattr(p, "ref_field", None):
                        # H3 多图对齐：字段由 profile.video.ref_field / --ref-field 指定。
                        # 用实例属性存 data URL 列表，各 provider 的 _generate_with_key
                        # 在 ref_field 存在时读取（minimax 已支持，其余按需扩展）。
                        try:
                            import base64 as _b64
                            # 先按「该模型的上限」裁剪再读盘编码：agnes 视频只收 5 张，
                            # 第 6 张会让整段 400（2026-12-17），也白读一次盘。
                            _refs_for_p = _cap_video_refs(refs_multi, getattr(p, "model_id", ""))
                            _arr = []
                            for _rp in _refs_for_p:
                                _fp = Path(_rp)
                                if not _fp.exists():
                                    continue
                                _ext = (_fp.suffix.lower().lstrip(".") or "png")
                                if _ext == "jpg":
                                    _ext = "jpeg"
                                _arr.append("data:image/%s;base64,%s"
                                            % (_ext, _b64.b64encode(_fp.read_bytes()).decode("ascii")))
                            if _arr:
                                p.ref_images_data = _arr
                                p.supports_ref_image = True
                        except Exception as _e:
                            sys.stderr.write("  [warn] 多图参考载入选 skipped：%s\n" % str(_e)[:160])
                    return p.generate(prompt, duration, resolution, aspect)
                return _gen_with_fallback(_call)
            try:
                data = _vid_gen(args.prompt, args.duration, args.resolution, args.aspect)
            except AsyncSubmitted as _a:
                # 已提交 = 不是失败。落一条记录（含 dest），由网关终态回调把 mp4 写进来。
                # 退出码 3 是与调用方的约定：board 见到 3 就知道「本段在排队」，
                # 既不算失败（不触发熔断），也不当成功（不急着做质感/合集）。
                _async_record_submitted(_a)
                print("⏳ 视频已提交异步生成：task_id=%s%s" % (
                    _a.task_id, ("，eta≈%ss" % _a.eta) if _a.eta else ""))
                print("   网关出片后回调直写：%s" % args.out)
                print("   退出码 3＝已提交（不是失败），调用方请继续提交下一段")
                sys.exit(3)
            with open(args.out, "wb") as f:
                f.write(data)
            print("✓ 视频已保存: %s (%d bytes)" % (args.out, len(data)))
    except Exception as e:
        sys.stderr.write("生成失败: %s\n" % e)
        # 按错误类型给出可操作提示：以前只有一句 HTTP 400/429，用户不知道该配哪个 key、
        # 还是该起哪个服务。这里把「该做什么」直接写进日志（④b 告警会透传这段）。
        _msg = str(e)
        _hints = []
        if "401" in _msg or "Unauthorized" in _msg:
            _hints.append("凭据失效(401) → 在 webapp/credentials.json 更新 agnes / 对应 profile 的 API key")
        if "429" in _msg or "配额" in _msg or "QuotaExhausted" in _msg or "上游" in _msg:
            _hints.append("网关上游配额耗尽(429) → 8798 网关当前无可用图片上游，需配上游 key 或启动 local-comfyui")
        if "400" in _msg or "checkpoint" in _msg or "Bad Request" in _msg:
            _hints.append("工作流被拒(400) → 确认 ComfyUI 已加载 checkpoint 且 /object_info 可读")
        if "comfyui" in _msg.lower() or "ComfyUI" in _msg:
            _hints.append("ComfyUI 兜底 → 需本机 8188 已启动并在界面加载过模型")
        for _h in _hints:
            sys.stderr.write("  → 排查提示: %s\n" % _h)
        sys.exit(1)


if __name__ == "__main__":
    main()
