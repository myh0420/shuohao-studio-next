# -*- coding: utf-8 -*-
"""delivery_page.py — 成片交付页（单文件离线 HTML）。

为什么单独一页（2026-12-17）：
    report.html 是**制作台**（22 道门、批次、QC、剧本），给合作方/客户看太重，
    而且它的「成片」面板只认 final/episodes.json——⑫还没跑时整页是空的。
    这里出一份**只讲结果**的页面：分集播放、规格核验（画幅/时长）、下载、缺件清单，
    双击即开、零外链、无后端。

数据来源（全部只读）：
    storyboard/board.json   集号、段序、段秒数、画幅
    final/E##_final.mp4     ⑫ 成片（优先）
    frames/episodes/E##.mp4 ⑪ 合集
    frames/<seg>.mp4        ⑨ 单段（没有整集时的分段预览）
    frames/E##/manifest.json 关键帧（取第一张当封面）

规格核验：有 ffprobe 就实测分辨率/时长并与声明值对账（画幅、总时长误差 >2s 记差异）；
没有 ffprobe 就只报声明值，不假装验过。
"""
import json
import os
import subprocess
import time
from pathlib import Path

# 时长对账容差（秒）：合集/成片可能因帧对齐差几帧，2s 内不算差异。
DURATION_TOL = 2.0


