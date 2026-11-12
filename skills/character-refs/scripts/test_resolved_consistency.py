# -*- coding: utf-8 -*-
"""
test_resolved_consistency.py —— 「人物出图描述单一事实源」跨语言一致性回归。

验证目标（对应 front-full / composite 十视图 / direct 整卡描述漂移的根因修复）：
  1. Node core.mjs::resolveDescription 产出的 resolvedDescription 字段【一个不删】：
     身份/脸/发/身形/皮肤/服装全层/全部 details/backCue/画风三层。
  2. Python 两条链路（studio_tenview_spec.derive_spec、studio_direct）优先消费同一份
     resolvedDescription，且画风层（texture/backdrop）与 Node 派生逐字同源。
  3. 旧 asset（无 resolvedDescription）走等价回退，行为零扰动、画风仍写死常量。
  4. 修掉的 skirt bug：古风 skirt 字段进穿戴句、不再误写成 bottom。
  5. look.clean 的 exactly-one-person 数量约束不混进共享画风 backdrop（多分区打架）。

纯确定性：只跑 node describe（短 JSON）+ Python 纯函数，不烧任何出图/LLM 请求。
运行：python test_resolved_consistency.py
"""
import json
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from studio_tenview_spec import derive_spec, look_layers, compose_style_suffix, STYLE_SUFFIX  # noqa: E402

NODE = 'node'
MJS = os.path.join(HERE, 'character-refs.mjs')

PASS = 0
FAIL = 0


def check(name, cond, detail=''):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print(f'  ✗ {name}' + (f' — {detail}' if detail else ''))


def node_describe(asset_obj, write=False):
    """把 asset 写到临时文件，调 node describe 拿 Node 权威派生；write 时回写磁盘。"""
    fd, path = tempfile.mkstemp(suffix='.json', dir=HERE)
    os.close(fd)
    try:
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(asset_obj, f, ensure_ascii=False)
        cmd = [NODE, MJS, 'describe', path]
        if write:
            cmd.append('--write')
        r = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', timeout=30)
        if r.returncode != 0:
            raise RuntimeError(f'node describe 失败：{r.stderr[:400]}')
        if write:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        return json.loads(r.stdout)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def fixture(modern=False, with_overrides=False):
    """一份最小但字段齐全的资产：古风多层 + 全部 details + skin；或现代写真。"""
    if modern:
        look = {
            'id': 'realistic-studio', 'medium': 'photo',
            'style': 'A real photograph, studio portrait: shot on a full-frame 85mm at f/5.6, natural true-to-life skin, no retouching, real fabric, subtle film grain.',
            'clean': 'Pure white seamless backdrop, soft directional key with gentle fill. Exactly one person, empty hands, no props, no text, no watermark.',
            'neg': 'CGI, 3D render, anime, cartoon, illustration, plastic skin, beauty filter.',
            'label': {'zh': '写真棚拍', 'en': 'Studio portrait'},
        }
        layers = {
            'identity': {'en': 'a 30-year-old woman of contemporary urban setting, a meticulous forensic accountant', 'age': 30, 'gender': 'female'},
            'face': {'en': 'Oval face with a faint knowing smile, dark almond eyes, a small straight nose'},
            'hair': {'en': 'Chestnut hair tied in a low ponytail with a matte black hair tie'},
        }
        outfit = {
            'top': {'en': 'A tailored charcoal-grey business suit jacket over a white silk blouse'},
            'bottom': {'en': 'Matching charcoal-grey suit trousers and black leather oxford shoes'},
            'details': [
                {'slot': 'hair', 'en': 'A matte black fabric hair tie, no ornament'},
                {'slot': 'neck', 'en': 'A small plain silver pendant on a fine chain'},
                {'slot': 'sleeve', 'en': 'A thin silver wristwatch at the left cuff'},
            ],
            'look': look,
        }
    else:
        look = {
            'id': 'xianxia-cinematic', 'medium': 'photo',
            'style': 'A real photograph with a xianxia costume-drama cinematic look: gufeng makeup, intricate fabric with dark patterns, jade with soft translucency; filmic grade.',
            'clean': 'Plain pale neutral backdrop (rice-white / soft grey), evenly lit. Exactly one person in gufeng costume, no extra props, no text, no watermark.',
            'neg': 'CGI, 3D render, anime, cartoon, oil painting, plastic skin, beauty filter.',
            'label': {'zh': '仙侠古风真人电影感', 'en': 'Xianxia costume drama'},
        }
        layers = {
            'identity': {'en': 'a 27-year-old man of ancient Chinese cultivation world setting, a wandering swordsman', 'age': 27, 'gender': 'male'},
            'face': {'en': 'Lean sharp-jawed face, dark eyes, straight nose, thin mouth, calm reserved expression'},
            'hair': {'en': 'Black hair gathered halfway at the crown with a simple wooden hairpin, long hair flowing down the back'},
            'skin': {'en': 'Sun-weathered adult skin with faint scars at the jaw'},
        }
        outfit = {
            'top': {'en': 'Plain grey linen cross-collar robe, right-over-left, medium-width sleeves'},
            'bottom': {'en': 'Dark grey silk-knit ku and soft-soled cloth boots'},
            'outer': {'en': 'A faded indigo travel cloak with a worn hem'},
            'skirt': {'en': 'A layered off-white under-robe falling to the ankles'},
            'cape': {'en': 'A narrow pale-grey silk shawl'},
            'hairpin': {'en': 'A single carved wooden hairpin'},
            'details': [
                {'slot': 'hair', 'en': 'A carved wooden hairpin holding the half-up knot'},
                {'slot': 'neck', 'en': 'A weathered antique jade pendant on a coarse cord'},
                {'slot': 'sleeve', 'en': 'Narrow-medium sleeves, no cultivation aura'},
                {'slot': 'feet', 'en': 'Dark grey soft-soled cloth boots, no laces'},
            ],
            'look': look,
        }
    if with_overrides:
        outfit['overrides'] = {
            'hair': {'en': 'Silver-white hair tied in a high topknot with a jade crown'},
            'face': {'en': 'A weathered face with a thin scar across the left brow'},
        }
    return {'name': '测试角色', 'lang': 'zh', 'layers': layers, 'outfits': {'default': outfit}}


