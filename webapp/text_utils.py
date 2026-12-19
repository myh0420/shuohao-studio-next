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


def _escape_inner_quotes(text):
    """把 JSON 字符串里**未转义**的英文双引号补上反斜杠。

    这是 LLM 输出 JSON 的头号坏法（实测《门没锁》第 5 集，2026-11-18）：
    `"cliff": "陆沉问出"他是不是左撇子"，话未落…"` —— 模型在中文句子内部直接
    用了英文双引号且没转义 → 整份 JSON 语法坏掉 → `_repair_json` 的
    围栏/注释/尾逗号/全角/括号对齐**全都救不回**（连括号配对都会被带偏），
    只能退到「抢救场次」；而抢救用同一套引号边界判断，同样被带偏，
    结果 3 个场次只救回 1 个 → 整集判「疑似被截断」→ 反复重试 → 骨架顶替。

    判据：字符串内遇到 `"` 时，看它后面（跳过空白）是不是 JSON 里「字符串该结束」
    的位置（, } ] : 或文本结尾）——不是就说明这是**内容里**的引号，按内容处理：

      "他问："谁走了？""   → 内层两个引号后面都不是 ,}] ： → 转义；最后那个后面是 } → 收尾
      "key": "value"       → key 的引号后面是 : → 收尾；value 的后面是 , 或 } → 收尾

    对**合法 JSON 是恒等变换**（每个未转义的 `"` 后面必然是 ,}] : 或结尾）。
    """
    s = str(text or "")
    if '"' not in s:
        return s
    out = []
    in_str = False
    esc = False
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if in_str:
            if esc:
                out.append(ch)
                esc = False
                i += 1
                continue
            if ch == "\\":
                out.append(ch)
                esc = True
                i += 1
                continue
            if ch == '"':
                j = i + 1
                while j < n and s[j] in " \t\r\n":
                    j += 1
                nxt = s[j] if j < n else ""
                if nxt in (",", "}", "]", ":", ""):
                    in_str = False
                    out.append(ch)
                else:
                    out.append('\\"')   # 内容里的引号 → 转义
                i += 1
                continue
            out.append(ch)
            i += 1
            continue
        if ch == '"':
            in_str = True
        out.append(ch)
        i += 1
    return "".join(out)


_COLON_IN_ARRAY_RE = re.compile(
    r'\[\s*"[^"\n]{1,40}"\s*:\s*"[^"\n]{0,60}"\s*'
    r'(?:,\s*"[^"\n]{1,40}"\s*:\s*"[^"\n]{0,60}"\s*)*\]')


def _fix_colon_in_array(text):
    """把 `["C01": "平安", "C02": "如意"]` 修成 `["C01", "C02"]`。

    实测（.tmp/real-outline，真实 1.1 万字原文、8 集）LLM 把 id 数组写成了
    「数组里塞键值对」的形式，整份大纲因此 JSONDecodeError 作废，5120 字节的
    完整响应被判废。合法的 JSON 数组里不会出现 `"k": "v"`，所以这条替换不会
    误伤正常结构；名字部分直接丢弃——下游只认 id。
    """
    def repl(m):
        keys = re.findall(r'"([^"\n]{1,40})"\s*:\s*"', m.group(0))
        return "[" + ", ".join('"%s"' % k for k in keys) + "]"
    return _COLON_IN_ARRAY_RE.sub(repl, text)


def _fix_missing_comma(text):
    """给「相邻对象之间漏逗号」补上逗号：`}{` → `}, {`。

    实测（真实原文 8 集分阶段补写，776 字节响应）LLM 用换行分隔数组元素，
    对象之间不写逗号，整批 JSONDecodeError 作废。合法 JSON 里 `}` 紧跟 `{`
    只能出现在字符串内容中，所以这里跳过字符串扫描，不会误伤。
    """
    out = []
    i, n = 0, len(text)
    instr, esc = False, False
    while i < n:
        ch = text[i]
        if instr:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                instr = False
            i += 1
            continue
        if ch == '"':
            instr = True
            out.append(ch)
            i += 1
            continue
        if ch in "}]":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "{[":
                out.append(ch)
                out.append(",")
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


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
    # 修复「数组里写键值对」：["C01": "平安", ...] → ["C01", ...]
    # 必须放在转义引号之前 —— 那一步会改写字符串边界，届时数组结构已不可辨。
    text = _fix_colon_in_array(text)
    # 修复「相邻对象漏逗号」：}{ → }, {（同样必须在转义引号之前）
    text = _fix_missing_comma(text)
    # ★ 转义「内容里的英文双引号」（2026-11-18）——必须放在所有解析尝试之前：
    # 不先修好引号边界，下面的括号配对、引号内标点判断全都会被带偏。
    text = _escape_inner_quotes(text)
    # 尝试直接解析（含全角/中文引号/裸换行的兜底规范化）
    parsed = _try_parse_json(text)
    if parsed is not None:
        return parsed
    # 后续所有兜底都基于规范化文本：全角大括号/方括号若不在这一步统一，
    # 下面的 find('{') 会找不到起点，整份大纲直接判废。
    text = _normalize_llm_json(text)
    # 提取第一个**括号配对完整**的 JSON 块（比 rfind 准）：
    # 模型常在 JSON 后面追加「**自检：**…」清单，rfind('}') 会把清单里的
    # 闭合符当结尾；括号配对只认 JSON 自己那一段。
    start = text.find('{')
    if start != -1:
        frag = _balanced_json_slice(text, start)
        if frag:
            parsed = _try_parse_json(frag)
            if parsed is not None:
                return parsed
    # 提取第一个 { 或 [ 开始的 JSON 块（跳过模型写的前后缀文字）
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


