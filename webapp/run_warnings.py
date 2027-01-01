#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""执行告警收集：把流水线步骤里的告警/失败汇总成一份 JSON，给报告页用。

背景（用户原话「生成步骤提示，但在报告里却没有这些警告」）：
  告警一直只活在两个地方——任务详情弹窗的步骤列表，和 `job["warnings"]` 字符串数组。
  打开报告（report.html）看到的是一片「全绿」，根本不知道哪一步没完全成功。

做法：
  1) collect_warnings() 从 steps 里挑出 warn/error/fail/timeout 的步骤；
  2) write_run_warnings() 落成 <run>/run-warnings.json；
  3) report.mjs 读它渲染报告顶部的「执行告警」面板；页面在浏览器里打开时
     还会再拉一次这份文件——⑧报告 渲染之后才产生的告警（⑪合集 / ⑫成片）
     在静态快照里是没有的。

单独一个零依赖模块：board.py（渲染报告）与 pipeline.py（跑流水线）都要用，
而 pipeline.py 不该为了一个函数把 board.py 那一串重依赖拖进来。
"""
import json
import os
import time
from pathlib import Path

# sidecar 文件名。report.mjs 按同名约定去 run 目录里找它（相对 report.html）。
SIDECAR_NAME = "run-warnings.json"

# 步骤状态 → 严重度。同名步骤多次出现时保留更严重的那条（warn → error 升级）。
_SEVERITY = {"warn": 1, "timeout": 2, "fail": 3, "error": 4}
_ALERT_STATUS = tuple(_SEVERITY)

_DETAIL_MAX = 300

# 自由文本告警的「名: 详情」分隔符：半角冒号与全角冒号都认
_NAME_SEP = "："


def _split_name_detail(text):
    """把自由文本告警拆成 (名, 详情)。

    流水线里的自由文本告警两种分隔符都有：
      "③圣经卡-陆沉: LLM 生成 intake 失败"   （半角）
      "⑩QC阻断：…"                            （全角）
    """
    s = str(text or "").strip()
    if not s:
        return "", ""
    i = s.find(":")
    j = s.find(_NAME_SEP)
    if i < 0 or (0 <= j < i):
        i = j
    if i < 0:
        return s, ""
    return s[:i].strip(), s[i + 1:].strip()

# 进程内缓存：上一次写出去的告警集合。流水线里 _notify() 调得很频繁，
# 告警集合通常不变 —— 变了才落盘。（跨进程不共享，但每个 run 目录由一个 worker 写。）
_LAST_WRITTEN = {}


def collect_warnings(steps, extra=None):
    """从 steps 里挑出告警/失败条目。

    返回 [{"name", "status", "detail"}]，按首次出现顺序排列。
    同名步骤只留一条：状态取最严重的，detail 取更长（信息更多）的那份。

    extra 是流水线的自由文本告警（ctx.warnings，形如 "③圣经卡-陆沉: …"）。
    其中一部分已经有配对的步骤条目（那部分以步骤为准，detail 更准），
    另一部分只存在于 warnings 里（如「LLM 生成 intake 失败」——它 continue 掉了，
    根本没有步骤条目），这些补进来，否则报告里会漏。
    """
    out = []
    idx = {}
    # 自由文本告警先建索引：既用来补 steps 里没有的条目，
    # 也用来在步骤条目本身没有 stderr/stdout 详情时补一句说明。
    # P87：这里原来按"名"去重，于是 T6 质检的三条告警（抽稀说明 / 判冻口径偏弱 /
    # 8 镜插画退回纯色底）只剩一条，报告顶部只看到"抽稀判定"，而"8 镜没贴上图"
    # 这件真正要人管的事凭空消失。改成按「名 + 详情」去重：同一步的多条告警
    # 是不同的事实，不该互相覆盖。
    extra_pairs = []
    for raw in extra or []:
        nm, dt = _split_name_detail(raw)
        if nm and (nm, dt) not in extra_pairs:
            extra_pairs.append((nm, dt))
    extra_map = {}
    for nm, dt in extra_pairs:
        extra_map.setdefault(nm, dt[:_DETAIL_MAX])
    for st in steps or []:
        if not isinstance(st, dict):
            continue
        status = str(st.get("status") or "").strip().lower()
        if status not in _ALERT_STATUS:
            continue
        name = str(st.get("name") or "").strip()
        if not name:
            continue
        detail = ""
        for key in ("stderr", "stdout"):
            raw = str(st.get(key) or "").strip()
            if raw:
                detail = raw.splitlines()[0].strip()[:_DETAIL_MAX]
                break
        if not detail:
            # 步骤没带 stderr/stdout（判断型步骤常见）→ 用自由文本告警的说明兜底，
            # 免得报告里只剩一个光秃秃的步骤名。
            detail = extra_map.get(name, "")
        pos = idx.get(name)
        if pos is None:
            idx[name] = len(out)
            out.append({"name": name, "status": status, "detail": detail})
        else:
            old = out[pos]
            if _SEVERITY.get(status, 0) >= _SEVERITY.get(old["status"], 0):
                old["status"] = status
            if len(detail) > len(old.get("detail") or ""):
                old["detail"] = detail
    # 自由文本告警：steps 里没有同名条目的补进来；有同名条目的也照补 ——
    # 因为那可能是"同一步里的另一件事"（见上面 P87 的说明）。
    # 既要防重复（同一句话），也要防"同一件事说了两遍"（步骤 stderr 与自由文本
    # 往往只是截断长度不同），所以先看已有详情是不是互相包含。
    for nm, dt in extra_pairs:
        if not nm:
            continue
        dt = dt[:_DETAIL_MAX]
        same = [e for e in out if e["name"] == nm]
        if any((e.get("detail") or "") == dt for e in same):
            continue
        # 只把"足够长的互相包含"判成同一件事：短的往往是"已退回""完成"这类
        # 尾巴，被长句包含是常态，拿它去重会把真告警吃掉。
        if any(dt and len(min(dt, e.get("detail") or "", key=len)) >= 20
               and (dt in (e.get("detail") or "") or (e.get("detail") or "") in dt)
               for e in same if (e.get("detail") or "")):
            continue
        out.append({"name": nm, "status": "warn", "detail": dt})
        idx.setdefault(nm, len(out) - 1)
    return out


def build_payload(steps, extra=None):
    """告警 sidecar 的完整内容。"""
    warnings = collect_warnings(steps, extra)
    return {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(warnings),
        "warnings": warnings,
    }


def append_warning(output_dir, name, detail, status="warn"):
    """把一条非流水线告警并入 sidecar，供报告顶部立即显示。

    场景：用户在任务详情里手动保存了 script.json / outline.json。保存接口只写回
    文件并打过期标记，不自动重跑；但报告页的告警面板必须马上能看到「下游可能过期」。
    同名告警按最新一次覆盖，避免反复保存堆成几十条。
    """
    try:
        d = Path(output_dir)
        if not d.is_dir():
            return None
        f = d / SIDECAR_NAME
        old = {}
        try:
            old = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            old = {}
        warnings = [w for w in (old.get("warnings") or []) if isinstance(w, dict)]
        warnings = [w for w in warnings if str(w.get("name") or "") != str(name)]
        warnings.insert(0, {"name": str(name), "status": str(status or "warn"),
                            "detail": str(detail or "")[:_DETAIL_MAX]})
        payload = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "count": len(warnings),
            "warnings": warnings,
        }
        tmp = d / (SIDECAR_NAME + ".edit.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(f))
        _LAST_WRITTEN[str(f)] = warnings
        return f
    except Exception:
        return None


def write_run_warnings(output_dir, steps, extra=None, force=False):
    """把告警写到 <run>/run-warnings.json（原子替换）。

    内容没变就不重写——流水线里 _notify() 调得很频繁，而告警集合通常不变。
    返回写好的文件路径；写不了（目录不存在 / 只读）返回 None，不抛异常。
    """
    try:
        d = Path(output_dir)
        if not d.is_dir():
            return None
        warnings = collect_warnings(steps, extra)
        f = d / SIDECAR_NAME
        key = str(f)
        if not force and _LAST_WRITTEN.get(key) == warnings:
            return f
        if not force:
            try:
                old = json.loads(f.read_text(encoding="utf-8"))
                if old.get("warnings") == warnings:
                    _LAST_WRITTEN[key] = warnings
                    return f
            except Exception:
                pass
        payload = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "count": len(warnings),
            "warnings": warnings,
        }
        tmp = d / (SIDECAR_NAME + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(f))
        _LAST_WRITTEN[key] = warnings
        return f
    except Exception:
        return None
