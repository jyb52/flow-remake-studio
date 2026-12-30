@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ==============================================================
echo   Flow Remake Studio - Windows 一键启动脚本
echo ==============================================================

where python >nul 2>nul
if errorlevel 1 (
    echo [错误] 未检测到 Python，请先安装 Python 3.10+ 并勾选 "Add Python to PATH"：
    echo        https://www.python.org/downloads/
    pause
    exit /b 1
)

where ffmpeg >nul 2>nul
if errorlevel 1 (
    echo [提示] 未检测到 FFmpeg，请先安装 FFmpeg（打开终端运行：winget install Gyan.FFmpeg）
    echo        安装完成后重新双击 start.bat 即可。
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo [1/2] 首次运行，正在创建 Python 虚拟环境并安装依赖（约需 1-2 分钟）...
    python -m venv .venv
    .venv\Scripts\python.exe -m pip install --upgrade pip -q
    .venv\Scripts\pip.exe install -r requirements.txt
)

.venv\Scripts\python.exe -c "import playwright, onnxruntime" >nul 2>nul
if errorlevel 1 (
    echo [更新] 检测到新版本依赖，正在补充安装 playwright / onnxruntime 深度视频引擎...
    .venv\Scripts\pip.exe install -r requirements.txt -q
)

set PORT=8765
echo [2/2] 正在启动 Flow Remake Studio，稍后将自动打开浏览器...
echo       访问地址：http://127.0.0.1:%PORT%
echo       （关闭此黑框窗口即可停止服务）
start "" "http://127.0.0.1:%PORT%"
.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port %PORT%
pause
