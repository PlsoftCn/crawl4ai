@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Crawl4AI - type a URL and press Enter
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1
set CRAWL4AI_NO_CLOUD_NOTICE=1

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] .venv not found. Rebuild it, see manual section 3.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" "crawl_shell.py"

echo.
echo Session closed.
pause