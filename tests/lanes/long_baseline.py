# -*- coding: utf-8 -*-
"""长片基线：同一张表连跑 1080 / 整片 4K / 按镜 4K，把耗时、体积、帧预算落成一份账。

P128 从 `.tmp/p127_long.py` 转正（那一版写死 40 秒 8 镜，换一张表就得改代码）。
转正的理由很直接：这张表是"按镜 4K 到底值不值"的唯一实测来源，每批都要复跑，
写死在临时目录里等于每批重写一遍，而重写就会漏掉上次的取数口径。

用法：
    python tests/lanes/long_baseline.py --sec 40 --shots 8
    python tests/lanes/long_baseline.py --sec 18 --shots 5 --rounds 1080,4khi --doc docs/P128/long18.json
    python tests/lanes/long_baseline.py --sec 40 --shots 8 --hi 3,6      # 指定点名镜而不是 auto
    python tests/lanes/long_baseline.py --sec 40 --shots 8 --rounds 4khi --reuse-out   # 只补跑一轮

服务要在 8799 上跑着（脚本只提交、轮询、量 mp4，不自己拉管线）。
"""
from __future__ import annotations

import argparse
import json
import time
import urllib.request
from pathlib import Path

BASE = "http://127.0.0.1:8799"
ROOT = Path(__file__).resolve().parents[2]

# 镜型轮换：一张表里把六种镜头都用上，4K 值不值才不是只看标题镜
KINDS = ("title", "bars", "quote", "kpi", "steps", "kpi2")


def make_edit(sec=40.0, shots=8, tag="长片基线"):
    """按"总秒数 / 镜数"均分，生成一张每种镜型都出现过的表。"""
    sec = float(sec)
    shots = max(1, int(shots))
    dur = round(sec / shots, 3)
    rows = []
    for i in range(shots):
        k = KINDS[i % len(KINDS)]
        if k == "title":
            rows.append({"type": "title", "dur": dur, "title": "%s：第 %d 镜" % (tag, i + 1),
                         "kicker": "基线", "sub": "%d 秒 %d 镜实测" % (int(sec), shots)})
        elif k == "bars":
            rows.append({"type": "bars", "dur": dur, "title": "钱花在哪三处",
                         "items": [{"k": "真渲", "v": 0.62}, {"k": "放大", "v": 0.21},
                                   {"k": "合成", "v": 0.17}]})
        elif k == "quote":
            rows.append({"type": "quote", "dur": dur,
                         "text": "省不省时间看真渲帧数占了多少，不是片子有多长", "by": "基线"})
        elif k == "kpi":
            rows.append({"type": "kpi", "dur": dur, "num": str(shots), "label": "镜",
                         "cap": "挑几镜真渲"})
        elif k == "steps":
            rows.append({"type": "steps", "dur": dur, "title": "三轮怎么跑",
                         "items": ["1080 拿基线", "整片 4K 拿上限", "按镜 4K 比比例"]})
        else:
            rows.append({"type": "kpi", "dur": dur, "num": "30", "label": "真渲占比上限",
                         "unit": "%", "cap": "帧预算卡死"})
    return {"title": tag, "shots": rows}


