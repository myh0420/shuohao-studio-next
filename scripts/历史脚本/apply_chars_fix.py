#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""应用 characters 字段修复（47处）"""
import json, re, sys

BOARD_PATH = sys.argv[1] if len(sys.argv) > 1 else 'E:/mayuh/AI/shuohao-studio-next/output/run-1792845435/storyboard/board.json'

d = json.load(open(BOARD_PATH, encoding='utf-8'))

def get_ids(ch):
    if isinstance(ch, list): return ch
    return re.findall(r'C\d{2}', str(ch))

def guess_chars(frame_text, current_ids):
    f = frame_text.lower()
    needed = set(current_ids)
    if '执法长老' in f: needed.add('C04')
    if '玄衡叟' in f or '宗主' in f or '为师' in f: needed.add('C03')
    if '如意' in f or '小师妹' in f or '她' in f or '女子' in f or '少女' in f or '女孩' in f: needed.add('C02')
    if '平安' in f or '他' in f or '男子' in f or '少年' in f: needed.add('C01')
    if '死士首领' in f or '死士' in f or '凶手' in f: needed.add('C05')
    return sorted(needed)

fixes = []
for i, ep in enumerate(d['episodes'], 1):
    for j, seg in enumerate(ep.get('segments', []), 1):
        for k, cut in enumerate(seg.get('cuts', []), 1):
            raw = cut.get('characters', [])
            ids = get_ids(raw)
            frame = str(cut.get('frame', ''))
            fixed = guess_chars(frame, ids)
            if fixed != ids:
                fixes.append({
                    'ep': i, 'seg': j, 'cut': k,
                    'orig': ids, 'fixed': fixed,
                    'frame': frame[:60]
                })

print(f"找到 {len(fixes)} 处需修复")

applied = 0
for fix in fixes:
    ep = d['episodes'][fix['ep'] - 1]
    seg = ep['segments'][fix['seg'] - 1]
    cut = seg['cuts'][fix['cut'] - 1]
    cut['characters'] = fix['fixed']
    applied += 1

with open(BOARD_PATH, 'w', encoding='utf-8') as f:
    json.dump(d, f, ensure_ascii=False, indent=2)

print(f"已应用 {applied} 处修复")
print(f"文件: {BOARD_PATH}")
