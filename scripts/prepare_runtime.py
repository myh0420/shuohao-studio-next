#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
prepare_runtime.py — 为桌面安装包准备「目标平台」的内置运行时。

为什么需要它：`webapp/electron/runtime/` 被 .gitignore 排除（300 MB 二进制不进仓库），
本地那份只有 Windows 版。CI 在 ubuntu / macos runner 上构建时，必须现场拉一份对应
平台的 python / node / ffmpeg，否则安装包里会缺运行时 —— main.js 的打包态分支固定读
`runtime/python/bin/python3`、`runtime/node/node`、`runtime/ffmpeg/ffmpeg`，缺一个就起不来。

布局（与 main.js:150-155 的判定严格一致）：

    runtime/python/python.exe          win
    runtime/python/bin/python3         mac / linux
    runtime/node/node.exe | node
    runtime/ffmpeg/ffmpeg.exe | ffmpeg
    runtime/ffmpeg/ffprobe.exe | ffprobe

来源（2026-12-19 实测可下载）：
    python  astral-sh/python-build-standalone 的 cpython-3.13.*-<triple>-install_only
    node    nodejs.org/dist 固定版本
    ffmpeg  BtbN/FFmpeg-Builds（win/linux，静态 gpl）
            eugeneware/ffmpeg-static（mac，原生 arm64/x64，含 ffmpeg 与 ffprobe）

用法：
    python scripts/prepare_runtime.py --platform linux-x64
    python scripts/prepare_runtime.py --platform mac-arm64 --dry-run
    python scripts/prepare_runtime.py --platform win-x64 --force

