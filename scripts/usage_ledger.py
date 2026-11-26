#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""usage 记账（P0-3）：每个 run 花了多少 token / 多少次调用，可见可查。

设计约束（踩坑后的硬规矩，改动前先读）：
  1. **零副作用**：记账失败（文件锁/权限/坏路径）一律静默，绝不影响出图/生成/LLM。
     本模块任何函数抛异常都是 bug —— 调用点也全包了 try/except 兜底。
  2. **append-only jsonl**：⑨ 每段一个子进程、⑧ 并发 4 路、LLM 并发 3 路，
     多个进程/线程同时写。用「每行一次 write + 行级 append」而非「读-改-写整个
     JSON」——后者会互相覆盖（与 keypool 账本的读改写不同，这里只增不改）。
     POSIX 下 O_APPEND 的短行写入是原子的；Windows 下用 threading.Lock +
     单行 write 已足够（单行 < 4KB，一次 write 落盘）。
  3. **只记数字、不记密钥**：账本只存 token 数 / 调用次数 / kind / model 名，
     绝不落 API key（key 只进 keypool ledger 的哈希）。
  4. **抽取宽容**：各家响应形状不一（OpenAI `usage.prompt_tokens`、agnes 顶层
     `usage`、网关 `usage.total_tokens`、缺失）。缺 usage 返回 None，调用点跳过，
     不臆造数字。整数布尔值（True 是 int 子类）要排除。
  5. **默认关/默认空**：没有 env SHUOHAO_USAGE_STATE 时 note() 是 no-op，
     summary() 返回空结构 —— 不设就是零行为，CLI 直跑也不写文件。

账本文件：`<run>/.usage.jsonl`，每行一条 JSON：
  {"ts": 1690000000.0, "kind": "llm|image|video", "model": "agnes-2.5-flash",
   "prompt_tokens": 123, "completion_tokens": 45, "total_tokens": 168, "calls": 1}
