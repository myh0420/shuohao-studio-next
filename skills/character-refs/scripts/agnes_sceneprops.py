#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
⑧ 场景/道具分支出图器（agnes-image-2.5-flash）。

与角色参考图适配器不同：场景/道具不洗白底——场景保留自身环境、道具用暗色台座产品级打光。
仅复用 agnes 的 b64_json 内联落盘逻辑，不调用任何后处理。

用法：
  python agnes_sceneprops.py --art <art-seed.json> --outdir <scene-props> [--only S01] [--scene-size 1280x720] [--prop-size 1024x1024]

依赖：标准库 + AGNES_API_KEY 环境变量 + HTTPS_PROXY（本机本地代理）。
"""
import sys
import os
import json
import time
import base64
import argparse
import urllib.request
import urllib.error

API_URL = "https://apihub.agnes-ai.com/v1/images/generations"
MODEL = "agnes-image-2.5-flash"


def _post_json(url, payload):
    payload = dict(payload)
    payload["response_format"] = "b64_json"
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": "Bearer " + (os.environ.get("AGNES_API_KEY") or ""),
            "Content-Type": "application/json",
        },
        method="POST",
    )
    # urlopen 自动读取 HTTPS_PROXY/HTTP_PROXY 走本地代理
    with urllib.request.urlopen(req, timeout=180) as resp:
        return json.loads(resp.read().decode("utf-8"))


def generate(prompt, neg, size, seed, tries=4):
    if neg:
        prompt = prompt + " | Avoid: " + neg
    payload = {"model": MODEL, "prompt": prompt, "size": size, "n": 1}
    if seed:
        payload["seed"] = seed
    last = None
    for i in range(tries):
        try:
            resp = _post_json(API_URL, payload)
            items = (resp or {}).get("data") or []
            if not items or not items[0].get("b64_json"):
                raise RuntimeError("返回无 b64_json: %s" % json.dumps(resp, ensure_ascii=False)[:300])
            return base64.b64decode(items[0]["b64_json"])
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")
            last = "HTTP %s: %s" % (e.code, body[:300])
            if e.code == 429:
                wait = 15 * (i + 1)
                sys.stderr.write("  429 限流，%ds 后重试(%d/%d)\n" % (wait, i + 1, tries))
                time.sleep(wait)
                continue
            raise
    raise RuntimeError("重试耗尽: %s" % last)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--art", required=True)
    ap.add_argument("--outdir", required=True)
    ap.add_argument("--only", default=None, help="只出指定 id，如 S01 / P01")
    ap.add_argument("--scene-size", default="1280x720")
    ap.add_argument("--prop-size", default="1024x1024")
    ap.add_argument("--seed", type=int, default=None)
    args = ap.parse_args()

    if not os.environ.get("AGNES_API_KEY"):
        sys.stderr.write("AGNES_API_KEY 未设置\n")
        sys.exit(2)

    art = json.load(open(args.art, encoding="utf-8"))
    os.makedirs(args.outdir, exist_ok=True)

    def walk(group, kind, size):
        for item in art.get(group, []):
            sid = item.get("id")
            if args.only and sid != args.only:
                continue
            img = item.get("image", {})
            prompt = (img.get("prompt") or "").strip()
            if not prompt:
                sys.stderr.write("%s %s 无提示词，跳过\n" % (kind, sid))
                continue
            out = os.path.join(args.outdir, "%s.png" % sid)
            print("→ %s %s (%s) ..." % (kind, sid, item.get("name", "")), flush=True)
            png = generate(prompt, img.get("negativePrompt", "").strip(), size, args.seed)
            with open(out, "wb") as f:
                f.write(png)
            rel = os.path.relpath(out, os.path.dirname(os.path.abspath(args.art)))
            img["sheet"] = rel.replace("\\", "/")
            print("  ✓ %s -> %s (%d bytes)\n" % (sid, img["sheet"], len(png)), flush=True)

    walk("scenes", "场景", args.scene_size)
    walk("props", "道具", args.prop_size)

    json.dump(art, open(args.art, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    print("=== 场景/道具出图完成，已回填 image.sheet 到 %s ===" % args.art)


if __name__ == "__main__":
    main()
