#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
runtime_deps.py —— 运行时依赖解析与预检（跨平台，仅标准库）。

为什么需要它：
  裸机（Windows/macOS/Linux）与容器（Docker）里 ffmpeg / node 的落点完全不同。
  过去 _find_ffmpeg() 里硬编码了 <项目根>/tools/... 这类绝对路径，
  换台机器或进容器就找不到。本模块把「找依赖」变成一条有优先级的统一链路，
  并提供机器可读的预检报告，供 webapp 的「运行环境」卡片直接展示。

ffmpeg / ffprobe 解析顺序（先命中先用）：
  ① 环境变量 FFMPEG_BIN / FFMPEG_PATH（ffprobe 用 FFPROBE_BIN / FFPROBE_PATH）
  ② 项目自带 vendor/ffmpeg/、tools/ffmpeg/（放二进制即可，适合离线分发）
  ③ 本地 npm 的 ffmpeg-static 包（webapp/electron/node_modules/ffmpeg-static/）
  ④ 系统 PATH（shutil.which —— Docker 里 apt 装的 /usr/bin/ffmpeg 走这条）
  ⑤ 已知安装落点兜底（Windows 老环境，兼容历史行为）

命令行：
  python scripts/runtime_deps.py check            # 人类可读预检
  python scripts/runtime_deps.py check --json     # 机器可读（webapp / CI）
  python scripts/runtime_deps.py which ffmpeg      # 只打印解析到的路径
  python scripts/runtime_deps.py env               # 打印环境画像（含容器判定）
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

IS_WIN = os.name == "nt"
EXE_EXT = ".exe" if IS_WIN else ""

# 老环境兜底路径：只在前面全部未命中时才用，指向仓库内的 tools/ffmpeg，
# 不再硬编码本机绝对路径（如需自定义，设环境变量 FFMPEG_BIN / FFMPEG_PATH）。
_LEGACY_FFMPEG_HINTS = []


def project_root() -> Path:
    """项目根目录（本文件位于 <root>/scripts/）。"""
    return Path(__file__).resolve().parent.parent


def _existing_file(p: Path) -> str | None:
    try:
        if p.is_file():
            return str(p)
    except OSError:
        pass
    return None


def _env_path(*names: str) -> str | None:
    for n in names:
        v = os.environ.get(n)
        if v and os.path.exists(v):
            return v
    return None


def _which(name: str) -> str | None:
    """shutil.which 的容错版：Windows 上补 .exe，PATH 里有坏目录也不抛。"""
    for cand in (name, name + EXE_EXT):
        try:
            p = shutil.which(cand)
        except Exception:
            p = None
        if p:
            return p
    return None


def _candidates(bin_name: str, env_names: tuple[str, ...]):
    """按优先级产出候选路径（可读的 generator，便于 which 命令排查）。"""
    root = project_root()

    v = _env_path(*env_names)
    if v:
        yield ("env:" + env_names[0], v)

    for d in ("vendor/ffmpeg", "tools/ffmpeg", "vendor/ffmpeg-static", "tools/ffmpeg-static"):
        p = _existing_file(root / d / (bin_name + EXE_EXT))
        if p:
            yield ("project:" + d, p)

    for d in ("webapp/electron/node_modules/ffmpeg-static",
              "node_modules/ffmpeg-static"):
        p = _existing_file(root / d / (bin_name + EXE_EXT))
        if p:
            yield ("npm:ffmpeg-static", p)

    p = _which(bin_name)
    if p:
        yield ("PATH", p)

    if IS_WIN:
        for hint in [str(project_root() / "tools" / "ffmpeg")]:
            p = _existing_file(Path(hint) / (bin_name + EXE_EXT))
            if p:
                yield ("legacy", p)


def resolve(bin_name: str, env_names: tuple[str, ...] = ()) -> tuple[str | None, str]:
    """返回 (路径, 来源标签)。找不到返回 (None, "")。"""
    for label, path in _candidates(bin_name, env_names):
        return path, label
    return None, ""


def find_ffmpeg() -> str | None:
    return resolve("ffmpeg", ("FFMPEG_BIN", "FFMPEG_PATH"))[0]


def find_ffprobe() -> str | None:
    return resolve("ffprobe", ("FFPROBE_BIN", "FFPROBE_PATH"))[0]


