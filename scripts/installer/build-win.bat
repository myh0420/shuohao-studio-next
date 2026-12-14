@echo off
setlocal
cd /d "%~dp0..\.."

echo === [1/3] Prepare Windows runtime (Python/Node/ffmpeg) ===
powershell -NoProfile -ExecutionPolicy Bypass -File "scripts\installer\prepare-runtime-win.ps1"
if errorlevel 1 goto :fail

echo === [2/3] Install build dependencies ===
cd webapp\electron
set "ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/"
set "ELECTRON_BUILDER_BINARIES_MIRROR=https://npmmirror.com/mirrors/electron-builder-binaries/"
call npm install --registry=https://registry.npmmirror.com
if errorlevel 1 goto :fail

echo === [3/3] Build NSIS installer ===
call npm run dist:win
if errorlevel 1 goto :fail

echo.
echo BUILD OK: ..\..\installer-output\Shuohao Studio Setup 1.0.0.exe
exit /b 0

:fail
echo BUILD FAILED
exit /b 1
