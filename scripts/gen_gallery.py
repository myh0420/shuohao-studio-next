#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成《平安如意渡仙途》分集关键帧汇总画廊页。

读取 storyboard/board.json，按集/段/镜头组织 270 张关键帧，
输出一个自包含的 HTML 画廊（分集导航 + 分镜网格 + 点开大图）。
"""
import json
import os

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUN = os.path.join(BASE, "output", "run-1792845435")
BOARD = os.path.join(RUN, "storyboard", "board.json")
OUT_HTML = os.path.join(RUN, "分集关键帧汇总.html")

# 场景 index -> 名称（与 board.json sceneIndex 分配一致）
SCENE_MAP = {
    1: "青阳宗·演武台",
    2: "后山·思过崖",
    3: "青阳宗·主殿",
    4: "青阳城·上空",
}

# 角色编码 -> 姓名
CHAR_MAP = {
    "C01": "平安",
    "C02": "如意",
    "C03": "玄衡叟",
    "C04": "执法长老",
    "C05": "死士首领",
}


def parse_chars(raw):
    """把 "['C01','C02']" 这类字符串安全解析为姓名列表。"""
    if not raw:
        return []
    if isinstance(raw, list):
        items = raw
    else:
        try:
            items = json.loads(raw.replace("'", '"'))
        except Exception:
            # 退化：正则抓 Cxx
            import re
            items = re.findall(r"C\d{2}", raw)
    return [CHAR_MAP.get(str(c).strip(), str(c).strip()) for c in items]


def main():
    with open(BOARD, encoding="utf-8") as f:
        data = json.load(f)
    episodes = data.get("episodes", [])

    ep_sections = []
    nav_items = []
    total_frames = 0

    for idx, ep in enumerate(episodes, start=1):
        ep_code = ep.get("ep") or f"E{idx:02d}"
        folder = f"E{idx:02d}"  # 与生成脚本一致
        segments = ep.get("segments", [])

        # 取本集场景（多数段一致）
        scene_idx = None
        for seg in segments:
            si = seg.get("sceneIndex")
            if si:
                scene_idx = int(si)
                break
        scene_name = SCENE_MAP.get(scene_idx, f"场景{scene_idx}")

        nav_items.append((idx, ep_code, scene_name))

        seg_blocks = []
        for si, seg in enumerate(segments, start=1):
            seg_folder = f"s{si:02d}"
            agnes = (seg.get("agnesPrompt") or seg.get("h3Prompt") or "").strip()
            seg_cuts = []
            for cj, cut in enumerate(seg.get("cuts", []), start=1):
                file_folder = f"f{cj:02d}"
                rel = f"frames/{folder}/{seg_folder}/{file_folder}.png"
                abs_p = os.path.join(RUN, rel)
                exists = os.path.exists(abs_p)
                chars = parse_chars(cut.get("characters"))
                frame_desc = (cut.get("frame") or "").strip()
                shot = (cut.get("shot") or "").strip()
                camera = (cut.get("camera") or "").strip()
                size = (cut.get("size") or "").strip()
                seg_cuts.append({
                    "rel": rel,
                    "exists": exists,
                    "chars": chars,
                    "frame": frame_desc,
                    "shot": shot,
                    "camera": camera,
                    "size": size,
                    "label": f"段{si}·镜{cj}",
                })
                total_frames += 1
            seg_blocks.append({
                "idx": si,
                "agnes": agnes,
                "cuts": seg_cuts,
            })

        ep_sections.append({
            "idx": idx,
            "code": ep_code,
            "folder": folder,
            "scene": scene_name,
            "segs": seg_blocks,
        })

    # 渲染 HTML
    html = render_html(ep_sections, nav_items, total_frames)
    with open(OUT_HTML, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"已生成: {OUT_HTML}")
    print(f"集数: {len(ep_sections)} | 帧总数: {total_frames}")


def render_html(ep_sections, nav_items, total_frames):
    nav_html = "\n".join(
        f'<a class="nav-item" href="#ep{idx}">第{idx}集<span class="nav-scene">{scene}</span></a>'
        for idx, ep_code, scene in nav_items
    )

    sections_html = ""
    for ep in ep_sections:
        segs_html = ""
        for seg in ep["segs"]:
            agnes = seg["agnes"]
            agnes_html = f'<div class="seg-agnes">{agnes}</div>' if agnes else ""
            cuts_html = ""
            for cut in seg["cuts"]:
                chars = " · ".join(cut["chars"]) if cut["chars"] else "无人物"
                meta = " · ".join(filter(None, [cut["size"], cut["camera"], cut["shot"]]))
                caption = cut["frame"] or ""
                if cut["exists"]:
                    img_tag = f'<img loading="lazy" src="{cut["rel"]}" alt="{cut["label"]}" onclick="openLightbox(this.src, this.alt)">'
                else:
                    img_tag = f'<div class="missing">图片缺失</div>'
                cuts_html += f'''
                <div class="cut">
                  <div class="thumb">{img_tag}</div>
                  <div class="cut-meta">
                    <span class="cut-label">{cut["label"]}</span>
                    <span class="cut-chars">{chars}</span>
                  </div>
                  <div class="cut-desc">{caption}</div>
                  <div class="cut-tech">{meta}</div>
                </div>'''
            segs_html += f'''
            <div class="segment">
              <div class="seg-head">段 {seg["idx"]}</div>
              {agnes_html}
              <div class="cuts">{cuts_html}</div>
            </div>'''
        sections_html += f'''
        <section class="episode" id="ep{ep['idx']}">
          <div class="ep-head">
            <h2>第 {ep['idx']} 集 <span class="ep-code">{ep['code']}</span></h2>
            <span class="ep-scene">场景：{ep['scene']}</span>
          </div>
          <div class="segments">{segs_html}</div>
        </section>'''

    return f'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>《平安如意渡仙途》分集关键帧汇总</title>
<style>
  :root {{
    --bg: #0f1115; --panel: #171a21; --panel2:#1f232c; --line:#2a2f3a;
    --text:#e6e9ef; --sub:#9aa3b2; --accent:#6ea8fe; --accent2:#c084fc;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; background:var(--bg); color:var(--text);
    font-family: "PingFang SC","Microsoft YaHei",system-ui,sans-serif; }}
  header {{ padding:24px 28px 16px; border-bottom:1px solid var(--line);
    background:linear-gradient(180deg,#1a1f29,#0f1115); position:sticky; top:0; z-index:20; }}
  header h1 {{ margin:0 0 4px; font-size:22px; letter-spacing:1px; }}
  header .meta {{ color:var(--sub); font-size:13px; }}
  nav {{ display:flex; flex-wrap:wrap; gap:8px; margin-top:14px; }}
  .nav-item {{ display:flex; flex-direction:column; align-items:center; gap:2px;
    padding:8px 14px; background:var(--panel2); border:1px solid var(--line);
    border-radius:10px; color:var(--text); text-decoration:none; font-size:14px; min-width:64px; }}
  .nav-item:hover {{ border-color:var(--accent); color:var(--accent); }}
  .nav-scene {{ font-size:11px; color:var(--sub); }}
  main {{ padding:8px 28px 60px; }}
  .episode {{ margin:32px 0; }}
  .ep-head {{ display:flex; align-items:baseline; gap:14px; border-left:4px solid var(--accent);
    padding-left:12px; margin:24px 0 12px; }}
  .ep-head h2 {{ margin:0; font-size:20px; }}
  .ep-code {{ color:var(--sub); font-size:14px; font-weight:400; }}
  .ep-scene {{ color:var(--accent2); font-size:14px; }}
  .segment {{ background:var(--panel); border:1px solid var(--line); border-radius:12px;
    padding:14px 16px; margin:14px 0; }}
  .seg-head {{ font-weight:600; color:var(--accent); margin-bottom:6px; font-size:15px; }}
  .seg-agnes {{ color:var(--sub); font-size:12.5px; margin-bottom:10px; line-height:1.5;
    background:var(--panel2); padding:8px 10px; border-radius:8px; }}
  .cuts {{ display:grid; grid-template-columns:repeat(3,1fr); gap:12px; }}
  @media(max-width:1100px){{ .cuts{{grid-template-columns:repeat(2,1fr);}} }}
  @media(max-width:680px){{ .cuts{{grid-template-columns:1fr;}} }}
  .cut {{ background:var(--panel2); border:1px solid var(--line); border-radius:10px;
    overflow:hidden; display:flex; flex-direction:column; }}
  .thumb {{ aspect-ratio:16/9; background:#000; display:flex; align-items:center; justify-content:center; cursor:pointer; }}
  .thumb img {{ width:100%; height:100%; object-fit:cover; display:block; }}
  .thumb .missing {{ color:var(--sub); font-size:13px; }}
  .cut-meta {{ display:flex; justify-content:space-between; padding:8px 10px 2px; font-size:12.5px; }}
  .cut-label {{ color:var(--accent); font-weight:600; }}
  .cut-chars {{ color:var(--sub); }}
  .cut-desc {{ padding:0 10px 6px; font-size:12px; color:var(--text); line-height:1.5;
    max-height:54px; overflow:hidden; }}
  .cut-tech {{ padding:0 10px 10px; font-size:11px; color:var(--sub); }}
  /* lightbox */
  #lb {{ position:fixed; inset:0; background:rgba(0,0,0,.9); display:none;
    align-items:center; justify-content:center; z-index:50; }}
  #lb img {{ max-width:94vw; max-height:90vh; border-radius:8px; }}
  #lb {{ cursor:zoom-out; }}
</style>
</head>
<body>
<header>
  <h1>《平安如意渡仙途》· 分集关键帧汇总</h1>
  <div class="meta">共 {len(ep_sections)} 集 · {total_frames} 张关键帧 · 点击缩略图查看大图</div>
  <nav>{nav_html}</nav>
</header>
<main>
{sections_html}
</main>
<div id="lb" onclick="this.style.display='none'"><img id="lbimg" src=""></div>
<script>
function openLightbox(src, alt){{
  document.getElementById('lbimg').src = src;
  document.getElementById('lbimg').alt = alt;
  document.getElementById('lb').style.display = 'flex';
}}
document.addEventListener('keydown', e => {{ if(e.key==='Escape') document.getElementById('lb').style.display='none'; }});
</script>
</body>
</html>'''


if __name__ == "__main__":
    main()
