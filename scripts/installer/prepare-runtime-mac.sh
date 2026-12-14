#!/usr/bin/env bash
# 准备 macOS 内置运行时：可重定位 Python 3.13 + Node + 静态 ffmpeg
# 必须在 macOS 上执行。用法：bash scripts/installer/prepare-runtime-mac.sh
# 可用环境变量：
#   PYTHON_STANDALONE_URL  覆盖 Python tarball 地址（默认 python-build-standalone）
#   NODE_VERSION           覆盖 Node 版本（默认 v22.19.0）
#   FFMPEG_SRC             本地目录，含 ffmpeg / ffprobe（默认从 evermeet.cx 下载静态版）
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$SCRIPT_DIR/../.." && pwd)"
RT="$REPO/webapp/electron/runtime"
PY_DST="$RT/python"
NODE_DST="$RT/node"
FF_DST="$RT/ffmpeg"

ARCH="$(uname -m)"
if [ "$ARCH" = "arm64" ]; then PY_ARCH="aarch64"; NODE_ARCH="arm64"; else PY_ARCH="x86_64"; NODE_ARCH="x64"; fi

PY_TAG="${PYTHON_BUILD_TAG:-20250106}"
PY_VER="${PYTHON_VERSION:-3.13.1}"
PYTHON_STANDALONE_URL="${PYTHON_STANDALONE_URL:-https://github.com/astral-sh/python-build-standalone/releases/download/${PY_TAG}/cpython-${PY_VER}+${PY_TAG}-${PY_ARCH}-apple-darwin-install_only.tar.gz}"
NODE_VERSION="${NODE_VERSION:-v22.19.0}"
NODE_URL="https://nodejs.org/dist/${NODE_VERSION}/node-${NODE_VERSION}-darwin-${NODE_ARCH}.tar.gz"

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$RT"

echo "[1/4] Download portable Python: $PYTHON_STANDALONE_URL"
curl -fL --retry 3 -o "$TMP/python.tar.gz" "$PYTHON_STANDALONE_URL"
rm -rf "$PY_DST"
mkdir -p "$PY_DST"
tar -xzf "$TMP/python.tar.gz" -C "$PY_DST" --strip-components=1
chmod +x "$PY_DST/bin/python3" 2>/dev/null || true

echo "[2/4] Install Python dependencies"
"$PY_DST/bin/python3" -m pip install --no-cache-dir Pillow edge-tts python-docx

echo "[3/4] Download Node: $NODE_URL"
curl -fL --retry 3 -o "$TMP/node.tar.gz" "$NODE_URL"
tar -xzf "$TMP/node.tar.gz" -C "$TMP"
rm -rf "$NODE_DST"
mkdir -p "$NODE_DST"
cp "$TMP/node-${NODE_VERSION}-darwin-${NODE_ARCH}/bin/node" "$NODE_DST/node"
chmod +x "$NODE_DST/node"

echo "[4/4] Prepare ffmpeg"
rm -rf "$FF_DST"
mkdir -p "$FF_DST"
if [ -n "${FFMPEG_SRC:-}" ]; then
  cp "$FFMPEG_SRC/ffmpeg" "$FF_DST/ffmpeg"
  cp "$FFMPEG_SRC/ffprobe" "$FF_DST/ffprobe"
else
  curl -fL --retry 3 -o "$TMP/ffmpeg.zip" 'https://evermeet.cx/ffmpeg/getrelease/ffmpeg/zip'
  curl -fL --retry 3 -o "$TMP/ffprobe.zip" 'https://evermeet.cx/ffmpeg/getrelease/ffprobe/zip'
  unzip -o -q "$TMP/ffmpeg.zip" -d "$FF_DST"
  unzip -o -q "$TMP/ffprobe.zip" -d "$FF_DST"
fi
chmod +x "$FF_DST/ffmpeg" "$FF_DST/ffprobe"

# 清理字节码缓存
find "$RT" -type d -name __pycache__ -prune -exec rm -rf {} + 2>/dev/null || true

"$PY_DST/bin/python3" -c "import PIL, edge_tts, docx; print('runtime selfcheck OK')"
echo "Runtime prepared at: $RT"