# 跨平台字体候选：Windows / macOS / Linux(Docker 里靠 fonts-noto-cjk)
# Windows 字体目录从 %SystemRoot% 推导，不写死 C:（Windows 装在其他盘也能找到）
_WIN_FONTS = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "Fonts")
_FONT_CANDIDATES = [
    os.path.join(_WIN_FONTS, "msyh.ttc"),
    os.path.join(_WIN_FONTS, "msyhbd.ttc"),
    os.path.join(_WIN_FONTS, "simhei.ttf"),
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/STHeiti Medium.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def find_font() -> str | None:
    """找一个能渲染中文的字体文件（PIL 打标签/封面用）。找不到返回 None。"""
    v = _env_path("FONT_PATH", "CJK_FONT")
    if v:
        return v
    for cand in _FONT_CANDIDATES:
        if os.path.exists(cand):
            return cand
    return None


def require_ffmpeg() -> str:
    """拿到 ffmpeg 路径，拿不到就抛带修复指引的异常（流水线里早失败早省事）。"""
    p = find_ffmpeg()
    if p:
        return p
    raise RuntimeError(
        "未找到 ffmpeg。三种解决办法任选其一：\n"
        "  1) 装系统 ffmpeg 并加入 PATH（Windows: winget install Gyan.FFmpeg；Linux: apt install ffmpeg）；\n"
        "  2) 把 ffmpeg 可执行文件放到 <项目根>/vendor/ffmpeg/ 下（离线分发推荐）；\n"
        "  3) 设置环境变量 FFMPEG_BIN 指向 ffmpeg 可执行文件的绝对路径。"
    )


_version_cache: dict[str, dict] = {}


def version_of(bin_path: str) -> dict:
    """跑一次 `-version` 取版本行（带缓存）。返回 {ok, version, error}。"""
    if bin_path in _version_cache:
        return _version_cache[bin_path]
    info = {"ok": False, "version": "", "error": ""}
    try:
        r = subprocess.run([bin_path, "-version"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=15)
        first = (r.stdout or r.stderr or "").splitlines()
        line = first[0].strip() if first else ""
        info["ok"] = r.returncode == 0
        # 只留 "ffmpeg version 7.1-..." 这一段，后面 builds 信息对预检没意义
        if line:
            info["version"] = line[:90]
    except FileNotFoundError:
        info["error"] = "文件不存在或不可执行"
    except subprocess.TimeoutExpired:
        info["error"] = "执行超时（15s）"
    except Exception as e:  # noqa: BLE001
        info["error"] = str(e)[:120]
    _version_cache[bin_path] = info
    return info


def _node_version() -> dict:
    """node -v（走 PATH；Docker 里由镜像安装）。"""
    exe = _which("node")
    if not exe:
        return {"ok": False, "path": "", "version": "", "error": "未找到 node（skills 里的 *.mjs 需要 Node ≥ 18）"}
    try:
        r = subprocess.run([exe, "-v"], capture_output=True, text=True, timeout=15)
        return {"ok": r.returncode == 0, "path": exe, "version": (r.stdout or "").strip(), "error": ""}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "path": exe, "version": "", "error": str(e)[:120]}


def _python_pkgs() -> list[dict]:
    """检查流水线用到的第三方 Python 包（目前只有 Pillow 是硬需求）。"""
    out = []
    spec = [("PIL", "Pillow", "十视图拼贴 / 封面排版需要（pip install Pillow）")]
    for mod, pkg, hint in spec:
        try:
            m = __import__(mod)
            ver = getattr(m, "__version__", "")
            out.append({"name": pkg, "ok": True, "version": str(ver), "hint": ""})
        except Exception:  # noqa: BLE001
            out.append({"name": pkg, "ok": False, "version": "", "hint": hint})
    return out


def is_container() -> bool:
    """尽力判断是否在容器里（只用于提示，不做逻辑分支）。"""
    if os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv"):
        return True
    try:
        with open("/proc/1/cgroup", "r", encoding="utf-8", errors="ignore") as f:
            txt = f.read()
        return any(k in txt for k in ("docker", "kubepods", "containerd"))
    except OSError:
        return False


def _writable(p: Path) -> tuple[bool, str]:
    """返回 (是否可写, 失败原因)。

    固定文件名 .write_probe 在并发复检时会互相踩（一个进程刚 unlink，
    另一个正好写），所以用 pid + 线程号做唯一名；异常文本一并带回，
    否则「输出目录不可写」只能显示一句通用提示，Windows 裸机上还被
    误导成「容器里请挂载 /app/output」。
    """
    probe = p / (".write_probe_%d_%d" % (os.getpid(), __import__("threading").get_ident()))
    try:
        p.mkdir(parents=True, exist_ok=True)
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True, ""
    except Exception as e:  # noqa: BLE001
        return False, "%s: %s" % (type(e).__name__, e)
    finally:
        try:
            if probe.exists():
                probe.unlink()
        except Exception:
            pass


def collect() -> dict:
    """完整预检报告（JSON 友好）。webapp 的 /api/system/deps 直接返回本结构。"""
    root = project_root()
    ff_path, ff_src = resolve("ffmpeg", ("FFMPEG_BIN", "FFMPEG_PATH"))
    fp_path, fp_src = resolve("ffprobe", ("FFPROBE_BIN", "FFPROBE_PATH"))

    ff_info = version_of(ff_path) if ff_path else {"ok": False, "version": "", "error": "未找到 ffmpeg"}
    fp_info = version_of(fp_path) if fp_path else {"ok": False, "version": "", "error": "未找到 ffprobe"}

    items = [
        {
            "key": "python", "label": "Python", "required": True,
            "ok": True, "version": platform.python_version(), "path": sys.executable,
            "source": "runtime", "hint": "",
        },
        dict({"key": "node", "label": "Node.js", "required": True}, **_node_version(),
             source="PATH" if _which("node") else ""),
        {
            "key": "ffmpeg", "label": "ffmpeg", "required": True,
            "ok": bool(ff_path) and ff_info.get("ok", False),
            "version": ff_info.get("version", ""), "path": ff_path or "",
            "source": ff_src, "error": ff_info.get("error", ""),
            "hint": "" if ff_path else "装系统 ffmpeg、或放到 vendor/ffmpeg/、或设 FFMPEG_BIN",
        },
        {
            "key": "ffprobe", "label": "ffprobe", "required": False,
            "ok": bool(fp_path) and fp_info.get("ok", False),
            "version": fp_info.get("version", ""), "path": fp_path or "",
            "source": fp_src, "error": fp_info.get("error", ""),
            "hint": "" if fp_path else "可选：探测视频时长/分辨率时用；与 ffmpeg 同目录一般自带",
        },
    ]
    for pkg in _python_pkgs():
        items.append({
            "key": pkg["name"].lower(), "label": pkg["name"], "required": True,
            "ok": pkg["ok"], "version": pkg["version"], "path": "", "source": "pip",
            "hint": pkg["hint"] if not pkg["ok"] else "",
        })

    out_dir = root / "output"
    out_ok, out_err = _writable(out_dir)   # 只探测一次：旧版在 ok 和 hint 里各探一次
    in_docker = is_container()
    if out_ok:
        out_hint = ""
    elif in_docker:
        out_hint = "容器内请挂载可写卷到 /app/output；宿主目录若属 root，chown -R $USER output 或加 user: \"${UID}:${GID}\""
    else:
        out_hint = ("裸机：检查目录只读属性/ACL、磁盘剩余空间、安全软件拦截；"
                    "服务进程若被沙箱限制写盘也会只报这一项失败")
    items.append({
        "key": "output", "label": "输出目录可写", "required": True,
        "ok": out_ok, "version": "", "path": str(out_dir),
        "source": "fs", "error": out_err, "hint": out_hint,
    })

    missing = [i["label"] for i in items if i["required"] and not i["ok"]]
    return {
        "ok": not missing,
        "missing": missing,
        "items": items,
        "env": {
            "platform": platform.platform(),
            "machine": platform.machine(),
            "python": platform.python_version(),
            "cwd": os.getcwd(),
            "project_root": str(root),
            "container": in_docker,
            "ffmpeg_source": ff_src,
        },
    }


def _human(report: dict) -> str:
    lines = []
    env = report["env"]
    lines.append(f"运行环境：{env['platform']}  ({env['machine']})")
    lines.append(f"Python {env['python']}    容器内运行：{'是' if env['container'] else '否'}")
    lines.append(f"项目根：{env['project_root']}")
    lines.append("")
    for it in report["items"]:
        mark = "✓" if it["ok"] else ("✗" if it.get("required") else "·")
        ver = it.get("version") or it.get("error") or ""
        src = f" [{it['source']}]" if it.get("source") else ""
        lines.append(f"  {mark} {it['label']:<14} {ver[:70]}{src}")
        if not it["ok"] and it.get("hint"):
            lines.append(f"      → {it['hint']}")
    lines.append("")
    if report["ok"]:
        lines.append("结论：全部必需依赖就绪，可以跑流水线。")
    else:
        lines.append("结论：缺少 " + "、".join(report["missing"]) + "，按上面提示补齐即可。")
    return "\n".join(lines)


def main(argv: list[str]) -> int:
    cmd = (argv[1] if len(argv) > 1 else "check").lower()

    if cmd == "check":
        rep = collect()
        if "--json" in argv:
            print(json.dumps(rep, ensure_ascii=False, indent=1))
        else:
            print(_human(rep))
        return 0 if rep["ok"] else 1

    if cmd == "which":
        target = (argv[2] if len(argv) > 2 else "ffmpeg").lower()
        if target.startswith("ffprobe"):
            p, src = resolve("ffprobe", ("FFPROBE_BIN", "FFPROBE_PATH"))
        elif target == "node":
            p, src = _which("node"), "PATH"
        else:
            p, src = resolve("ffmpeg", ("FFMPEG_BIN", "FFMPEG_PATH"))
        if not p:
            print(f"{target}: 未找到", file=sys.stderr)
            return 1
        print(f"{p}  [{src}]")
        return 0

    if cmd == "env":
        rep = collect()
        print(json.dumps(rep["env"], ensure_ascii=False, indent=1))
        return 0

    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
