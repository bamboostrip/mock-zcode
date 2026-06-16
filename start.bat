@echo off
REM zcode-relay Windows 启动脚本（uv 管理）
setlocal
cd /d "%~dp0"

where uv >nul 2>nul
if errorlevel 1 (
  echo [错误] 未找到 uv。请先安装：https://docs.astral.sh/uv/
  pause
  exit /b 1
)

if not exist config.json (
  if exist config.example.json (
    echo [初始化] 从 config.example.json 复制一份 config.json ...
    copy config.example.json config.json >nul
    echo [提示] 请编辑 config.json 设置 management_key，然后重新运行本脚本。
    notepad config.json
  ) else (
    echo [错误] 缺少 config.json。
  )
  pause
  exit /b 1
)

echo [启动] zcode-relay ... (Ctrl+C 停止)
uv sync
uv run python relay.py %*
pause
