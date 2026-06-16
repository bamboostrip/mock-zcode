@echo off
REM zcode-relay Windows 启动脚本
REM 双击即可运行，或在此目录打开 cmd 执行 start.bat
setlocal
cd /d "%~dp0"

REM 优先用 py launcher，其次 python，最后 python3
set "PY="
where py >nul 2>nul && set "PY=py"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY where python3 >nul 2>nul && set "PY=python3"

if not defined PY (
  echo [错误] 未找到 Python。请先安装 Python 3.8+：https://www.python.org/downloads/
  echo        安装时勾选 "Add Python to PATH"。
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

echo [启动] zcode-relay ...
echo        按 Ctrl+C 停止。
%PY% relay.py %*
pause
