#!/bin/bash
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"
echo "========================================"
echo "  短剧制作流水线 Web UI"
echo "========================================"
echo ""
echo "启动中..."
echo "浏览器打开: http://127.0.0.1:8765"
echo ""
python3 server.py --port 8765