"""

import json
import os
import threading
import time
from pathlib import Path

ENV_STATE = "SHUOHAO_USAGE_STATE"

# 同一进程内多线程写串行化；跨进程靠 append 的原子性。
_LOCK = threading.Lock()

_TOKEN_KEYS = {
    "prompt_tokens": ("prompt_tokens", "input_tokens", "promptTokens", "inputTokens"),
    "completion_tokens": ("completion_tokens", "output_tokens", "completionTokens", "outputTokens"),
    "total_tokens": ("total_tokens", "totalTokens"),
}


def _as_int(v):
    """只接受非负整数（含纯数字字符串）；bool / None / 负数 / 垃圾返回 None。"""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v if v >= 0 else None
    if isinstance(v, float):
        return int(v) if v >= 0 and v.is_integer() else None
    if isinstance(v, str):
        s = v.strip()
        if s.isdigit():
            try:
                return int(s)
            except Exception:
                return None
    return None


def _find_usage(resp):
    """在多处常见位置找 usage 字典，找不到返回 None。"""
    if not isinstance(resp, dict):
        return None
    for key in ("usage", "token_usage", "tokens", "meta"):
        v = resp.get(key)
        if isinstance(v, dict):
            # meta 里要再找一层 usage
            if key == "meta" and not any(
                    k in v for group in _TOKEN_KEYS.values() for k in group):
                v = v.get("usage")
                if not isinstance(v, dict):
                    continue
            return v
    return None


def extract_usage(resp, model="", kind=""):
    """从一条上游响应里抽出归一化的 usage 记录；无 token 信息返回 None。

    `kind`/`model` 由调用点填（它比响应本身更清楚这次是图/视频/LLM、用的谁）。
    返回 dict 结构固定，缺的 token 项为 0，calls=1。
    """
    if not isinstance(resp, dict):
        return None
    u = _find_usage(resp)
    if u is None:
        # 少数网关把 total 直接放顶层（无 usage 包裹）
        top = {}
        for canon, keys in _TOKEN_KEYS.items():
            for k in keys:
                n = _as_int(resp.get(k))
                if n is not None:
                    top[canon] = n
                    break
        if not top:
            return None
        u = top

    rec = {"kind": str(kind or ""), "model": str(model or ""), "calls": 1}
    got = False
    for canon, keys in _TOKEN_KEYS.items():
        val = None
        for k in keys:
            n = _as_int(u.get(k))
            if n is not None:
                val = n
                break
        if val is not None:
            rec[canon] = val
            got = True
        else:
            rec[canon] = 0
    if not got:
        return None
    # total 缺失但从 prompt+completion 能算出合理值 → 补齐（不臆造，仅求和）
    if not rec.get("total_tokens") and (rec.get("prompt_tokens") or rec.get("completion_tokens")):
        rec["total_tokens"] = rec.get("prompt_tokens", 0) + rec.get("completion_tokens", 0)
    rec["ts"] = time.time()
    return rec


def note(rec, state_path=None):
    """追加一条 usage 记录。任何异常静默吞掉；无路径=no-op。

    state_path 缺省时读 env SHUOHAO_USAGE_STATE。返回是否真的写入。
    """
    if not isinstance(rec, dict) or not rec:
        return False
    p = state_path if state_path is not None else os.environ.get(ENV_STATE, "")
    if not p:
        return False
    try:
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n"
        with _LOCK:
            path = Path(p)
            path.parent.mkdir(parents=True, exist_ok=True)
            # 单行 append：a 模式不截断、不读改写，多进程各写各的行。
            with open(path, "a", encoding="utf-8") as f:
                f.write(line)
        return True
    except Exception:
        return False


def note_usage(resp, *, model="", kind="", state_path=None):
    """便捷入口：extract_usage + note 一步完成。返回写入的记录或 None。"""
    try:
        rec = extract_usage(resp, model=model, kind=kind)
    except Exception:
        return None
    if rec is None:
        return None
    note(rec, state_path=state_path)
    return rec


def _empty_summary():
    return {
        "calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0,
        "by_kind": {}, "by_model": {},
    }


def _accum(bucket, rec):
    bucket["calls"] += int(rec.get("calls") or 0)
    for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
        bucket[k] += int(rec.get(k) or 0)


def summary(state_path=None):
    """读取账本全量并汇总。坏行跳过；无文件/无路径返回空结构。

    返回：
      {calls, prompt_tokens, completion_tokens, total_tokens,
       by_kind: {llm:{同四列}, image:{...}, ...},
       by_model: {name:{同四列}}}
    """
    p = state_path if state_path is not None else os.environ.get(ENV_STATE, "")
    out = _empty_summary()
    if not p:
        return out
    try:
        path = Path(p)
        if not path.exists():
            return out
        with path.open("r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if not isinstance(rec, dict):
                    continue
                # 合法的记账行至少带 calls 或某个 token 字段；其余（坏行/空字典）跳过
                if not any(k in rec for k in ("calls", "total_tokens", "prompt_tokens")):
                    continue
                _accum(out, rec)
                kind = str(rec.get("kind") or "unknown")
                model = str(rec.get("model") or "unknown")
                kb = out["by_kind"].setdefault(kind, _empty_summary_kind())
                _accum(kb, rec)
                mb = out["by_model"].setdefault(model, _empty_summary_kind())
                _accum(mb, rec)
        return out
    except Exception:
        return out


def _empty_summary_kind():
    return {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}


def clear(state_path=None):
    """清空账本（仅自测用）。返回是否删掉。"""
    p = state_path if state_path is not None else os.environ.get(ENV_STATE, "")
    if not p:
        return False
    try:
        path = Path(p)
        if path.exists():
            path.unlink()
            return True
    except Exception:
        pass
    return False


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="usage 账本汇总/查看")
    ap.add_argument("--state", default="", help="账本路径，缺省读 env SHUOHAO_USAGE_STATE")
    ap.add_argument("--clear", action="store_true", help="清空账本")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    a = ap.parse_args()
    if a.clear:
        ok = clear(a.state or None)
        print("cleared" if ok else "no file")
    else:
        s = summary(a.state or None)
        if a.json:
            print(json.dumps(s, ensure_ascii=False, indent=2))
        else:
            print("calls=%(calls)d prompt=%(prompt_tokens)d completion=%(completion_tokens)d "
                  "total=%(total_tokens)d" % s)
            for k, v in (s.get("by_kind") or {}).items():
                print("  %-8s calls=%(calls)d total=%(total_tokens)d" % (k, v))
            for m, v in (s.get("by_model") or {}).items():
                print("  %-24s calls=%(calls)d total=%(total_tokens)d" % (m, v))