# 场次对象起始位置：容忍 '{ "sceneId": ...' 这种带空格的写法
_SCENE_OBJ_RE = re.compile(r'\{\s*"sceneId"\s*:')


def _balanced_json_slice(text, start):
    """从 text[start]（应为 '{'）起按括号配对截出一个完整片段。

    跟踪字符串/转义状态，避免字符串里的 '{' '}' 干扰配对。
    截不到完整闭合时返回 None。
    """
    if start >= len(text) or text[start] != "{":
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
    return None


def rescue_scenes_from_broken_json(text):
    """从「整体语法坏掉」的 LLM JSON 里抢救出还能解析的场景对象。

    背景（2026-11-17）：《门没锁》第 8 集连续 5 次生成失败，原因都是
    「JSON 不可用（正文 4172 字）」——模型**确实产出了内容**，只是整体语法坏掉
    （少一个逗号 / 字符串里有未转义引号 / 中间某处截断），
    _repair_json 的围栏/注释/尾逗号/全角/尾部补齐都救不回，
    于是整集退化成 4 拍骨架（估 10s，目标 90s），时长门必然红。

    但坏掉的 JSON 里往往**嵌着几个完整可解析的场次对象**，只差最外层一点东西。
    整份丢弃太浪费 —— 这里逐个定位 '{"sceneId"' 开头的对象，
    按括号配对截出候选片段再单独解析，能救回来的场次就救回来。

    返回 list[dict]（每个至少含 sceneId）；一个都救不回来时返回 []。
    """
    if not text or not isinstance(text, str):
        return []
    # 先把内容里的未转义引号转义掉（2026-11-18）：不修的话括号配对会被带偏，
    # 3 个场次只救回 1 个（实测《门没锁》第 5 集）。
    text = _escape_inner_quotes(text)
    out = []
    seen = set()
    idx = 0
    while True:
        # 用正则定位而不是 find('{"sceneId"') —— 模型常写成 '{ "sceneId": ...'
        # （左花括号后有空格），硬找会整段漏掉。
        m = _SCENE_OBJ_RE.search(text, idx)
        if not m:
            break
        idx = m.start()
        frag = _balanced_json_slice(text, idx)
        if frag:
            try:
                obj = json.loads(frag)
            except Exception:
                obj = None
            if isinstance(obj, dict) and obj.get("sceneId"):
                # 去重键必须含 flow 内容，不能只用 (sceneId, 拍数) ——
                # 同一场被切成多段时各段拍数可能相同，只看拍数会把不同片段误判成重复而丢掉。
                key = (obj.get("sceneId"),
                       json.dumps(obj.get("flow") or [], ensure_ascii=False, sort_keys=True))
                if key not in seen:
                    seen.add(key)
                    out.append(obj)
        idx += 1
    return _merge_same_scene(out)


def _merge_same_scene(scenes):
    """把同名 sceneId 的片段合并成一场（按首次出现顺序，flow 顺次拼接）。

    为什么必须合：坏 JSON 里往往同一场被切成了好几段
    （「{"sceneId":"S01", ...}」出现十几次），直接当独立场次会让一集变成 33 场 ——
    实测《门没锁》第 5 集就是这样，下游美术锚点、时长估时全乱。
    同名合并后语义才对：它本来就是同一场，只是被坏 JSON 切碎了。

    去重：同一场里完全相同的 flow 项（JSON 序列化后一致）只保留第一次 ——
    坏 JSON 常把同一段重复输出。
    """
    order = []
    merged = {}
    for sc in scenes or []:
        if not isinstance(sc, dict):
            continue
        sid = str(sc.get("sceneId") or "").strip()
        if not sid:
            continue
        if sid not in merged:
            merged[sid] = dict(sc)
            merged[sid]["flow"] = []
            order.append(sid)
        tgt = merged[sid]
        seen_flow = {json.dumps(b, ensure_ascii=False, sort_keys=True)
                     for b in (tgt.get("flow") or [])}
        for b in (sc.get("flow") or []):
            if not isinstance(b, dict):
                continue
            key = json.dumps(b, ensure_ascii=False, sort_keys=True)
            if key in seen_flow:
                continue
            seen_flow.add(key)
            tgt["flow"].append(b)
        # 角色/光照等 scene 级字段：取第一个非空值，不覆盖已有的
        for k, v in sc.items():
            if k in ("sceneId", "flow"):
                continue
            if v in (None, "", [], {}):
                continue
            if k not in tgt or tgt.get(k) in (None, "", [], {}):
                tgt[k] = v
    return [merged[sid] for sid in order]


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

    ③圣经卡 `character-refs.mjs new` 会校验英文穿搭字段不能含中文，否则不写 asset.json，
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
