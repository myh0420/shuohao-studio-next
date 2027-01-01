# -*- coding: utf-8 -*-
"""念法模板库（P121）：把一片的 voice_text.json 存成模板，下一片能直接套。

为什么单独做一层，而不是直接让人拷文件：念法表是"这一片刻意怎么写"的知识
（"续渲"念成"续渲染"、"P102"念成"第一百零二批"），它在同一系列片里几乎不变。
让人每开一片手工再敲一遍，实际结果就是没人敲——旁白一路念错到成片。

三条设计取舍：
  * **模板只是文本表**，不含音色/语速。音色是"谁在说"，念法是"这些字怎么念"，
    两者跟片的生命周期不同（同一系列常常换音色、不换念法）。
  * **套用默认只填空**（mode=fill）。当前片已经写过的镜，是这一片自己的判断，
    不该被上一片的知识盖掉；要整表替换得显式说 replace，并在回话里报"冲掉几处"。
  * **落盘位置与模板库其它成员并列**（templates/voice_text/），可用环境变量
    SHUOHAO_VT_TPL_DIR 指到别处——单测要隔离，不能往真库写。
"""

import hashlib
import json
import os
import re
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SAFE = re.compile(r"[^a-z0-9]+")
_NAME_MAX = 60


def tpl_dir():
    """念法模板目录；SHUOHAO_VT_TPL_DIR 可覆盖（单测隔离用）。"""
    env = os.environ.get("SHUOHAO_VT_TPL_DIR")
    d = Path(env) if env else (_ROOT / "templates" / "voice_text")
    d.mkdir(parents=True, exist_ok=True)
    return d


def make_id(name):
    """名字 → 稳定 id。纯中文名用短哈希：拼音化要靠第三方库，不值得为它引依赖。

    注意顺序是"先小写再折叠"：反过来先折叠会把大写字母当成非法字符（"MuYu S1" →
    "u-u-1"），同一个人两次打名字大小写不同就会得到两个 id、存成两份模板。
    """
    s = _SAFE.sub("-", (name or "").strip().lower()).strip("-")
    if len(s) >= 2:
        return "vt-" + s[:48]
    return "vt-" + hashlib.sha1((name or "").encode("utf-8")).hexdigest()[:8]


def _path(tid):
    """id → 文件路径。只认 id 里的安全字符，挡住 ../ 这类穿越。"""
    t = str(tid or "").strip()
    if not re.match(r"^[a-z0-9\-_]{2,64}$", t):
        raise ValueError("模板 id 不合法：%r" % tid)
    return tpl_dir() / (t + ".json")


def _counts(texts):
    """表里几个是"改过"、几个是"不念"。给列表和回话用，别让人点开看。"""
    n = len(texts or {})
    off = len([1 for v in (texts or {}).values() if not str(v).strip()])
    return {"n": n, "off": off, "on": n - off}


def save(name, texts, from_job="", note=""):
    """把一个 {镜号: 念法} 表存成模板。同名会覆盖（同一个 id），不生成一堆 v2。"""
    nm = str(name or "").strip()[:_NAME_MAX]
    if not nm:
        raise ValueError("模板要有个名字")
    clean = {}
    for k, v in (texts or {}).items():
        if not isinstance(v, str):
            continue
        clean[str(k)] = v
    if not clean:
        raise ValueError("这一片还没有任何念法可存（表是空的）")
    tid = make_id(nm)
    doc = {"v": 1, "id": tid, "name": nm, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
           "from_job": str(from_job or ""), "note": str(note or "")[:200],
           "texts": clean}
    doc.update(_counts(clean))
    p = _path(tid)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
    return doc


def load(tid):
    p = _path(tid)
    if not p.is_file():
        raise FileNotFoundError("没有这个念法模板：%s" % tid)
    doc = json.loads(p.read_text(encoding="utf-8"))
    doc["texts"] = doc.get("texts") if isinstance(doc.get("texts"), dict) else {}
    return doc


def list_templates():
    """列出模板：按时间倒序。坏文件不抛异常，标一个 problems 让人看得见。"""
    out = []
    for p in sorted(tpl_dir().glob("*.json")):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:
            out.append({"id": p.stem, "name": p.stem, "problems": ["读不出：%s" % str(e)[:60]]})
            continue
        c = _counts(d.get("texts") if isinstance(d.get("texts"), dict) else {})
        out.append({"id": d.get("id") or p.stem, "name": d.get("name") or p.stem,
                    "at": d.get("at") or "", "from_job": d.get("from_job") or "",
                    "n": c["n"], "off": c["off"], "on": c["on"]})
    out.sort(key=lambda x: str(x.get("at") or ""), reverse=True)
    return out


def delete(tid):
    p = _path(tid)
    if not p.is_file():
        return False
    p.unlink()
    return True


def merge_into(cur, texts, mode="fill"):
    """把模板表套进当前表：返回 (新表, 账)。

    mode=fill   → 只补当前没写过的镜（默认）
    mode=replace→ 模板里的镜直接盖掉，其余保留
    账里记"补了几处 / 盖了几处 / 留着几处"——用户要能一眼看出这次套用动了他的东西没有。
    """
    cur = {str(k): v for k, v in (cur or {}).items() if isinstance(v, str)}
    new = dict(cur)
    filled = overwritten = 0
    for k, v in (texts or {}).items():
        k = str(k)
        if k in cur and mode != "replace":
            continue
        if k in cur:
            overwritten += 1
        else:
            filled += 1
        new[k] = v
    keep = len([1 for k in cur if k not in (texts or {})])
    return new, {"mode": "replace" if mode == "replace" else "fill",
                 "filled": filled, "overwritten": overwritten, "keep": keep,
                 "n": len(new)}