def post(path, obj, timeout=120):
    data = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def get(path, timeout=60):
    with urllib.request.urlopen(BASE + path, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def run(edit, scale, out_dir, hi="", budget=2400, reuse_out=False, denoise=""):
    cfg = {
        "lane": "codev",
        "codev_edit": json.dumps(edit, ensure_ascii=False),
        "aspect_ratio": "9:16",
        "codev_style": "signal",
        "codev_fps": 30,
        "codev_music": 1,
        "codev_music_intensity": 0.6,
        "codev_music_bed": "auto",
        "codev_sfx": 1,
        "codev_sfx_kit": "auto",
        "codev_scale": scale,
        "codev_voice": 0,
        "codev_gate": 0,
        "output_dir": out_dir,
        "reuse": True,
        "resume": True,
    }
    # P129：降噪开关随提交带上。留空 = 不给这个键（后端默认 light），
    # 这样"老账（没这个键）"和"新账（light）"在同一档上可直接并排。
    if denoise:
        cfg["codev_denoise"] = denoise
    if hi:
        cfg["codev_hi_shots"] = hi
    if reuse_out:
        cfg["reuse_out"] = True
    d = post("/api/run", cfg)
    jid = d.get("id")
    tag = ("%dK" % (scale * 2)) + (("·hi=" + hi) if hi else "")
    print("[%s] submitted %s" % (tag, jid), flush=True)
    t0 = time.time()
    marks, last, st = [], "", {}
    while time.time() - t0 < budget:
        st = get("/api/job/" + jid)
        cur = st.get("status") or ""
        steps = st.get("steps") or []
        name = (steps[-1].get("name") if steps else "") or ""
        now = name + "/" + cur
        if now != last:
            marks.append({"at": round(time.time() - t0, 1), "step": name, "status": cur})
            print("  %6.1fs  %s" % (time.time() - t0, now), flush=True)
            last = now
        if cur in ("done", "error", "failed"):
            break
        time.sleep(2)
    cost = round(time.time() - t0, 1)
    fin = st.get("final") or {}
    c4 = ""
    for s in (st.get("steps") or []):
        if (s.get("name") or "").startswith("C4"):
            c4 = s.get("stdout") or ""
    return {"scale": scale, "hi": hi, "job": jid, "status": st.get("status"),
            "sec": cost, "marks": marks, "c4": c4,
            "bytes": fin.get("mp4_bytes") or fin.get("bytes"),
            "w": fin.get("w"), "h": fin.get("h"),
            "err": (st.get("error") or "")[:300]}


def fill_mp4(row, out_dir):
    """`/api/job/<id>` 的 final 不带 w/h/bytes（P127 踩过），用 ffprobe 量盘上那条补账。"""
    import subprocess
    final = Path(out_dir) / "final"
    if not final.is_dir():
        return row
    cands = sorted(final.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not cands:
        return row
    p = cands[0]
    try:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                            "-show_entries", "stream=width,height", "-of",
                            "json", str(p)], capture_output=True, text=True, timeout=60)
        st = (json.loads(r.stdout or "{}").get("streams") or [{}])[0]
        row["w"], row["h"] = st.get("width"), st.get("height")
    except Exception:
        pass
    try:
        row["bytes"] = p.stat().st_size
    except OSError:
        pass
    row["mp4"] = str(p.relative_to(ROOT)) if p.is_relative_to(ROOT) else str(p)
    return row


