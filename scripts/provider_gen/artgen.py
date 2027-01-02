#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P188 从 provider_gen.py 拆出的art.json 出图：遍历场景/道具、写回 image.sheetImage

拆出原因：provider_gen.py 到 2678 行、94 个顶层符号、69 个函数，最大函数 main 313 行；
出图/出视频八种 provider、异步回调、key 池、错误分类、ComfyUI 工作流全挤在一个文件里，
加一个 provider 就要在 2600 行里找落点。按函数级依赖图切成 11 块（组级 DAG 无环，
ORDER：state → asyncflow → errors → keypool → httpc → imageprov → comfy → videoprov
→ factory → artgen → cli），本文件是 artgen 块。函数体与原文件逐字一致，只是搬了位置。

依赖 `asyncflow`。对外统一由 provider_gen/__init__.py 门面 re-export，`import provider_gen` 一行不用改。

打桩纪律（P188，同 P187）：本包的可变全局（_DEADLINE / _ASYNC_CFG / _ASYNC_ASSET / _P10_BASES）
与 time 只在 state.py 里有一份，子模块一律 `from . import state as _st` 后写 `_st._DEADLINE`；
`_http` 只在 httpc.py 里有一份，子模块一律 `from . import httpc as _httpm` 后写 `_httpm._http(...)`。
不要在子模块里各自 import 它们 —— 否则拆包后同一个名字会有好几份副本，测试打一处只改到一份。
"""

import sys
import os
import json
import copy
import re
import base64
import hashlib
import random
import threading
import argparse
import urllib.request
import urllib.error
import urllib.parse
from pathlib import Path
from keypool_ledger import (FailureLedger, classify_http, key_from_headers,
                            is_placeholder)
from model_manifest import (auth_header as _mf_auth_header, manifest_for as _mf_manifest_for,
                            cap_refs as _mf_cap_refs, put_refs as _mf_put_refs,
                            resolve_engine_family as _mf_resolve_engine)


from . import state as _st  # noqa: F401  P188 全局面：可变全局与 time 只此一份
from .asyncflow import (  # noqa: F401  P188 拆分后按依赖图引用
    AsyncSubmitted,
    _async_record_submitted,
    async_asset,
)

# ── 图片：art.json 场景/道具出图（移植自 agnes_sceneprops 的遍历逻辑）──
def _is_image_path(v):
    """旧版把出图路径写进 image.sheet，这里识别出来好迁移到 image.sheetImage。"""
    import re
    return bool(re.search(r"\.(png|jpe?g|webp|gif|bmp)(\?.*)?$", str(v or "").strip(), re.I))


def gen_images_from_art(gen_func, art_file, outdir, scene_size="1280x720", prop_size="1024x1024",
                        only_ids=None):
    """gen_func(prompt, neg, size) -> bytes（内部已含故障转移：主模型失败自动切下一个）。

    早期版本这里直接吃一个 provider；改为吃生成函数，便于在调用方做多模型故障转移。
    only_ids：非空时只出这些 id（补图用），避免把已成功的图整批重出、白烧配额。

    异步兜底（2026-11-24）：gen_func 可能抛 AsyncSubmitted（网关 202 已受理）。
    这类条目**不算失败**：落一条 `.img-async/<task_id>.json` 后继续下一张，
    等网关回调把 png 写到 scene-props/ 即可。同步/异步混跑时本轮会把
    能同步出完的全部出完，剩下的交给回调——不再因为「最慢的一张」整批卡死。
    """
    art = json.load(open(art_file, encoding="utf-8"))
    os.makedirs(outdir, exist_ok=True)
    failed = []       # [(kind, sid, 原因)]
    succeeded = []
    submitted = []    # [(kind, sid, task_id)]
    consecutive_fail = 0
    aborted = False
    _only = set(str(x).strip() for x in (only_ids or []) if str(x).strip())

    # 进度行协议：父进程（pipeline.run_checked）只扫 stdout 的 `[done/total]`，
    # 逐张回报才能让前端进度条/ETA 动起来。此前 ④b 只在步骤表里挂一行「运行中」，
    # 一张图几十秒，界面看着像卡死（2026-12-16 报障）。stderr 的「使用模型[1/3]」
    # 不进进度解析，不会把计数搅乱。
    _total_img = 0
    for _g in ("scenes", "props"):
        for _it in art.get(_g) or []:
            if _only and _it.get("id") not in _only:
                continue
            if (((_it.get("image") or {}).get("prompt")) or "").strip():
                _total_img += 1
    _done_img = 0
    if _total_img:
        print("[0/%d] 待出图 %d 张" % (_total_img, _total_img), flush=True)

    def _tick(kind, sid, state):
        nonlocal _done_img
        _done_img += 1
        print("[%d/%d] %s %s %s" % (_done_img, _total_img, kind, sid, state), flush=True)

    def walk(group, kind, size):
        nonlocal consecutive_fail, aborted
        for item in art.get(group, []):
            if aborted:
                break
            sid = item.get("id")
            if _only and sid not in _only:
                continue
            img = item.get("image", {})
            prompt = (img.get("prompt") or "").strip()
            if not prompt:
                sys.stderr.write("%s %s 无提示词，跳过\n" % (kind, sid))
                continue
            out = os.path.join(outdir, "%s.png" % sid)
            print("→ %s %s (%s) ..." % (kind, sid, item.get("name", "")), flush=True)
            async_asset(sid, kind, os.path.abspath(out))
            try:
                png = gen_func(prompt, img.get("negativePrompt", "").strip(), size)
                with open(out, "wb") as f:
                    f.write(png)
                rel = os.path.relpath(out, os.path.dirname(os.path.abspath(art_file)))
                # image.sheet 是「设定图版面指令」（英文提示词），不是图片路径。
                # 旧版把出图结果路径直接写进去，把提示词整段覆盖 → novel-art 的
                # 「道具白底可抠」「尺度短语写进提示词」两道门必定挂，报告里
                # 「设定图提示词」也变成一行 ../scene-props/P01.png。
                # 图片路径单独放 image.sheetImage，两个语义互不侵占。
                if _is_image_path(img.get("sheet")):
                    img.setdefault("sheetImage", img["sheet"])
                    img["sheet"] = ""
                img["sheetImage"] = rel.replace("\\", "/")
                succeeded.append(sid)
                consecutive_fail = 0     # 中途成功 → 说明只是偶发抖动，继续出完
                print("  ✓ %s -> %s (%d bytes)\n" % (sid, img["sheetImage"], len(png)), flush=True)
                _tick(kind, sid, "完成")
            except AsyncSubmitted as a:
                # 已受理，不是失败：不写 png、不计连续失败、继续下一张
                submitted.append((kind, sid, a.task_id))
                _async_record_submitted(a)
                consecutive_fail = 0
                print("  ⏳ %s 已提交异步生成（task_id=%s, eta=%ss），继续下一张\n"
                      % (sid, a.task_id, a.eta), flush=True)
                _tick(kind, sid, "已提交异步")
            except Exception as e:
                # 单张失败不中断整批：以前 S01 一挂，后面 9 张一张都不试（全或无）。
                failed.append((kind, sid, str(e)[:200]))
                consecutive_fail += 1
                sys.stderr.write("  ✗ %s %s 失败：%s\n" % (kind, sid, str(e)[:200]))
                print("  ✗ %s 失败，继续下一张\n" % sid, flush=True)
                _tick(kind, sid, "失败")
                if consecutive_fail >= 2:
                    # 整条 fallback 链都挂（429/401/400 全灭）时别再空转 10×3 次请求。
                    aborted = True
                    sys.stderr.write("  连续 %d 张全链失败，判定出图服务整体不可用，提前止损\n"
                                     % consecutive_fail)

    walk("scenes", "场景", scene_size)
    walk("props", "道具", prop_size)
    async_asset("", "", "")
    # 部分成功也要回填 image.sheetImage，别让已出的图白费（image.sheet 保持英文版面指令）
    json.dump(art, open(art_file, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("=== 出图结束：成功 %d 张，异步排队 %d 张，失败 %d 张，已回填 image.sheetImage 到 %s ===\n"
          % (len(succeeded), len(submitted), len(failed), art_file), flush=True)
    if submitted:
        print("异步任务清单：%s\n" % "；".join("%s/%s:%s" % (k, s, t) for k, s, t in submitted),
              flush=True)
    if failed:
        sys.stderr.write("出图失败清单：%s\n" % "；".join("%s/%s: %s" % f for f in failed))
        if not succeeded and not submitted:
            raise RuntimeError("全部 %d 张出图失败：%s" % (len(failed), failed[0][2]))
