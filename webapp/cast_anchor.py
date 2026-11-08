# -*- coding: utf-8 -*-
"""cast_anchor.py —— 角色权威设定（config/cast-intakes）的名字稳定化解析。

【要解决的问题】
LLM 每次跑给同一个人物起的名可能不同：这一次叫「死士统领」，下一次叫「死士首领」，
再下一次叫「夺念死士」。而权威设定是按文件名查找的：

    config/cast-intakes/<角色名>.json

一旦名字变了，手写的权威设定就静默失效，流水线退回「让 LLM 重新瞎编造型」，
于是服装、发型、配饰全部漂移 —— 用户视角就是「同一个角色每次长得都不一样」。

【解法：五级解析 + 命中后自动记忆】

    1 精确文件名            <name>.json
    2 显式别名表            _aliases.json  {"死士首领": "死士统领"}
    3 文件内 aliases 数组    {"aliases": ["死士首领", "夺念死士"]}
    4 characterId 绑定       {"characterId": "C05"} 与 cast.json 的 id 相同
    5 核心词相似             去掉「首领/统领/头目/队长/群/众…」等身份后缀后的核心词
                            相同，或较短者是较长者的前缀（长度 >= 2）

第 5 级只在核心词足够接近时命中，宁可漏配也不许乱配（「平安」绝不能配到「如意」）。
命中后把本次名 → 目标文件写回 _aliases.json，下次第 2 级直接命中：
既是自愈，也留下可人工审计、可手工纠正的映射表。

本模块只做「查得到、记得住」，不负责校验 intaken 内容是否合法（那是 story_bible 的活）。
"""
import json
import re
import sys
import time
import threading
import unicodedata
from pathlib import Path

# 别名表是项目级共享文件（config/cast-intakes/_aliases.json）。多个任务同时跑时
# 「读整表 -> 加一条 -> 整表覆盖写」会互相丢映射。进程内用锁串行化，跨进程用
# 文件句柄独占锁；写入走原子替换，避免别的线程读到半截 JSON。
try:
    from runlock import atomic_write_text as _atomic_write_text, ExclusiveLock as _ExclusiveLock
except Exception:
    try:
        sys.path.insert(0, str(Path(__file__).parent))
        from runlock import atomic_write_text as _atomic_write_text, ExclusiveLock as _ExclusiveLock
    except Exception:
        _atomic_write_text, _ExclusiveLock = None, None

_alias_lock = threading.RLock()
ALIAS_FILE = "_aliases.json"

# 身份后缀：这些词是「称谓」而不是「名字本体」，比对核心词时要剥掉。
# 顺序从长到短，避免「首领」先被「首」吃掉半截。
_ROLE_SUFFIXES = (
    "众弟子", "弟子群", "长老团", "亲传弟子", "内门弟子", "外门弟子",
    "首领", "统领", "头目", "队长", "组长", "军师", "管家", "掌柜",
    "大人", "前辈", "师父", "师尊", "师兄", "师姐", "师弟", "师妹",
    "众人", "群像", "群众", "弟子", "门人", "帮众", "族人", "兵卒",
    "死士",  # 「夺念死士」的核心是「夺念」，剥掉后仍能与「死士首领」的「死士」区分开
)

# 姓名/称谓里可以忽略的修饰词（比对核心词前先剥）
_DECOR = ("夺念", "亲传", "内门", "外门", "首席", "大", "老", "小")


def _norm(s):
    """归一化：全角转半角、去空白与标点、转小写。"""
    if not isinstance(s, str):
        return ""
    s = unicodedata.normalize("NFKC", s)
    s = re.sub(r"[\s\u3000·・\.\-_/\\|（）()\[\]【】「」『』:：,，、;；!！?？'\"“”‘’]+", "", s)
    return s.lower()


def _core(s):
    """取核心词：剥掉身份后缀。剥完不足 2 字就退回归一化全名（防止「死士」这类词被剥成空）。"""
    n = _norm(s)
    for suf in _ROLE_SUFFIXES:
        if n.endswith(suf) and len(n) - len(suf) >= 2:
            return n[: -len(suf)]
    return n


