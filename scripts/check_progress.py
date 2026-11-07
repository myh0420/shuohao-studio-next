#!/usr/bin/env python3
from pathlib import Path
REPO_ROOT = Path(__file__).resolve().parent.parent
# -*- coding: utf-8 -*-
"""检查关键帧生成进度"""
import json
import os
from datetime import datetime

BASE = REPO_ROOT / "output" / "run-1792845435"
BOARD = f'{BASE}/storyboard/board.json'
FRAMES_DIR = f'{BASE}/frames'

def main():
    with open(BOARD, encoding='utf-8') as f:
        board = json.load(f)
    
    total = 0
    existing = 0
    missing = []
    by_episode = {}
    
    for i, ep in enumerate(board['episodes'], 1):
        ep_key = f'E{i:02d}'
        by_episode[ep_key] = {'total': 0, 'existing': 0, 'missing': []}
        
        for j, seg in enumerate(ep.get('segments', []), 1):
            seg_key = f's{j:02d}'
            for k, cut in enumerate(seg.get('cuts', []), 1):
                cut_key = f'f{k:02d}'
                total += 1
                by_episode[ep_key]['total'] += 1
                
                frame_path = os.path.join(FRAMES_DIR, ep_key, seg_key, f'{cut_key}.png')
                if os.path.exists(frame_path):
                    existing += 1
                    by_episode[ep_key]['existing'] += 1
                else:
                    missing.append(f'{ep_key}/{seg_key}/{cut_key}')
                    by_episode[ep_key]['missing'].append(cut_key)
    
    print(f'=== 关键帧生成进度 ===')
    print(f'总计: {total} 张')
    print(f'已生成: {existing} 张')
    print(f'缺失: {len(missing)} 张')
    print(f'进度: {existing/total*100:.1f}%')
    print()
    print('=== 分集统计 ===')
    for ep, stats in sorted(by_episode.items()):
        pct = stats['existing']/stats['total']*100 if stats['total'] > 0 else 0
        print(f'{ep}: {stats["existing"]}/{stats["total"]} ({pct:.0f}%)')
        if stats['missing']:
            print(f'  缺失: {", ".join(stats["missing"])}')
    print()
    print(f'=== 缺失帧列表 ({len(missing)}张) ===')
    for m in missing:
        print(f'  {m}')

if __name__ == '__main__':
    main()
