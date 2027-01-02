# -*- coding: utf-8 -*-
"""分镜动态预览（Animatic）回归自测。

背景（2026-12-18）：⑨ 一开烧就是上百段视频、几十上百元额度，而「这 90 秒节奏对不对」
此前只能盯静态首帧脑补。本自测锁住五条链路：

  [1] 脚本本体：cut.seconds 决定时长、缺图沿用上一张、路径两种历史形态都认
  [2] 拼片正确性：真跑一次 ffmpeg，验证时长 = 分镜声明秒数之和（不是张数×固定值）
  [3] 后端：animatic_ready 标记 + POST /api/job/<id>/animatic 路由与 handler
  [4] 前端：列表卡片、详情弹窗（三态）、交付页导航三处入口
  [5] JS / Python 语法

跑法：python tests/webapp/selftest_animatic.py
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


def _make_png(path, size=(320, 180)):
    """用 ffmpeg 造一张纯色 png（不依赖 PIL，也不塞二进制到仓库里）。"""
    import animatic
    ff = animatic._ffmpeg()
    path.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run([ff, "-v", "error", "-y", "-f", "lavfi",
                        "-i", "color=c=0x223344:s=%dx%d" % size, "-frames:v", "1",
                        str(path)], capture_output=True, text=True, timeout=60)
    return r.returncode == 0 and path.is_file()


def _fake_run(root, cuts_per_seg=(2, 2), seconds=(3, 7, 5, 4), missing=()):
    """造一个最小 run：两段各两镜，首帧按 E01-01-c1 命名放在 frames/E01/。"""
    (root / "storyboard").mkdir(parents=True, exist_ok=True)
    segs, k = [], 0
    for si, n in enumerate(cuts_per_seg, start=1):
        sid = "E01-%02d" % si
        cuts = []
        for ci in range(1, n + 1):
            cuts.append({"seconds": seconds[k % len(seconds)], "size": "wide"})
            name = "%s-c%d.png" % (sid, ci)
            if (si, ci) not in missing:
                _make_png(root / "frames" / "E01" / name)
            k += 1
        segs.append({"id": sid, "cuts": cuts})
    (root / "storyboard" / "board.json").write_text(json.dumps(
        {"source": "自测片名", "aspectRatio": "16:9",
         "episodes": [{"ep": 1, "segments": segs}]}, ensure_ascii=False),
        encoding="utf-8")


def main():
    import animatic

    print("\n[1] 脚本本体的关键约定")
    body = _read(ROOT / "scripts" / "animatic.py")
    check("时长取 cut.seconds，不是张数×固定值",
          '_cut_seconds(cut)' in body and "cut.get(\"seconds\")" in body)
    check("脏数据兜底成 3 秒而非 0", 'return v if v > 0 else 3.0' in body)
    check("两种首帧落盘形态都认（平铺 / 按集分目录）",
          'root / "frames" / name' in body and '("E%02d" % no)' in body)
    check("concat 清单里写绝对路径（否则 ffmpeg 按临时目录解析）",
          "Path(run_root).resolve()" in body)
    check("末项重复一次，避免最后一镜被吃掉", "lines.append(\"file '%s'\" % last)" in body)
    check("ffmpeg 走 grade_concat 的定位（与 ⑪⑫ 同一个二进制）",
          "from grade_concat import _find_ffmpeg" in body)
    check("index.html 用占位替换而非 % 格式化（CSS 的 100% 会炸）",
          "__CARDS__" in body and "width:100%" in body)

    print("\n[2] 拼一条真片并核对时长")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _fake_run(root)                      # 4 镜，秒数 3+7+5+4 = 19
        shots = animatic.collect_episode(root, json.loads(
            (root / "storyboard" / "board.json").read_text(encoding="utf-8"))["episodes"][0])
        check("按分镜顺序展开 4 镜", len(shots) == 4, str(len(shots)))
        check("秒数逐镜对上", [s["seconds"] for s in shots] == [3.0, 7.0, 5.0, 4.0])
        check("首帧全部命中（frames/E01/ 形态）", all(s["img"] for s in shots))
        res = animatic.build(root, audio=True, log=lambda *_: None)
        check("build 成功", res.get("ok"), res.get("msg"))
        out = root / "animatic" / "E01_animatic.mp4"
        check("产出 E01_animatic.mp4", out.is_file())
        dur = 0.0
        ffp = shutil.which("ffprobe") or shutil.which("ffprobe.EXE")
        if not ffp:
            cand = ROOT.parent / "OpenMontage" / "tools" / "ffmpeg" / "ffprobe.EXE"
            ffp = str(cand) if cand.is_file() else ""
        if ffp and out.is_file():
            r = subprocess.run([ffp, "-v", "error", "-show_entries", "format=duration",
                                "-of", "default=nw=1:nk=1", str(out)],
                               capture_output=True, text=True, timeout=60)
            try:
                dur = float((r.stdout or "0").strip().splitlines()[0])
            except Exception:
                dur = 0.0
            check("成片时长 = 声明秒数之和（19s ±0.6）", abs(dur - 19.0) <= 0.6, "%.3f" % dur)
            check("有音轨（静音轨，便于后续配音对齐）",
                  "audio" in subprocess.run([ffp, "-v", "error", "-show_entries",
                                             "stream=codec_type", "-of", "csv=p=0", str(out)],
                                            capture_output=True, text=True,
                                            timeout=60).stdout)
        else:
            print("  · 跳过：没有 ffprobe")
        meta = root / "animatic" / "animatic.json"
        check("写了 animatic.json", meta.is_file())
        if meta.is_file():
            d = json.loads(meta.read_text(encoding="utf-8"))
            check("json 记录声明秒数 19.0", abs(float(d["episodes"][0]["declared"]) - 19.0) < 0.01)
        check("写了 index.html 且指向同目录 mp4",
              (root / "animatic" / "index.html").is_file()
              and 'src="E01_animatic.mp4"' in (root / "animatic" / "index.html").read_text(encoding="utf-8"))

    print("\n[3] 缺图不炸，且计数如实上报")
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        _fake_run(root, missing={(1, 2)})     # 第 2 镜没有首帧
        res = animatic.build(root, log=lambda *_: None)
        check("缺 1 张仍能出片", res.get("ok"), res.get("msg"))
        check("missing 计数 = 1", res["episodes"][0].get("missing") == 1,
              str(res["episodes"][0].get("missing")))
        check("时长仍按分镜算（缺口不缩短节奏）",
              abs(res["episodes"][0]["declared"] - 19.0) < 0.01)

    print("\n[4] 后端标记与路由")
    server = _read(ROOT / "webapp" / "server.py")
    handlers = _read(src_path("handlers_jobs.py"))
    check("_job_output_flags 下发 animatic_ready",
          'out["animatic_ready"] = (base / "animatic" / "index.html").is_file()' in server)
    check("默认值里有 animatic_ready（老服务/空目录不出 undefined）",
          '"animatic_ready": False' in server)
    check("注册 POST /api/job/<id>/animatic",
          "'^/api/job/([^/]+)/animatic$', '_h_post_animatic'" in server)
    fn = handlers.split("def _h_post_animatic")[1].split("\n    def ")[0]
    check("handler 走 run_checked（可被「停止」掐断）", "run_checked(" in fn)
    check("没有分镜时明确拒绝而不是空跑", "board.json 不存在" in fn)
    check("失败回 500 带 stderr 尾部（不留白屏）", "returncode != 0" in fn and "500" in fn)

    print("\n[5] 三处前端入口")
    core = _read(WEBAPP / "static" / "core.js")
    jobs = _read(src_path("static/jobs.js"))
    check("列表卡片有「动态预览」按钮",
          "'/animatic/index.html', '🎞 动态预览'" in core and "j.animatic_ready" in core)
    check("卡片重绘签名含 animatic_ready", "j.animatic_ready ? 1 : 0" in core)
    check("详情弹窗有入口", "'/animatic/index.html', '🎞 动态预览'" in jobs)
    check("详情能就地生成", "makeAnimaticFor(" in jobs and "/animatic'" in jobs)
    check("未生成时按钮禁用并说明原因", "动态预览（未生成）" in jobs)
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / "animatic").mkdir()
        (root / "animatic" / "index.html").write_text("<html></html>", encoding="utf-8")
        nav = dp._nav_html(root, root / "delivery.html")
        check("交付页导航出现动态预览", 'href="animatic/index.html"' in nav, nav[:160])
        check("相对路径可双击打开", "🎞 动态预览" in nav)
        (root / "animatic" / "index.html").unlink()
        check("没生成时不出现死链",
              "animatic/index.html" not in dp._nav_html(root, root / "delivery.html"))

    print("\n[6] ⑧ 之后自动拼一次（不阻断主链路）")
    steps_py = _read(ROOT / "webapp" / "pipeline_steps.py")
    check("_S11_keyframes 尾部调用 _make_animatic",
          "_make_animatic(output_path, steps, _notify, env, job_id)" in steps_py)
    mfn = steps_py.split("def _make_animatic")[1].split("\ndef ")[0]
    check("失败只记 warn", '"status": "warn"' in mfn and "不影响后续" in mfn)
    check("取消照常向上抛", "except _PipelineCancelled:" in mfn and "raise" in mfn)

    print("\n[7] 语法")
    for f in ("core.js",) + JOBS_PARTS:
        node = shutil.which("node") or shutil.which("node.exe")
        if not node:
            print("  · 跳过：环境里没有 node")
            break
        r = subprocess.run([node, "--check", str(WEBAPP / "static" / f)],
                           capture_output=True, text=True, timeout=60)
        check("%s 语法通过" % f, r.returncode == 0, (r.stderr or "")[:200])
    r = subprocess.run([sys.executable, "-m", "py_compile", str(ROOT / "scripts" / "animatic.py")],
                       capture_output=True, text=True, timeout=60)
    check("animatic.py 可编译", r.returncode == 0, (r.stderr or "")[:200])

    print("\n" + "=" * 62)
    if FAILS:
        print("✗ 失败 %d 项：%s" % (len(FAILS), "；".join(FAILS)))
        print("（通过 %d 项）" % len(OKS))
        return 1
    print("✓ 全部通过（%d 项）" % len(OKS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
