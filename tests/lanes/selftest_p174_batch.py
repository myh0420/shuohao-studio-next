# -*- coding: utf-8 -*-
"""P174 单测：列表封面别再拉 1.33 MB 的原图。

量出来的事实：口播 226 行里 113 行有封面，合计 **7.86 MB**，中位数才 33 KB，
但 `_tests/p86|p87` 那三张各 1.3 MB，而它们在行上占的格子是 **76×43 像素**。
这一批给封面加了一条缩图路：`/api/thumb/<相对路径>?w=320`，第一次缩一次落盘，
之后直接发那份小的（约 3 KB），前端 `onerror` 再说退回原图。

这个测试盯六件事：缩图模块自己的边界（档位白名单、原图变旧要重建、开关、坏图不抛）、
路由与 handler 的防线（越权、非图、非法档位）、列表响应有没有多给 `thumb_url`、
前端是不是真优先用了它并带回落、线上缩图与复用是不是真快、真机列表 113 行是不是都拿到了。

跑法：python tests/lanes/selftest_p174_batch.py
"""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "webapp" / "lanes")):
    if _p not in sys.path:
        sys.path.insert(0, _p)
os.environ.setdefault("LANES_ROOT", str(ROOT))

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    if cond:
        PASS.append(name)
        print(f"  \u2713 {name}")
    else:
        FAIL.append(f"{name} | {detail}")
        print(f"  \u2717 {name}  {detail}")


TAG = "p174t%d" % int(time.time())
TMP = ROOT / ".tmp" / TAG
TMP.mkdir(parents=True, exist_ok=True)

print("[1] 缩图模块：档位、重建、开关、坏图")
import thumbs  # noqa: E402

print(f"  （允许的档位 {thumbs.SIZES}，默认 {thumbs.DEFAULT_W}，编码 method={thumbs.METHOD}）")
ok("档位是白名单，不是任意数字", isinstance(thumbs.SIZES, tuple) and all(isinstance(x, int) for x in thumbs.SIZES))
ok("编码方法用 2（method=4 实测 443 ms，2 只要 9 ms）", thumbs.METHOD == 2)

from PIL import Image  # noqa: E402
from _src import src_norm, src_of, src_path    # noqa: E402  P189：handlers_jobs 已拆子包；P191 拆包后读碎片拼接

src = TMP / "shot.png"
Image.new("RGB", (1200, 675), (40, 60, 90)).save(str(src))
# 加点内容，别让 webp 压到 0 字节
im = Image.open(str(src))
for x in range(0, 1200, 40):
    for y in range(0, 675, 40):
        im.putpixel((x, y), (200, 120, 30))
im.save(str(src))

ok("缩图路径带档位（同目录、名字可追）", thumbs.target_of(src, 320).name == "shot_t320.webp")
ok("没生成过就重建", thumbs._stale(src, thumbs.target_of(src, 320)) is True)
t = time.perf_counter()
p1 = thumbs.ensure(src, 320)
ms1 = (time.perf_counter() - t) * 1000
ok("ensure 生成了文件", p1 is not None and p1.is_file())
ok(f"生成比原图小得多（{src.stat().st_size} → {p1.stat().st_size} B）",
   p1.stat().st_size < src.stat().st_size / 4)
ok("宽度落在 320（等比，不拉伸）", Image.open(str(p1)).size[0] == 320,
   str(Image.open(str(p1)).size))
t = time.perf_counter()
p2 = thumbs.ensure(src, 320)
ms2 = (time.perf_counter() - t) * 1000
ok("第二次直接复用（不再编码）", p2 == p1 and ms2 < ms1, f"{ms1:.1f} → {ms2:.1f} ms")
ok("非法档位落到默认 320", thumbs.ensure(src, 99999) == thumbs.target_of(src, 320))
ok("档位字符串也认", thumbs.ensure(src, "160") is not None)

# 原图重渲（更新 mtime）→ 必须重建
time.sleep(0.05)
src.write_bytes(src.read_bytes())
os.utime(str(src), (time.time() + 5, time.time() + 5))
ok("原图比缩图新就重建（不发旧图）", thumbs._stale(src, p1) is True)
thumbs.ensure(src, 320)

bad = TMP / "broken.png"
bad.write_bytes(b"\x89PNG\r\n\x1a\n broken")
ok("坏图不抛异常，返回 None（前端回落原图）", thumbs.ensure(bad, 320) is None)
ok("不存在的图返回 None", thumbs.ensure(TMP / "nope.png", 320) is None)
os.environ["SHUOHAO_NO_THUMB"] = "1"
ok("开关一开就不缩（直接说没有）", thumbs.ensure(src, 320) is None)
del os.environ["SHUOHAO_NO_THUMB"]
ok("stat 有账可查", set(["made", "reused", "failed"]) <= set(thumbs.stat()))

