#!/usr/bin/env bash
# zcode-relay Linux/macOS 启动脚本
set -e
cd "$(dirname "$0")"

PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  PY=python
fi
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "[错误] 未找到 python3/python。请先安装 Python 3.8+。" >&2
  exit 1
fi

if [ ! -f config.json ]; then
  if [ -f config.example.json ]; then
    echo "[初始化] 从 config.example.json 复制一份 config.json ..."
    cp config.example.json config.json
    echo "[提示] 请编辑 config.json 设置 management_key，然后重新运行：\$EDITOR config.json"
    exit 0
  else
    echo "[错误] 缺少 config.json。" >&2
    exit 1
  fi
fi

echo "[启动] zcode-relay ... (Ctrl+C 停止)"
exec "$PY" relay.py "$@"
