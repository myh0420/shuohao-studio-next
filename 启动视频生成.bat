@echo off
chcp 65001 >nul
title 视频生成自动重试 - 请保持窗口打开
cd /d E:\mayuh\AI\shuohao-studio-next

echo ========================================
echo  平安如意渡仙途 - 视频生成自动重试
echo ========================================
echo.
echo 目标: 90段视频 (E01-s01 到 E10-s09)
echo 重试间隔: 10分钟/次
echo API状态: Agnes AI (agnes-video-2.5-flash)
echo.
echo 日志: output\run-1792845435\video_retry.log
echo 输出: output\run-1792845435\videos\
echo.
echo 按 Ctrl+C 可中断
echo ========================================
echo.

:loop
python scripts\auto_video_retry_v2.py
if %errorlevel% neq 0 (
    echo.
    echo [%date% %time%] 脚本异常退出，30秒后重启...
    timeout /t 30 /nobreak >nul
    goto loop
)
echo.
echo [%date% %time%] 脚本正常结束
goto :eof
