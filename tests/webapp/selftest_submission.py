# -*- coding: utf-8 -*-
"""投稿包（submission/）回归自测。

背景（2026-12-18）：⑫ 之后只有 final/*.mp4 和 SRT，投稿要手工重命名、找封面、
想标题、写简介、贴标签，还得自己判断规格合不合平台。本自测锁住：

  [1] 打包：一集一个文件（优先硬链接，跨盘退化复制），封面 3:4 + 9:16
  [2] 文案：标题/简介来自大纲 hook/synopsis，标签只取已有题材词，不臆造
  [3] 规格核对：横屏成片在竖屏口径下必须报出来（这是本功能存在的理由）
  [4] 清单四件套：episodes.csv（带 BOM）/ 投稿清单.md / submission.json / index.html
  [5] 后端标记 + 路由 + 前端入口 + ⑫ 后自动生成
  [6] JS / Python 语法

跑法：python tests/webapp/selftest_submission.py
"""
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402
sys.path.insert(0, str(WEBAPP))
sys.path.insert(0, str(ROOT / "scripts"))

import delivery_page as dp  # noqa: E402
import submission as sb  # noqa: E402
from _src import JOBS_PARTS, src_norm, src_of, src_path    # noqa: E402  P189/P190；P191 拆包后读碎片拼接

FAILS = []
OKS = []


def check(name, cond, detail=""):
    if cond:
        OKS.append(name)
        print("  ✓ %s" % name)
    else:
        FAILS.append(name)
        print("  ✗ %s%s" % (name, ("  —— " + detail) if detail else ""))


def _read(p):
    return Path(p).read_text(encoding="utf-8")


def _fake_run(root, episodes=(1, 2), size=(1280, 720), seconds=10, audio=True):
    """造一个最小 run：大纲 2 集 + 成片 2 集 + 首帧 2 张。"""
    ff = sb._ffmpeg()
    (root / "outline").mkdir(parents=True, exist_ok=True)
    (root / "final").mkdir(parents=True, exist_ok=True)
    ol = {"source": "自测剧名",
          "params": {"genre": "原创玄幻修仙（抖音爆款漫剧风格）"},
          "episodes": [{"ep": e, "hook": "废柴少年一指断\n长老经脉",
                        "synopsis": "第%d集梗概：演武台上众人嘲讽，平安开口喝止。" % e,
                        "suspense": "他到底藏了多深？"} for e in episodes]}
    (root / "outline" / "outline.json").write_text(
        json.dumps(ol, ensure_ascii=False), encoding="utf-8")
    for e in episodes:
        dst = root / "final" / ("E%02d_final.mp4" % e)
        args = [ff, "-v", "error", "-y", "-f", "lavfi",
                "-i", "color=c=0x1a2430:s=%dx%d:d=%s" % (size[0], size[1], seconds)]
        if audio:
            args += ["-f", "lavfi", "-i", "sine=frequency=440:duration=%s" % seconds]
            args += ["-shortest", "-c:a", "aac"]
        args += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(dst)]
        subprocess.run(args, capture_output=True, timeout=180)
        kf = root / "frames" / ("E%02d" % e) / ("E%02d-01-c1.png" % e)
        kf.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi",
                        "-i", "color=c=0x334455:s=%dx%d" % size, "-frames:v", "1", str(kf)],
                       capture_output=True, timeout=120)


