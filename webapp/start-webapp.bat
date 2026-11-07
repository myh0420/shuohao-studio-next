@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ========================================
echo   Shuohao Studio Web UI
echo ========================================
echo.
echo Starting...
echo Browser: http://127.0.0.1:8765
echo.
echo Press Ctrl+C to stop
echo.
python server.py --port 8765
pause