def _esc(t):
    return (str(t if t is not None else "")
            .replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def _read_json(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except Exception:
        return None


def _fmt_size(n):
    n = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%.0f %s" if unit == "B" else "%.1f %s") % (n, unit)
        n /= 1024.0
    return ""


def _fmt_dur(s):
    try:
        s = float(s)
    except (TypeError, ValueError):
        return "-"
    return "%d:%05.2f" % (int(s // 60), s % 60)


def probe(path):
    """ffprobe 实测 (width, height, duration)；不可用/失败返回 None。"""
    try:
        from grade_concat import _find_ffprobe  # scripts/ 在 sys.path
    except Exception:
        return None
    exe = _find_ffprobe()
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "-v", "error", "-select_streams", "v:0",
                            "-show_entries", "stream=width,height:format=duration",
                            "-of", "json", str(path)],
                           capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            return None
        data = json.loads(r.stdout or "{}")
        st = (data.get("streams") or [{}])[0]
        w, h = int(st.get("width") or 0), int(st.get("height") or 0)
        dur = float((data.get("format") or {}).get("duration") or 0)
        return {"width": w, "height": h, "duration": dur} if w and h else None
    except Exception:
        return None


def _seg_seconds(seg):
    """段的秒数：段上有就取，没有就按镜累加（board.json 的秒数写在 cut 上）。"""
    try:
        v = float(seg.get("seconds") or 0)
    except (TypeError, ValueError):
        v = 0.0
    if not v:
        for c in (seg.get("cuts") or []):
            try:
                v += float(c.get("seconds") or 0)
            except (TypeError, ValueError):
                continue
    return round(v, 2)


def spec_of(board, cfg=None):
    """交付规格：集数 / 段数 / 声明总时长 / 画幅 / 分辨率。"""
    board = board or {}
    eps = [e for e in (board.get("episodes") or []) if isinstance(e, dict)]
    segs = [s for e in eps for s in (e.get("segments") or []) if isinstance(s, dict)]
    total = 0.0
    for s in segs:
        total += _seg_seconds(s)
    return {
        "episodes": len(eps),
        "segments": len(segs),
        "seconds": round(total, 2),
        "aspectRatio": board.get("aspectRatio") or "",
        "resolution": (cfg or {}).get("default_resolution") or "",
        "title": board.get("source") or "",
    }


def _rel(p, root):
    try:
        return os.path.relpath(str(p), str(root)).replace("\\", "/")
    except Exception:
        return str(p)


def collect(run_root):
    """扫描一集的可用素材。返回 {spec, episodes:[...], counts:{...}}。"""
    root = Path(run_root)
    board = _read_json(root / "storyboard" / "board.json") or {}
    spec = spec_of(board, _read_json(root / "params.json") or {})
    episodes = []
    for ep in (board.get("episodes") or []):
        if not isinstance(ep, dict):
            continue
        no = ep.get("ep")
        try:
            no = int(no)
        except (TypeError, ValueError):
            continue
        segs = [s for s in (ep.get("segments") or []) if isinstance(s, dict)]
        seg_entries = []
        for s in segs:
            sid = s.get("id") or ""
            mp4 = root / "frames" / ("%s.mp4" % sid)
            seg_entries.append({
                "id": sid,
                "seconds": _seg_seconds(s),
                "video": mp4 if mp4.exists() else None,
            })
        cands = [root / "final" / ("E%02d_final.mp4" % no),
                 root / "frames" / "episodes" / ("E%02d.mp4" % no)]
        full = next((p for p in cands if p.exists()), None)
        poster = None
        for s in segs:
            sid = s.get("id") or ""
            for name in ("-c1_thumb.webp", "-c1.png", "-c1_thumb.png"):
                p = root / "frames" / ("%s%s" % (sid, name))
                if p.exists():
                    poster = p
                    break
            if poster:
                break
        subs = [root / "final" / ("E%02d_final.srt" % no),
                root / "final" / ("E%02d.srt" % no)]
        sub = next((p for p in subs if p.exists()), None)
        episodes.append({
            "ep": no,
            "segments": seg_entries,
            "declared_seconds": sum(_seg_seconds(s) for s in segs),
            "video": full,
            "video_kind": ("成片" if full and full.parent.name == "final" else "合集") if full else "",
            "poster": poster,
            "subtitle": sub,
            "probe": probe(full) if full else None,
        })
    counts = {
        "final": len(list((root / "final").glob("*_final.mp4"))) if (root / "final").exists() else 0,
        "concat": len(list((root / "frames" / "episodes").glob("E*.mp4")))
        if (root / "frames" / "episodes").exists() else 0,
        "segments": len(list((root / "frames").glob("E*-*.mp4"))),
        "keyframes": sum(len(_read_json(p) or {}) for p in (root / "frames").glob("E*/manifest.json")),
    }
    return {"spec": spec, "episodes": episodes, "counts": counts}


def _spec_check(episodes, spec):
    """实测 vs 声明：画幅按宽高比核，时长按段合计核。返回 [(ep, kind, msg)]。"""
    issues = []
    want = str(spec.get("aspectRatio") or "")
    for e in episodes:
        pr = e.get("probe")
        if not pr:
            continue
        w, h = pr["width"], pr["height"]
        if want == "16:9" and not (w / float(h) > 1.6):
            issues.append((e["ep"], "画幅", "实测 %dx%d，声明 16:9" % (w, h)))
        elif want == "9:16" and not (h / float(w) > 1.6):
            issues.append((e["ep"], "画幅", "实测 %dx%d，声明 9:16" % (w, h)))
        dec = e.get("declared_seconds") or 0
        if dec and abs(pr["duration"] - dec) > DURATION_TOL:
            issues.append((e["ep"], "时长", "实测 %.1fs，分镜合计 %.1fs" % (pr["duration"], dec)))
    return issues


def _nav_html(root, out):
    """交付页顶部的「同目录其他页面」导航（只列真的存在的文件）。

    交付页是用户最先打开的那一页，但分镜看板/制作台报告/QC 报告以前只能去
    run 目录里翻。这里用相对路径串起来，整目录拷走也照样能点。
    """
    items = [
        ("storyboard/board.html", "🖼 分镜看板", "逐镜时间码 + 首帧/运动双段提示词"),
        ("animatic/index.html", "🎞 动态预览", "逐镜首帧按分镜秒数拼成的无声预览，先看节奏"),
        ("submission/index.html", "📤 投稿包", "逐集封面 + 标题/简介/标签 + 平台规格核对"),
        ("report.html", "📄 制作台报告", "22 道门 / 批次 / QC / 剧本"),
        ("qc-report.html", "🔍 QC 报告", "质检不通过的镜头与扣分原因"),
        ("frames/episodes.html", "🎬 合集页", "各集合集视频一览"),
        ("storyboard/storyboard-report.html", "🎬 分镜报告", "分镜成套报表"),
    ]
    links = []
    for rel, label, tip in items:
        if (Path(root) / rel).is_file():
            links.append('<a href="%s" title="%s">%s</a>'
                         % (_esc(rel), _esc(tip), _esc(label)))
    return ('<nav class="nav">%s</nav>' % "".join(links)) if links else ""


def render(run_root, out=None):
    root = Path(run_root)
    data = collect(root)
    spec = data["spec"]
    episodes = data["episodes"]
    counts = data["counts"]
    issues = _spec_check(episodes, spec)
    out = Path(out) if out else root / "delivery.html"
    title = spec.get("title") or root.name

    have_full = [e for e in episodes if e["video"]]
    missing = [e for e in episodes if not e["video"]]
    cards = []
    for e in episodes:
        no = e["ep"]
        badge = ('<span class="ok">%s</span>' % e["video_kind"]) if e["video"] else '<span class="bad">未合成整集</span>'
        info = "%d 段 · 分镜合计 %ss" % (len(e["segments"]), ("%.0f" % e["declared_seconds"]))
        if e.get("probe"):
            info += " · 实测 %s · %dx%d" % (_fmt_dur(e["probe"]["duration"]),
                                            e["probe"]["width"], e["probe"]["height"])
        player = ""
        if e["video"]:
            poster = (' poster="%s"' % _esc(_rel(e["poster"], out.parent))) if e["poster"] else ""
            size = _fmt_size(e["video"].stat().st_size)
            player = ('<video controls preload="metadata"%s><source src="%s" type="video/mp4"></video>'
                      % (poster, _esc(_rel(e["video"], out.parent))))
            links = ['<a href="%s" download>下载%s（%s）</a>' % (
                _esc(_rel(e["video"], out.parent)), e["video_kind"], size)]
            if e["subtitle"]:
                links.append('<a href="%s" download>字幕 SRT</a>' % _esc(_rel(e["subtitle"], out.parent)))
        else:
            # 没有整集：按段列出可播的小播放器（默认折叠，避免一屏几十个 video 元素）
            seg_items = []
            for s in e["segments"]:
                if s["video"]:
                    seg_items.append(
                        '<div class="seg"><div class="seed">%s · %ss</div>'
                        '<video controls preload="none"><source src="%s" type="video/mp4"></video>'
                        '<a class="dl" href="%s" download>下载本段</a></div>'
                        % (_esc(s["id"]), _esc(s["seconds"]), _esc(_rel(s["video"], out.parent)),
                           _esc(_rel(s["video"], out.parent))))
                else:
                    seg_items.append('<div class="seg miss"><div class="seed">%s · %ss</div>'
                                     '<div class="dim">该段视频未生成</div></div>'
                                     % (_esc(s["id"]), _esc(s["seconds"])))
            ok_n = sum(1 for s in e["segments"] if s["video"])
            player = ('<details><summary>分段预览（%d/%d 段已出）</summary><div class="segs">%s</div></details>'
                      % (ok_n, len(e["segments"]), "".join(seg_items)))
            links = ['<span class="dim">整集未合成，可展开分段预览逐段下载</span>'] if ok_n else []
        cards.append(
            '<section class="card"><div class="head"><h2>E%02d</h2>%s<span class="meta">%s</span></div>%s'
            '<div class="links">%s</div></section>'
            % (no, badge, _esc(info), player, " · ".join(links) or '<span class="dim">无可下载文件</span>'))

    issue_html = ("".join('<li>E%02d %s：%s</li>' % (i[0], _esc(i[1]), _esc(i[2])) for i in issues)
                  or '<li class="dim">未发现规格差异（有 ffprobe 的集已实测；无 ffprobe 时只显示声明值）</li>')
    spec_bits = [
        '画幅 <b>%s</b>' % _esc(spec.get("aspectRatio") or "-"),
        '集数 <b>%d</b>' % spec.get("episodes", 0),
        '段数 <b>%d</b>' % spec.get("segments", 0),
        '声明总时长 <b>%s</b>' % _esc(_fmt_dur(spec.get("seconds") or 0)),
    ]
    if spec.get("resolution"):
        spec_bits.append('分辨率档 <b>%s</b>' % _esc(spec["resolution"]))
    # ⑦ 锁定的交付规格（有锁才显示；与眼前 board 不一致就点出来，说明中途被改过）
    try:
        import delivery_spec as DS
        _lock = DS.load(root / "storyboard")
    except Exception:
        _lock = None
    if _lock:
        _lock_txt = "%d 集 / %s" % (_lock.get("episode_count", 0),
                                    _lock.get("aspectRatio") or "-")
        _same = (_lock.get("episode_count") == spec.get("episodes")
                 and _lock.get("aspectRatio") == (spec.get("aspectRatio") or ""))
        spec_bits.append('规格锁 <b>%s</b>%s' % (
            _esc(_lock_txt), "" if _same else ' <span class="bad">与当前分镜不一致</span>'))
    hit = '<span class="ok">%d 集有整集成片</span>' % len(have_full)
    if missing:
        hit += ' <span class="bad">%d 集未合成：%s</span>' % (
            len(missing), "、".join("E%02d" % m["ep"] for m in missing[:8])
            + (" …" if len(missing) > 8 else ""))

    html = TEMPLATE
    for k, v in {
        "__TITLE__": _esc(title), "__SPEC__": " · ".join(spec_bits), "__HIT__": hit,
        "__ISSUES__": issue_html, "__CARDS__": "".join(cards) or '<div class="dim">没有分集数据（board.json 缺失？）</div>',
        "__FINAL__": str(counts["final"]), "__CONCAT__": str(counts["concat"]),
        "__SEGS__": str(counts["segments"]), "__KF__": str(counts["keyframes"]),
        "__NAV__": _nav_html(root, out),
        "__GEN__": time.strftime("%Y-%m-%d %H:%M:%S"),
    }.items():
        html = html.replace(k, v)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    return {"path": out, "issues": issues, "have_full": len(have_full),
            "missing": [m["ep"] for m in missing], "counts": counts}


TEMPLATE = """<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>__TITLE__ · 成片交付</title>
<style>
:root{--bg:#0b0d11;--card:#141821;--line:#222a38;--fg:#e6ebf3;--dim:#8b97a8;--accent:#ff6a3d;--ok:#59d19b;--bad:#ff6b7a}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:14px/1.6 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
header{padding:26px 28px 14px;border-bottom:1px solid var(--line)}
h1{margin:0 0 8px;font-size:22px;letter-spacing:.5px}
.spec{color:var(--dim);font-size:13px}.spec b{color:var(--fg);font-weight:600}
.hit{margin-top:6px;font-size:13px}
main{padding:20px 28px 40px;display:grid;gap:16px;grid-template-columns:repeat(auto-fill,minmax(360px,1fr))}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px}
.head{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px}
.head h2{margin:0;font-size:16px}.meta{color:var(--dim);font-size:12px}
video{width:100%;border-radius:8px;background:#000;display:block}
.ok{color:var(--ok)}.bad{color:var(--bad)}.dim{color:var(--dim);font-size:13px}
.links{margin-top:10px;font-size:13px}.links a{color:var(--accent);text-decoration:none;margin-right:8px}
details{margin-top:6px}summary{cursor:pointer;color:var(--dim);font-size:13px}
.segs{display:grid;gap:10px;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));margin-top:10px}
.seg{border:1px solid var(--line);border-radius:8px;padding:6px}.seed{font-size:12px;color:var(--dim);margin-bottom:4px}
.seg .dl{display:inline-block;margin-top:4px;font-size:12px;color:var(--accent);text-decoration:none}
.seg.miss{opacity:.6}
.panel{margin:0 28px 18px;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px}
.panel h3{margin:0 0 8px;font-size:14px}.panel ul{margin:0;padding-left:18px}
table{border-collapse:collapse;font-size:13px}td{padding:2px 14px 2px 0;color:var(--dim)}td b{color:var(--fg)}
footer{padding:0 28px 30px;color:var(--dim);font-size:12px}
.nav{padding:10px 28px;border-bottom:1px solid var(--line);display:flex;gap:10px;flex-wrap:wrap}
.nav a{color:var(--accent);text-decoration:none;font-size:13px;border:1px solid var(--line);border-radius:999px;padding:4px 12px}
.nav a:hover{border-color:var(--accent)}
</style></head><body>
<header>
  <h1>__TITLE__ · 成片交付</h1>
  <div class="spec">__SPEC__</div>
  <div class="hit">__HIT__</div>
</header>
__NAV__
<div class="panel"><h3>规格核验（声明 vs 实测）</h3><ul>__ISSUES__</ul></div>
<main>__CARDS__</main>
<div class="panel"><h3>交付清单</h3><table>
<tr><td>成片（final/*_final.mp4）</td><td><b>__FINAL__</b></td></tr>
<tr><td>合集（frames/episodes/*.mp4）</td><td><b>__CONCAT__</b></td></tr>
<tr><td>单段视频（frames/E##-*.mp4）</td><td><b>__SEGS__</b></td></tr>
<tr><td>关键帧（manifest 条目）</td><td><b>__KF__</b></td></tr>
</table></div>
<footer>生成于 __GEN__ · 本页零外链，可整目录拷走；视频用相对路径引用，同级移动不失效。</footer>
</body></html>
"""


def main(argv=None):
    import sys
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print("用法：python webapp/delivery_page.py <run 目录> [输出 html]")
        return 2
    run = Path(argv[0])
    out = Path(argv[1]) if len(argv) > 1 else None
    res = render(run, out)
    print("交付页：%s" % res["path"])
    print("成片 %d 集，未合成 %d 集，规格差异 %d 项"
          % (res["have_full"], len(res["missing"]), len(res["issues"])))
    return 0


if __name__ == "__main__":
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    sys.exit(main())