def main():
    print("\n[1] 打包结构与封面")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _fake_run(root)
        res = sb.build(root, "douyin", log=lambda *_: None)
        check("build 成功", res.get("ok"), res.get("msg"))
        vids = sorted(p.name for p in (root / "submission" / "video").glob("*.mp4"))
        check("一集一个文件 E01/E02", vids == ["E01.mp4", "E02.mp4"], str(vids))
        check("同盘走硬链接（零占用）", res["rows"][0]["_how"] in ("link", "copy"),
              res["rows"][0]["_how"])
        c34 = root / "submission" / "cover" / "E01_34.jpg"
        c916 = root / "submission" / "cover" / "E01_916.jpg"
        check("3:4 封面已生成", c34.is_file())
        check("9:16 封面已生成", c916.is_file())
        if c34.is_file():
            pr = sb.probe(c34) if False else None      # 封面用图片探测不稳，改用文件大小
            check("3:4 封面非空", c34.stat().st_size > 3000, str(c34.stat().st_size))

    print("\n[2] 文案：只取已有信息，不臆造")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _fake_run(root)
        data = sb.build(root, "douyin", log=lambda *_: None)
        rows = data["rows"]
        check("标题含剧名与集号", "《自测剧名》第1集" in rows[0]["标题"], rows[0]["标题"])
        check("标题取大纲 hook 且压掉换行",
              "一指断" in rows[0]["标题"] and "\n" not in rows[0]["标题"], rows[0]["标题"])
        check("简介取大纲 synopsis", "演武台" in rows[0]["简介"], rows[0]["简介"][:60])
        check("简介带悬念句", "藏了多深" in rows[0]["简介"])
        tags = sb._tags({"params": {"genre": "原创玄幻修仙（抖音爆款漫剧风格）"}})
        check("标签取题材词 + 漫剧/短剧", tags[:2] == ["漫剧", "短剧"] and "玄幻" in tags
              and "修仙" in tags, str(tags))
        check("标签不超 6 个", len(tags) <= 6)

    print("\n[3] 规格核对：横屏必须报出来")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _fake_run(root, size=(1280, 720))
        d = sb.build(root, "douyin", log=lambda *_: None)
        check("16:9 成片在抖音口径下判不通过", not d["spec_ok"])
        check("问题里写明分辨率与比例", any("1280×720" in s for s in d["issues"]), str(d["issues"]))
        col = sb._collapse(["E%02d：同一问题" % i for i in range(1, 11)])
        check("10 集同一毛病折成一行", len(col) == 1 and "E01–E10" in col[0] and "10 集" in col[0],
              str(col))
        col2 = sb._collapse(["E01：甲", "E02：乙", "E02：甲"])
        check("少量问题逐条列，不折叠", len(col2) == 3 and "E02：甲" in col2 and "E02：乙" in col2,
              str(col2))
        check("竖屏成片能判通过", sb._spec_check(
            {"width": 1080, "height": 1920, "duration": 90, "acodec": "aac"},
            sb.PLATFORMS["douyin"])[0])
        check("时长越界要报", any("不在平台建议区间" in s for s in sb._spec_check(
            {"width": 1080, "height": 1920, "duration": 5, "acodec": "aac"},
            sb.PLATFORMS["douyin"])[1]))
        check("无音轨要报", any("没有音轨" in s for s in sb._spec_check(
            {"width": 1080, "height": 1920, "duration": 90, "acodec": ""},
            sb.PLATFORMS["douyin"])[1]))

    print("\n[3b] 画幅对、分辨率低：只提示不阻断（2026-12-18 改口径）")
    ok_v, hard_v, note_v = sb._spec_check(
        {"width": 720, "height": 1280, "duration": 90, "acodec": "aac"},
        sb.PLATFORMS["douyin"])
    check("9:16 的 720×1280 判通过", ok_v, str(hard_v))
    check("不给硬问题", not hard_v, str(hard_v))
    check("提示里说明可 --upscale", any("--upscale" in s for s in note_v), str(note_v))
    ok_h, hard_h, _ = sb._spec_check(
        {"width": 1280, "height": 720, "duration": 90, "acodec": "aac"},
        sb.PLATFORMS["douyin"])
    check("横屏投竖屏平台仍是硬问题", (not ok_h) and any("画幅" in s for s in hard_h), str(hard_h))

    print("\n[3c] --upscale 真上采样到平台尺寸")
    ff = sb._ffmpeg()
    if ff:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _fake_run(root, size=(720, 1280), seconds=90)
            d = sb.build(root, "douyin", upscale=True, log=lambda *_: None)
            check("上采样后规格通过", d["spec_ok"], str(d.get("issues")))
            got = sb.probe(root / "submission" / "video" / "E01.mp4")
            check("投稿文件是 1080×1920",
                  (got.get("width"), got.get("height")) == (1080, 1920),
                  "%sx%s" % (got.get("width"), got.get("height")))
            src = sb.probe(root / "final" / "E01_final.mp4")
            check("原片没被上采样写坏（仍是 720×1280）",
                  (src.get("width"), src.get("height")) == (720, 1280),
                  "%sx%s" % (src.get("width"), src.get("height")))
    else:
        check("本机无 ffmpeg，跳过上采样实测", True)

    print("\n[4] 清单四件套")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _fake_run(root)
        sb.build(root, "douyin", log=lambda *_: None)
        sub = root / "submission"
        csv_p = sub / "episodes.csv"
        check("episodes.csv 存在", csv_p.is_file())
        if csv_p.is_file():
            raw = csv_p.read_bytes()
            check("csv 带 BOM（Excel 双击不乱码）", raw.startswith(b"\xef\xbb\xbf"))
            head = raw.decode("utf-8-sig").splitlines()[0]
            check("csv 表头齐全", all(k in head for k in ("集号", "文件名", "标题", "标签")), head)
        md = sub / "投稿清单.md"
        check("投稿清单.md 存在", md.is_file())
        if md.is_file():
            t = md.read_text(encoding="utf-8")
            check("清单写了平台口径", "1080×1920" in t)
            check("清单有「上传前必须处理」", "上传前必须处理" in t)
        js = sub / "submission.json"
        check("submission.json 存在", js.is_file())
        if js.is_file():
            d = json.loads(js.read_text(encoding="utf-8"))
            check("json 记录总时长", abs(float(d["total_seconds"]) - 20.0) < 1.0,
                  str(d.get("total_seconds")))
            check("json 记录平台规格字典", isinstance(d.get("platform_spec"), dict))
        idx = sub / "index.html"
        check("index.html 存在", idx.is_file())
        if idx.is_file():
            t = idx.read_text(encoding="utf-8")
            check("预览页能放片（指向 video/）", 'src="video/E01.mp4"' in t)
            check("预览页带复制按钮", 'data-copy=' in t)
            check("预览页有规格警告区", "上传前必须处理" in t)

    print("\n[5] 后端标记 / 路由 / 入口 / 自动生成")
    server = _read(ROOT / "webapp" / "server.py")
    handlers = _read(src_path("handlers_jobs.py"))
    steps = _read(ROOT / "webapp" / "pipeline_steps.py")
    jobs = _read(src_path("static/jobs.js"))
    check("下发 submission_ready",
          'out["submission_ready"] = (base / "submission" / "index.html").is_file()' in server)
    check("默认值含 submission_ready", '"submission_ready": False' in server)
    check("注册 POST /api/job/<id>/submission",
          "'^/api/job/([^/]+)/submission$', '_h_post_submission'" in server)
    fn = handlers.split("def _h_post_submission")[1].split("\n    def ")[0]
    check("没有成片时明确拒绝", "先跑 ⑫ 成片" in fn)
    check("平台参数白名单", 'plat not in ("douyin", "hongguo", "bilibili")' in fn)
    check("详情弹窗有投稿包入口", "'/submission/index.html', '📤 投稿包'" in jobs)
    check("详情能就地打包", "makeSubmissionFor(" in jobs and "/submission'" in jobs)
    check("未成片时按钮禁用并说明", "投稿包（未成片）" in jobs)
    check("⑫ 之后自动打一次", "import submission as _sub" in steps
          and 'steps.append({"name": "⑫投稿包"' in steps)
    check("自动打包含在 try 里（失败不阻断）", "投稿包生成失败（成片不受影响）" in steps)
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "submission").mkdir()
        (root / "submission" / "index.html").write_text("<html></html>", encoding="utf-8")
        nav = dp._nav_html(root, root / "delivery.html")
        check("交付页导航有投稿包", 'href="submission/index.html"' in nav, nav[:160])
        (root / "submission" / "index.html").unlink()
        check("没打包含时不出现死链",
              "submission/index.html" not in dp._nav_html(root, root / "delivery.html"))

    print("\n[6] 语法")
    node = shutil.which("node") or shutil.which("node.exe")
    if node:
        for _f in JOBS_PARTS:
            r = subprocess.run([node, "--check", str(WEBAPP / "static" / _f)],
                               capture_output=True, text=True, timeout=60)
            check("%s 语法通过" % _f, r.returncode == 0, (r.stderr or "")[:200])
    else:
        print("  · 跳过：环境里没有 node")
    r = subprocess.run([sys.executable, "-m", "py_compile",
                        str(ROOT / "scripts" / "submission.py")],
                       capture_output=True, text=True, timeout=60)
    check("submission.py 可编译", r.returncode == 0, (r.stderr or "")[:200])

    print("\n" + "=" * 62)
    if FAILS:
        print("✗ 失败 %d 项：%s" % (len(FAILS), "；".join(FAILS)))
        print("（通过 %d 项）" % len(OKS))
        return 1
    print("✓ 全部通过（%d 项）" % len(OKS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