# 群体标记词：出现在名字任意位置即可（「宗门众弟子」「黑衣人群」「守城士兵」）
_GROUP_WORDS = r"(众|群|们|队伍|族人|门人|兵卒|士兵|百姓|喽啰)"


def looks_group(name):
    """粗判群体角色（供 cast_anchor 之外的调用方复用，保持判定口径一致）。

    只认明显指向「一群人」的词，不做语义推断：宁可把群体当单人画（只是画面少几个人），
    也不能把单人误判成群体（那样十视图会被跳过，人物一致性彻底失守）。
    """
    n = _norm(name)
    if len(n) < 2:
        return False
    return bool(re.search(_GROUP_WORDS, n))


# 兼容内部旧调用名
_looks_group = looks_group


def load_aliases(spec_dir):
    """读取别名表；损坏或非 dict 时返回空表（绝不因别名表坏了阻断出图）。"""
    f = Path(spec_dir) / ALIAS_FILE
    if not f.exists():
        return {}
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        if isinstance(d, dict):
            return {str(k): str(v) for k, v in d.items() if isinstance(v, str)}
    except Exception:
        pass
    return {}


def save_aliases(spec_dir, aliases):
    with _alias_lock:
        try:
            f = Path(spec_dir) / ALIAS_FILE
            f.parent.mkdir(parents=True, exist_ok=True)
            text = json.dumps(aliases, ensure_ascii=False, indent=1, sort_keys=True)
            if _atomic_write_text is not None:
                _atomic_write_text(f, text)
            else:
                f.write_text(text, encoding="utf-8")
            return True
        except Exception:
            return False


def remember(spec_dir, char_name, target_name):
    """记住「本次角色名 → 权威设定文件名」。只增不改，避免覆盖人工维护的映射。

    read-modify-write 全程加锁：两个任务同时给不同角色记别名时，旧实现会让
    后写者整表覆盖、丢掉先写者那条映射（下次解析又得重新猜，造型可能漂移）。
    """
    key = str(char_name or "").strip()
    if not key or not target_name or key == target_name:
        return False
    lk = None
    if _ExclusiveLock is not None:
        lk = _ExclusiveLock(Path(spec_dir) / ".aliases.lock")
        # 同一进程里 N 个任务线程会依次抢同一把文件锁；非阻塞一次拿不到就直接
        # return False 会静默丢掉别名（实测 30 线程只留下 1 条）。短暂排队等待，
        # 最多 2 秒；超时仍写不进去就放弃，下一轮解析会自愈，不拖住流水线。
        for _ in range(40):
            if lk.acquire():
                break
            time.sleep(0.05)
        else:
            return False
    try:
        with _alias_lock:
            aliases = load_aliases(spec_dir)
            if aliases.get(key) == target_name:
                return False
            aliases[key] = target_name
            return save_aliases(spec_dir, aliases)
    finally:
        if lk is not None:
            lk.release()


def _iter_specs(spec_dir):
    """遍历权威设定文件（跳过 _ 开头的元文件，如 _aliases.json / _README.md）。"""
    d = Path(spec_dir)
    if not d.is_dir():
        return
    for f in sorted(d.glob("*.json")):
        if f.name.startswith("_"):
            continue
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        # 只认「看起来像角色卡」的文件，避免误读别的配置
        if not any(k in data for k in ("identity", "outfit", "outfits", "layers")):
            continue
        yield f, data


def _file_core(f):
    return _core(f.stem)


