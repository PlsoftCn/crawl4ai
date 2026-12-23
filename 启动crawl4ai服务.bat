@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Crawl4AI Docker Service

where docker >nul 2>nul
if errorlevel 1 (
    echo [INFO] docker not found. This mode is unavailable on this machine.
    echo        Use ??crawl4ai.bat for the Python CLI mode instead.
    pause
    exit /b 1
)

if "%CRAWL4AI_API_TOKEN%"=="" (
    echo [INFO] CRAWL4AI_API_TOKEN is empty, the API will reject requests.
    echo        Run first: set CRAWL4AI_API_TOKEN=your_token
)

echo Starting container, service on port 11235 ...
docker compose up -d
echo.
echo Dashboard : http://localhost:11235/dashboard
echo Playground: http://localhost:11235/playground
echo Stop      : docker compose down
pause