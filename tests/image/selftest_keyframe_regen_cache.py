# -*- coding: utf-8 -*-
"""
自测：关键帧「重出」绕过网关响应缓存（single-asset regen cache bypass）。

根因回归：本地图片网关按 (model+prompt+temperature+...) 做响应缓存，命中即短路、
不转发上游 → 重出时 prompt 不变 → 永远命中旧图（网关监控无调用、图片不换）。

抓点：网关缓存 key 纳入 temperature，但组装上游 fwd 时不透传 temperature。
修复：--force 时 agnes_keyframes.py 设 SHUOHAO_IMG_CACHE_SALT，provider_gen 的
MediaGatewayImageProvider 读它映射成变化的 temperature → 强制 miss，出图语义不变。

纯本地、不调模型、不花额度。
"""
import os
import sys
import json
import hashlib
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
sys.path.insert(0, str(ROOT / "scripts"))

OK = 0
FAIL = 0


def check(name, cond, detail=""):
    global OK, FAIL
    if cond:
        OK += 1
        print("  ✓ %s" % name)
    else:
        FAIL += 1
        print("  ✗ %s %s" % (name, ("— " + str(detail)) if detail else ""))


import provider_gen as pg
from _src import src_of  # noqa: E402  P188 拆包后按碎片清单拼源码

# ── 1. helper：无 salt 零副作用 ──────────────────────────────────
os.environ.pop("SHUOHAO_IMG_CACHE_SALT", None)
check("无 salt 时返回 None（正常出图不吃扰动）", pg._gw_cache_buster_temperature() is None)

# ── 2. helper：不同 salt → 不同且合法的 temperature ──────────────
vals = {}
for s in ["1000-abc", "1001-def", "regen-1", "regen-2", "regen-3"]:
    os.environ["SHUOHAO_IMG_CACHE_SALT"] = s
    v = pg._gw_cache_buster_temperature()
    vals[s] = v
check("salt 映射出 (0,1) 内的合法 temperature",
      all(v is not None and 0 < v < 1 for v in vals.values()), vals)
check("不同 salt → 不同 temperature", len(set(vals.values())) == len(vals), vals)

# ── 3. 同一 salt 稳定（可复现，便于排查）──────────────────────────
os.environ["SHUOHAO_IMG_CACHE_SALT"] = "stable-salt"
a = pg._gw_cache_buster_temperature()
os.environ["SHUOHAO_IMG_CACHE_SALT"] = "stable-salt"
b = pg._gw_cache_buster_temperature()
check("同一 salt 映射稳定", a == b, (a, b))

# ── 4. 网关缓存 key 契约：temperature 进 key ─────────────────────
def gw_key(payload):
    salient = {
        "model": payload.get("model", ""),
        "messages": payload.get("prompt", ""),
        "max_tokens": None, "top_p": None,
        "n": payload.get("n"), "size": payload.get("size"),
        "temperature": payload.get("temperature"),
    }
    blob = json.dumps(salient, ensure_ascii=False, sort_keys=True, default=str)
    return "image:" + hashlib.sha256(blob.encode()).hexdigest()[:24]

base = {"model": "agnes-image-2.5-flash", "prompt": "完全相同的 prompt",
        "n": 1, "size": "1280x720"}
k_no = gw_key(base)
k_salts = set()
for v in vals.values():
    p = dict(base)
    p["temperature"] = v
    k_salts.add(gw_key(p))
check("相同 prompt 无扰动 → 同一缓存 key（命中旧图的根因）", k_no == gw_key(dict(base)))
check("加 salt 后 → 不同缓存 key（强制 miss）",
      k_no not in k_salts and len(k_salts) == len(vals), len(k_salts))

# ── 5. 契约：网关 fwd 不透传 temperature（出图语义零污染）────────
gw_src = ROOT.parent / "Enhanced Gateways" / "image" / "image-gateway.py"
if gw_src.exists():
    src = gw_src.read_text(encoding="utf-8", errors="replace")
    # 定位 openai 分支 fwd 构造段（572 行附近）原文
    seg = src[src.find("fwd = {\n                \"model\""):]
    seg = seg[:seg.find("if _aid:")] if "if _aid:" in seg else seg[:2000]
    check("网关上游 fwd 不含 temperature（扰动不会传给 agnes）",
          '"temperature"' not in seg and "'temperature'" not in seg)
    check("网关缓存 make_key 纳入 temperature",
          '"temperature": payload.get("temperature")' in
          (ROOT.parent / "Enhanced Gateways" / "core" / "cache.py").read_text(encoding="utf-8", errors="replace"))
else:
    print("  · 网关源码不在本机，跳过 fwd/key 静态断言（helper 逻辑已验证）")

# ── 6. 源码接线断言：provider 用 helper、agnes --force 设 salt ────
pg_src = src_of("scripts/provider_gen.py")
check("MediaGatewayImageProvider 调用 _gateway_payload 注入扰动",
      "self._gateway_payload(full, neg, size)" in pg_src)
ak_src = (ROOT / "skills" / "character-refs" / "scripts" / "agnes_keyframes.py").read_text(encoding="utf-8")
check("--force 时设置 SHUOHAO_IMG_CACHE_SALT",
      "if args.force:" in ak_src and 'os.environ["SHUOHAO_IMG_CACHE_SALT"]' in ak_src)

os.environ.pop("SHUOHAO_IMG_CACHE_SALT", None)
print("\n结果：%d 通过 / %d 失败" % (OK, FAIL))
sys.exit(1 if FAIL else 0)