def resolve(spec_dir, char_name, char_id=None):
    """解析角色对应的权威设定文件。

    返回 (path, data, reason)：
      path   Path 或 None
      data   解析出的 dict（便于调用方免二次读盘）
      reason 中文说明，用于步骤日志（命中的是哪一级）
    """
    spec_dir = Path(spec_dir)
    name = str(char_name or "").strip()
    if not name or not spec_dir.is_dir():
        return None, None, ""

    # ── 1 精确文件名 ───────────────────────────────
    exact = spec_dir / f"{name}.json"
    if exact.exists():
        try:
            data = json.loads(exact.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return exact, data, "精确命中"
        except Exception:
            pass

    specs = list(_iter_specs(spec_dir))
    if not specs:
        return None, None, ""

    nname = _norm(name)

    # ── 2 显式别名表 ───────────────────────────────
    aliases = load_aliases(spec_dir)
    for alias_key, target in aliases.items():
        if _norm(alias_key) != nname:
            continue
        cand = spec_dir / target
        if cand.suffix != ".json":
            cand = spec_dir / f"{target}.json"
        for f, data in specs:
            if f.name == cand.name:
                return f, data, f"别名表命中（{alias_key} → {f.stem}）"

    # ── 3 文件内 aliases 数组 ──────────────────────
    for f, data in specs:
        al = data.get("aliases") or []
        if isinstance(al, str):
            al = [al]
        if any(_norm(a) == nname for a in al if isinstance(a, str)):
            return f, data, f"文件内别名命中（{f.stem}.aliases）"

    # ── 4 characterId 绑定 ────────────────────────
    cid = str(char_id or "").strip()
    if cid:
        for f, data in specs:
            if str(data.get("characterId") or "").strip() == cid:
                return f, data, f"角色ID命中（{f.stem}.characterId={cid}）"

    # ── 5 核心词相似 ──────────────────────────────
    ncore = _core(name)
    best = None
    for f, data in specs:
        fcore = _file_core(f)
        if not fcore or not ncore:
            continue
        score = 0.0
        if ncore == fcore:
            score = 1.0
        elif len(ncore) >= 2 and len(fcore) >= 2:
            short, long_ = (ncore, fcore) if len(ncore) <= len(fcore) else (fcore, ncore)
            if long_.startswith(short):
                # 「死士」是「死士首领」的核心前缀 → 0.75；越短越不可靠
                score = 0.6 + 0.15 * min(len(short), 4)
        if score >= 0.7 and (best is None or score > best[0]):
            best = (score, f, data)
    if best:
        return best[1], best[2], f"核心词匹配（{name} ≈ {best[1].stem}）"

    return None, None, ""


def resolve_and_remember(spec_dir, char_name, char_id=None):
    """解析并记住映射（命中非精确级时写回 _aliases.json）。"""
    path, data, reason = resolve(spec_dir, char_name, char_id)
    if path is not None and "精确命中" not in reason:
        remember(spec_dir, char_name, path.stem)
    return path, data, reason


# ---------------------------------------------------------------- 自测
if __name__ == "__main__":
    import tempfile

    # 自测夹具也重定向到仓库内 .tmp（E 盘），避免写 C 盘 AppData/Local/Temp
    _tmpd = Path(__file__).resolve().parent.parent / ".tmp"
    _tmpd.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="castanchor_", dir=str(_tmpd)))
    (tmp / "死士统领.json").write_text(
        json.dumps({"identity": {"en": "x"}, "aliases": ["夺念死士"], "characterId": "C05"},
                   ensure_ascii=False), encoding="utf-8")
    (tmp / "沈砚.json").write_text(
        json.dumps({"identity": {"en": "y"}, "characterId": "C01"}, ensure_ascii=False),
        encoding="utf-8")
    (tmp / "如意.json").write_text(
        json.dumps({"identity": {"en": "z"}}, ensure_ascii=False), encoding="utf-8")

    cases = [
        ("死士统领", None, True),   # 1 精确
        ("死士首领", None, True),   # 5 核心词（死士 == 死士）
        ("夺念死士", None, True),   # 3 文件内别名
        ("黑衣刺客", "C05", True),  # 4 characterId
        ("某甲", "C01", True),      # 4 characterId
        ("如意", None, True),       # 1 精确
        ("平安", None, False),      # 绝不该命中任何人
        ("路人乙", None, False),    # 不该命中
    ]
    bad = 0
    for nm, cid, want in cases:
        p, _d, why = resolve_and_remember(tmp, nm, cid)
        got = p is not None
        flag = "OK " if got == want else "FAIL"
        if got != want:
            bad += 1
        print(f"{flag} {nm}(id={cid}) -> {p.stem if p else None} | {why}")
    print("\n别名表:", json.loads((tmp / ALIAS_FILE).read_text(encoding="utf-8")))
    print("群体判定:", looks_group("宗门众弟子"), _looks_group("平安"), _looks_group("死士首领"))
    print("SELF_TEST", "PASS" if bad == 0 else f"FAIL({bad})")
