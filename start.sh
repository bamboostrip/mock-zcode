#!/usr/bin/env bash
# zcode-relay Linux/macOS 启动脚本（uv 管理）
set -e
cd "$(dirname "$0")"

if ! command -v uv >/dev/null 2>&1; then
  echo "[错误] 未找到 uv。请先安装：https://docs.astral.sh/uv/" >&2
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
uv sync
exec uv run python relay.py "$@"
