#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
character-refs 自定义出图适配器（agnes-image-2.5-flash）。

character-refs 的 custom:<name> 模型把一条命令模板里的占位符
{prompt_file} {negative_file} {out} {width} {height} {ratio} {seed} 展开后，
通过 cmd.exe /c 调用本脚本。脚本职责：
  1. 读提示词文件（与反向词文件）
  2. 调 agnes /v1/images/generations 拿回 PNG（优先内联 b64_json，没有则下载返回的 url）
  3. 把 PNG 落盘到 {out}
  4. 把柔和影棚灰底洗成纯白（agnes 不服从「纯白底」指令），保证白底门通过

所有网络请求都走 HTTPS_PROXY / HTTP_PROXY 环境变量（若配置）。
网络部分仅用标准库；白底后处理用 Pillow（受管 python 已内置）。
"""
import sys
import os
import json
import time
import urllib.request
import urllib.error
from PIL import Image

API_URL = "https://apihub.agnes-ai.com/v1/images/generations"
MODEL = "agnes-image-2.5-flash"
# agnes 的排队/上游类错误是瞬时的（实测 "image queue is full"、5xx），重试就能过。
# 出图排队经常连续饱和，次数太少会直接把一整张圣经卡打掉。
RETRY_STATUS = {429, 500, 502, 503, 504}
RETRY_TIMES = 16
RETRY_MAX_WAIT = 45


def _http_json(url, payload, tries=RETRY_TIMES, timeout=180):
    """POST JSON，遇到瞬时错误自动退避重试。"""
    data = json.dumps(payload).encode("utf-8")
    last_err = ""
    for attempt in range(tries):
        req = urllib.request.Request(
            url,
            data=data,
            headers={
                "Authorization": "Bearer " + (os.environ.get("AGNES_API_KEY") or ""),
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            # 直接用 urlopen：urllib 会自动读取 HTTPS_PROXY/HTTP_PROXY 环境变量走本地代理
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:200]
            last_err = "HTTP %s: %s" % (e.code, body)
            if e.code in RETRY_STATUS and attempt < tries - 1:
                wait = min(RETRY_MAX_WAIT, 8 * (attempt + 1))
                sys.stderr.write("第 %d/%d 次请求失败，%ds 后重试：%s\n"
                                 % (attempt + 1, tries, wait, last_err))
                time.sleep(wait)
                continue
            sys.stderr.write("请求失败且不再重试：%s\n" % last_err)
            sys.exit(1)
        except Exception as e:
            last_err = str(e)[:200]
            if attempt < tries - 1:
                wait = min(RETRY_MAX_WAIT, 6 * (attempt + 1))
                sys.stderr.write("第 %d/%d 次请求异常，%ds 后重试：%s\n"
                                 % (attempt + 1, tries, wait, last_err))
                time.sleep(wait)
                continue
            sys.stderr.write("请求异常且不再重试：%s\n" % last_err)
            sys.exit(1)
    sys.stderr.write("请求最终失败：%s\n" % last_err)
    sys.exit(1)


def _post_json(url, payload, out_path):
    """调 agnes 出图：优先取内联 b64_json，否则从返回的 url 下载 PNG 落盘。

    注意：不要强制 response_format="b64_json"——agnes 在该模型上强制内联会返回
    空的 b64_json（同时也不给 url）。不传该字段时，agnes 会返回可用的 url。
    """
    import base64

    resp_json = _http_json(url, payload)
    items = (resp_json or {}).get("data") or []
    if not items:
        sys.stderr.write("返回里没有 data: %s\n" % json.dumps(resp_json, ensure_ascii=False)[:400])
        sys.exit(1)
    item = items[0]
    b64 = item.get("b64_json") or ""
    if b64:
        png_bytes = base64.b64decode(b64)
    else:
        img_url = item.get("url") or ""
        if not img_url:
            sys.stderr.write("返回里既没有 b64_json 也没有 url: %s\n" % json.dumps(resp_json, ensure_ascii=False)[:400])
            sys.exit(1)
        try:
            with urllib.request.urlopen(img_url, timeout=120) as imgr:
                png_bytes = imgr.read()
        except Exception as e:
            sys.stderr.write("下载 url 失败: %s\n" % e)
            sys.exit(1)
    with open(out_path, "wb") as f:
        f.write(png_bytes)
    return resp_json


def _fit_exact_ratio(png_path, target_w, target_h):
    """把 agnes 回图裁到请求的确切宽高比并重定尺寸，确保 character-refs 比例门通过。

    agnes 对 4:5 会吸附成最接近的预设（实测返回 3:4 的 864×1152），导致比例门
    |实际比 - 目标比| 超过容差。这里按目标比例居中裁剪 + 精确缩放修正，比例对齐后再交给白底后处理。
    """
    try:
        tw, th = int(target_w), int(target_h)
    except (TypeError, ValueError):
        return
    if tw <= 0 or th <= 0:
        return
    im = Image.open(png_path).convert("RGB")
    w, h = im.size
    target_ratio = tw / th
    cur_ratio = w / h
    if abs(cur_ratio - target_ratio) <= 0.01:
        # 比例已一致：仅按需重定到目标尺寸
        if (w, h) != (tw, th):
            im = im.resize((tw, th), Image.LANCZOS)
            im.save(png_path)
        return
    if cur_ratio > target_ratio:
        new_w = int(round(h * target_ratio))
        x0 = (w - new_w) // 2
        im = im.crop((x0, 0, x0 + new_w, h))
    else:
        new_h = int(round(w / target_ratio))
        y0 = (h - new_h) // 2
        im = im.crop((0, y0, w, y0 + new_h))
    im = im.resize((tw, th), Image.LANCZOS)
    im.save(png_path)
    sys.stderr.write("比例修正：%dx%d -> %dx%d (%.3f)\n" % (w, h, tw, th, target_ratio))


def _whiten_background(png_path, fill=0.94, thr_min=198, thr_neutral=20, tol=30, scale=2):
    """把 agnes 给的柔和影棚灰底洗成纯白，并留出干净白边，保证 character-refs 白底门通过。

    做法：
      1. 四边种子 flood fill，只沿「亮且中性」的像素扩散（背景浅灰 vs 人物深色/暖肤/灰蓝衣，天然可分）；
         这样人物内部的亮高光不会被误洗成白洞（它与背景不连通）。
      2. 把结果缩到 94% 居中贴在纯白画布上：尺寸/比例不变，四边距 3% > 门的 2% 检测带，
         于是四边保险为纯白（即便人物脚/影贴到画面底边也不影响）。
    """
    try:
        from PIL import Image, ImageFilter, ImageOps
        from collections import deque
    except Exception as e:  # noqa
        sys.stderr.write("Pillow 不可用，跳过白底处理：%s\n" % e)
        return

    im = Image.open(png_path)
    if im.mode != "RGB":
        im2 = im.convert("RGBA")
        bg = Image.new("RGBA", im2.size, (255, 255, 255, 255))
        im = Image.alpha_composite(bg, im2).convert("RGB")
    else:
        im = im.convert("RGB")
    w, h = im.size

    # --- 1. 下采样后做背景 flood fill（快，且对渐变/暗角稳健）---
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

    mask = Image.new("L", (sw, sh), 255)  # 255=前景, 0=背景
    mp = mask.load()
    for y in range(sh):
        row = y * sw
        for x in range(sw):
            if vis[row + x]:
                mp[x, y] = 0
    # 放大回原尺寸并轻微羽化边缘，人物与新白底衔接自然
    mask = mask.resize((w, h), Image.BILINEAR).filter(ImageFilter.GaussianBlur(radius=max(1, w // 360)))
    comp = Image.composite(im, Image.new("RGB", (w, h), (255, 255, 255)), mask)

    # --- 2. 缩到 94% 居中贴到纯白画布，保证四边是纯白 ---
    inset = ImageOps.contain(comp, (int(w * fill), int(h * fill)), Image.LANCZOS)
    canvas = Image.new("RGB", (w, h), (255, 255, 255))
    canvas.paste(inset, ((w - inset.width) // 2, (h - inset.height) // 2))
    canvas.save(png_path)
    sys.stderr.write("白底处理完成：%dx%d -> 纯白底\n" % (w, h))


def _parse_args(argv):
    """解析 --key value（value 取到下一个 -- 为止）。

    参考图有两种传法都要支持：
      --ref a.png --ref b.png        （重复键）
      --ref a.png b.png              （{refs} 展开成空格分隔的多个值）
    旧写法只取第一个值且重复键会互相覆盖，参考图会被吞掉。
    """
    opts = {}
    refs = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a.startswith("--"):
            key = a.lstrip("-").replace("-", "_")
            i += 1
            vals = []
            while i < len(argv) and not argv[i].startswith("--"):
                vals.append(argv[i])
                i += 1
            if key == "ref":
                refs.extend(v for v in vals if v)
            else:
                opts[key] = vals[0] if vals else ""
        else:
            i += 1
    # ref1/ref2/ref3 的单键形式也并进来（防止模板里混用）
    for k in ("ref1", "ref2", "ref3"):
        if opts.get(k):
            refs.append(opts[k])
    opts["refs"] = refs
    return opts


def _encode_ref_image(path, max_side):
    """把参考图缩到 max_side 内并编成 base64。

    必须缩放：原图 ~1MB 编成 base64 约 1.4MB，实测 agnes 会直接断开连接。
    """
    import base64
    import io

    im = Image.open(path)
    if im.mode not in ("RGB", "L"):
        im = im.convert("RGB")
    im.thumbnail((max_side, max_side), Image.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, format="PNG", optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _build_ref_images(paths, budget=800000):
    """把若干参考图编成 agnes 能吃的 image 列表；总 b64 体积超预算就逐级降尺寸。"""
    paths = [p for p in (paths or []) if p and os.path.exists(p)]
    if not paths:
        return []
    last = []
    for side in (1024, 896, 768, 640, 512, 384):
        enc = []
        ok = True
        for p in paths:
            try:
                enc.append(_encode_ref_image(p, side))
            except Exception as e:  # noqa
                sys.stderr.write("参考图处理失败（%s）：%s\n" % (p, e))
                ok = False
        if not ok or not enc:
            return []
        total = sum(len(x) for x in enc)
        last = enc
        if total <= budget:
            sys.stderr.write("参考图 %d 张：max_side=%d，b64 合计 %d\n" % (len(enc), side, total))
            return enc
    sys.stderr.write("参考图体积始终超预算，本次不带参考图\n")
    return []


def main():
    if not os.environ.get("AGNES_API_KEY"):
        sys.stderr.write("AGNES_API_KEY 未设置\n")
        sys.exit(2)
    opts = _parse_args(sys.argv[1:])
    prompt_file = opts.get("prompt_file")
    neg_file = opts.get("neg_file")
    out = opts.get("out")
    size = opts.get("size", "1024x1024")
    if not (prompt_file and out):
        sys.stderr.write("缺少 --prompt-file 或 --out\n")
        sys.exit(2)

    prompt = open(prompt_file, encoding="utf-8").read().strip()
    neg = ""
    if neg_file and os.path.exists(neg_file):
        neg = open(neg_file, encoding="utf-8").read().strip()
    if neg:
        # OpenAI 兼容模型通常能理解 Avoid: 反向词写法
        prompt = prompt + " | Avoid: " + neg

    payload = {
        "model": MODEL,
        "prompt": prompt,
        "size": size,
        "n": 1,
    }
    # 参考图：十视图圣经卡、侧面/背面等派生视图必须与已确认的锚点（front-full / face-front）
    # 是同一个人，所以这里把上游传来的参考图一起发给模型。
    ref_images = _build_ref_images(opts.get("refs"))
    # agnes-image-2.5-flash 单次最多 6 张输入图，超了整请求 400（too many input images）。
    # 视图链叠加（锚图 + 已出派生视图）可能超限，截尾兜底，别发一个注定失败的请求。
    if len(ref_images) > 6:
        sys.stderr.write("参考图 %d 张超过 agnes 上限 6 张，已截断尾部 %d 张\n"
                         % (len(ref_images), len(ref_images) - 6))
        ref_images = ref_images[:6]
    if ref_images:
        payload["image"] = ref_images

    try:
        resp = _post_json(API_URL, payload, out)
    except urllib.error.HTTPError as e:
        sys.stderr.write("HTTP %s: %s\n" % (e.code, e.read().decode("utf-8", "replace")[:400]))
        sys.exit(1)
    except Exception as e:  # noqa
        sys.stderr.write("请求失败: %s\n" % e)
        sys.exit(1)

    # 把回图裁到请求的确切宽高比（agnes 对 4:5 会吸附成 3:4），确保比例门通过
    try:
        size = opts.get("size", "1024x1024")
        sw, sh = size.split("x", 1) if "x" in size else ("1024", "1024")
        _fit_exact_ratio(out, int(sw), int(sh))
    except Exception as e:  # noqa
        sys.stderr.write("比例修正失败（保留原图）：%s\n" % e)

    # 白底后处理（失败不致命：退回原图，但白底门可能拦）
    try:
        _whiten_background(out)
    except Exception as e:  # noqa
        sys.stderr.write("白底处理失败（保留原图）：%s\n" % e)

    sys.stderr.write("OK wrote %s\n" % out)


if __name__ == "__main__":
    main()
