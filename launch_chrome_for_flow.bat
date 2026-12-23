@echo off
chcp 65001 >nul
title Launch Chrome/Edge for Flow Remake Studio (CDP 9222)

set "PROFILE_DIR=%LOCALAPPDATA%\FlowRemakeChromeProfile"
set "PORT=9222"
set "URL=https://flow.google.com/"

echo ========================================================
echo  启动 Flow Remake Studio 专用浏览器（远程调试端口 %PORT%）
echo ========================================================
echo.
echo [提示]
echo  1. 首次启动请在新窗口手动登录你的 Google 账号（仅需登录一次，会自动保存）。
echo  2. 浏览器界面已强制简体中文（--lang=zh-CN），以完全匹配 hualun-flow 控件识别。
echo  3. 请不要关闭此浏览器窗口；回到 Flow Remake Studio 点击「🌐 浏览器操控 Flow」即可自动执行！
echo.

set "BROWSER_EXE="
if exist "%ProgramFiles%\Google\Chrome\Application\chrome.exe" set "BROWSER_EXE=%ProgramFiles%\Google\Chrome\Application\chrome.exe"
if "%BROWSER_EXE%"=="" if exist "%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe" set "BROWSER_EXE=%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"
if "%BROWSER_EXE%"=="" if exist "%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe" set "BROWSER_EXE=%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"
if "%BROWSER_EXE%"=="" if exist "%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe" set "BROWSER_EXE=%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"
if "%BROWSER_EXE%"=="" if exist "%ProgramFiles%\Microsoft\Edge\Application\msedge.exe" set "BROWSER_EXE=%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"

if "%BROWSER_EXE%"=="" (
    echo [错误] 未找到 Chrome 或 Edge，请安装 Google Chrome 后重试。
    pause
    exit /b 1
)

echo [启动] "%BROWSER_EXE%"
start "" "%BROWSER_EXE%" ^
    --remote-debugging-port=%PORT% ^
    --user-data-dir="%PROFILE_DIR%" ^
    --lang=zh-CN ^
    --no-first-run ^
    "%URL%"

echo [完成] 浏览器已启动，等待你登录 https://flow.google.com/ ...
timeout /t 4 >nul
