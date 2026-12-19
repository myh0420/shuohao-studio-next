#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
convert-to-agnes.py —— 把 storyboard 的 Seedance/H3 提示词转成 Agnes 自然语言格式。

转换规则：
  1. 去掉所有协议符号（@[图片N] = ...、【镜头k】、<音效>、（BGM））
  2. 把结构化字段合并成一段连贯画面描述
  3. 保留关键信息：景别 / 运镜 / 画面内容 / 台词 / 光影 / 镜头语言
  4. 参考图引用保留为 "参考图: ..." 行（供 generate-video.py 读取附件）
  5. 多镜头段落拆成多个 prompt（每个一段，供分段生成或串联）

用法：
  python convert-to-agnes.py --seedance <seedance.md> [--out <prompt.txt>]
  python convert-to-agnes.py --h3-dir <E01-01/> [--out <prompt.txt>]

依赖：标准库。AGNES_API_KEY 只在 generate-video.py 里用。
"""
import sys
import os
import re
import json
import argparse


# 同段相邻镜头的站位连贯约束。只约束「人物彼此的相对关系」，
# 画面左右/正侧仍随新机位重排，不与「换机位只改点名段」冲突。
CUT_CONTINUITY_LINE = (
    "本镜延续上一镜的人物站位与朝向关系：人物彼此的相对方位、面向与所处空间位置保持不变；"
    "仅机位、景别、构图可按本镜设定改变，画面中的左右/前后/正侧随新机位重新排布，"
    "不得因此改动人物相互之间的站位与朝向。"
)


# 画外音标记：与 webapp/board.py::_is_offscreen_line 同口径。视频模型看到这句，
# 就知道台词是画外音、画面人物嘴部不动——否则电话那头的台词会被画到出镜人物嘴上，
# 与「按 script speaker 配音」的音色/口型全对不上。
OFFSCREEN_HINT = "以画外音说，画面人物唇形完全闭合、嘴部不动"


def _is_offscreen_line(speaker, on_screen_chars):
    """说话人是否不在画面里（画外音/电话那头）。口径与 board.py 完全一致：
    speaker 空 → False；VO/画外/旁白/心声 → True；
    有 speaker 但不在画面角色里 → True；画面角色缺失 → False（保守不标）。"""
    sp = str(speaker or "").strip()
    if not sp:
        return False
    if sp.upper() in ("VO", "O.S", "OS") or any(
            k in sp for k in ("画外", "旁白", "心声", "画外音")):
        return True
    chars = {str(x).strip() for x in (on_screen_chars or []) if str(x).strip()}
    if not chars:
        return False
    return sp not in chars


def parse_seedance(raw):
    """解析 Seedance 提示词文本，返回结构化数据。"""
    lines = raw.strip().split('\n')
    refs = {}  # @图片N -> label
    shots = []
    soundscape = ""
    music = ""
    blocking = ""
    current_shot = None

    ref_pattern = re.compile(r'^@\[图片(\d+)\]\s*=\s*(.+)$')
    shot_pattern = re.compile(r'^【镜头(\d+)】$')
    section_pattern = re.compile(r'^【(.+?)】$')
    field_pattern = re.compile(r'^(焦距|机位|构图|运镜|景别|画面|表演|情绪|光影|台词|视线落点|焦点|稳定性|音效)\s*[：:]\s*(.+)$')
    angle_pattern = re.compile(r'^<(.+)>$')  # 音效
    music_pattern = re.compile(r'^（(.+)）\s*$')  # BGM（注意中文括号）
    music_pattern2 = re.compile(r'^\(.*music.*\)$', re.I)

    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if not line:
            i += 1
            continue

        m = ref_pattern.match(line)
        if m:
            refs[m.group(1)] = m.group(2)
            i += 1
            continue

        m = shot_pattern.match(line)
        if m:
            if current_shot:
                shots.append(current_shot)
            current_shot = {
                'index': int(m.group(1)),
                'fields': {},
                'frame': '',
                'dialogue': '',
                'continuity': '',
                'notes': []
            }
            i += 1
            continue

        m = section_pattern.match(line)
        if m:
            tag = m.group(1)
            if tag == '人物关系与构图逻辑':
                # 读下一行作为 blocking
                if i + 1 < len(lines):
                    blocking = lines[i + 1].strip()
                    i += 2
                    continue
            if tag == '镜头连续性' and current_shot:
                # 读下一行作为本镜的相邻镜头连贯约束
                if i + 1 < len(lines):
                    current_shot['continuity'] = lines[i + 1].strip()
                    i += 2
                    continue
            i += 1
            continue

        m = field_pattern.match(line)
        if m and current_shot:
            key, val = m.group(1), m.group(2)
            current_shot['fields'][key] = val
            i += 1
            continue

        m = angle_pattern.match(line)
        if m:
            soundscape = m.group(1)
            i += 1
            continue

        m = music_pattern.match(line) or music_pattern2.match(line)
        if m:
            music = m.group(1)
            i += 1
            continue

        # 其他行（可能是自由文本）
        if current_shot:
            current_shot['notes'].append(line)
        i += 1

    if current_shot:
        shots.append(current_shot)

    return {
        'refs': refs,
        'shots': shots,
        'blocking': blocking,
        'soundscape': soundscape,
        'music': music,
    }


# 视频 prompt 风格前缀：必须与本任务题材一致。
# 历史 bug：这里写死「古装仙侠」，导致都市悬疑题材的每一段视频都被模型画成古装
# （实测 run-1795759960-e4fe72ca 的 83 段全中招）。前缀是模型最强的风格锚点，
# 一旦与画面描述冲突，关键帧也会被压过去 —— 绝不能留题材写死。
# 默认值取「中性」：不声称任何朝代/题材，让关键帧与画面描述自己定调。
# 画幅同理（2026-12-18）：写死「16:9 横画幅」时，竖屏 run 的提示词会和
# aspect_ratio=9:16 打架，模型倾向按文字画宽画幅，成片两侧被裁。改为按画幅取词。
CANVAS_PHRASE = {
    "16:9": "16:9 横画幅，",
    "9:16": "9:16 竖画幅（手机竖屏构图，主体居中偏上，底部留字幕安全区），",
    "1:1": "1:1 方画幅，",
}
DEFAULT_VIDEO_STYLE = "真人电影感，写实画质，电影级调色，16:9 横画幅，"

# 题材 / look → 风格短语。只覆盖项目里实际在用的枚举，未收录的一律中性。
_GENRE_STYLE = {
    "仙侠古风": "古装仙侠", "武侠": "古装武侠", "古装": "古装",
    "玄幻": "古装玄幻", "民国谍战": "民国年代", "年代怀旧": "年代写实",
    "港风": "港风年代", "都市复仇": "现代都市", "都市职场": "现代都市",
    "现代悬疑": "现代都市", "都市现实悬疑": "现代都市", "末世": "末世废土",
    "克苏鲁": "现代都市", "赛博奇幻": "赛博朋克", "二次元": "动画",
    "轻小说": "动画", "甜宠恋爱": "现代都市", "无限流": "现代都市",
}
_LOOK_STYLE = {
    "xianxia-cinematic": "古装仙侠", "wuxia": "古装武侠",
    "realistic-cinematic": "现代都市", "realistic-studio": "现代都市",
    "vintage": "年代写实", "cyberpunk": "赛博朋克", "anime": "动画",
}


def video_style_prefix(genre='', look='', aspect='16:9'):
    """按题材 / 画风 / 画幅生成视频风格前缀。纯函数，未识别题材回中性默认值。

    优先级 genre > look：用户填写的题材是硬约束，look 只是画风预设；
    两者都为空时给中性前缀，宁可少给风格线索，也不胡猜题材。
    画幅只影响最后那句画幅用语，不参与题材判断。
    """
    canvas = CANVAS_PHRASE.get(str(aspect or '16:9').strip(), CANVAS_PHRASE['16:9'])
    for key in (_GENRE_STYLE, _LOOK_STYLE):
        v = key.get(str(genre or '').strip()) or key.get(str(look or '').strip())
        if v:
            return "真人电影感，%s，写实画质，电影级调色，%s" % (v, canvas)
    if canvas == CANVAS_PHRASE['16:9']:
        return DEFAULT_VIDEO_STYLE          # 逐字保持旧行为
    return "真人电影感，写实画质，电影级调色，" + canvas


def _sentence(parts):
    """把片段拼成一句：去掉片段自带的句末标点，只保留一个句号。
    历史 bug：画面字段自带「。」时拼出「。。」，视频模型会把重复标点当强调。"""
    s = "；".join(parts)
    return s.rstrip("。；;，, ") + "。"


def _shot_parts(shot, multi):
    """单镜的语义片段（运镜/画面/台词/镜头语言）。to_agnes_prompt 与双段提示词共用，
    保证「整段提示词」与「运动段提示词」逐字同源，不会两套写法越飘越远。"""
    fields = shot.get('fields', {})
    shot_parts = []

    # 同段相邻镜头的站位连贯（只从第 2 镜起，且只约束相对关系）
    continuity = (shot.get('continuity') or '').strip()
    if continuity:
        shot_parts.append(continuity)

    # 景别
    size = fields.get('景别', '')
    if size:
        shot_parts.append(f"{'镜头' if multi else ''}【{size}】")

    # 运镜
    move = fields.get('运镜', '')
    if move:
        shot_parts.append(move)

    # 表演 / 情绪（固定槽位，先给「怎么演」再给「演什么」）。
    # 这两层是 ⑦ 切镜时按 ACTING/EMOTION 规则写的，程序只负责摆位置，不改写。
    acting = fields.get('表演', '')
    if acting:
        shot_parts.append(f"表演：{acting}")
    emotion = fields.get('情绪', '')
    if emotion:
        shot_parts.append(f"情绪：{emotion}")

    # 画面内容
    frame = fields.get('画面', '') or '\n'.join(shot.get('notes', []))
    if frame:
        shot_parts.append(frame)

    # 台词。`台词：` 字段值形如 '{原话}' 或 '以画外音说…，{原话}'——
    # 用正则剥掉那对 {} 只留原话，前缀（画外音标记）保留在括号外。
    # 旧写法 .strip('{}') 遇到前缀会留下半个括号（首尾不是 {} 剥不掉），
    # 导致 agnesPrompt 里出现「以画外音说…{原话」这种半截括号。
    dlg_field = fields.get('台词', '')
    m_dlg = re.search(r'\{(.*)\}', dlg_field, re.S)
    if m_dlg:
        cue = dlg_field[:m_dlg.start()].strip('，, ')
        dialogue = m_dlg.group(1)
        rendered = ((cue + '，' if cue else '') + f"「{dialogue}」") if dialogue.strip() else ''
    else:
        dialogue = dlg_field.strip('{}')
        rendered = f"「{dialogue}」" if dialogue and dialogue != '{}' else ''
    if rendered:
        shot_parts.append(f"台词：{rendered}")

    # 镜头语言
    lens = fields.get('焦距', '')
    camera = fields.get('机位', '')
    composition = fields.get('构图', '')
    lighting = fields.get('光影', '')
    lang_parts = []
    if lens: lang_parts.append(f"焦距{lens}")
    if camera: lang_parts.append(f"机位{camera}")
    if composition: lang_parts.append(f"构图{composition}")
    if lighting: lang_parts.append(f"光影{lighting}")
    if lang_parts:
        shot_parts.append("、".join(lang_parts))

    return shot_parts


def to_agnes_prompt(parsed, segment_id='', style=None):
    """把解析后的结构转成 Agnes 自然语言提示词。

    style 为 None 时用中性前缀（不锁定题材）；调用方有题材信息时显式传入
    `video_style_prefix(genre, look)` 的结果。
    """
    parts = []

    # 风格前缀（题材相关，由调用方按本任务题材传入）
    parts.append(style if style is not None else DEFAULT_VIDEO_STYLE)

    # 场景与氛围
    if parsed['blocking']:
        parts.append(parsed['blocking'])
    if parsed['soundscape']:
        parts.append(f"环境音效：{parsed['soundscape']}")
    if parsed['music']:
        parts.append(f"背景音乐：{parsed['music']}")

    # 镜头描述
    multi = len(parsed['shots']) > 1
    for shot in parsed['shots']:
        shot_parts = _shot_parts(shot, multi)
        if shot_parts:
            parts.append(_sentence(shot_parts))

    # 负向块固定放最后（理由见 NEGATIVE_BLOCK 注释），单独成段
    parts.append(NEGATIVE_BLOCK)
    return "\n".join(parts)


# 双段提示词的固定槽位（借 omniailab-canvas-director 的「首帧/运动分开下单」）：
# 首帧段只描述第 0 秒的静态画面，运动段只描述这几秒怎么动。
# ⑨ 有 keyframe 图时只发运动段（首帧已由图锁住），没图时两段都发。
FRAME_TAIL = ("以上为首帧画面：动作尚未开始，人物保持起始姿态，画面清晰、无运动模糊，"
              "不含字幕、水印与镜头编号。")
MOTION_TAIL = ("运动说明：以上动作按镜头顺序在本段时长内首尾相接、依次占满，"
               "不重叠、不留空、不跳切、不新增人物，速度自然，"
               "镜头运动与人物动作同时进行。")

# 独立负向块（2026-12-19 采纳 awesome-seedance / printfilm 的铁律）：
# 负向清单必须单独成块、固定放在最后，才对本条提示词整体生效；
# 混在正文中间时，模型只会把它当成那一句的修饰，等于没写。
# 另外「字幕/文字」要写明是画面内文字，不能写成「台词」——台词是要说的，不是要禁的。
NEGATIVE_BLOCK = ("【不出现】画面字幕、字幕气泡、水印、logo、台标、画面内文字、分屏、黑边、"
                  "多余手指、肢体畸变、面部崩坏、口型与配音不同步、镜头跳切、人物穿模。")

# 会被上游判成「视频编辑 / 延长」任务的措辞（2026-12-19 实测确认）：
# 提示词里出现「编辑/延长/续写/替换上一段」这类意图，异步接口会按 video edit/extend 处理，
# 随后 duration / ratio 报错，等于这一段的钱花了却拿不到片。
# 这里只做**检测**、不改写：文案源头是各切的 shot，程序自动改写会把分镜师的本意搞丢。
FORBIDDEN_EDIT_WORDS = ("编辑视频", "延长视频", "续写视频", "替换人物", "替换背景",
                        "把上一段", "接上一段", "在上一段基础", "基于上一段",
                        "再生成一版", "重做这一镜")


def find_forbidden_edit_words(text):
    """返回命中的禁用措辞列表（空列表 = 干净）。供 ⑦ 落盘时告警，不阻断。"""
    s = text or ""
    return [w for w in FORBIDDEN_EDIT_WORDS if w in s]


def to_agnes_prompts(parsed, style=None):
    """返回三段式提示词：整段（兼容旧调用）/ 首帧 / 运动。

    - `full`：与 to_agnes_prompt 逐字一致，旧路径零扰动；
    - `first_frame`：第 0 秒静态画面（景别/机位/构图/光影/首镜画面 + 定格说明）；
    - `motion`：逐镜运镜与动作 + 音效 + 配乐（不含“首帧定格”类静态约束）。
    """
    style_prefix = style if style is not None else DEFAULT_VIDEO_STYLE
    full = to_agnes_prompt(parsed, style=style)

    fparts = [style_prefix]
    if parsed['blocking']:
        fparts.append(parsed['blocking'])
    first = parsed['shots'][0] if parsed['shots'] else None
    if first:
        f = first.get('fields') or {}
        bits = []
        if f.get('景别'):
            bits.append(f"【{f['景别']}】")
        if f.get('机位'):
            bits.append(f"机位{f['机位']}")
        if f.get('焦距'):
            bits.append(f"焦距{f['焦距']}")
        if f.get('构图'):
            bits.append(f"构图{f['构图']}")
        if f.get('光影'):
            bits.append(f"光影{f['光影']}")
        frame = f.get('画面', '') or '\n'.join(first.get('notes') or [])
        if frame:
            bits.append(frame)
        if bits:
            fparts.append(_sentence(bits))
    fparts.append(FRAME_TAIL)
    fparts.append(NEGATIVE_BLOCK)
    first_frame = "\n".join(fparts)

    mparts = [style_prefix]
    # 走位是整段的空间地基：运动段也必须带，否则多图参考下人物会各走各的
    if parsed['blocking']:
        mparts.append(parsed['blocking'])
    multi = len(parsed['shots']) > 1
    for shot in parsed['shots']:
        shot_parts = _shot_parts(shot, multi)
        if shot_parts:
            mparts.append(_sentence(shot_parts))
    if parsed['soundscape']:
        mparts.append(f"环境音效：{parsed['soundscape']}")
    if parsed['music']:
        mparts.append(f"背景音乐：{parsed['music']}")
    mparts.append(MOTION_TAIL)
    mparts.append(NEGATIVE_BLOCK)
    motion = "\n".join(mparts)

    return {'full': full, 'first_frame': first_frame, 'motion': motion}


def to_agnes_with_refs(parsed, segment_id='', style=None):
    """转成 Agnes 格式，附带参考图声明。

    `refs.declared` 只是 seedance.md 里「@图片N = 某某」的图注，说明每张图代表谁；
    真正传给引擎的图片路径由流水线在选定首帧后回填成 `refs.image` / `refs.images`。
    声明与实参分开放，避免把「图上是谁」误当成「传了哪个文件」。
    """
    prompt = to_agnes_prompt(parsed, segment_id, style=style)
    declared = parsed.get('refs') or {}
    refs = {'declared': declared} if declared else {}
    return {
        'prompt': prompt,
        'refs': refs,
    }


# ── 结构化分镜 → Agnes 自然语言提示词 ──────────────────────────────
# 供流水线⑦分镜内联生成，免去单独跑 CLI 再回读；逻辑完全复用上面的
# parse_seedance / to_agnes_prompt，保证与「seedance.md → CLI」路径输出一致。
SHOT_SIZES_ZH = {
    'extreme-wide': '大远景', 'wide': '全景', 'medium': '中景',
    'close': '特写', 'extreme-close': '大特写',
}
SEEDANCE_CAMERA = {'Static Shot': '固定镜头', 'Push In': '推镜', 'Pull Out': '拉镜'}
CAMERA_MOVES_ZH = {
    'Static Shot': '固定', 'Push In': '推', 'Pull Out': '拉', 'Zoom In': '变焦推',
    'Zoom Out': '变焦拉', 'Pan Left': '左摇', 'Pan Right': '右摇', 'Truck Left': '左移',
    'Truck Right': '右移', 'Tilt Up': '仰摇', 'Tilt Down': '俯摇', 'Pedestal Up': '升',
    'Pedestal Down': '降', 'Arc Shot': '环绕', 'Tracking Shot': '跟拍',
    'Shake Slightly': '轻微晃动', 'Shake Strongly': '强烈晃动', 'POV': '主观视角',
    'Roll Clockwise': '顺旋', 'Roll Counterclockwise': '逆旋',
}
STABILITY_ZH = {'stable': '稳定', 'slight-shake': '微晃', 'handheld': '手持'}


def _agnes_int_pair(v):
    try:
        return (int(v[0]), int(v[1]))
    except Exception:
        return (0, 0)


def build_seedance_markdown(seg, scene=None):
    """把结构化分镜段（与 novel-storyboard 的 board.json 同构）拼成 Seedance markdown，
    以便复用下面的 parse_seedance / to_agnes_prompt。"""
    out = []
    blocking = (seg.get('blocking') or '').strip()
    if blocking:
        out.append('【人物关系与构图逻辑】')
        out.append(blocking)
        out.append('')
    beats_by_index = {}
    if isinstance(scene, dict):
        for b in (scene.get('beats') or []):
            if isinstance(b, dict) and b.get('n') is not None:
                beats_by_index[b['n']] = b
    for ci, cut in enumerate(seg.get('cuts') or []):
        out.append(f'【镜头{ci + 1}】')
        if ci > 0:
            out.append('【镜头连续性】')
            out.append(CUT_CONTINUITY_LINE)

        def line(k, v):
            v = (v or '').strip()
            if v:
                out.append(f'{k}：{v}')

        line('焦距', cut.get('lens'))
        line('机位', cut.get('cameraPosition'))
        line('构图', cut.get('composition'))
        cam = cut.get('camera')
        mv = SEEDANCE_CAMERA.get(cam) or CAMERA_MOVES_ZH.get(cam) or ''
        if mv:
            out.append(f'运镜：{mv}')
        sz = SHOT_SIZES_ZH.get(cut.get('size'), '')
        if sz:
            out.append(f'景别：{sz}')
        shot = (cut.get('shot') or '').strip()
        # 表演/情绪层（固定槽位）：写在画面之前，视频模型先拿到「怎么演」再拿到「演什么」。
        # 只有 ⑦ 填了才输出，旧 board 的提示词逐字不变。
        line('表演', cut.get('acting'))
        line('情绪', cut.get('emotion'))
        if shot:
            out.append(f'画面：{shot}')
        line('光影', cut.get('lighting'))
        frm, to = _agnes_int_pair(cut.get('beats'))
        dlg = '{}'
        if frm and to and beats_by_index:
            spoken = [beats_by_index[b] for b in range(frm, to + 1) if b in beats_by_index]
            spoken = [b for b in spoken if b.get('kind') == 'line']
            if spoken:
                # 画外音判定按「说话人在不在画面角色里」，不是只认 speaker=='VO'——
                # 电话那头/画外音在剧本里通常带真实角色 id（如 C04），画面是另一人（C01）。
                on_screen = cut.get('characters')
                dlg = ' '.join(
                    ((OFFSCREEN_HINT + '，' if _is_offscreen_line(b.get('speaker'), on_screen) else '')
                     + '{' + (b.get('text') or '') + '}')
                    for b in spoken)
        out.append(f'台词：{dlg}')
        line('视线落点', cut.get('eyeline'))
        line('焦点', cut.get('focus'))
        stab = STABILITY_ZH.get(cut.get('stability'), cut.get('stability') or '')
        if stab:
            out.append(f'稳定性：{stab}')
        out.append('')
    soundscape = (seg.get('soundscape') or '').strip()
    music = (seg.get('music') or '').strip()
    if soundscape:
        out.append(f'<{soundscape}>')
    if music:
        out.append(f'（{music}）')
    return '\n'.join(out)


def agnes_prompt_from_segment(seg, scene=None, style=None):
    """直接对结构化分镜段生成 Agnes 自然语言提示词（无需先落盘 seedance.md 再 CLI 转换）。"""
    md = build_seedance_markdown(seg, scene)
    return to_agnes_prompt(parse_seedance(md), style=style)


def agnes_prompts_from_segment(seg, scene=None, style=None):
    """结构化分镜段 → 整段 / 首帧 / 运动 三段式提示词。

    与 agnes_prompt_from_segment 同一条解析链（build_seedance_markdown → parse_seedance），
    所以 `full` 就是 ⑦ 一直写在 segment.agnesPrompt 上的那段文本，一字不差。
    """
    md = build_seedance_markdown(seg, scene)
    return to_agnes_prompts(parse_seedance(md), style=style)


def main():
    ap = argparse.ArgumentParser(description='把 Seedance/H3 提示词转成 Agnes 格式')
    ap.add_argument('--seedance', help='Seedance 提示词文件路径（seedance.md）')
    ap.add_argument('--h3-dir', help='H3 提示词目录（段文件夹，含 prompt.md）')
    ap.add_argument('--out', help='输出文件路径（默认 stdout）')
    ap.add_argument('--genre', default='', help='题材（如 都市现实悬疑），决定视频风格前缀；不填用中性前缀')
    ap.add_argument('--look', default='', help='画风预设（如 xianxia-cinematic），题材缺失时兜底')
    ap.add_argument('--aspect', default='16:9', help='画幅（16:9 / 9:16 / 1:1），只改写提示词里的画幅用语')
    args = ap.parse_args()
    style = video_style_prefix(args.genre, args.look, args.aspect)

    if args.seedance:
        with open(args.seedance, encoding='utf-8') as f:
            raw = f.read()
        parsed = parse_seedance(raw)
        result = to_agnes_with_refs(parsed, os.path.basename(args.seedance), style=style)
    elif args.h3_dir:
        prompt_file = os.path.join(args.h3_dir, 'prompt.md')
        if not os.path.exists(prompt_file):
            print(f"错误：{prompt_file} 不存在", file=sys.stderr)
            sys.exit(1)
        with open(prompt_file, encoding='utf-8') as f:
            raw = f.read()
        # H3 格式与 Seedance 类似，也走同一解析器
        parsed = parse_seedance(raw)
        result = to_agnes_with_refs(parsed, os.path.basename(args.h3_dir), style=style)
    else:
        print("错误：必须指定 --seedance 或 --h3-dir", file=sys.stderr)
        sys.exit(1)

    output = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, 'w', encoding='utf-8') as f:
            f.write(output)
        print(f"✓ 已写入 {args.out}", file=sys.stderr)
    else:
        print(output)


if __name__ == '__main__':
    main()

