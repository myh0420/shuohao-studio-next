#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
⑧ 场景/道具总览报告生成器。

读 art-seed.json（含 image.sheet 回填路径），输出一份与「角色参考图」同一套
视觉语言（CSS 变量 + 明暗自适应）的 HTML 总览。

用法：
  python render_sceneprops.py --art <art-seed.json> --out <场景道具-总览.html>
"""
import sys
import os
import json
import html
import argparse
import datetime


CSS = """
:root{--bg:#f2f2ef;--ink:#1c1f22;--ink2:#5f666c;--rule:#d4d6d1;--card:#fff;--ok:#2f6b47;--bad:#a3342a;--warn:#9a6a12}
@media (prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#16181a;--ink:#e7e8e6;--ink2:#9ba2a8;--rule:#34383c;--card:#1f2225;--ok:#6fbf8f;--bad:#e7867c;--warn:#e0b25a}}
:root[data-theme=dark]{--bg:#16181a;--ink:#e7e8e6;--ink2:#9ba2a8;--rule:#34383c;--card:#1f2225;--ok:#6fbf8f;--bad:#e7867c;--warn:#e0b25a}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.6 system-ui,-apple-system,"PingFang SC","Hiragino Sans GB","Microsoft YaHei","Noto Sans CJK SC",sans-serif}
main{max-width:1400px;margin:0 auto;padding:24px 16px 56px}
h1{font-size:20px;margin:0 0 4px}
.lead{color:var(--ink2);margin:0 0 20px;max-width:70ch}
.meta{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 28px}
.meta span{font-size:12px;color:var(--ink2);border:1px solid var(--rule);border-radius:999px;padding:2px 10px;background:var(--card)}
h2{font-size:16px;margin:36px 0 4px;padding-bottom:8px;border-bottom:1px solid var(--rule);display:flex;gap:10px;align-items:baseline}
h2 span{font-size:12px;font-weight:400;color:var(--ink2)}
h2:first-of-type{margin-top:0}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(400px,1fr));gap:20px;margin-top:16px}
.grid.props{grid-template-columns:repeat(auto-fill,minmax(330px,1fr))}
.card{background:var(--card);border:1px solid var(--rule);border-radius:5px;overflow:hidden;display:flex;flex-direction:column}
.shot{position:relative;background:#0e1012;display:flex;align-items:center;justify-content:center}
.shot.wide{aspect-ratio:16/9}
.shot.sq{aspect-ratio:1/1}
.shot img{width:100%;height:100%;object-fit:cover;display:block;cursor:zoom-in}
.shot .miss{color:var(--ink2);font-size:13px;padding:40px}
.badge{position:absolute;top:8px;left:8px;font:600 11px/1 ui-monospace,Menlo,monospace;letter-spacing:.04em;background:#000a;color:#fff;padding:4px 7px;border-radius:3px;backdrop-filter:blur(4px)}
.body{padding:12px 14px 14px;display:flex;flex-direction:column;gap:8px;flex:1}
.name{font-size:15px;font-weight:600;margin:0;display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}
.name em{font-style:normal;font-size:11px;font-weight:500;color:var(--warn);border:1px solid var(--warn);border-radius:2px;padding:0 5px}
.sum{margin:0;color:var(--ink2);font-size:13px}
dl{display:grid;grid-template-columns:max-content 1fr;gap:3px 12px;margin:0;font-size:12.5px}
dt{color:var(--ink2);white-space:nowrap}
dd{margin:0}
.tags{display:flex;flex-wrap:wrap;gap:5px}
.tag{font-size:11px;color:var(--ink2);border:1px solid var(--rule);border-radius:999px;padding:1px 8px}
details{border-top:1px solid var(--rule);padding-top:8px;margin-top:auto}
details summary{cursor:pointer;font-size:12px;color:var(--ink2);outline:none}
details summary:hover{color:var(--ink)}
.prompt{margin:8px 0 0;font-size:12px;line-height:1.7;color:var(--ink2);white-space:pre-wrap;word-break:break-word}
.prompt b{color:var(--ink);font-weight:600}
.neg{color:var(--bad)}
footer{margin-top:48px;padding-top:14px;border-top:1px solid var(--rule);color:var(--ink2);font-size:12px}
.lb{position:fixed;inset:0;background:#000d;display:none;align-items:center;justify-content:center;z-index:99}
.lb.on{display:flex}
.lb img{max-width:94vw;max-height:94vh;object-fit:contain;box-shadow:0 8px 40px #000a}
.lb .x{position:absolute;top:16px;right:22px;color:#fff;font-size:28px;cursor:pointer;line-height:1;opacity:.8}
@media(max-width:560px){.grid,.grid.props{grid-template-columns:1fr}}
"""

JS = """
document.querySelectorAll('.shot img').forEach(function(im){
  im.addEventListener('click',function(){
    var lb=document.getElementById('lb');
    lb.querySelector('img').src=im.src;
    lb.classList.add('on');
  });
});
document.getElementById('lb').addEventListener('click',function(){this.classList.remove('on');});
document.addEventListener('keydown',function(e){if(e.key==='Escape'){document.getElementById('lb').classList.remove('on');}});
"""


def esc(v):
    return html.escape("" if v is None else str(v))


def resolve_sheet(sheet, base):
    """art-seed 里的 image.sheet 是相对 art 文件所在目录写的；
    报告 HTML 可能在别的目录，这里统一重算成「相对 HTML 的路径」。"""
    if not sheet:
        return ""
    art_dir = base.get("art_dir") or ""
    html_dir = base.get("html_dir") or ""
    raw = sheet.replace("\\", "/")
    absp = os.path.normpath(raw if os.path.isabs(raw) else os.path.join(art_dir, raw))
    try:
        rel = os.path.relpath(absp, html_dir)
    except ValueError:
        rel = absp
    return rel.replace("\\", "/")


def render_scene(it, base):
    sid = esc(it.get("id"))
    name = esc(it.get("name"))
    img = it.get("image") or {}
    sheet = resolve_sheet(img.get("sheet"), base)
    summary = esc(it.get("summary"))
    lighting = it.get("lighting") or []
    usage = it.get("usage") or {}
    eps = usage.get("episodes") or []
    beats = usage.get("beats") or []
    tags = img.get("tags") or []

    if sheet:
        shot = '<img src="%s" alt="%s" loading="lazy">' % (esc(sheet), name)
    else:
        shot = '<div class="miss">未出图</div>'

    ep_txt = "、".join("第%d集" % e for e in eps) if eps else "—"
    rows = []
    if summary:
        rows.append("<dt>用途</dt><dd>%s</dd>" % summary)
    if lighting:
        rows.append("<dt>光照</dt><dd>%s</dd>" % "、".join(esc(x) for x in lighting))
    if eps:
        rows.append("<dt>出场</dt><dd>%s</dd>" % ep_txt)
    if beats:
        rows.append("<dt>节拍</dt><dd>%s</dd>" % "、".join(esc(b) for b in beats))

    prompt = esc(img.get("prompt"))
    neg = esc(img.get("negativePrompt"))
    return """
<div class="card">
  <div class="shot wide"><span class="badge">%s</span>%s</div>
  <div class="body">
    <p class="name">%s</p>
    <dl>%s</dl>
    <div class="tags">%s</div>
    <details><summary>生成提示词</summary>
      <p class="prompt"><b>Prompt</b>　%s</p>
      <p class="prompt neg"><b>Negative</b>　%s</p>
    </details>
  </div>
</div>""" % (
        sid, shot, name, "".join(rows),
        "".join('<span class="tag">%s</span>' % esc(t) for t in tags),
        prompt, neg,
    )


def render_prop(it, base):
    sid = esc(it.get("id"))
    name = esc(it.get("name"))
    img = it.get("image") or {}
    sheet = resolve_sheet(img.get("sheet"), base)
    summary = esc(it.get("summary"))
    scale = it.get("scale")
    states = it.get("states") or []
    rel = it.get("relatedScenes") or []
    carried = it.get("carriedBy") or []
    usage = it.get("usage") or {}
    eps = usage.get("episodes") or []
    tags = img.get("tags") or []

    if sheet:
        shot = '<img src="%s" alt="%s" loading="lazy">' % (esc(sheet), name)
    else:
        shot = '<div class="miss">未出图</div>'

    rows = []
    if summary:
        rows.append("<dt>用途</dt><dd>%s</dd>" % summary)
    if scale:
        rows.append("<dt>尺度</dt><dd>%s</dd>" % esc(scale))
    if states:
        rows.append("<dt>状态</dt><dd>%s</dd>" % " / ".join(esc(s) for s in states))
    if rel:
        rows.append("<dt>场景</dt><dd>%s</dd>" % "、".join(esc(s) for s in rel))
    if carried:
        rows.append("<dt>持有</dt><dd>%s</dd>" % "、".join(esc(s) for s in carried))
    if eps:
        rows.append("<dt>出场</dt><dd>%s</dd>" % "、".join("第%d集" % e for e in eps))

    prompt = esc(img.get("prompt"))
    neg = esc(img.get("negativePrompt"))
    return """
<div class="card">
  <div class="shot sq"><span class="badge">%s</span>%s</div>
  <div class="body">
    <p class="name">%s</p>
    <dl>%s</dl>
    <div class="tags">%s</div>
    <details><summary>生成提示词</summary>
      <p class="prompt"><b>Prompt</b>　%s</p>
      <p class="prompt neg"><b>Negative</b>　%s</p>
    </details>
  </div>
</div>""" % (
        sid, shot, name, "".join(rows),
        "".join('<span class="tag">%s</span>' % esc(t) for t in tags),
        prompt, neg,
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--art", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--title", default="场景与道具参考图")
    args = ap.parse_args()

    art = json.load(open(args.art, encoding="utf-8"))
    scenes = art.get("scenes") or []
    props = art.get("props") or []
    src = art.get("source") or ""
    style = art.get("style") or "realistic"

    base = {
        "art_dir": os.path.dirname(os.path.abspath(args.art)),
        "html_dir": os.path.dirname(os.path.abspath(args.out)),
    }

    n_ok = sum(1 for it in scenes + props if ((it.get("image") or {}).get("sheet") or "").strip())
    total = len(scenes) + len(props)

    scenes_html = "".join(render_scene(it, base) for it in scenes)
    props_html = "".join(render_prop(it, base) for it in props)

    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    doc = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>%(title)s</title><style>%(css)s</style></head><body><main>
<h1>%(title)s</h1>
<p class="lead">%(src)s · 场景空镜与叙事道具定稿。与角色参考图同一「写实电影感」美术基调：场景保留自身环境氛围，道具用暗色台座的产品级打光。用于分镜关键帧与视频生成的环境/道具一致性锚定。</p>
<div class="meta"><span>画风 %(style)s</span><span>出图 agnes-image-2.5-flash</span><span>场景 16:9 · 道具 1:1</span><span>已出图 %(n_ok)d / %(total)d</span><span>%(now)s</span></div>

<h2>场景 <span>%(ns)d 个 · 16:9 空镜</span></h2>
<div class="grid">%(scenes)s</div>

<h2>叙事道具 <span>%(np)d 件 · 产品级打光</span></h2>
<div class="grid props">%(props)s</div>

<footer>数据源：%(art)s　·　本报告由 render_sceneprops.py 生成，图片路径取自 art-seed.json 的 image.sheet 字段。</footer>
</main>
<div class="lb" id="lb"><span class="x">&times;</span><img alt=""></div>
<script>%(js)s</script>
</body></html>""" % {
        "title": esc(args.title),
        "css": CSS,
        "js": JS,
        "src": esc(src),
        "style": esc(style),
        "n_ok": n_ok,
        "total": total,
        "now": now,
        "ns": len(scenes),
        "np": len(props),
        "scenes": scenes_html,
        "props": props_html,
        "art": esc(os.path.basename(args.art)),
    }

    with open(args.out, "w", encoding="utf-8") as f:
        f.write(doc)
    print("✓ %s（%d 场景 / %d 道具，已出图 %d/%d）" % (args.out, len(scenes), len(props), n_ok, total))


if __name__ == "__main__":
    main()
