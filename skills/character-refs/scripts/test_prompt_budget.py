# -*- coding: utf-8 -*-
"""
test_prompt_budget.py —— 十视图 direct 纯文本 prompt 预算 / 去重复回归。

根因（2026-11-17）：agnes-image-2.5-flash 的 /v1/images/generations 对 prompt 有
10000 字符硬上限，超过直接 HTTP 400 invalid_request。真实角色「平安」的 txtonly
整卡 prompt 拼到 10432 字符，必然 400（图生图 7810 没事）。

修复：studio_direct.build_prompt 超预算（默认 9600，留 400 余量）时，仅纯文本模式
把 CONSISTENCY 里与 CHARACTER SOURCE 重复的 ident/cloth/acc 改成引用句（信息不丢，
骨架常量一字不动）。本测试锁住：
  1. 未超预算 / img2img 与旧逻辑逐字一致（零扰动）
  2. 超预算时压进 10000 以下且留余量
  3. 身份/服装/配饰/分区/题材锁等锚仍在（只是不再复述第二遍）
  4. budget 可配置（env + 显式参数）
  5. 极端超长（短 budget）也不抛异常、仍返回可用 prompt

纯确定性：只调用纯函数、不烧任何出图请求。运行：python test_prompt_budget.py
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import studio_direct as sd  # noqa: E402

PASS = 0
FAIL = 0


def check(name, cond, detail=''):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f'  ✗ {name}' + (f' — {detail}' if detail else ''))


def _fixture_asset():
    """一份足够复杂、能稳定触发超长 prompt 的旧 asset（无 resolvedDescription 也走得通）。"""
    return {
        'name': '测试角色', 'source': 'selftest', 'lang': 'zh',
        'layers': {
            'identity': {'age': 23, 'gender': 'male', 'ethnicity': 'East Asian'},
            'face': {'en': 'Lean and angular face with pale, almost ashen complexion; sharp '
                               'cheekbones and a firm jawline; dark, intense eyes that appear '
                               'calm yet conceal restrained power; thick eyebrows lightly '
                               'furrowed with faint seal markings visible between them; straight '
                               'nose; thin lips set in a neutral expression; overall countenance '
                               'is cold and aloof, befitting a restrained cultivator hiding '
                               'immense inner strength and a carefully guarded true identity '
                               'that must never be revealed to the outside world.'},
            'hair': {'en': 'Black hair gathered into a traditional topknot secured with a black '
                               'sandalwood hairpin; wisps of bangs fall loosely over the forehead '
                               'partially covering the eyebrows; the remaining hair is neatly '
                               'tied back, showing a disciplined cultivation aesthetic '
                               'appropriate for an ancient Chinese martial world setting.'},
            'build': {'en': 'Lean and angular build, tall disciplined posture, trained body.'},
            'backCue': {'en': 'The back of the changpao shows a clean, uninterrupted seam running '
                              'down the center; the lower robe falls straight and unmixed; no '
                              'distinctive patterns or emblems on the rear surface, maintaining '
                              'the deliberately plain appearance expected of an inconspicuous '
                              'outer sect disciple; the black sandalwood hairpin remains visible '
                              'from behind, anchoring the neat topknot against the nape.'},
        },
        'outfits': {'default': {
            'top': {'en': 'Dark-colored narrow-sleeve long robe with cross-collar right-lapel '
                              'closure; fitted silhouette suitable for cultivation practice; '
                              'woven brocade sash cinched at the waist; clean and unadorned, '
                              'reflecting the humble status of an outer sect disciple.'},
            'bottom': {'en': 'Full-length lower garment matching the upper robe in color and '
                                 'fabric; dark harem-style pantaloons worn underneath; '
                                 'soft-soled black cloth shoes without laces, consistent with '
                                 'ancient Chinese footwear traditions.'},
            'details': [
                {'slot': 'waist', 'en': 'plain jade pendant suspended from the sash'},
                {'slot': 'hair', 'en': 'single black sandalwood hairpin holding the topknot'},
                {'slot': 'neck', 'en': 'NO necklace, NO pendant, NO neck ornament; bare neckline.'},
            ],
        }},
    }


def _old_full_prompt(asset, spec, mode, oid='default'):
    """改动前的 build_prompt 逻辑，逐字复刻，用于零扰动对比。"""
    is_txt = mode == 'txtonly'
    blocks = []
    if is_txt:
        blocks.append(sd.CARD_HEAD_TXT)
        blocks.append('<<<CHARACTER SOURCE — full written description of the character, '
                      'replacing the reference image>>>\n' + sd.build_character_source(asset, spec, oid))
    else:
        blocks.append(sd.CARD_HEAD_IMG)
    blocks.append(sd.ABSOLUTE_LAYOUT)
    za = (sd.ZONE_A_HEAD_PREFIX + sd._back_view_band4(asset) + '\n'
          + (sd.ZONE_A_BAND5_TXT if is_txt else sd.ZONE_A_BAND5_IMG)
          + '\n' + sd.ZONE_A_EXPRS)
    blocks.append(za)
    blocks.append((sd.ZONE_B_HEAD_TXT if is_txt else sd.ZONE_B_HEAD_IMG)
                  + '\n' + sd.build_zone_b(spec, asset))
    ident, cloth = sd.build_identity_and_outfit(spec, mode)
    ident += sd._accessory_suffix(asset)
    c = '<<<CONSISTENCY RULES>>>\n' + ident + '\n' + cloth + '\n' + sd._WARDROBE_LOCK.strip()
    el = sd._era_lock_line(asset)
    if el:
        c += '\n' + el.strip()
    c += '\n' + (sd.CONSISTENCY_TAIL_TXT if is_txt else sd.CONSISTENCY_TAIL_IMG)
    blocks.append(c)
    return '\n\n'.join(blocks)


def main():
    asset = _fixture_asset()
    spec = sd.derive_spec(asset, 'default')

    print('[1] 默认预算与硬上限留余量')
    check('默认预算 = 9600', sd._prompt_budget() == 9600, str(sd._prompt_budget()))
    check('预算 < Agnes 10000 硬限', sd._prompt_budget() < 10000)

    print('[2] 未超预算：两模式与旧逻辑逐字一致（零扰动）')
    for mode in ('txtonly', 'img2img'):
        now = sd.build_prompt(asset, spec, mode, budget=20000)
        old = _old_full_prompt(asset, spec, mode)
        check(f'{mode} 未压缩逐字一致', now == old,
              f'now={len(now)} old={len(old)}')

    print('[3] 超预算：纯文本压进硬限且留余量')
    long_prompt = sd.build_prompt(asset, spec, 'txtonly', budget=20000)
    check('fixture 自身足够长以触发压缩', len(long_prompt) > 9600,
          f'len={len(long_prompt)}')
    compact = sd.build_prompt(asset, spec, 'txtonly')
    check('压缩后 < 10000', len(compact) < 10000, f'len={len(compact)}')
    check('压缩后 <= 预算 9600', len(compact) <= 9600, f'len={len(compact)}')
    check('压缩确实变短', len(compact) < len(long_prompt),
          f'{len(long_prompt)} → {len(compact)}')

    print('[4] 身份/服装/配饰/分区/题材锁锚仍在（信息不丢）')
    for kw in ['CHARACTER SOURCE', 'sandalwood hairpin', 'jade pendant',
               'NO necklace', 'BAND 1', 'BAND 5', 'EXACT SAME',
               'ERA / WARDROBE LOCK']:
        check(f'锚保留: {kw}', kw in compact)

    print('[5] 压缩只去「重复那段」，不动其它块')
    # CHARACTER SOURCE 块在压缩前后必须逐字相同
    def _cs(p):
        b = p.split('\n\n')
        return next((x for x in b if x.startswith('<<<CHARACTER SOURCE')), '')
    check('CHARACTER SOURCE 逐字未动', _cs(long_prompt) == _cs(compact))
    # 分区骨架逐字相同
    def _za(p):
        return next((x for x in p.split('\n\n') if x.startswith('<<<ZONE A')), '')
    check('ZONE A 骨架逐字未动', _za(long_prompt) == _za(compact))

    print('[6] 图生图永不压缩（无 CHARACTER SOURCE，三段是唯一描述源）')
    img_hi = sd.build_prompt(asset, spec, 'img2img', budget=20000)
    img_lo = sd.build_prompt(asset, spec, 'img2img', budget=3000)
    check('img2img 不受预算影响', img_hi == img_lo, f'{len(img_hi)} vs {len(img_lo)}')
    check('img2img 无 CHARACTER SOURCE', 'CHARACTER SOURCE' not in img_hi)

    print('[7] 预算可配置（显式参数 + 环境变量）')
    # 单层去重能压到约 9005（信息不丢的前提下的下限）；budget 设更低仍会压到这个下限，
    # 不保证压到任意低值——断言「预算触发了压缩」而非「硬压到任意值」。
    p8000 = sd.build_prompt(asset, spec, 'txtonly', budget=8000)
    check('budget=8000 触发压缩', len(p8000) < len(long_prompt), f'len={len(p8000)}')
    old_env = os.environ.get('STUDIO_TENVIEW_PROMPT_BUDGET')
    try:
        os.environ['STUDIO_TENVIEW_PROMPT_BUDGET'] = '8000'
        check('环境变量覆盖预算', sd._prompt_budget() == 8000)
        hi = sd.build_prompt(asset, spec, 'txtonly', budget=20000)
        p_env = sd.build_prompt(asset, spec, 'txtonly')
        check('环境变量驱动压缩', len(p_env) < len(hi), f'{len(hi)} → {len(p_env)}')
    finally:
        if old_env is None:
            os.environ.pop('STUDIO_TENVIEW_PROMPT_BUDGET', None)
        else:
            os.environ['STUDIO_TENVIEW_PROMPT_BUDGET'] = old_env

    print('[8] 极端短预算不抛异常、仍返回可用 prompt')
    tiny = sd.build_prompt(asset, spec, 'txtonly', budget=2000)
    check('budget=2000 返回非空', bool(tiny) and 'CONSISTENCY RULES' in tiny)

    print(f'\n=== {PASS} 通过 / {FAIL} 失败 ===')
    return 1 if FAIL else 0


if __name__ == '__main__':
    sys.exit(main())