print("[2] 服务端：路由与防线")
SERVER = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
HJ = (src_path("handlers_jobs.py")).read_text(encoding="utf-8")
ok("路由表里有 /api/thumb/", "'/api/thumb/', '_h_get_thumb'" in SERVER)
ok("_send_file 能接调用方给的缓存头", "def _send_file(self, path, mime=\"application/octet-stream\", cache=None)" in SERVER)
ok("默认缓存头还是 P173 的 60 秒（没被改掉）",
   'cache = "private, max-age=60, must-revalidate"' in SERVER)
ok("handler 拦穿越", '".." in rel' in HJ)
ok("handler 只让缩图片", "只缩图片" in HJ)
ok("handler 判路径归属（不是字符串前缀）", "_is_within(full, PROJECT_ROOT)" in HJ)
ok("缩图发 immutable（内容不变，一天免验证）", "max-age=86400, immutable" in HJ)
ok("缩不出来就 404 让前端回落", "缩图不可用" in HJ)

print("[3] 列表响应：三个支路都多给了 thumb_url")
HL = src_path("handlers_lanes.py").read_text(encoding="utf-8")
ok("有 _thumb_url 这个出口", "def _thumb_url(abs_path, w=320)" in HL)
ok("_thumb_url 只从 /api/output/ 派（越权的给空串）", 'u.startswith("/api/output/")' in HL)
ok("口播行带 thumb_url", '"thumb_url": _thumb_url(poster)' in HL)
ok("拆片行带 thumb_url", '"thumb_url": (_thumb_url(out_dir / "poster.jpg")' in HL)
ok("轻剪辑行带 thumb_url", '"thumb_url": _thumb_url(sheet)' in HL)
ok("thumb_url 出现 3 次（三支路各一）", HL.count('"thumb_url"') == 3, str(HL.count('"thumb_url"')))

print("[4] 前端：优先缩图，缩不出来回落原图")
JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
i = JS.find("P174：这个格子 CSS 定的是 76×43")
ok("lanes.js 里有这条改动的说明", i > 0)
seg = JS[i:i + 1400] if i > 0 else ""
ok("优先用 j.thumb_url", "j.thumb_url || j.poster_url" in seg)
ok("onerror 退回原图一次（dataset.full）", "dataset.full" in seg and "this.src=f" in seg)
ok("退回也失败就藏掉格子（不留破图标）", "visibility='hidden'" in seg)
ok("宽高属性与 CSS 一致（76×43，省一次重排）", 'width="76" height="43"' in seg)
ok("lazy 仍在（P126 那笔别被这批吃掉）", 'loading="lazy"' in seg)

print("[5] 真机：服务在跑就验线上行为")
BASE = "http://127.0.0.1:8799"
REL = "output/_tests/p86/ui_run3/frames/s0001.png"
U = BASE + "/api/thumb/" + REL + "?w=320"


def get(url):
    t = time.perf_counter()
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.status, dict(r.headers), r.read(), (time.perf_counter() - t) * 1000


try:
    st, hd, body, ms = get(U)
    ok("缩图 200", st == 200)
    ok("回的是 webp", hd.get("Content-Type") == "image/webp", str(hd.get("Content-Type")))
    ok(f"缩图真的小（{len(body)/1024:.1f} KB）", len(body) < 51200, f"{len(body)} B")
    ok("带 immutable 长缓存", "immutable" in (hd.get("Cache-Control") or ""))
    ok("带 ETag", bool(hd.get("ETag")))
    st2, hd2, body2, ms2 = get(U)
    ok(f"复用比首发快（{ms:.0f} → {ms2:.0f} ms）", ms2 < ms, f"{ms:.0f}/{ms2:.0f}")
    ok("复用是同一份字节", hd2.get("ETag") == hd.get("ETag") and body2 == body)

    for tag, url in [("穿越", BASE + "/api/thumb/../webapp/server.py"),
                     ("非图片", BASE + "/api/thumb/webapp/server.py")]:
        try:
            get(url)
            ok(f"{tag}被拦", False, "居然 200")
        except urllib.error.HTTPError as e:
            ok(f"{tag}被拦（{e.code}）", e.code in (400, 403), str(e.code))

    st, hd, body, _ = get(BASE + "/api/lanes/jobs?lane=talk")
    d = json.loads(body.decode("utf-8"))
    rows = d.get("items") or []
    has = [r for r in rows if r.get("thumb_url")]
    ok("列表还有 226 行（没把行吃坏）", len(rows) == 226, str(len(rows)))
    ok("113 行带 thumb_url", len(has) == 113, str(len(has)))
    ok("thumb_url 都指向 /api/thumb/", all(r["thumb_url"].startswith("/api/thumb/") for r in has))
    ok("带 w=320 档位", all("w=320" in r["thumb_url"] for r in has))
except Exception as e:  # noqa: BLE001
    print(f"  ! 服务没在 8799 上，跳过真机段（{type(e).__name__}）")

print()
print(f"PASS {len(PASS)} / FAIL {len(FAIL)}")
if FAIL:
    for f in FAIL:
        print("  FAIL:", f)
sys.exit(1 if FAIL else 0)
