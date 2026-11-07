#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
第 N 集分镜关键帧总览报告生成器。

读 keyframes/epN/manifest.json + storyboard.json（用于补齐尚未生成的 cut 占位），
输出一份与「角色参考图 / 场景道具」同一套视觉语言的 HTML。

用法：
  python render_keyframes.py --storyboard <storyboard.json> --manifest <keyframes/ep1/manifest.json> \
      --out <第1集-关键帧总览.html> --ep 1
"""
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
main{max-width:1520px;margin:0 auto;padding:24px 16px 56px}
h1{font-size:20px;margin:0 0 4px}
.lead{color:var(--ink2);margin:0 0 20px;max-width:74ch}
.meta{display:flex;flex-wrap:wrap;gap:8px;margin:0 0 28px}
.meta span{font-size:12px;color:var(--ink2);border:1px solid var(--rule);border-radius:999px;padding:2px 10px;background:var(--card)}
h2{font-size:16px;margin:40px 0 4px;padding-bottom:8px;border-bottom:1px solid var(--rule);display:flex;gap:10px;align-items:baseline;flex-wrap:wrap}
h2 span{font-size:12px;font-weight:400;color:var(--ink2)}
h2:first-of-type{margin-top:0}
h2 .segtag{font:600 11px/1 ui-monospace,Menlo,monospace;background:var(--ink);color:var(--bg);padding:4px 8px;border-radius:3px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(420px,1fr));gap:18px;margin-top:16px}
.card{background:var(--card);border:1px solid var(--rule);border-radius:5px;overflow:hidden;display:flex;flex-direction:column}
.shot{position:relative;background:#0e1012;aspect-ratio:16/9;display:flex;align-items:center;justify-content:center}
.shot img{width:100%;height:100%;object-fit:cover;display:block;cursor:zoom-in}
.shot .miss{color:#7c8388;font-size:13px;padding:40px;text-align:center}
.badge{position:absolute;top:8px;left:8px;font:600 11px/1 ui-monospace,Menlo,monospace;letter-spacing:.04em;background:#000a;color:#fff;padding:4px 7px;border-radius:3px;backdrop-filter:blur(4px)}
.badge.size{left:auto;right:8px;background:#00000099}
.body{padding:11px 14px 13px;display:flex;flex-direction:column;gap:7px;flex:1}
.name{font-size:14px;font-weight:600;margin:0;display:flex;gap:8px;align-items:baseline;flex-wrap:wrap}
.name em{font-style:normal;font-size:11px;font-weight:500;color:var(--warn);border:1px solid var(--warn);border-radius:2px;padding:0 5px}
.line{margin:0;font-size:13px;color:var(--ink)}
.line b{color:var(--warn);font-weight:600}
dl{display:grid;grid-template-columns:max-content 1fr;gap:2px 10px;margin:0;font-size:12px;color:var(--ink2)}
dt{white-space:nowrap;opacity:.8}
dd{margin:0;color:var(--ink)}
.tags{display:flex;flex-wrap:wrap;gap:5px}
.tag{font-size:11px;color:var(--ink2);border:1px solid var(--rule);border-radius:999px;padding:1px 8px}
details{border-top:1px solid var(--rule);padding-top:7px;margin-top:auto}
details summary{cursor:pointer;font-size:12px;color:var(--ink2);outline:none}
details summary:hover{color:var(--ink)}
.prompt{margin:8px 0 0;font-size:11.5px;line-height:1.7;color:var(--ink2);white-space:pre-wrap;word-break:break-word}
footer{margin-top:48px;padding-top:14px;border-top:1px solid var(--rule);color:var(--ink2);font-size:12px}
.lb{position:fixed;inset:0;background:#000e;display:none;align-items:center;justify-content:center;z-index:99}
.lb.on{display:flex}
.lb img{max-width:94vw;max-height:94vh;object-fit:contain;box-shadow:0 8px 40px #000c}
.lb .x{position:absolute;top:16px;right:22px;color:#fff;font-size:28px;cursor:pointer;line-height:1;opacity:.8}
@media(max-width:560px){.grid{grid-template-columns:1fr}}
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

SIZE_CN = {"wide": "远景", "medium": "中景", "close": "特写"}


def esc(v):
    return html.escape("" if v is None else str(v))


def rel(path, base_dir):
    try:
        return os.path.relpath(path, base_dir).replace("\\", "/")
    except Exception:
        return path.replace("\\", "/")


def card_html(key, m, img_rel, cut_dir):
    miss = not img_rel
    if miss:
        shot = '<div class="shot"><div class="miss">待出<br><span style="font-size:11px;opacity:.7">%s</span></div></div>' % esc(key)
    else:
        shot = ('<div class="shot"><img src="%s" alt="%s" loading="lazy">'
                '<span class="badge">%s</span><span class="badge size">%s</span></div>'
                % (esc(img_rel), esc(key), esc(key), esc(SIZE_CN.get(m.get("size"), m.get("size") or ""))))

    chars = m.get("characters") or []
    tags = "".join('<span class="tag">%s</span>' % esc(c) for c in chars) or '<span class="tag">空镜/画外</span>'
    secs = m.get("seconds")
    dur = ("%.1fs" % secs) if isinstance(secs, (int, float)) else ""

    line = ""
    if m.get("dialogue"):
        line = '<p class="line">台词：<b>%s</b>「%s」</p>' % (esc(m.get("speaker") or ""), esc(m.get("dialogue")))

    det = ""
    if m.get("prompt"):
        det = ("<details><summary>提示词 / 参考图</summary>"
               '<div class="prompt">%s\n\n参考图：%s</div></details>'
               % (esc(m["prompt"]), esc(", ".join(m.get("refs") or []) or "无（纯文生图）")))

    return (
        '<article class="card">%s<div class="body">'
        '<h3 class="name">%s <em>%s</em></h3>%s'
        '<dl><dt>镜头</dt><dd>%s</dd><dt>机位</dt><dd>%s</dd>'
        '<dt>构图</dt><dd>%s</dd><dt>时长</dt><dd>%s</dd></dl>'
        '<div class="tags">%s</div>%s</div></article>'
        % (
            shot, esc(key), esc(m.get("camera") or ""), line,
            esc(m.get("shot") or ""), esc(m.get("cameraPosition") or ""),
            esc(m.get("composition") or ""), esc(dur), tags, det,
        )
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--storyboard", required=True)
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--ep", type=int, default=1)
    args = ap.parse_args()

    sb = json.load(open(args.storyboard, encoding="utf-8"))
    ep = next((e for e in sb.get("episodes", []) if e.get("ep") == args.ep), None)
    if not ep:
        raise SystemExit("找不到第 %d 集" % args.ep)

    manifest = {}
    if os.path.exists(args.manifest):
        manifest = json.load(open(args.manifest, encoding="utf-8"))

    out_dir = os.path.dirname(os.path.abspath(args.out))
    kf_dir = os.path.dirname(os.path.abspath(args.manifest))

    # scene 名映射
    scene_names, lighting = {}, {}
    for s in ep.get("seedScenes", []):
        lighting[s["sceneIndex"]] = s.get("lighting", "")
    art_p = os.path.join(os.path.dirname(os.path.dirname(kf_dir)), "art", "art-seed.json")
    if os.path.exists(art_p):
        art = json.load(open(art_p, encoding="utf-8"))
        scene_names = {s["id"]: s.get("name", s["id"]) for s in art.get("scenes", [])}

    segs_html = []
    done = total = 0
    size_stat = {"wide": 0, "medium": 0, "close": 0}
    # beat 表：sceneIndex -> {n: beat}，用于取该 cut 覆盖的台词
    beat_map = {}
    for s in ep.get("seedScenes", []):
        beat_map[s.get("sceneIndex")] = {b.get("n"): b for b in (s.get("beats") or [])}
    name_of = {"C01": "平安", "C02": "如意", "C03": "玄衡叟", "C04": "执法长老",
               "C05": "夺念死士", "C06": "青阳宗弟子群", "C07": "长老堂"}
    for seg in ep.get("segments", []):
        cards = []
        beats = beat_map.get(seg.get("sceneIndex"), {})
        for ci, cut in enumerate(seg.get("cuts", []), start=1):
            total += 1
            key = "%s-c%d" % (seg["id"], ci)
            # 该 cut 覆盖的台词（可能多条）
            lines = []
            for bn in (cut.get("beats") or []):
                b = beats.get(bn) or {}
                if b.get("kind") == "line" and b.get("text"):
                    lines.append("%s「%s」" % (name_of.get(b.get("speaker"), b.get("speaker") or "VO"), b["text"]))
            dialogue = " / ".join(lines)
            m = manifest.get(key)
            if m and os.path.exists(os.path.join(kf_dir, m.get("file", ""))):
                img_rel = rel(os.path.join(kf_dir, m["file"]), out_dir)
                done += 1
                size_stat[cut.get("size", "medium")] = size_stat.get(cut.get("size", "medium"), 0) + 1
                mm = dict(m)
                if dialogue:
                    mm["dialogue"] = dialogue
                    mm["speaker"] = ""
                cards.append(card_html(key, mm, img_rel, kf_dir))
            else:
                # 占位：用分镜原始字段
                cards.append(card_html(key, {
                    "size": cut.get("size"),
                    "camera": cut.get("camera"),
                    "shot": cut.get("shot"),
                    "cameraPosition": cut.get("cameraPosition"),
                    "composition": cut.get("composition"),
                    "characters": [name_of.get(c, c) for c in (cut.get("characters") or [])],
                    "seconds": cut.get("seconds"),
                    "dialogue": dialogue,
                    "speaker": "",
                }, None, kf_dir))

        sm = next((s for s in ep.get("seedScenes", []) if s.get("sceneIndex") == seg.get("sceneIndex")), {})
        sid = sm.get("sceneId", "")
        sname = scene_names.get(sid, sid)
        segs_html.append(
            '<h2><span class="segtag">%s</span>%s<span>场景 %s %s · %s · %d 个 cut</span></h2>'
            '<div class="grid">%s</div>'
            % (esc(seg["id"]), esc("第 %d 段" % seg.get("scene", 0)), esc(sid), esc(sname),
               esc(sm.get("lighting", "")), len(seg.get("cuts", [])), "".join(cards))
        )

    pct = (100.0 * done / total) if total else 0
    doc = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>平安如意渡仙途 · 第 {args.ep} 集 分镜关键帧</title>
<style>{CSS}</style></head><body><main>
<h1>平安如意渡仙途 · 第 {args.ep} 集 分镜关键帧</h1>
<p class="lead">按 ⑤/⑥ 分镜表逐个 cut 落帧：场景图 + 角色定妆图作为参考图输入 agnes-image-2.5-flash 多图合成，景别、机位、构图、对焦均取自分镜字段，逐帧锁定同一套写实电影感与人物形象。</p>
<div class="meta">
  <span>已出 {done} / {total} 帧（{pct:.0f}%）</span>
  <span>远景 {size_stat.get('wide',0)}</span><span>中景 {size_stat.get('medium',0)}</span><span>特写 {size_stat.get('close',0)}</span>
  <span>画幅 16:9 · 1280×720</span>
  <span>生成于 {datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}</span>
</div>
{''.join(segs_html)}
<footer>关键帧由 agnes-image-2.5-flash 生成；参考图：scene-props/S01–S04 + character-refs 各角色定妆图。点击画面可放大，Esc 关闭。</footer>
</main>
<div class="lb" id="lb"><span class="x">&times;</span><img alt=""></div>
<script>{JS}</script></body></html>"""

    with open(args.out, "w", encoding="utf-8") as f:
        f.write(doc)
    print("✓ 报告：%s（%d/%d 帧）" % (args.out, done, total))


if __name__ == "__main__":
    main()
