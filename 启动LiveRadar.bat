@echo off
title AlphaSift Live Radar
cd /d "%~dp0"

netstat -ano | findstr ":8767" | findstr "LISTENING" >nul
if %errorlevel% equ 0 goto OPEN

echo 正在启动 AlphaSift Live Radar，请稍候...
start "AlphaSift Live Radar" /min "D:\Python312\python.exe" "run.py"
timeout /t 3 /nobreak >nul

:OPEN
echo 正在打开盘中雷达页面...
start "" "http://127.0.0.1:8767/"
timeout /t 2 /nobreak >nul
