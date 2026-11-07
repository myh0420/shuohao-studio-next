#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
修复角色定妆图跨视图脸/发型不一致（agnes-image-2.5-flash，img2img 锁锚点）。

问题根因：character-refs 的 agnes 适配器出图时只发 prompt/size/n，从不发 extra_body.image，
于是每个视图（front-full / face-front / side-full / back-full）都只是按文字描述重新想象脸，
导致同一角色的脸/发型在视图间漂移。

本脚本：把 face-front / side-full / back-full 以 front-full（锚点，tier-1）作为参考图重新 img2img 出图，
强制脸/发型/服装与锚点一致。覆盖原 png（文件名不变，asset.json 的引用自动生效），
并同步更新该版本条目的 sha256 / createdAt。

仅处理指定的角色（默认 3 个）。
"""
import os
import sys
import json
import base64
import time
import hashlib
import urllib.request
import urllib.error
from datetime import datetime, timezone
from PIL import Image

API_URL = "https://apihub.agnes-ai.com/v1/images/generations"
MODEL = "agnes-image-2.5-flash"

# 角色参考图目录：不硬编码本机路径，按项目用环境变量 CHAR_REFS_DIR 指定；
# 未设置时回落到相对路径 character-refs（从运行目录解析）。
REFS = os.environ.get("CHAR_REFS_DIR", "character-refs")
# 处理用户标记的 3 个角色 + 平安（关建帧平安特写暴露 face-front 漂移，须同步锁定）
CHARS = ["执法长老", "夺念死士", "青阳宗弟子群", "平安"]
# 要重出的视图（不含 front-full，front-full 是锚点不重出）
VIEWS = {
    "face-front": "864x1080",   # 4:5
    "side-full": "832x1248",    # 2:3
    "back-full": "832x1248",    # 2:3
}


def _post(payload, tries=8):
    body = dict(payload)
    body["response_format"] = "b64_json"
    data = json.dumps(body).encode("utf-8")
    last = None
    for i in range(tries):
        req = urllib.request.Request(
            API_URL, data=data,
            headers={
                "Authorization": "Bearer " + (os.environ.get("AGNES_API_KEY") or ""),
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=240) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            txt = e.read().decode("utf-8", "replace")
            last = "HTTP %s: %s" % (e.code, txt[:300])
            if e.code in (429, 503, 500):
                w = min(30 * (i + 1), 150)
                sys.stderr.write("  %s 限流/排队，%ds 后重试(%d/%d)\n" % (e.code, w, i + 1, tries))
                time.sleep(w)
                continue
            raise RuntimeError(last)
        except Exception as e:  # 网络抖动
            last = str(e)
            time.sleep(8 * (i + 1))
    raise RuntimeError("重试耗尽: %s" % last)


def b64_file(p):
    with open(p, "rb") as f:
        return base64.b64encode(f.read()).decode()


def _fit_exact_ratio(png, tw, th):
    try:
        tw, th = int(tw), int(th)
        im = Image.open(png).convert("RGB")
        w, h = im.size
        tr = tw / th
        cr = w / h
        if abs(cr - tr) <= 0.01:
            if (w, h) != (tw, th):
                im = im.resize((tw, th), Image.LANCZOS)
                im.save(png)
            return
        if cr > tr:
            nw = int(round(h * tr))
            x = (w - nw) // 2
            im = im.crop((x, 0, x + nw, h))
        else:
            nh = int(round(w / tr))
            y = (h - nh) // 2
            im = im.crop((0, y, w, y + nh))
        im = im.resize((tw, th), Image.LANCZOS)
        im.save(png)
    except Exception as e:
        sys.stderr.write("比例修正失败（保留原图）: %s\n" % e)


def _whiten(png, fill=0.94, thr_min=198, thr_neutral=20, tol=30, scale=2):
    try:
        from PIL import ImageFilter, ImageOps
        from collections import deque
    except Exception as e:
        sys.stderr.write("Pillow 不可用，跳过白底: %s\n" % e)
        return
    im = Image.open(png)
    if im.mode != "RGB":
        im2 = im.convert("RGBA")
        bg = Image.new("RGBA", im2.size, (255, 255, 255, 255))
        im = Image.alpha_composite(bg, im2).convert("RGB")
    else:
        im = im.convert("RGB")
    w, h = im.size
    sw, sh = max(1, int(w / scale)), max(1, int(h / scale))
    small = im.resize((sw, sh), Image.BILINEAR)
    sp = small.load()

    def is_bg(c):
        r, g, b = c
        mn = min(r, g, b)
        mx = max(r, g, b)
        return mn >= thr_min and (mx - mn) <= thr_neutral

    vis = bytearray(sw * sh)
    dq = deque()
    for x in range(sw):
        for y in (0, sh - 1):
            if is_bg(sp[x, y]) and not vis[y * sw + x]:
                vis[y * sw + x] = 1
                dq.append((x, y))
    for y in range(sh):
        for x in (0, sw - 1):
            if is_bg(sp[x, y]) and not vis[y * sw + x]:
                vis[y * sw + x] = 1
                dq.append((x, y))
    while dq:
        x, y = dq.popleft()
        c0 = sp[x, y]
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = x + dx, y + dy
            if 0 <= nx < sw and 0 <= ny < sh and not vis[ny * sw + nx]:
                c1 = sp[nx, ny]
                if is_bg(c1) and max(abs(c1[0] - c0[0]), abs(c1[1] - c0[1]), abs(c1[2] - c0[2])) <= tol:
                    vis[ny * sw + nx] = 1
                    dq.append((nx, ny))
    mask = Image.new("L", (sw, sh), 255)
    mp = mask.load()
    for y in range(sh):
        row = y * sw
        for x in range(sw):
            if vis[row + x]:
                mp[x, y] = 0
    mask = mask.resize((w, h), Image.BILINEAR).filter(ImageFilter.GaussianBlur(radius=max(1, w // 360)))
    comp = Image.composite(im, Image.new("RGB", (w, h), (255, 255, 255)), mask)
    inset = ImageOps.contain(comp, (int(w * fill), int(h * fill)), Image.LANCZOS)
    canvas = Image.new("RGB", (w, h), (255, 255, 255))
    canvas.paste(inset, ((w - inset.width) // 2, (h - inset.height) // 2))
    canvas.save(png)
    sys.stderr.write("白底处理完成 %dx%d\n" % (w, h))


def sha256_file(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    if not os.environ.get("AGNES_API_KEY"):
        sys.stderr.write("AGNES_API_KEY 未设置\n")
        sys.exit(2)
    total = len(CHARS) * len(VIEWS)
    done = 0
    fail = 0
    for name in CHARS:
        ap = os.path.join(REFS, name, "asset.json")
        if not os.path.exists(ap):
            sys.stderr.write("跳过 %s（无 asset.json）\n" % name)
            continue
        a = json.load(open(ap, encoding="utf-8"))
        outf = a["outfits"]["default"]["views"]
        ff_rel = outf["front-full"]["versions"][0]["file"]  # "default/front-full.v1.png"
        ff_path = os.path.join(REFS, name, ff_rel)
        if not os.path.exists(ff_path):
            sys.stderr.write("%s 缺少锚点 %s，跳过\n" % (name, ff_path))
            continue
        ff_b64 = b64_file(ff_path)
        for view, size in VIEWS.items():
            if view not in outf:
                sys.stderr.write("%s 无视图 %s\n" % (name, view))
                continue
            v = outf[view]["versions"][0]
            prompt = v.get("prompt", "")
            neg = v.get("negative", "")
            out_rel = v["file"]  # "default/face-front.v1.png"
            out_path = os.path.join(REFS, name, out_rel)
            # 断点续跑：若本视图 png 已比锚点(front-full)更晚生成，说明上轮已修复，跳过
            try:
                if os.path.exists(out_path) and os.path.getmtime(out_path) > os.path.getmtime(ff_path) + 120:
                    sys.stderr.write("  已修复(跳过): %s/%s\n" % (name, view)); done += 1; continue
            except Exception:
                pass
            payload = {
                "model": MODEL,
                "prompt": prompt + (" | Avoid: " + neg if neg else ""),
                "size": size,
                "n": 1,
                "extra_body": {"image": [ff_b64]},
            }
            print("→ %s/%s  (ref=%s)" % (name, view, os.path.basename(ff_rel)), flush=True)
            t0 = time.time()
            try:
                resp = _post(payload)
                items = (resp or {}).get("data") or []
                b64 = items[0].get("b64_json") if items else None
                if not b64:
                    raise RuntimeError("无 b64_json: %s" % json.dumps(resp, ensure_ascii=False)[:300])
                with open(out_path, "wb") as f:
                    f.write(base64.b64decode(b64))
                tw, th = size.split("x")
                _fit_exact_ratio(out_path, int(tw), int(th))
                _whiten(out_path)
                v["sha256"] = sha256_file(out_path)
                v["createdAt"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
                json.dump(a, open(ap, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
                done += 1
                print("  ✓ %s/%s %.0fs %d bytes" % (name, view, time.time() - t0, os.path.getsize(out_path)), flush=True)
            except Exception as e:
                fail += 1
                print("  ✗ %s/%s 失败: %s" % (name, view, e), flush=True)
            time.sleep(3)
    print("\n=== 修复完成：成功 %d，失败 %d（共 %d）===" % (done, fail, total))


if __name__ == "__main__":
    main()
