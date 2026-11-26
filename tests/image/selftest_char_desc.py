# -*- coding: utf-8 -*-
"""char_desc 双向映射自测：描述改完 composite 与 direct 两条路线都要吃到。"""
import copy
import json
import sys
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
sys.path.insert(0, str(ROOT / 'webapp'))
sys.path.insert(0, str(ROOT / 'skills' / 'character-refs' / 'scripts'))
import char_desc
import studio_direct as sd
import studio_tenview_spec as sts

ASSET = ROOT / 'output' / 'run-1794923340-b28621d1' / 'cast' / '执法长老' / 'asset.json'

_fail = 0
_pass = 0


def check(label, cond, detail=''):
    global _fail, _pass
    print(('PASS ' if cond else 'FAIL ') + label + (('  ' + detail) if detail else ''))
    if cond:
        _pass += 1
    else:
        _fail += 1


def snapshot(asset):
    spec = sts.derive_spec(asset)
    cs = sd.build_character_source(asset, spec, 'default')
    return json.dumps(spec, ensure_ascii=False, sort_keys=True), cs


def main():
    if not ASSET.exists():
        print('SKIP: 真实 asset 不存在（%s）' % ASSET)
        return 0
    base = char_desc.load_asset(str(ASSET))

    # [1] describe 产出所有预期段落
    text = char_desc.describe(base)
    for key in ['身份', '面容', '发型', '上身', '下身与鞋', '鞋履细节', '背影']:
        check('describe 含【%s】' % key, ('【%s】' % key) in text)

    # [2] 解析 round-trip：describe → parse 值一致
    parsed = char_desc._parse(text)
    check('解析段落数 >= 7', len(parsed) >= 7, 'got %d' % len(parsed))
    check('下身与鞋解析出原文', 'cloth boots' in parsed.get('下身与鞋', '').lower()
          or 'leather' in parsed.get('下身与鞋', '').lower(), parsed.get('下身与鞋', '')[:80])

    # [3] 改「下身与鞋」→ 两处字段都写，且两条生成路线都变
    new_bottom = 'Dark indigo wide-leg trousers with plain black CLOTH SHOES, no leather, no boots.'
    edited = text.replace(
        [l for l in text.splitlines() if l.startswith('【下身与鞋】')][0],
        '【下身与鞋】' + new_bottom)
    asset2 = copy.deepcopy(base)
    changed = char_desc.apply_description(asset2, edited)
    check('apply 返回改动摘要含 key', '下身与鞋' in changed)
    rd_bottom = asset2['outfits']['default']['resolvedDescription']['garment']['bottom']['en']
    of_bottom = asset2['outfits']['default']['bottom']['en']
    check('resolvedDescription.garment.bottom.en 已改', rd_bottom == new_bottom)
    check('outfits.default.bottom.en 已改（direct 路线）', of_bottom == new_bottom)

    s0, c0 = snapshot(base)
    s1, c1 = snapshot(asset2)
    check('composite 路线(spec)吃到改动', s1 != s0 and 'CLOTH SHOES' in s1)
    check('direct 路线(charsource)吃到改动', c1 != c0 and 'CLOTH SHOES' in c1)

    # [4] 改 details「鞋履细节」→ 两处 details 都写
    new_feet = 'Simple dark cloth slippers, flat sole, NO leather, NO boots, NO laces.'
    edited2 = edited.replace(
        [l for l in edited.splitlines() if l.startswith('【鞋履细节】')][0],
        '【鞋履细节】' + new_feet)
    asset3 = copy.deepcopy(base)
    char_desc.apply_description(asset3, edited2)
    rd_d = [d for d in asset3['outfits']['default']['resolvedDescription']['details'] if d.get('slot') == 'feet']
    of_d = [d for d in asset3['outfits']['default']['details'] if d.get('slot') == 'feet']
    check('resolvedDescription.details[feet].en 已改', bool(rd_d) and rd_d[0]['en'] == new_feet)
    check('outfits.details[feet].en 已改', bool(of_d) and of_d[0]['en'] == new_feet)

    # [5] 只改 value、不改 key；未知 key 忽略；空 value 跳过
    asset4 = copy.deepcopy(base)
    ch4 = char_desc.apply_description(asset4, '【身份】NEW IDENTITY\n【未知段】xxx\n【面容】   ')
    check('未知 key 被忽略', '未知段' not in ch4)
    check('空 value 跳过', '面容' not in ch4)
    check('有效 value 写入', asset4['outfits']['default']['resolvedDescription']['identity']['en'] == 'NEW IDENTITY')

    # [6] 原 asset 未被修改（apply 是原地改传入对象，但 base 本身在 deepcopy 后没动）
    check('base 未被污染', base['outfits']['default']['resolvedDescription']['identity']['en'] != 'NEW IDENTITY')

    print('\n%d PASS / %d FAIL' % (_pass, _fail))
    return 1 if _fail else 0


if __name__ == '__main__':
    sys.exit(main())
