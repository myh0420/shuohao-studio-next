#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""任务列表小说名（novel_title）回归自测。

背景（2026-11-27）：任务卡片只显示 job id + run 目录名（run-<时间戳>-<随机串>），
多个任务挤在列表里分不清哪条是哪本小说。outline.json 的 source 字段就是书名
（如「平安如意渡仙途」），后端 /api/jobs 读它下发给前端卡片显示。

本自测：
  1. novel_title_from_output 纯函数：真实 run / 空 / 不存在 / 缺 source / 越界路径
  2. 缓存按 (mtime_ns, size) 失效
  3. 源码形状锁：/api/jobs 把 novel_title 加进 item，前端卡片与签名都用到它
不重启服务、不调真实 API。
"""
import sys
import json
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))

import server  # noqa: E402
from _src import src_norm, src_of, src_path    # noqa: E402  P189：handlers_jobs 已拆子包；P191 拆包后读碎片拼接

FAILED = []
PASS = 0


def ok(cond, msg):
    global PASS
    if cond:
        PASS += 1
        print("  ✓ " + msg)
    else:
        FAILED.append(msg)
        print("  ✗ " + msg)


print("\n[1] novel_title_from_output —— 真实 run / 边界")
f = server.novel_title_from_output
ok(f("") == "", "空 rel 返回空串")
ok(f("output/does-not-exist-xyz") == "", "不存在的 run 返回空串")

# 原项目里那条样例 run 的 outline source = 平安如意渡仙途。
# 但 output/ 不在版本控制里（复制项目时也排除了），样例目录可能根本不存在——
# 存在才验，不存在就跳过：不能因为缺素材把测试判成红。
real = "output/run-1795765467-3177050e"
if (ROOT / real / "outline" / "outline.json").is_file():
    got = f(real)
    ok(got == "平安如意渡仙途", "真实 run 读到 source 小说名（实际 %r）" % got)
else:
    print("  – 跳过：样例 run %s 不在本机（output/ 未随项目复制）" % real)

# 临时造一个缺 source 的 outline.json（在 PROJECT_ROOT 内才不被 _is_within 拒）
with tempfile.TemporaryDirectory(dir=str(ROOT / "output")) as td:
    rel = str(Path(td).relative_to(ROOT)).replace("\\", "/")
    (Path(td) / "outline").mkdir()
    p = Path(td) / "outline" / "outline.json"
    p.write_text(json.dumps({"episodes": []}, ensure_ascii=False), encoding="utf-8")
    ok(f(rel) == "", "outline 缺 source 返回空串")

    # 缓存失效：改写文件（mtime/size 变）后应重读到新值
    p.write_text(json.dumps({"source": "新书名"}, ensure_ascii=False), encoding="utf-8")
    ok(f(rel) == "新书名", "outline 改写后缓存按 mtime/size 失效并重读")

    # 超长截断
    p.write_text(json.dumps({"source": "书" * 100}, ensure_ascii=False), encoding="utf-8")
    ok(len(f(rel, limit=12)) == 12, "超长书名按 limit 截断")

# 越界路径（PROJECT_ROOT 之外）不许读
ok(f("../outside") == "", "越界路径返回空串（_is_within 拦）")

print("\n[2] 源码形状锁：后端下发 + 前端渲染 + 签名")
src_h = (src_path("handlers_jobs.py")).read_text(encoding="utf-8")
ok('novel_title_from_output' in src_h, "handlers_jobs.py import 了纯函数")
# P75：下发改走 3 秒 TTL 缓存（列表是轮询接口，名字取自稿子、run 结束就不再变），
# 但纯函数仍是唯一的读稿实现 —— 两条一起锁，避免"改了缓存把读稿实现也搬走"。
ok('item["novel_title"] = _ti' in src_h and "_facts_for(" in src_h,
   "/api/jobs 把 novel_title 下发到 item（P77：经 _facts_for 取值）")
ok('_cache_put(_TITLE_CACHE, rel, novel_title_from_output(rel)' in src_h,
   "P75：下发走缓存，读稿仍用纯函数")

src_c = (WEBAPP / "static" / "core.js").read_text(encoding="utf-8")
ok("j.novel_title" in src_c, "core.js 卡片渲染用到 novel_title")
ok("job-novel" in src_c, "小说名有独立样式类")
sig = src_c[src_c.index("function jobsListSignature"):src_c.index("function jobsListSignature") + 500]
ok("j.novel_title" in sig, "签名纳入 novel_title（从无到有会重绘）")

src_css = (WEBAPP / "static" / "app.css").read_text(encoding="utf-8")
ok(".job-novel" in src_css and ".job-id" in src_css, "CSS 有小说名/任务 id 样式")

print("\n" + "=" * 64)
if FAILED:
    print("任务列表小说名自测：%d 通过 / %d 失败" % (PASS, len(FAILED)))
    for x in FAILED:
        print("  ✗ " + x)
    sys.exit(1)
print("任务列表小说名自测：%d 通过 / 0 失败" % PASS)