def main():
    print('=== 单一事实源跨语言一致性 ===\n')

    print('[1] Node 派生字段完整性（古风，含 overrides/skin/古风多层）')
    a = fixture(with_overrides=True)
    d = node_describe(a)
    for key in ('schema', 'role', 'identity', 'face', 'hair', 'skin', 'garment', 'details', 'backCue', 'look', 'hash'):
        check(f'含 {key}', key in d)
    check('schema=1', d.get('schema') == 1)
    check('build 缺失时不硬造', 'build' not in d)
    check('details 全 4 条一个不丢', len(d['details']) == 4, f"got {len(d['details'])}")
    check('古风 outer/skirt/cape/hairpin 全在', all(k in d['garment'] for k in ('outer', 'skirt', 'cape', 'hairpin')))
    check('overrides 已应用（银发）', 'Silver-white hair' in d['hair']['en'], d['hair']['en'][:60])
    check('overrides 脸已应用（疤）', 'scar across the left brow' in d['face']['en'])
    check('skin 自动补齐', bool(d['skin']['en']))
    check('族裔提取', d['identity']['ethnicity'] == 'Chinese', d['identity']['ethnicity'])
    check('hash 是 16 位', bool(re.fullmatch(r'[0-9a-f]{16}', d.get('hash', ''))))

    print('[2] skirt bug 已修：穿戴句写 below skirt、不用 bottom 冒名')
    # 注：core.mjs::bare() 会去掉句首冠词（A layered → layered），故断言用去冠词后的文本
    check('wearing 含 below <skirt>（非 bottom 冒名）', 'below layered off-white under-robe' in d['garment']['wearing'], d['garment']['wearing'][:160])
    check('wearing 也含 bottom（裤/内衬单独出现）', 'Dark grey silk-knit ku' in d['garment']['wearing'])

    print('[3] 画风三层：backdrop 剥掉 exactly-one-person 数量约束')
    check('backdrop 不含 Exactly one person', 'exactly one person' not in d['look']['backdrop'].lower(), d['look']['backdrop'])
    check('backdrop 含 rice-white', 'rice-white' in d['look']['backdrop'].lower())
    check('texture = look.style 原文', d['look']['texture'] == a['outfits']['default']['look']['style'].strip())
    check('medium 透传', d['look']['medium'] == 'photo')

    print('[4] Python 消费同一份 resolvedDescription：画风与字段同源')
    a2 = node_describe(a, write=True)   # 写回 resolvedDescription
    spec = derive_spec(a2, 'default')
    check('走 resolved 路径', spec.get('resolved') is True)
    tex, back, neg = look_layers(a2, 'default')
    check('Python texture == Node texture', tex == d['look']['texture'])
    check('Python backdrop == Node backdrop', back == d['look']['backdrop'])
    check('style_suffix 含角色 backdrop', 'rice-white' in spec['style_suffix'].lower())
    check('style_suffix 不含写死 ancient Chinese xianxia aesthetic', 'ancient Chinese xianxia aesthetic' not in spec['style_suffix'])
    check('identity 含 overrides 银发（Python 也吃 resolved）', 'Silver-white hair' in spec['identity'])
    check('identity_face 含脸（剥微笑后仍保留骨架）', 'sharp-jawed' in spec['identity_face'].lower() or 'scar' in spec['identity_face'].lower())
    check('macro 补齐 6 格', len(spec['macro']) == 6)
    check('expr 前缀背景 > 1 字', len(spec.get('expr_prefix', '')) > 50)

    print('[5] 现代角色：画风跟随 realistic-studio，不再被灌仙侠')
    m = fixture(modern=True)
    md = node_describe(m)
    m2 = node_describe(m, write=True)
    mspec = derive_spec(m2, 'default')
    check('现代 backdrop = pure white', 'pure white' in md['look']['backdrop'].lower(), md['look']['backdrop'])
    check('现代 style_suffix 含 pure white', 'pure white' in mspec['style_suffix'].lower())
    check('现代 style_suffix 不含 xianxia/gufeng', 'xianxia' not in mspec['style_suffix'].lower() and 'gufeng' not in mspec['style_suffix'].lower())
    check('现代 details 全 3 条', len(md['details']) == 3)

    print('[6] 旧 asset（无 resolvedDescription）零扰动回退')
    legacy = fixture()
    lspec = derive_spec(legacy, 'default')
    check('走旧派生', lspec.get('resolved') is False)
    check('画风回落写死 STYLE_SUFFIX', lspec['style_suffix'] == STYLE_SUFFIX)
    check('旧路径仍出 6 格 macro', len(lspec['macro']) == 6)

    print(f'\n=== {PASS} 通过 / {FAIL} 失败 ===')
    return 1 if FAIL else 0


if __name__ == '__main__':
    sys.exit(main())
