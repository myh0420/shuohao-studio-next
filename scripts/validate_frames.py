#!/usr/bin/env python3
from pathlib import Path
REPO_ROOT = Path(__file__).resolve().parent.parent
# -*- coding: utf-8 -*-
"""验证关键帧修复状态 - 检查哪些帧需要重生成"""

import json
import os
import re
from datetime import datetime

RUN_DIR = REPO_ROOT / "output" / "run-1792845435"
BOARD_FILE = os.path.join(RUN_DIR, 'storyboard/board.json')
FRAMES_DIR = os.path.join(RUN_DIR, 'frames')
CAST_DIR = os.path.join(RUN_DIR, 'cast')

CHAR_NAMES = {
    'C01': '平安',
    'C02': '如意',
    'C03': '玄衡叟',
    'C04': '执法长老',
    'C05': '死士首领',
}

def get_tenview_mtime(role_id):
    """获取角色ten-view的最后修改时间"""
    tenview_path = os.path.join(CAST_DIR, role_id, 'default', 'ten-view.png')
    if os.path.exists(tenview_path):
        return os.path.getmtime(tenview_path)
    # 尝试带版本号的ten-view
    for f in os.listdir(os.path.join(CAST_DIR, role_id, 'default')):
        if f.startswith('ten-view.'):
            return os.path.getmtime(os.path.join(CAST_DIR, role_id, 'default', f))
    return 0

def get_frame_mtime(ep, seg, cut):
    """获取帧文件的修改时间"""
    frame_path = os.path.join(FRAMES_DIR, f'E{ep:02d}', f's{seg:02d}', f'f{cut:02d}.png')
    if os.path.exists(frame_path):
        return os.path.getmtime(frame_path)
    return 0

def frame_mentions_role(frame_text, role_id):
    """检查frame描述是否提到某个角色"""
    f = frame_text.lower()
    if role_id == 'C01':
        return any(k in f for k in ['平安', '他', '男子', '少年'])
    elif role_id == 'C02':
        return any(k in f for k in ['如意', '师妹', '她', '女子', '少女', '女孩'])
    elif role_id == 'C03':
        return any(k in f for k in ['玄衡叟', '宗主', '为师', '老者'])
    elif role_id == 'C04':
        return '执法长老' in f
    elif role_id == 'C05':
        return any(k in f for k in ['死士首领', '死士', '凶手'])
    return False

def main():
    print("=" * 70)
    print("关键帧修复状态验证")
    print("=" * 70)
    print(f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print()

    # 读取board.json
    with open(BOARD_FILE, 'r', encoding='utf-8') as f:
        board = json.load(f)

    # 统计总帧数
    total_frames = 0
    for ep in board['episodes']:
        for seg in ep.get('segments', []):
            total_frames += len(seg.get('cuts', []))
    print(f"设计总帧数: {total_frames}")
    print()

    # 检查每个帧
    existing = 0
    missing = 0
    outdated = 0  # 帧存在但characters不匹配
    outdated_details = []

    for ep_idx, ep in enumerate(board['episodes'], 1):
        for seg_idx, seg in enumerate(ep.get('segments', []), 1):
            for cut_idx, cut in enumerate(seg.get('cuts', []), 1):
                frame_path = os.path.join(FRAMES_DIR, f'E{ep_idx:02d}', f's{seg_idx:02d}', f'f{cut_idx:02d}.png')
                characters = cut.get('characters', [])

                # 检查文件是否存在
                if not os.path.exists(frame_path):
                    missing += 1
                    continue

                existing += 1

                # 检查characters是否包含frame描述的角色
                frame_text = cut.get('frame', '')
                mismatched = []
                for char_id in ['C01', 'C02', 'C03', 'C04', 'C05']:
                    if frame_mentions_role(frame_text, char_id) and char_id not in characters:
                        mismatched.append(char_id)

                if mismatched:
                    outdated += 1
                    outdated_details.append({
                        'ep': ep_idx,
                        'seg': seg_idx,
                        'cut': cut_idx,
                        'chars': characters,
                        'missing': mismatched,
                        'frame': frame_text[:60]
                    })

    print(f"现有帧数: {existing}")
    print(f"缺失帧数: {missing}")
    print(f"characters不匹配: {outdated}")
    print()

    if outdated > 0:
        print("=" * 70)
        print(f"需要重生成的帧 ({outdated} 处)")
        print("=" * 70)
        for d in outdated_details[:20]:
            missing_names = [CHAR_NAMES[c] for c in d['missing']]
            print(f"E{d['ep']:02d}/s{d['seg']:02d}/f{d['cut']:02d}")
            print(f"  当前: {d['chars']}")
            print(f"  缺: {missing_names} ({', '.join(d['missing'])})")
            print(f"  Frame: {d['frame']}...")
            print()
        if len(outdated_details) > 20:
            print(f"... 还有 {len(outdated_details)-20} 处")

    print()
    print("=" * 70)
    print(f"总计: 现有 {existing} + 缺失 {missing} = {existing + missing} / {total_frames}")
    print("=" * 70)

    # 保存详细报告
    report_file = os.path.join(RUN_DIR, 'frame_validation_report.txt')
    with open(report_file, 'w', encoding='utf-8') as f:
        f.write(f"现有帧数: {existing}\n")
        f.write(f"缺失帧数: {missing}\n")
        f.write(f"characters不匹配: {outdated}\n\n")
        for d in outdated_details:
            missing_names = [CHAR_NAMES[c] for c in d['missing']]
            f.write(f"E{d['ep']:02d}/s{d['seg']:02d}/f{d['cut']:02d} - 缺{missing_names}\n")
    print(f"\n详细报告已保存到: {report_file}")

if __name__ == '__main__':
    main()
