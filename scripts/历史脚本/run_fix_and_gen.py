#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""应用修复并重跑关键帧"""
import subprocess, sys, os

RUN = 'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435'
BOARD = f'{RUN}/storyboard/board.json'
BACKUP = f'{RUN}/storyboard/board.json.bak-20261028'
LOG = f'{RUN}/frames_gen.log'

print("=== 第1步：备份 board.json ===")
subprocess.run(['cp', BOARD, BACKUP], check=True)
print(f"已备份: {BACKUP}")

print("\n=== 第2步：应用 characters 修复 ===")
subprocess.run([sys.executable, 'E:/mayuh/AI/shuohao-studio-next/scripts/apply_chars_fix.py', BOARD], check=True)

print("\n=== 第3步：重跑关键帧 ===")
print(f"日志: {LOG}")
proc = subprocess.Popen(
    [sys.executable, '-u', 'E:/mayuh/AI/shuohao-studio-next/scripts/gen_frames_v3.py'],
    stdout=open(LOG, 'w', encoding='utf-8'),
    stderr=subprocess.STDOUT,
    cwd='E:/mayuh/AI/shuohao-studio-next'
)
print(f"后台进程启动 PID={proc.pid}")
print("等待完成...")
proc.wait()
print(f"退出码: {proc.returncode}")
print("\n=== 完成 ===")
print(f"日志: {LOG}")
with open(LOG, encoding='utf-8') as f:
    lines = f.readlines()
    # 打印统计
    for line in lines[-10:]:
        if any(k in line for k in ['跳过', '✓', '✗', '成功', '失败', '完成']):
            print(line.rstrip())
