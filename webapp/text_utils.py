#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""文本与 JSON 工具（P3b 从 server.py 抽出，零上层依赖）。

包含：docx 解析、LLM 返回 JSON 的修复 / 截断补救 / 括号闭合、
大纲归一化、英文文本清洗、LLM 正文提取。
纯 stdlib，可脱离 server 独立 import 单测。
"""
import json
import re
from pathlib import Path


def parse_docx(data):
    """解析 .docx 文件，返回纯文本内容。"""
    try:
        import io
        from docx import Document
        doc = Document(io.BytesIO(data))
        # 提取所有段落文本
        paragraphs = [p.text for p in doc.paragraphs if p.text.strip()]
        # 提取表格文本
        tables = []
        for table in doc.tables:
            for row in table.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                if row_text:
                    tables.append(row_text)
        # 合并内容
        content = "\n".join(paragraphs)
        if tables:
            content += "\n\n" + "\n".join(tables)
        return {"ok": True, "content": content}
    except ImportError:
        return {"ok": False, "error": "python-docx 未安装，请运行: pip install python-docx"}
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}


def _normalize_llm_json(text):
    """兜底规范化 LLM 写歪的 JSON（只在严格解析失败后才调用）。

    只改 JSON **结构位置**的全角标点（字符串外的 `：`/`，`/中文引号），
    字符串内容原样保留——中文正文里的全角逗号、引号是合法内容，全局替换会毁掉它。
    字符串内的裸换行/制表/控制字符转成合法转义（JSON 不允许裸控制字符）。
    """
    out = []
    in_str = False
    escape = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_str:
            if escape:
                out.append(ch)
                escape = False
                i += 1
                continue
            if ch == '\\':
                out.append(ch)
                escape = True
                i += 1
                continue
            if ch == '"':
                out.append(ch)
                in_str = False
                i += 1
                continue
            # 全角右引号后面紧跟结构符 → 模型把闭引号写成了全角；
            # 若后面还是正文（如「他说“你好”就走了」）则原样保留，不当边界。
            if ch == '\u201d':
                j = i + 1
                while j < n and text[j].isspace():
                    j += 1
                # 闭引号后可能是半角或全角结构符（模型写歪时两者常同时出现）
                if j >= n or text[j] in ':,}]，：':
                    out.append('"')
                    in_str = False
                    i += 1
                    continue
            if ch == '\n':
                out.append('\\n')
                i += 1
                continue
            if ch == '\r':
                out.append('\\r')
                i += 1
                continue
            if ch == '\t':
                out.append('\\t')
                i += 1
                continue
            if ord(ch) < 0x20:
                out.append(' ')
                i += 1
                continue
            out.append(ch)
            i += 1
            continue
        # 字符串外：结构标点规范化
        if ch == '"':
            in_str = True
            out.append('"')
        elif ch == '\u201c':
            in_str = True
            out.append('"')
        elif ch == '\u201d':
            out.append('"')
        elif ch == '\uff1a':
            out.append(':')
        elif ch == '\uff0c':
            out.append(',')
        elif ch == '\uff5b':
            out.append('{')
        elif ch == '\uff5d':
            out.append('}')
        elif ch == '\uff3b':
            out.append('[')
        elif ch == '\uff3d':
            out.append(']')
        else:
            out.append(ch)
        i += 1
    return ''.join(out)


def _fix_bracket_mismatch(text):
    """修复 LLM 输出「闭合括号写错类型」的常见错误。

    实测形态：`"merge": [ {...}, {...} },` —— 数组开了 `[` 却用 `}` 收尾，
    真正的 `}` 在后面（risks 之后）才闭合对象；整份大纲末尾也常少根的 `}`。
    逐字符扫描、感知字符串边界：遇到闭合符与栈顶类型不符时，**就地把它当成
    栈顶所需的闭合符**（栈顶 `[` 就把 `}` 当 `]` 用，反之亦然），不额外增删层级
    ——外层的 `}` 才能留给真正的外层对象。末尾补齐仍未闭合的栈。
    对合法 JSON 是恒等变换，不会误改正常输出。
    """
    out = []
    stack = []
    in_str = False
    escape = False
    for ch in text:
        if in_str:
            out.append(ch)
            if escape:
                escape = False
            elif ch == '\\':
                escape = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            continue
        if ch == '{' or ch == '[':
            stack.append(ch)
            out.append(ch)
            continue
        if ch == '}' or ch == ']':
            if not stack:
                continue   # 多余的闭合符：丢弃
            top = stack.pop()
            # 类型不符 → 就地替换（LLM 把 ] 写成 } 是最常见笔误）
            out.append(ch if top == ('{' if ch == '}' else '[')
                       else (']' if top == '[' else '}'))
            continue
        out.append(ch)
    while stack:
        out.append(']' if stack.pop() == '[' else '}')
    return ''.join(out)


def _try_parse_json(text):
    """先严格解析；失败再用规范化、括号对齐依次兜底。"""
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError, ValueError):
        pass
    norm = _normalize_llm_json(text)
    try:
        return json.loads(norm)
    except (json.JSONDecodeError, TypeError, ValueError):
        pass
    # 中间漏 `]` / 末尾漏 `}`：规范化动不了它们，必须单独做括号对齐
    if norm != text:
        aligned = _fix_bracket_mismatch(norm)
    else:
        aligned = _fix_bracket_mismatch(text)
    if aligned != norm:
        try:
            return json.loads(aligned)
        except (json.JSONDecodeError, TypeError, ValueError):
            pass
    return None


def _repair_json(text):
    """修复 LLM 输出的常见 JSON 错误，并尽力从截断/损坏的输出中恢复。"""
    if not text or not text.strip():
        return None
    text = text.strip()
    # 去掉 Markdown 围栏
    text = re.sub(r'^```(?:json)?\s*', '', text)
    text = re.sub(r'\s*```$', '', text)
    # 去掉单行注释：只认行首的 //，避免把字符串里的 URL（http://…）截成 "http:
    text = re.sub(r'(?m)^\s*//[^\n]*$', '', text)
    # 去掉多行注释
    text = re.sub(r'/\*.*?\*/', '', text, flags=re.DOTALL)
    # 修复尾逗号（,} 或 ,]）
    text = re.sub(r',\s*}', '}', text)
    text = re.sub(r',\s*]', ']', text)
    # 尝试直接解析（含全角/中文引号/裸换行的兜底规范化）
    parsed = _try_parse_json(text)
    if parsed is not None:
        return parsed
    # 后续所有兜底都基于规范化文本：全角大括号/方括号若不在这一步统一，
    # 下面的 find('{') 会找不到起点，整份大纲直接判废。
    text = _normalize_llm_json(text)
    # 尝试提取第一个 { 或 [ 开始的 JSON 块（跳过模型写的前后缀文字）
    for start_char, end_char in [('{', '}'), ('[', ']')]:
        start = text.find(start_char)
        if start == -1:
            continue
        end = text.rfind(end_char)
        if end > start:
            parsed = _try_parse_json(text[start:end + 1])
            if parsed is not None:
                return parsed
    # 截断/损坏恢复：尽力补闭合引号与括号
    return _rescue_truncated_json(text)


def _loads_llm(content):
    """把 LLM 输出稳妥地转成 Python 对象。

    `_repair_json` 返回的是「已解析好的对象」，只有极少数兜底路径才返回未解析的文本。
    所以这里两种形态都要能吃，避免调用方再套一层 json.loads 时撞上
    "the JSON object must be str, bytes or bytearray, not dict"。
    """
    if isinstance(content, (dict, list)):
        return content
    if isinstance(content, (bytes, bytearray)):
        content = content.decode("utf-8", errors="replace")
    if not isinstance(content, str):
        return None
    repaired = _repair_json(content)
    if isinstance(repaired, (dict, list)):
        return repaired
    if isinstance(repaired, str):
        try:
            return json.loads(repaired)
        except Exception:
            return None
    return None


def _rescue_truncated_json(text):
    """从可能被截断的 JSON 文本中尽力恢复。返回解析后的对象或 None。"""
    for open_ch, close_ch in [('{', '}'), ('[', ']')]:
        start = text.find(open_ch)
        if start == -1:
            continue
        body = _close_brackets(text[start:])
        if body is not None:
            parsed = _try_parse_json(body)
            if parsed is not None:
                return parsed
    return None


def _close_brackets(body):
    """body 以 { 或 [ 开头，可能截断。

    逐字符扫描，跟踪字符串/转义状态与括号深度，在末尾补闭合引号与括号，
    使被截断（如输出在字符串中途或对象中途被切断）的 JSON 可解析。
    返回修复后的字符串；若无法修复返回 None。"""
    stack = []          # 未闭合的开括号 { [
    in_string = False
    escape = False
    i = 0
    n = len(body)
    last_meaningful = -1
    while i < n:
        ch = body[i]
        if in_string:
            if escape:
                escape = False
            elif ch == '\\':
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
        elif ch == '{' or ch == '[':
            stack.append(ch)
        elif ch == '}' or ch == ']':
            if stack:
                stack.pop()
        if not ch.isspace():
            last_meaningful = i
        i += 1
    # 若末尾仍处于字符串内，说明该字符串被截断，补一个闭合引号
    if in_string:
        body = body + '"'
    # 若末尾是一个不完整的键名（如 "...\"tex" 后直接截断），直接丢弃该残键
    # 情形：去掉可能的尾逗号后，最后一个字符是未闭合的引号（已补）之前是键名，
    # 但无法判断，这里用更稳妥的做法：若补引号后末尾形如 "xxx" 且无后续值，
    # 尝试再截掉这个残键。
    body = re.sub(r',\s*$', '', body.rstrip())
    # 末尾若是单独的 "..." 残键（前一个是 , 或 {），截掉它
    body = re.sub(r'([,\{]\s*)"[^"]*"$', r'\1', body)
    body = re.sub(r',\s*$', '', body.rstrip())
    # 按栈逆序补闭合括号（{ -> }, [ -> ]）
    close_map = {'{': '}', '[': ']'}
    while stack:
        body = body + close_map[stack.pop()]
    if body and body[0] in '{[':
        return body
    return None


def _normalize_outline(outline_file):
    """把 agnes / 上传的大纲里本应是数组却被模型输出成字符串的字段纠正为数组。

    典型问题：characters[].from 被输出成字符串（如 "原著主角"），而 novel-characters
    的 seed 命令会执行 (c.from ?? []).join('、')，字符串没有 join 方法会直接崩溃。
    这里在 seed 之前统一纠正，避免整条流水线在 ②角色 步失败。"""
    p = Path(outline_file)
    if not p.exists():
        return
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return

    def as_list(v):
        if v is None:
            return []
        if isinstance(v, list):
            return v
        return [v]

    for k in ("characters", "scenes", "beats", "episodes"):
        if k in data and not isinstance(data.get(k), list):
            data[k] = as_list(data[k])
    for ch in (data.get("characters") or []):
        if isinstance(ch, dict):
            ch["from"] = as_list(ch.get("from"))
            for ak in ("characterIds", "sceneIds", "propIds", "warnings"):
                if ak in ch and not isinstance(ch.get(ak), list):
                    ch[ak] = as_list(ch[ak])
    ad = data.get("adaptation") or {}
    if isinstance(ad, dict):
        for ak in ("keep", "cut", "merge", "risks"):
            if ak in ad and not isinstance(ad.get(ak), list):
                ad[ak] = as_list(ad[ak])
    for ep in (data.get("episodes") or []):
        if isinstance(ep, dict):
            for ak in ("characterIds", "sceneIds", "propIds", "warnings"):
                if ak in ep and not isinstance(ep.get(ak), list):
                    ep[ak] = as_list(ep[ak])

    try:
        p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _sanitize_en(x):
    """清理所有 en 字段：去掉中日韩字符、画风词、推断标记，避免 new 命令校验失败。"""
    STYLE = re.compile(
        r'\b(anime|cartoon|manga|realistic|photorealistic|cinematic|3d|render|rendering|cgi|'
        r'painting|illustration|concept art|octane|unreal|hyperrealistic)\b', re.I)
    CJK = re.compile(r'[\u3000-\u9fff\uff00-\uffef]')

    def clean(s):
        if not isinstance(s, str):
            return s
        s = CJK.sub('', s)
        s = s.replace('(inferred)', '').replace('（推断）', '')
        s = STYLE.sub('', s)
        s = re.sub(r'\s{2,}', ' ', s).strip().strip(' ,.;')
        return s

    for path in ("identity", "face", "hair", "backCue"):
        if isinstance(x.get(path), dict) and 'en' in x[path]:
            x[path]['en'] = clean(x[path]['en'])
    o = x.get("outfit")
    if isinstance(o, dict):
        for sub in ("top", "bottom"):
            if isinstance(o.get(sub), dict) and 'en' in o[sub]:
                o[sub]['en'] = clean(o[sub]['en'])
        for d in (o.get("details") or []):
            if isinstance(d, dict) and 'en' in d:
                d['en'] = clean(d['en'])


def _strip_cjk_from_en(obj):
    """递归清除 intake 中所有 `en` 字段里残留的中日韩字符。

    ⑥圣经卡 `character-refs.mjs new` 会校验英文穿搭字段不能含中文，否则不写 asset.json，
    导致后续 gen/十视图全步 ENOENT（实测平安/夺念死士/青阳宗众弟子因此没出图）。
    _repair_intake_costume 的 LLM/兜底改写仍可能漏网，这里做最后一道确定性兜底。
    """
    import re as _re
    _CJK = _re.compile(r"[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uff00-\uffef]")
    if isinstance(obj, dict):
        for k, v in list(obj.items()):
            if k == "en" and isinstance(v, str):
                obj[k] = _CJK.sub("", v).strip()
            else:
                _strip_cjk_from_en(v)
    elif isinstance(obj, list):
        for item in obj:
            _strip_cjk_from_en(item)
    return obj


def _extract_llm_content(body_text):
    """从 chat completions 响应里取正文，兼容「推理型模型只给 reasoning_content」的情况。

    实测：本机轮询网关（8797）会自行换模型（如 google/gemma-4-31b-it 这类推理模型），
    当 max_tokens 偏小时全部预算被 reasoning_content 吃掉，message.content 为空 →
    原来的 `["message"]["content"]` 直接 KeyError，错误信息还误导成「调用失败」。
    现在按 content → reasoning_content → 报错 的顺序兜底，并在报错里点明真正原因。
    """
    try:
        data = json.loads(body_text)
    except Exception as e:
        raise RuntimeError("LLM 响应不是合法 JSON: %s" % str(e)[:120])
    try:
        msg = (data.get("choices") or [{}])[0].get("message") or {}
    except Exception:
        msg = {}
    content = msg.get("content")
    if isinstance(content, list):          # 少数网关返回 content 数组分段
        content = "".join(str(c.get("text", "")) if isinstance(c, dict) else str(c) for c in content)
    if content and str(content).strip():
        return content
    reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
    if reasoning and str(reasoning).strip():
        # 推理内容本身也是有效文本（至少不会让流程崩），标注来源便于排查
        return str(reasoning)
    finish = ((data.get("choices") or [{}])[0] or {}).get("finish_reason") or "?"
    raise RuntimeError(
        "LLM 返回空正文（content 为空，finish_reason=%s，model=%s）"
        "——多为 max_tokens 偏小被 reasoning 占满，调大 max_tokens 或换非推理模型"
        % (finish, data.get("model") or "?"))