幂等：目标目录已齐全时直接跳过（CI 命中 cache 后零下载）。
"""
import argparse
import gzip
import json
import os
import shutil
import stat
import sys
import tarfile
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DEST = os.path.join(ROOT, "webapp", "electron", "runtime")

DEFAULT_PY = "3.13"
DEFAULT_NODE = "22.23.2"

# python-build-standalone 的 release tag ↔ CPython 版本。
# 默认走固定 tag 直接拼下载地址：不依赖 GitHub API（该 release 有 991 个 asset，
# latest 端点响应 1.7 MB，本机实测会 IncompleteRead 断在半路），CI 也可复现。
PY_RELEASES = {
    "20261215": "3.13.18",
}
DEFAULT_PY_TAG = "20261215"

PY_TRIPLES = {
    "win-x64": "x86_64-pc-windows-msvc",
    "linux-x64": "x86_64-unknown-linux-gnu",
    "mac-arm64": "aarch64-apple-darwin",
    "mac-x64": "x86_64-apple-darwin",
}
NODE_ASSET = {
    "win-x64": ("win-x64", "zip"),
    "linux-x64": ("linux-x64", "tar.xz"),
    "mac-arm64": ("darwin-arm64", "tar.gz"),
    "mac-x64": ("darwin-x64", "tar.gz"),
}
FFMPEG_BTBN = {
    "win-x64": "ffmpeg-master-latest-win64-gpl.zip",
    "linux-x64": "ffmpeg-master-latest-linux64-gpl.tar.xz",
}
FFMPEG_STATIC_ARCH = {"mac-arm64": "darwin-arm64", "mac-x64": "darwin-x64"}

UA = {"User-Agent": "shuohao-studio-packager"}
MIRROR_PREFIX = ""  # --mirror-prefix 注入，如 https://ghfast.top/


def log(msg):
    print(msg, flush=True)


def fetch_json(url, tries=3):
    """小体积 JSON 请求。分块读 + 重试：本机连 api.github.com 常在 1.7 MB 响应中断流。"""
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=90) as r:
                buf = bytearray()
                while True:
                    chunk = r.read(65536)
                    if not chunk:
                        break
                    buf.extend(chunk)
                return json.loads(buf.decode("utf-8"))
        except Exception as exc:  # 网络抖动 / IncompleteRead
            last = exc
            log("  [warn] API 第 %d 次失败：%s" % (i + 1, exc))
    raise SystemExit("请求失败（已重试 %d 次）：%s" % (tries, last))


def python_asset_name(tag, triple, minor):
    """优先用固定 tag 拼出文件名；未知 tag 才回落 GitHub API 查找。"""
    if tag in PY_RELEASES:
        ver = PY_RELEASES[tag]
        return ("cpython-%s+%s-%s-install_only.tar.gz" % (ver, tag, triple),
                "https://github.com/astral-sh/python-build-standalone/releases/"
                "download/%s/cpython-%s+%s-%s-install_only.tar.gz" % (tag, ver, tag, triple))
    log("  [warn] tag %s 不在已知映射里，改用 GitHub API 查资产" % tag)
    return pick_python_asset(tag, triple, minor)


def download(url, dst, dry=False):
    if dry:
        log("  [dry] 将下载 %s" % url)
        return
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    real = (MIRROR_PREFIX.rstrip("/") + "/" + url) if MIRROR_PREFIX else url
    log("  ↓ %s" % real)
    req = urllib.request.Request(real, headers=UA)
    with urllib.request.urlopen(req, timeout=600) as r, open(dst, "wb") as f:
        shutil.copyfileobj(r, f, 1024 * 512)
    log("    %.1f MB → %s" % (os.path.getsize(dst) / 1048576.0, dst))


def pick_python_asset(tag, triple, minor):
    """从 release 里挑 cpython-<minor>.*-<triple>-install_only.tar.gz（排除 freethreaded）。"""
    assets = fetch_json("https://api.github.com/repos/astral-sh/python-build-standalone/"
                        "releases/tags/%s" % tag)["assets"]
    cand = [a for a in assets
            if a["name"].startswith("cpython-%s." % minor)
            and a["name"].endswith("-%s-install_only.tar.gz" % triple)
            and "freethreaded" not in a["name"]]
    if not cand:
        raise SystemExit("python-build-standalone %s 里没有 %s 的 install_only 包" % (tag, triple))
    # 同名多版本时取名字里版本号最大的
    cand.sort(key=lambda a: a["name"])
    return cand[-1]["name"], cand[-1]["browser_download_url"]


def extract_member(archive, want, dst_file, tmp):
    """从 zip / tar 里取出第一个路径以 want 结尾的文件，写到 dst_file。"""
    if archive.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            names = [n for n in z.namelist() if n.endswith(want)]
            if not names:
                raise SystemExit("%s 里没有 %s" % (os.path.basename(archive), want))
            with z.open(names[0]) as src, open(dst_file, "wb") as out:
                shutil.copyfileobj(src, out)
    else:
        mode = "r:xz" if archive.endswith(".xz") else "r:gz"
        with tarfile.open(archive, mode) as t:
            members = [m for m in t.getmembers() if m.name.endswith(want)]
            if not members:
                raise SystemExit("%s 里没有 %s" % (os.path.basename(archive), want))
            src = t.extractfile(members[0])
            if src is None:
                raise SystemExit("%s 不是普通文件" % want)
            with src, open(dst_file, "wb") as out:
                shutil.copyfileobj(src, out)


def make_exec(path):
    if os.name == "nt":
        return
    st = os.stat(path)
    os.chmod(path, st.st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def prepare_python(dest, platform, minor, tmp, dry, tag=DEFAULT_PY_TAG):
    target_dir = os.path.join(dest, "python")
    exe = os.path.join(target_dir, "python.exe" if platform == "win-x64" else "bin/python3")
    if os.path.exists(exe):
        log("· python 已就绪，跳过：%s" % exe)
        return
    triple = PY_TRIPLES[platform]
    log("python：%s（%s）" % (triple, minor))
    name, url = python_asset_name(tag, triple, minor)
    archive = os.path.join(tmp, name)
    download(url, archive, dry)
    if dry:
        return
    log("  解包 → %s" % target_dir)
    if os.path.isdir(target_dir):
        shutil.rmtree(target_dir)
    os.makedirs(target_dir, exist_ok=True)
    with tarfile.open(archive, "r:gz") as t:
        t.extractall(tmp)
    # install_only 包里是 `python/`，直接搬过去
    src = os.path.join(tmp, "python")
    if not os.path.isdir(src):
        raise SystemExit("解包后未找到 python/ 目录")
    for item in os.listdir(src):
        shutil.move(os.path.join(src, item), os.path.join(target_dir, item))
    shutil.rmtree(src, ignore_errors=True)
    if os.path.exists(exe):
        make_exec(exe)
        log("  ✓ %s" % exe)
    else:
        raise SystemExit("python 安装后未找到解释器：%s" % exe)


def prepare_node(dest, platform, version, tmp, dry):
    target_dir = os.path.join(dest, "node")
    exe = os.path.join(target_dir, "node.exe" if platform == "win-x64" else "node")
    if os.path.exists(exe):
        log("· node 已就绪，跳过：%s" % exe)
        return
    asset, ext = NODE_ASSET[platform]
    name = "node-v%s-%s.%s" % (version, asset, ext)
    url = "https://nodejs.org/dist/v%s/%s" % (version, name)
    log("node：%s" % name)
    archive = os.path.join(tmp, name)
    download(url, archive, dry)
    if dry:
        return
    os.makedirs(target_dir, exist_ok=True)
    want = "node.exe" if platform == "win-x64" else "bin/node"
    extract_member(archive, want, exe, tmp)
    make_exec(exe)
    log("  ✓ %s" % exe)


def prepare_ffmpeg(dest, platform, tmp, dry):
    target_dir = os.path.join(dest, "ffmpeg")
    exe_f = os.path.join(target_dir, "ffmpeg.exe" if platform == "win-x64" else "ffmpeg")
    exe_p = os.path.join(target_dir, "ffprobe.exe" if platform == "win-x64" else "ffprobe")
    if os.path.exists(exe_f) and os.path.exists(exe_p):
        log("· ffmpeg/ffprobe 已就绪，跳过：%s" % target_dir)
        return
    os.makedirs(target_dir, exist_ok=True)

    if platform in FFMPEG_BTBN:
        name = FFMPEG_BTBN[platform]
        url = ("https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/" + name)
        log("ffmpeg：%s" % name)
        archive = os.path.join(tmp, name)
        download(url, archive, dry)
        if dry:
            return
        for want, out in (("bin/ffmpeg.exe" if platform == "win-x64" else "bin/ffmpeg", exe_f),
                          ("bin/ffprobe.exe" if platform == "win-x64" else "bin/ffprobe", exe_p)):
            extract_member(archive, want, out, tmp)
            make_exec(out)
            log("  ✓ %s" % out)
        return

    arch = FFMPEG_STATIC_ARCH[platform]
    base = "https://github.com/eugeneware/ffmpeg-static/releases/latest/download"
    for tool, out in (("ffmpeg", exe_f), ("ffprobe", exe_p)):
        url = "%s/%s-%s.gz" % (base, tool, arch)
        gz = os.path.join(tmp, "%s-%s.gz" % (tool, arch))
        log("ffmpeg：%s-%s.gz" % (tool, arch))
        download(url, gz, dry)
        if dry:
            continue
        with gzip.open(gz, "rb") as src, open(out, "wb") as dst:
            shutil.copyfileobj(src, dst)
        make_exec(out)
        log("  ✓ %s" % out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--platform", required=True,
                    choices=sorted(PY_TRIPLES), help="目标平台")
    ap.add_argument("--dest", default=DEFAULT_DEST, help="runtime 输出目录")
    ap.add_argument("--python", default=DEFAULT_PY, help="Python 次版本（如 3.13）")
    ap.add_argument("--python-tag", default=DEFAULT_PY_TAG,
                    help="python-build-standalone 的 release tag（默认 %s）" % DEFAULT_PY_TAG)
    ap.add_argument("--node", default=DEFAULT_NODE, help="Node 版本（不带 v）")
    ap.add_argument("--force", action="store_true", help="已有文件也重下")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划，不下载")
    ap.add_argument("--only", default="all",
                    choices=["all", "python", "node", "ffmpeg"],
                    help="只准备其中一项（调试用）")
    ap.add_argument("--mirror-prefix", default="",
                    help="GitHub 下载加速前缀，如 https://ghfast.top/ （CI 里不要设）")
    args = ap.parse_args()

    global MIRROR_PREFIX
    MIRROR_PREFIX = (args.mirror_prefix or "").strip()

    dest = os.path.abspath(args.dest)
    if args.force:
        for sub in ("python", "node", "ffmpeg"):
            shutil.rmtree(os.path.join(dest, sub), ignore_errors=True)

    # 临时目录放在 dest 下（项目盘），不用 tempfile —— 默认会在 C 盘。
    tmp = os.path.join(dest, "_download")
    os.makedirs(tmp, exist_ok=True)
    log("目标平台 %s → %s" % (args.platform, dest))
    try:
        if args.only in ("all", "python"):
            prepare_python(dest, args.platform, args.python, tmp, args.dry_run, args.python_tag)
        if args.only in ("all", "node"):
            prepare_node(dest, args.platform, args.node, tmp, args.dry_run)
        if args.only in ("all", "ffmpeg"):
            prepare_ffmpeg(dest, args.platform, tmp, args.dry_run)
    finally:
        if not args.dry_run:
            shutil.rmtree(tmp, ignore_errors=True)

    if not args.dry_run:
        total = 0
        for sub in ("python", "node", "ffmpeg"):
            d = os.path.join(dest, sub)
            for base, _dirs, files in os.walk(d):
                for f in files:
                    total += os.path.getsize(os.path.join(base, f))
        log("\n完成：%s  %.1f MB" % (dest, total / 1048576.0))
    return 0


if __name__ == "__main__":
    sys.exit(main())
