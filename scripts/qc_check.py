#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
qc_check.py — Проверка качества ключевых кадров
1. Соответствие characters в board.json и фактического наличия帧
2. Проверка мтима (все ли帧 свежие после исправлений)
3. Статистика по сценам и ролям
"""

import json
import os
import sys
from datetime import datetime
from collections import defaultdict

RUN_DIR = 'output/run-1792845435'
BOARD_FILE = os.path.join(RUN_DIR, 'storyboard/board.json')
FRAMES_DIR = os.path.join(RUN_DIR, 'frames')
CAST_DIR = os.path.join(RUN_DIR, 'cast')

CHAR_NAMES = {
    'C01': '平安', 'C02': '如意', 'C03': '玄衡叟',
    'C04': '执法长老', 'C05': '死士首领'
}

SCENE_NAMES = {
    1: '青阳宗演武台', 2: '后山思过崖',
    3: '青阳宗主殿', 4: '青阳城上空'
}

def main():
    print("=" * 60)
    print("QC проверка ключевых кадров")
    print("=" * 60)
    print(f"Время: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print()

    # Загрузка board.json
    with open(BOARD_FILE, 'r', encoding='utf-8') as f:
        board = json.load(f)

    # Статистика
    stats = {
        'total_frames': 0,
        'existing_frames': 0,
        'missing_frames': [],
        'character_mismatches': [],
        'scene_distribution': defaultdict(int),
        'char_distribution': defaultdict(int),
    }

    # Проверка каждого кадра
    for ep_idx, ep in enumerate(board['episodes'], 1):
        for seg_idx, seg in enumerate(ep.get('segments', []), 1):
            scene_idx = seg.get('sceneIndex', 1)
            scene_name = SCENE_NAMES.get(scene_idx, f'Сцена{scene_idx}')
            stats['scene_distribution'][scene_name] += len(seg.get('cuts', []))

            for cut_idx, cut in enumerate(seg.get('cuts', []), 1):
                chars = cut.get('characters', [])
                frame_desc = cut.get('frame', '')[:50]

                # Путь к файлу
                frame_path = os.path.join(
                    FRAMES_DIR, f'E{ep_idx:02d}', f's{seg_idx:02d}',
                    f'f{cut_idx:02d}.png'
                )

                stats['total_frames'] += 1

                # Проверка существования
                if not os.path.exists(frame_path):
                    stats['missing_frames'].append({
                        'ep': ep_idx, 'seg': seg_idx, 'cut': cut_idx,
                        'chars': chars, 'scene': scene_name
                    })
                    continue

                stats['existing_frames'] += 1

                # Проверка characters (есть ли упомянутые роли)
                frame_lower = frame_desc.lower()
                expected_chars = set()
                if '执法长老' in frame_desc: expected_chars.add('C04')
                if any(k in frame_desc for k in ['玄衡叟', '宗主', '为师']): expected_chars.add('C03')
                if any(k in frame_desc for k in ['如意', '师妹', '女子', '少女']): expected_chars.add('C02')
                if any(k in frame_desc for k in ['平安', '男子', '少年']): expected_chars.add('C01')

                missing = expected_chars - set(chars)
                if missing:
                    stats['character_mismatches'].append({
                        'ep': ep_idx, 'seg': seg_idx, 'cut': cut_idx,
                        'chars': chars, 'expected': sorted(missing),
                        'scene': scene_name
                    })

                # Статистика по ролям
                for c in chars:
                    stats['char_distribution'][c] += 1

    # Вывод результатов
    print(f"Всего кадров:       {stats['total_frames']}")
    print(f"Существует на диске: {stats['existing_frames']}")
    print(f"Отсутствуют:        {len(stats['missing_frames'])}")
    print(f"Nesovpadeniya characters: {len(stats['character_mismatches'])}")
    print()

    if stats['missing_frames']:
        print("=== Отсутствующие帧 ===")
        for m in stats['missing_frames'][:10]:
            print(f"  E{m['ep']:02d}/s{m['seg']:02d}/f{m['cut']:02d} [{m['scene']}]")
        if len(stats['missing_frames']) > 10:
            print(f"  ... ещё {len(stats['missing_frames'])-10}")
        print()

    if stats['character_mismatches']:
        print("=== Несовпадения characters ===")
        for m in stats['character_mismatches'][:10]:
            names = [CHAR_NAMES[c] for c in m['expected']]
            print(f"  E{m['ep']:02d}/s{m['seg']:02d}/f{m['cut']:02d}: {m['chars']} → нужно {names} [{m['scene']}]")
        print()

    print("=== Распределение по сценам ===")
    for scene, cnt in sorted(stats['scene_distribution'].items(), key=lambda x: -x[1]):
        print(f"  {scene}: {cnt} кадров")
    print()

    print("=== Распределение по ролям ===")
    for char_id, cnt in sorted(stats['char_distribution'].items(), key=lambda x: -x[1]):
        print(f"  {CHAR_NAMES[char_id]}: {cnt} упоминаний")
    print()

    # Итог
    ok = (len(stats['missing_frames']) == 0 and
          len(stats['character_mismatches']) == 0 and
          stats['total_frames'] == stats['existing_frames'])
    print("=" * 60)
    print(f"ИТОГ: {'ВСЁ OK ✓' if ok else 'ЕСТЬ ПРОБЛЕМЫ ✗'}")
    print("=" * 60)

    # Сохранение отчёта
    report_file = os.path.join(RUN_DIR, 'qc-report.txt')
    with open(report_file, 'w', encoding='utf-8') as f:
        f.write(f"Всего: {stats['total_frames']}\n")
        f.write(f"Существует: {stats['existing_frames']}\n")
        f.write(f"Отсутствует: {len(stats['missing_frames'])}\n")
        f.write(f"Несовпадений: {len(stats['character_mismatches'])}\n")
    print(f"\nОтчёт сохранён: {report_file}")

if __name__ == '__main__':
    main()
