#!/usr/bin/env bash
# 在 macOS 上一键构建 DMG 安装包。
# 用法：bash scripts/installer/build-mac.sh
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.."

echo "=== [1/3] Prepare macOS runtime (Python/Node/ffmpeg) ==="
bash scripts/installer/prepare-runtime-mac.sh

echo "=== [2/3] Install build dependencies ==="
cd webapp/electron
npm install

echo "=== [3/3] Build DMG installer ==="
npm run dist:mac

echo ""
echo "BUILD OK: installer-output/*.dmg"
