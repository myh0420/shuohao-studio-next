@echo off
SET "TRACE=E:/mayuh/AI/.electron-logs\bat-trace.log"
echo === BAT started %DATE:~0,10% %TIME% === >> "%TRACE%"
echo [0] ELECTRON_RUN_AS_NODE=[%ELECTRON_RUN_AS_NODE%] >> "%TRACE%"
set "ELECTRON_RUN_AS_NODE="
echo [1] cleared ELECTRON_RUN_AS_NODE >> "%TRACE%"
cd /d "%~dp0electron"
echo [2] cwd=%CD% >> "%TRACE%"
set "npm_config_cache=E://mayuh//AI//.npm-cache"
set "ELECTRON_CACHE=E://mayuh//AI//.electron-cache"
set "ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/"
if not exist "E:/mayuh/AI/.electron-logs" mkdir "E:/mayuh/AI/.electron-logs"
if not exist "node_modules\electron\dist\electron.exe" (
  echo [3] electron.exe NOT FOUND, npm install >> "%TRACE%"
  call npm install --registry=https://registry.npmmirror.com >> "%TRACE%" 2>&1
  if errorlevel 1 (
    echo [3e] npm install failed >> "%TRACE%"
    echo Electron install failed. Use ..\start-webapp.bat for browser mode.
    pause
    exit /b 1
  )
) else (
  echo [3] electron.exe found >> "%TRACE%"
)
echo [4] launching electron via launch-desktop.vbs >> "%TRACE%"
rem IMPORTANT: keep every REM line pure ASCII with no shell metacharacters.
rem cmd decodes this file as GBK, so UTF-8 Chinese comments become mojibake,
rem and cmd still parses metacharacters inside REM text. A comment containing
rem angle brackets was parsed as a redirect and printed bogus command errors
rem in the console on every launch. Full explanation is in USAGE.md.
rem launch-desktop.vbs uses WScript.Shell.Run with window style 1 and no wait,
rem so this console exits at once while the Electron window stays alive.
wscript "%~dp0launch-desktop.vbs"
echo [5] bat console exiting >> "%TRACE%"
exit
