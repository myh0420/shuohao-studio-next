"""handlers_lanes/voices.py — 音色表（名单 / 试听 / 兜底）（P191 从 handlers_lanes.py 拆出）。

来源：webapp/handlers_lanes.py 原 L4610–L4714，逐字搬运。唯一改动是把 server 侧的裸名
（jobs / jobs_lock / PROJECT_ROOT / load_config / _json_safe / publish / _jr / _detaicache）
写成 `_deps.xxx`——测试打桩只有 deps 一处落点，拆包不会出现「各持一份副本」。
`tests/_src.py` 的 src_norm() 会把 `_deps.` 前缀剥掉再比，所以按原字面写的静态断言照旧成立。

⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，读切前快照；重跑会覆盖此后新增的业务。
"""

from pathlib import Path
import json
import time
from .views import _VOICE_CN, _VOICE_FALLBACK, _VOICE_TTL


def _voices_cache_file():
    return Path(__file__).resolve().parents[2] / ".cache" / "voices.json"


# 下拉很窄，label 不能塞 voice id（会被截成"云希 · 男声（zh-…"）。原来这 4 个
# 带使用场景的说明最好用，保留；其余用"中文名/英文名 · 性别"。
_VOICE_DESC = {
    "zh-CN-YunxiNeural": "云希 · 男声（沉稳叙述）",
    "zh-CN-YunjianNeural": "云健 · 男声（低哑悬疑）",
    "zh-CN-XiaoxiaoNeural": "晓晓 · 女声（清亮）",
    "zh-CN-XiaoyiNeural": "晓伊 · 女声（年轻）",
    # P120：方言音色也常被选（东北官话讲悬疑、陕西话讲市井），下拉里得能认出中文名，
    # 否则一堆「XiaobeiNeural」看不出男女、听不出腔调。
    "zh-CN-liaoning-XiaobeiNeural": "小北 · 女声（东北官话）",
    "zh-CN-shaanxi-XiaoniNeural": "晓妮 · 女声（陕西话）",
    "zh-CN-henan-YundengNeural": "云登 · 男声（河南话）",
    "zh-CN-shandong-YunxiangNeural": "云翔 · 男声（山东话）",
    "zh-CN-sichuan-YunxiNeural": "云希 · 男声（四川话）",
    "zh-HK-HiuMaanNeural": "曉曼 · 女声（粤语）",
    "zh-HK-WanLungNeural": "雲龍 · 男声（粤语）",
    "zh-TW-HsiaoChenNeural": "曉臻 · 女声（台湾）",
    "zh-TW-YunJheNeural": "雲哲 · 男声（台湾）",
}


def _voice_label(item):
    vid = str(item.get("id") or "")
    if vid in _VOICE_DESC:
        return _VOICE_DESC[vid]
    gender = str(item.get("gender") or "")
    cn = _VOICE_CN.get(vid)
    name = cn or str(item.get("friendly") or vid)
    g = "男声" if gender == "Male" else "女声" if gender == "Female" else ""
    return ("%s · %s" % (name, g)) if (g and name) else name or vid


def _voices_live():
    """向 edge-tts 要一份中文音色表。返回 (items|None, 原因)。"""
    try:
        import asyncio
        import voice_track
        mod = voice_track._ensure_edge_tts()
        raw = asyncio.run(mod.list_voices())
    except Exception as e:
        return None, "%s: %s" % (type(e).__name__, str(e)[:140])
    items = []
    for v in raw or []:
        loc = str(v.get("Locale") or "")
        if not loc.lower().startswith("zh"):
            continue
        vid = str(v.get("ShortName") or "").strip()
        if not vid:
            continue
        it = {"id": vid, "locale": loc, "gender": str(v.get("Gender") or ""),
              "friendly": str(v.get("FriendlyName") or "").split(" Online")[0].replace("Microsoft ", ""),
              "recommended": vid in _VOICE_CN}
        it["label"] = _voice_label(it)
        items.append(it)
    items.sort(key=lambda x: (not x["recommended"], x["id"]))
    if not items:
        return None, "edge-tts 返回了列表，但里面没有中文音色"
    return items, ""


def _voices(refresh=False):
    """音色表：live → 缓存 → 内置兜底。返回一份带出处的 dict。"""
    cf = _voices_cache_file()
    doc = None
    try:
        if cf.is_file():
            doc = json.loads(cf.read_text(encoding="utf-8"))
    except Exception:
        doc = None
    now = time.time()
    if doc and not refresh and doc.get("items") and (now - float(doc.get("ts") or 0)) < _VOICE_TTL:
        n = len(doc["items"])
        return {"items": doc["items"], "source": "cache", "count": n,
                "fetched_at": doc.get("fetched_at") or "",
                "text": "音色表：%d 个中文音色（缓存于 %s）" % (n, doc.get("fetched_at") or "?")}

    items, why = _voices_live()
    if items:
        stamp = time.strftime("%Y-%m-%d %H:%M")
        try:
            cf.parent.mkdir(parents=True, exist_ok=True)
            cf.write_text(json.dumps({"ts": now, "fetched_at": stamp, "items": items},
                                     ensure_ascii=False, indent=1), encoding="utf-8")
        except Exception:
            pass                      # 缓存写不进去不影响这次返回
        return {"items": items, "source": "live", "count": len(items),
                "fetched_at": stamp,
                "text": "音色表：%d 个中文音色（刚从 edge-tts 拉取）" % len(items)}

    if doc and doc.get("items"):
        n = len(doc["items"])
        return {"items": doc["items"], "source": "cache-stale", "count": n,
                "fetched_at": doc.get("fetched_at") or "",
                "text": "音色表：%d 个（%s 的缓存，这次没拉到在线列表：%s）"
                        % (n, doc.get("fetched_at") or "?", why)}
    return {"items": _VOICE_FALLBACK, "source": "fallback",
            "count": len(_VOICE_FALLBACK), "fetched_at": "",
            "text": "音色表：只有内置 %d 个（拉不到 edge-tts：%s）"
                    % (len(_VOICE_FALLBACK), why)}


