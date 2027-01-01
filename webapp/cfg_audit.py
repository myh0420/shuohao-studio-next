"""配置键对账：谁在读、能不能传进来。

为什么要有这个文件：P84 把"插画背景层"做进了渲染脚本，却忘了把
`talk_art_*` 四个键登记进 `_PIPELINE_CFG_KEYS`。结果是——功能在代码里，
表单填了没反应，接口传了被丢掉，日志里一句错都没有。真机跑了三次才发现
（`art_n` 恒为 0）。

这一类洞的共同特征：**读的地方在 `lanes/*.py`，写进来的路只有两条**
（请求体 → 白名单；`config.json` → 全局配置合并）。两条路都没有，这个键
就是写死的常量，界面上永远调不动。

所以这里把三条信息摆在一起对账：
  1. 代码里 `_cfg(ctx, "k")` 读到了哪些键；
  2. `server._PIPELINE_CFG_KEYS` 收哪些键（请求体那条路）；
  3. `config.json` 里有哪些键（配置合并那条路）。

判据只有一条：**既不在 2 也不在 3 的键 = 传不进来**。

刻意不用 import server：它对模块级有副作用（起 store、读密钥），单测里
import 一次就够重了。这里只做源码解析，一个字都不执行。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

# `_cfg(ctx, "key")` / `_cfg(ctx,"key", 默认值)` —— 只要第一个字符串参数
_CFG_RE = re.compile(r'_cfg\(\s*ctx\s*,\s*"([a-z0-9_]+)"')
_WL_RE = re.compile(r"_PIPELINE_CFG_KEYS = \[(.*?)\n\]", re.S)
_STR_RE = re.compile(r'"([a-z0-9_]+)"')


def read_used(root: Path) -> dict:
    """{键: {读它的文件}}。只扫 webapp 下的 py，扫 src/scripts 会把脚本参数名也算进来。

    要跳过本文件自己：它正文里就写着 `_cfg(ctx, "k")` 这种示例，扫进来会把
    "k" 和 "key" 报成缺口——工具把自己骗了，是最典型的假阳性来源。
    """
    used = {}
    webapp = Path(root) / "webapp"
    for p in sorted(webapp.rglob("*.py")):
        if p.name == "cfg_audit.py":
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        for k in _CFG_RE.findall(text):
            used.setdefault(k, set()).add(str(p.relative_to(root)).replace("\\", "/"))
    return used


def read_whitelist(root: Path) -> set:
    """从 server.py 源码里抠白名单。抠不到就返回空集——调用方要把这当成"读失败"，
    不能当成"白名单是空的"（那样每条键都会被报成缺口，噪音盖住真问题）。"""
    srv = Path(root) / "webapp" / "server.py"
    try:
        text = srv.read_text(encoding="utf-8")
    except OSError:
        return set()
    m = _WL_RE.search(text)
    return set(_STR_RE.findall(m.group(1))) if m else set()


def read_config_keys(root: Path) -> set:
    """config.json 的键。文件不存在时返回空集（新克隆的项目就是这种状态）。"""
    p = Path(root) / "webapp" / "config.json"
    try:
        return set((json.loads(p.read_text(encoding="utf-8")) or {}).keys())
    except Exception:
        return set()


def audit(root) -> dict:
    """返回对账结果。

    - `used`：代码读到的键数
    - `whitelist` / `config`：两条来路各有多少键
    - `unreachable`：**两条路都进不来**的键（这是要修的那一类）
    - `config_only`：只在 config.json、不在白名单（能进，但只能改文件，表单传不进去）
    - `ok`：`unreachable` 为空
    """
    root = Path(root)
    used = read_used(root)
    wl = read_whitelist(root)
    cfg = read_config_keys(root)
    unreachable = {k: sorted(v) for k, v in used.items() if k not in wl and k not in cfg}
    config_only = sorted(k for k in used if k in cfg and k not in wl)
    return {
        "used": len(used),
        "whitelist": len(wl),
        "config": len(cfg),
        "unreachable": unreachable,
        "config_only": config_only,
        "ok": not unreachable and bool(wl),
        "why_not_ok": "" if wl else "server.py 里的白名单没解析出来（判据不可信）",
    }


def line(rep: dict) -> str:
    """启动日志用的一行话。没有缺口就一句"对账干净"，有就点名。"""
    if not rep.get("ok"):
        if rep.get("why_not_ok"):
            return "[cfg] 配置键对账跳过：" + rep["why_not_ok"]
        ks = sorted(rep.get("unreachable") or {})
        return "[cfg] 有 %d 个键两条路都进不来（写死常量）：%s" % (len(ks), "、".join(ks))
    return ("[cfg] 配置键对账干净：读 %d 键，白名单 %d，config %d"
            % (rep.get("used") or 0, rep.get("whitelist") or 0, rep.get("config") or 0))
