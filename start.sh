#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

if ! command -v python3 >/dev/null 2>&1; then
  echo "[错误] 未检测到 python3，请先安装 Python 3.10+。"
  exit 1
fi

if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "[提示] 未检测到 FFmpeg："
  echo "  - macOS: brew install ffmpeg"
  echo "  - Ubuntu/Debian: sudo apt install ffmpeg"
  exit 1
fi

if [ ! -d ".venv" ]; then
  echo "[1/2] 首次运行，正在创建 Python 虚拟环境并安装依赖..."
  python3 -m venv .venv
  .venv/bin/pip install --upgrade pip -q
  .venv/bin/pip install -r requirements.txt
fi

PORT="${PORT:-8765}"
URL="http://127.0.0.1:${PORT}"
echo "=============================================================="
echo "  Flow Remake Studio 已启动"
echo "  访问地址: ${URL}"
echo "  按 Ctrl+C 停止服务"
echo "=============================================================="

# Auto-open browser in background if desktop opener is available
(
  sleep 1.5
  if command -v open >/dev/null 2>&1; then
    open "${URL}" >/dev/null 2>&1 || true
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "${URL}" >/dev/null 2>&1 || true
  fi
) &

exec .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port "${PORT}"
