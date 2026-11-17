# -*- coding: utf-8 -*-
"""角色描述的可编辑文本 <-> asset.json 结构化字段 双向映射。

背景：角色重出要支持「改描述」。角色描述是分层的（resolvedDescription + layers/outfits），
两段生成路线读不同字段：
  - composite 读 outfits.default.resolvedDescription（单一事实源）
  - direct    读 layers + outfits.default 的 .en 字段
所以写回必须两处同步，否则改了只有一条路线生效。

文本格式：每行一条 `【key】value`，空行忽略。key 是固定的稳定标识（见 _FIELDS），
用户只改 value，不改 key。解析时以行首 `【key】` 为锚，未知 key 忽略（向后兼容）。
"""
import json
from pathlib import Path

# (文本 key, 写回目标列表) —— 每个目标是一个 (路径tuple, 是否必需)
# 路径相对 asset dict：rd = asset['outfits']['default']['resolvedDescription']
_D = ('outfits', 'default', 'resolvedDescription')
_L = ('layers',)
_O = ('outfits', 'default')

FIELDS = [
    # key, [(路径, 说明), ...]
    ('身份', [
        (_D + ('identity', 'en'),),
        (_L + ('identity', 'en'),),
    ]),
    ('面容', [
        (_D + ('face', 'en'),),
        (_L + ('face', 'en'),),
    ]),
    ('发型', [
        (_D + ('hair', 'en'),),
        (_L + ('hair', 'en'),),
    ]),
    ('皮肤', [
        (_D + ('skin', 'en'),),
    ]),
    ('体型', [
        (_D + ('build', 'en'),),
        (_L + ('build', 'en'),),
    ]),
    ('上身', [
        (_D + ('garment', 'top', 'en'),),
        (_O + ('top', 'en'),),
    ]),
    ('下身与鞋', [
        (_D + ('garment', 'bottom', 'en'),),
        (_O + ('bottom', 'en'),),
    ]),
    ('背影', [
        (_D + ('backCue', 'en'),),
        (_L + ('backCue', 'en'),),
    ]),
]

# details 槽位：resolvedDescription.details[] 与 outfits.default.details[] 按 slot 对齐
_DETAIL_SLOTS = ['hair', 'sleeve', 'feet', 'neck', 'waist', 'hand']
_SLOT_LABEL = {'hair': '发饰', 'sleeve': '袖型', 'feet': '鞋履细节',
               'neck': '颈部配饰', 'waist': '腰部配饰', 'hand': '手部配饰'}


def _get(obj, path):
    cur = obj
    for p in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(p)
    return cur


def _set(obj, path, value):
    cur = obj
    for p in path[:-1]:
        nxt = cur.get(p)
        if not isinstance(nxt, dict):
            nxt = {}
            cur[p] = nxt
        cur = nxt
    cur[path[-1]] = value


def describe(asset):
    """从 asset 拼出可编辑文本。只取英文 .en（出图吃英文），中文 .text 不展示。"""
    lines = []
    for key, targets in FIELDS:
        val = None
        for (path,) in targets:
            v = _get(asset, path)
            if isinstance(v, str) and v.strip():
                val = v.strip()
                break
        if val:
            lines.append('【%s】%s' % (key, val))
    # details：按 slot 对齐两处，取 resolvedDescription 的英文优先
    rd_details = {}
    for d in (_get(asset, _D + ('details',)) or []):
        if isinstance(d, dict) and d.get('slot'):
            rd_details[d['slot']] = d.get('en') or ''
    for slot in _DETAIL_SLOTS:
        val = rd_details.get(slot, '')
        if not val:
            for d in (_get(asset, _O + ('details',)) or []):
                if isinstance(d, dict) and d.get('slot') == slot and (d.get('en') or '').strip():
                    val = d['en'].strip()
                    break
        if val and val.strip():
            lines.append('【%s】%s' % (_SLOT_LABEL.get(slot, slot), val.strip()))
    return '\n'.join(lines)


def _parse(text):
    """把可编辑文本解析成 {key: value}。以行首【key】为锚。"""
    out = {}
    valid = {k for k, _ in FIELDS} | set(_SLOT_LABEL.values())
    for raw in (text or '').splitlines():
        line = raw.strip()
        if not line.startswith('【'):
            continue
        end = line.find('】')
        if end < 0:
            continue
        key = line[1:end].strip()
        if key not in valid:
            continue
        out[key] = line[end + 1:].strip()
    return out


def apply_description(asset, text):
    """把编辑后的文本写回 asset（原地修改），返回 {key: new_value} 的改动摘要。

    只写有提供的 key；空 value 视为「用户清空该段」→ 跳过（不写空串，避免破坏 prompt）。
    同时写 resolvedDescription 与 layers/outfits 两处对应字段，保证 composite/direct 都生效。
    """
    parsed = _parse(text)
    changed = {}
    # 主字段
    for key, targets in FIELDS:
        if key not in parsed or not parsed[key]:
            continue
        new = parsed[key]
        for (path,) in targets:
            _set(asset, path, new)
        changed[key] = new
    # details 槽位：两处按 slot 同步
    for slot, label in _SLOT_LABEL.items():
        if label not in parsed or not parsed[label]:
            continue
        new = parsed[label]
        for base in (_D + ('details',), _O + ('details',)):
            arr = _get(asset, base) or []
            for d in arr:
                if isinstance(d, dict) and d.get('slot') == slot:
                    d['en'] = new
        changed[label] = new
    # 描述变了，hash 失效（无代码消费，但保持数据自洽）
    rd = _get(asset, _D)
    if changed and isinstance(rd, dict) and 'hash' in rd:
        rd['hash'] = ''
    return changed


def load_asset(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def save_asset(path, asset):
    """原子写回。用 os.replace 避免先删后写触发 safe-delete 守卫。"""
    import os
    p = Path(path)
    tmp = p.with_name(p.name + '.tmp')
    tmp.write_text(json.dumps(asset, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(str(tmp), str(p))
