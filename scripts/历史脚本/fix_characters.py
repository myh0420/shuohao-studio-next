#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
fix_characters.py — 精确修复board.json的characters字段
策略：只保留frame描述中明确提到的角色，去掉多余角色
"""
import json, os, shutil

RUN = r'E:\mayuh\AI\shuohao-studio-next\output\run-1792845435'
BOARD = os.path.join(RUN, 'storyboard', 'board.json')
BACKUP = os.path.join(RUN, 'storyboard', 'board.json.bak-fix-' + __import__('datetime').datetime.now().strftime('%Y%m%d-%H%M%S'))

CHAR = {'C01':'平安','C02':'如意','C03':'玄衡叟','C04':'执法长老','C05':'死士首领'}
# 每个角色在frame中可能出现的关键字（用于检测是否应该包含该角色）
CHAR_KEYWORDS = {
    'C01': ['平安', '他', '少年', '男子', '青衣', '持剑', '石刀'],
    'C02': ['如意', '师妹', '她', '少女', '女子', '绿袍', '长发', '念力'],
    'C03': ['玄衡叟', '宗主', '为师', '老者', '白发', '光头', '蓝袍', '灰袍', '面具'],
    'C04': ['执法长老'],
    'C05': ['死士首领', '死士', '面具', '凶手', '短刃', '黑雾', '黑影'],
}

def should_include(char_id, frame):
    """判断frame是否应该包含该角色"""
    if char_id not in CHAR_KEYWORDS:
        return False
    for kw in CHAR_KEYWORDS[char_id]:
        if kw in frame:
            return True
    return False

def fix_characters(d):
    fixes = []
    for i, ep in enumerate(d['episodes'], 1):
        for j, seg in enumerate(ep['segments'], 1):
            for k, cut in enumerate(seg['cuts'], 1):
                old_chars = cut.get('characters', [])
                frame = cut.get('frame', '')
                
                # 新策略：只保留frame明确提到的角色
                new_chars = sorted([c for c in CHAR if should_include(c, frame)])
                
                # 特殊处理：如果frame提到多人但characters只有单人，可能是遗漏
                # 例如E04/s07/f02提到"男子抱起女子""老者"，应该包含C01,C02,C03
                explicit_names = []
                if '平安' in frame: explicit_names.append('C01')
                if any(k in frame for k in ['如意','师妹']): explicit_names.append('C02')
                if any(k in frame for k in ['玄衡叟','宗主','老者']): explicit_names.append('C03')
                if '执法长老' in frame: explicit_names.append('C04')
                if any(k in frame for k in ['死士首领','死士']): explicit_names.append('C05')
                
                # 如果明确提到了多人，确保都包含
                if len(explicit_names) > 1:
                    new_chars = sorted(set(new_chars + explicit_names))
                
                if new_chars != old_chars:
                    fixes.append({
                        'ep': i, 'seg': j, 'cut': k,
                        'old': old_chars, 'new': new_chars,
                        'frame': frame[:60]
                    })
                    cut['characters'] = new_chars
    
    return fixes

def main():
    print("=" * 60)
    print("characters精确修复")
    print("=" * 60)
    
    # 备份
    shutil.copy2(BOARD, BACKUP)
    print(f"备份: {os.path.basename(BACKUP)}")
    
    # 加载
    with open(BOARD, 'r', encoding='utf-8') as f:
        d = json.load(f)
    
    # 修复
    fixes = fix_characters(d)
    
    # 保存
    with open(BOARD, 'w', encoding='utf-8') as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    
    print(f"\n共修复 {len(fixes)} 处")
    print()
    
    # 统计变化
    added = {}
    removed = {}
    for fix in fixes:
        for c in fix['new']:
            if c not in fix['old']:
                added[c] = added.get(c, 0) + 1
        for c in fix['old']:
            if c not in fix['new']:
                removed[c] = removed.get(c, 0) + 1
    
    if added:
        print("新增:")
        for c, n in sorted(added.items()):
            print(f"  {CHAR[c]}({c}): +{n}")
    if removed:
        print("移除:")
        for c, n in sorted(removed.items()):
            print(f"  {CHAR[c]}({c}): -{n}")
    
    print()
    print("=== 前20处修复详情 ===")
    for fix in fixes[:20]:
        print(f"E{fix['ep']:02d}/s{fix['seg']:02d}/f{fix['cut']:02d}")
        print(f"  {fix['old']} → {fix['new']}")
        print(f"  frame: {fix['frame']}...")
        print()
    
    if len(fixes) > 20:
        print(f"... 还有 {len(fixes)-20} 处")
    
    print("=" * 60)
    print("修复完成！")
    print("=" * 60)

if __name__ == '__main__':
    main()