def frame_diff(hi_dir, lo_dir, n, hi_idx):
    from PIL import Image
    rows = []
    for i in sorted(set([0, n // 4, n // 2, (3 * n) // 4, n - 2])):
        p4 = Path(hi_dir) / ("%05d.jpg" % i)
        p1 = Path(lo_dir) / ("%05d.jpg" % i)
        if not (p4.is_file() and p1.is_file()):
            rows.append({"i": i, "why": "缺帧"})
            continue
        a = Image.open(p4).convert("L").resize((270, 480))
        b = Image.open(p1).convert("L").resize((270, 480))
        pa, pb = a.load(), b.load()
        s = 0
        for y in range(0, 480, 2):
            for x in range(0, 270, 2):
                s += abs(pa[x, y] - pb[x, y])
        rows.append({"i": i, "diff": round(s / float(135 * 240), 2),
                     "size4k": list(Image.open(p4).size),
                     "in_hi": i in hi_idx})
    return rows


def _ssim_of(a, b):
    """两条成片之间的全片 SSIM（0–1，1 = 看不出差别）。

    P130 加了这一项，顺手把 `volume_probe.ssim` 抄成这里的一份——不是不爱复用，
    是这个脚本要能被单独拷走跑（P128 起它就成了"长片基线"的口径本身），
    少一个同目录依赖就少一次"import 不到"。
    """
    import re as _re
    import subprocess
    try:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(a), "-i", str(b),
                            "-lavfi", "ssim", "-f", "null", "-"],
                           capture_output=True, text=True, timeout=600)
    except Exception:
        return None
    m = _re.search(r"All:([0-9.]+)", (r.stderr or "") + (r.stdout or ""))
    return float(m.group(1)) if m else None


def compare_docs(doc, compare, vs_path, doc_p):
    """P129：把"这一版 vs 上一版"算成一张并排表。

    `compare` 是 --compare 的值："" 表示不比；"auto" 表示自己找同目录最近一份账
    （跳过 doc_p 自己）；其它值当作路径。`vs_path`（--vs）优先，给了就用它。
    只比 scale 与 hi 都相同的那一轮：1080 和 4K 比出来的"快了多少"没有意义，
    而 hi=auto 与 hi="" 也不是一回事（一个只真渲四镜，一个整片渲）。
    返回 {"doc": 上一份账的相对路径, "when": 它的时刻, "rows": [...]}；找不到/读不了返回 {}。
    """
    want = str(vs_path or "").strip()
    if not want and str(compare or "").strip():
        want = str(compare).strip()
        if want == "auto":
            cands = []
            try:
                for p in sorted(doc_p.parent.glob("*.json")):
                    if p.resolve() == doc_p.resolve():
                        continue
                    try:
                        j = json.loads(p.read_text(encoding="utf-8"))
                    except Exception:                         # noqa: BLE001
                        continue
                    if isinstance(j, dict) and isinstance(j.get("runs"), list) and j.get("when"):
                        cands.append((str(j.get("when")), p))
            except Exception:                                 # noqa: BLE001
                cands = []
            if not cands:
                print("compare: 同目录没有可比的账", flush=True)
                return {}
            want = str(sorted(cands, key=lambda x: x[0])[-1][1])
    if not want:
        return {}
    try:
        old = json.loads(Path(want).read_text(encoding="utf-8"))
    except Exception as e:                                    # noqa: BLE001
        print("compare: 读不了上一份账 %s" % str(e)[:120], flush=True)
        return {}
    if not isinstance(old, dict) or not isinstance(old.get("runs"), list):
        print("compare: 上一份账里没有 runs", flush=True)
        return {}
    ole = {}
    for r in old["runs"]:
        if isinstance(r, dict):
            ole[((r.get("scale") or 1), str(r.get("hi") or ""))] = r
    rows = []
    for r in doc["runs"]:
        k = ((r.get("scale") or 1), str(r.get("hi") or ""))
        o = ole.get(k)
        if not o:
            continue
        row = {"scale": k[0], "hi": k[1],
               "sec_old": o.get("sec"), "sec_new": r.get("sec"),
               "bytes_old": o.get("bytes"), "bytes_new": r.get("bytes"),
               "denoise_old": o.get("denoise") or "（未记）", "denoise_new": r.get("denoise") or "light"}
        try:
            if o.get("sec") and r.get("sec"):
                row["sec_pct"] = round(100.0 * (float(r["sec"]) - float(o["sec"]))
                                       / float(o["sec"]), 1)
            if o.get("bytes") and r.get("bytes"):
                row["bytes_pct"] = round(100.0 * (float(r["bytes"]) - float(o["bytes"]))
                                         / float(o["bytes"]), 1)
        except (TypeError, ValueError, ZeroDivisionError):
            pass
        # P130：画质差。前几批的并排表只讲"快了多少、小了多少"，但体积小一半有可能是
        # 把细节一起抹了——P129 两档的结论就靠这种对照才站得住。这里对两趟成片算一次
        # 全片 SSIM（ffmpeg ssim 滤镜），同 scale+hi 才比，和其余几列同一个口径。
        row["ssim"] = None
        try:
            pa, pb = o.get("mp4"), r.get("mp4")
            if not (pa and pb):
                row["ssim_why"] = "两趟里有一趟没记成片路径（老账没这一列）"
            else:
                _a = Path(pa) if Path(pa).is_absolute() else (ROOT / pa)
                _b = Path(pb) if Path(pb).is_absolute() else (ROOT / pb)
                if not (_a.is_file() and _b.is_file()):
                    row["ssim_why"] = "成片已经不在盘上了"
                else:
                    row["ssim"] = _ssim_of(_a, _b)
                    if row["ssim"] is None:
                        row["ssim_why"] = "ffmpeg 没报出 All: 数"
        except Exception as e:                                # noqa: BLE001
            row["ssim_why"] = "算画质失败：%s" % str(e)[:80]
        rows.append(row)
    try:
        rel = str(Path(want).resolve().relative_to(ROOT))
    except Exception:                                         # noqa: BLE001
        rel = str(want)
    if not rows:
        print("compare: 没有同 scale+hi 的一轮可比（上一份：%s）" % rel, flush=True)
    return {"doc": rel, "when": old.get("when"), "rows": rows}


def _first_mp4(d):
    """一个 run 目录的成片：final 下先找 E01.mp4 / preview.mp4，再退到任何一个 mp4。"""
    f = Path(d) / "final"
    for nm in ("E01.mp4", "preview.mp4"):
        if (f / nm).is_file():
            return f / nm
    if f.is_dir():
        for p in sorted(f.glob("*.mp4")):
            return p
    return None


def _run_meta(d):
    """从 run 目录里挑出"这版是哪个参数"：scale / hi / denoise。

    只读盘上的账（先 codev_report.json，再 run.json）；读不到就是空——
    宁可这一行少两列，也不要给并排表编参数。
    """
    out = {}
    for nm in ("codev_report.json", "run.json"):
        try:
            j = json.loads((Path(d) / nm).read_text(encoding="utf-8"))
        except Exception:
            continue
        # 报告的参数在 `info` 里（P129 的降噪记的是 denoise_mode，尺寸记 size）。
        info = j.get("info") if isinstance(j.get("info"), dict) else {}
        for src in (info, j):
            for k in ("scale", "hi", "hi_shots", "denoise", "denoise_mode"):
                v = src.get(k)
                if v not in (None, "", 0):
                    kk = "denoise" if k == "denoise_mode" else k
                    out.setdefault(kk, v)
            sz = src.get("size")
            if isinstance(sz, list) and len(sz) == 2 and "scale" not in out:
                try:
                    out["scale"] = 2 if int(sz[0]) >= 2000 else 1
                except Exception:
                    pass
        if out:
            break
    return out


def ssim_pair_dirs(a_dir, b_dir):
    """P131：只算两个 run 目录成片的 SSIM，把摘要写 `logs/long-baseline.json`。

    为什么单独开这个入口：详情页那句"画质掉没掉"要有真数，而"同一张表两个参数"
    这个场景在盘上是现成的（比如同一条表跑了 light 和 off 两趟），拿它算就是
    真并排；反过来在一条 run 里现找"上一版 mp4"是找不到的。
    """
    A, B = Path(a_dir), Path(b_dir)
    if not A.is_absolute():
        A = ROOT / A
    if not B.is_absolute():
        B = ROOT / B
    a_mp4, b_mp4 = _first_mp4(A), _first_mp4(B)
    row = {"scale": None, "hi": None, "ssim": None, "ssim_why": "",
           "denoise_old": "?", "denoise_new": "?", "sec_pct": None,
           "bytes_pct": None, "a": A.name, "b": B.name}
    ma, mb = _run_meta(A), _run_meta(B)
    row["scale"] = ma.get("scale") or mb.get("scale")
    row["hi"] = ma.get("hi_shots") or ma.get("hi") or mb.get("hi_shots") or mb.get("hi")
    row["denoise_old"] = ma.get("denoise") or "?"
    row["denoise_new"] = mb.get("denoise") or "?"
    if a_mp4 is None or b_mp4 is None:
        row["ssim_why"] = "有一边目录里没有成片（final/*.mp4）"
    else:
        sa, sb = a_mp4.stat().st_size, b_mp4.stat().st_size
        if sa and sb:
            row["bytes_pct"] = round((sb - sa) * 100.0 / sa, 2)
        row["ssim"] = _ssim_of(a_mp4, b_mp4)
        if row["ssim"] is None:
            row["ssim_why"] = "ffmpeg 没报出 All: 数（两版尺寸不一致时也会这样）"
    log = ROOT / "logs" / "long-baseline.json"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(json.dumps({"when": time.strftime("%Y-%m-%d %H:%M:%S"),
                               "doc": "pair: %s vs %s" % (A.name, B.name),
                               "rows": [row]}, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    print("SSIM %s（%s vs %s）→ %s" % (
        ("%.4f" % row["ssim"]) if row["ssim"] is not None
        else (row["ssim_why"] or "—"), row["denoise_old"], row["denoise_new"], log))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--sec", type=float, default=40.0, help="整片时长（秒），按 --shots 均分")
    ap.add_argument("--shots", type=int, default=8)
    ap.add_argument("--rounds", default="1080,4k,4khi",
                    help="跑哪几轮：1080 / 4k（整片）/ 4khi（按镜）")
    ap.add_argument("--hi", default="auto", help="按镜 4K 点名哪几镜（默认 auto）")
    ap.add_argument("--doc", default="", help="账落哪（默认 docs/P128/long-<sec>s-<shots>.json）")
    ap.add_argument("--under", default="", help="输出目录前缀（默认 output/_tests/p128）")
    ap.add_argument("--budget", type=int, default=2400, help="单轮最多等多少秒")
    ap.add_argument("--denoise", default="", help="4K 降噪开关：light / off（留空 = 后端默认 light）")
    # P129：和前一份账并排比。为什么需要：这张表每一批都在变（P125 改 4K 单价、
    # P126 加按镜、P127 合并趟、P128 加降噪），但"这版到底比上版快多少 / 小多少"
    # 一直靠人肉把两个 json 打开对着看——数错了也没人发现。--compare 把它固定成口径：
    # 同 scale、同 hi 的那一轮才并排（不同档比出来的数没有意义）。
    ap.add_argument("--compare", nargs="?", const="auto", default="",
                    help="与上一份账并排（--compare 或不给值 = 同目录最近一份；也可给 json 路径）")
    ap.add_argument("--vs", default="", help="--compare 的别名，直接给上一份账的路径")
    # P131：不跑管线、只算两个已经出片的 run 目录的画质差。用途是"同一张表、
    # 只换了一个参数"的那两版——详情页要的那句"画质掉没掉"，来源就是这一步。
    # 不现跑管线的理由很实在：一条 run 目录里只留最后一次成片，新片与旧片比不了；
    # 要真比，就得两趟都留着 mp4，那就只能拿两个 run 目录来比。
    ap.add_argument("--ssim-pair", nargs=2, default=None, metavar=("A", "B"),
                    help="只算两个 run 目录成片的 SSIM，写 logs/long-baseline.json，不跑管线")
    a = ap.parse_args(argv)

    if a.ssim_pair:
        return ssim_pair_dirs(a.ssim_pair[0], a.ssim_pair[1])

    edit = make_edit(a.sec, a.shots)
    under = a.under or "output/_tests/p128"
    tag = "long%gs%ds" % (a.sec, a.shots)
    doc_p = Path(a.doc) if a.doc else (ROOT / "docs" / "P128" / ("long-%gs-%dshot.json"
                                                                % (a.sec, a.shots)))
    rounds = [x.strip() for x in str(a.rounds).split(",") if x.strip()]
    got = {}
    for r in rounds:
        scale, hi, sub = (1, "", "1080") if r == "1080" else (
            (2, "", "4k") if r == "4k" else (2, a.hi, "4khi"))
        out_dir = "%s/%s" % (under, tag + "-" + sub)
        one = run(edit, scale, out_dir, hi=hi, budget=a.budget, denoise=a.denoise)
        got[sub] = fill_mp4(one, ROOT / out_dir)
        got[sub]["denoise"] = a.denoise or "light"
    doc = {"when": time.strftime("%Y-%m-%d %H:%M:%S"),
           "edit_sec": round(float(a.sec), 3), "shots": int(a.shots),
           "dur_per_shot": round(float(a.sec) / max(1, int(a.shots)), 3),
           "runs": [got[k] for k in ("1080", "4k", "4khi") if k in got]}
    hi_doc = {}
    try:
        hi_doc = json.loads((ROOT / under / (tag + "-4khi") / "frames" / "hi.json")
                            .read_text(encoding="utf-8"))
        doc["hi"] = hi_doc
        idx = set()
        for one in (hi_doc.get("hi") or []):
            if one.get("ok"):
                for k in range(int(one.get("n") or 0)):
                    idx.add(int(one.get("f0") or 0) + k)
        n = int(hi_doc.get("frames") or 0) or int(round(a.sec * 30))
        if "1080" in got:
            doc["frame_diff"] = frame_diff(ROOT / under / (tag + "-4khi") / "frames",
                                           ROOT / under / (tag + "-1080") / "frames", n, idx)
    except Exception as e:                        # noqa: BLE001
        doc["hi_err"] = str(e)[:200]
    lo = got.get("1080")
    if lo and lo.get("sec"):
        for k in ("4k", "4khi"):
            if got.get(k):
                doc["ratio_" + k] = round((got[k].get("sec") or 0) / lo["sec"], 2)
        if got.get("4k") and got.get("4khi"):
            doc["save_vs_full"] = round(1.0 - (got["4khi"].get("sec") or 0)
                                        / max(1.0, got["4k"].get("sec") or 1.0), 3)
    # P129：--compare / --vs 与上一份账并排。同 scale、同 hi 才比（不同档没意义）。
    vs = compare_docs(doc, a.compare, a.vs, doc_p)
    if vs:
        doc["vs"] = vs
    doc_p.parent.mkdir(parents=True, exist_ok=True)
    doc_p.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
    # P131：把这次"两版并排"的摘要另存一份到 logs/，详情页才有东西可看。
    # 账在 tests 的产物里等于只有跑脚本的人知道；这条摘要就是"把并排的结论
    # 搬到页面上去"的那一步，只留最近一次（并排的用途是看"改完这版掉了没有"，
    # 不是积累历史曲线——历史在各自的 doc 里）。
    if doc.get("vs"):
        try:
            _rows = []
            for r in doc["vs"].get("rows") or []:
                _rows.append({"scale": r.get("scale"), "hi": r.get("hi"),
                              "ssim": r.get("ssim"), "ssim_why": r.get("ssim_why"),
                              "sec_pct": r.get("sec_pct"), "bytes_pct": r.get("bytes_pct"),
                              "denoise_old": r.get("denoise_old"),
                              "denoise_new": r.get("denoise_new")})
            _log = ROOT / "logs" / "long-baseline.json"
            _log.parent.mkdir(parents=True, exist_ok=True)
            _log.write_text(json.dumps({
                "when": time.strftime("%Y-%m-%d %H:%M:%S"),
                "doc": str(doc_p), "rows": _rows}, ensure_ascii=False, indent=1),
                encoding="utf-8")
            print("并排摘要已写 logs/long-baseline.json（%d 行）" % len(_rows), flush=True)
        except Exception as _e:                              # noqa: BLE001
            print("并排摘要没写进去：%s" % str(_e)[:120], flush=True)
    print(json.dumps({k: doc.get(k) for k in ("ratio_4k", "ratio_4khi", "save_vs_full", "hi_err")
                      if k in doc}, ensure_ascii=False))
    for r in doc["runs"]:
        print("%dK hi=%s  %.1fs  %s  %sx%s  %s bytes  %s"
              % ((r.get("scale") or 1) * 2, r.get("hi") or "-", r.get("sec") or 0,
                 r.get("status"), r.get("w"), r.get("h"), r.get("bytes"), r.get("err") or ""))
    if hi_doc:
        print("sessions:", hi_doc.get("sessions"), "waste_frames:", hi_doc.get("waste_frames"),
              "up_frames:", hi_doc.get("up_frames"), "miss:", hi_doc.get("miss_n"),
              "ms:", hi_doc.get("ms"))
        print("why:", hi_doc.get("why"))
    if doc.get("vs"):
        print("vs %s (%s):" % (doc["vs"].get("doc"), doc["vs"].get("when")), flush=True)
        for row in doc["vs"].get("rows") or []:
            print("  %dK hi=%s  秒 %s → %s (%s%%)  体积 %s → %s (%s%%)  降噪 %s → %s  画质 SSIM %s"
                  % ((row.get("scale") or 1) * 2, row.get("hi") or "-",
                     row.get("sec_old"), row.get("sec_new"), row.get("sec_pct"),
                     row.get("bytes_old"), row.get("bytes_new"), row.get("bytes_pct"),
                     row.get("denoise_old"), row.get("denoise_new"),
                     ("%.4f" % row["ssim"]) if row.get("ssim") is not None
                     else (row.get("ssim_why") or "—")), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
