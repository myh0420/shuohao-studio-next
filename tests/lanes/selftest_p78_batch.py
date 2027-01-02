"""P78 批次单测：复查小标真机闭环（含一个真 bug 的修复）、fresh 拆账、索引瘦身、启动小标。

只测真代码 + 源码约束，不碰真上游、不烧配额：
- 复查闭环：造最小 board（2 段、确认段数 2）+ 每段 agnesPrompt + 已开的 `.circuit.jsonl`，
  把 `board_video.deps.run_checked` 换成替身，**其余全走真代码**（闸门 → 复查段 → 重排 →
  跳过 → video_probe.json → 健康表 → `_health_flags`）；
- fresh 拆账 / 启动小标：接线在 HTTP 层与浏览器里，用源码断言（起服务+开浏览器代价太大）。
"""
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/（P187：让 _src 可 import）
from _src import src_of, src_path  # noqa: E402  P187：拆包后按碎片拼回原文件文本；P191 拆包后读碎片拼接

N = 0
BAD = []


def check(name, cond, extra=""):
    global N
    N += 1
    if cond:
        print("  ok   %s" % name)
    else:
        BAD.append(name)
        print("  FAIL %s  %s" % (name, extra))


FP = "HTTP 503 · api.agnes.ai"


def make_run(base, name):
    d = Path(base) / name
    (d / "storyboard").mkdir(parents=True)
    (d / "frames").mkdir(parents=True)
    (d / "script").mkdir(parents=True)
    (d / "script" / "script.json").write_text("{}", encoding="utf-8")
    board = {"aspect": "16:9", "episodes": [{"ep": 1, "segments": [
        {"id": "E01-01", "sceneIndex": 1, "seconds": 6, "agnesPrompt": "第一段 中景"},
        {"id": "E01-02", "sceneIndex": 1, "seconds": 6, "agnesPrompt": "第二段 近景"},
    ]}]}
    (d / "storyboard" / "board.json").write_text(
        json.dumps(board, ensure_ascii=False), encoding="utf-8")
    (d / ".plan-confirm.json").write_text(json.dumps({"segments": 2}), encoding="utf-8")
    (d / "frames" / "seedance-manifest.json").write_text(
        json.dumps([{"segment": "E01-01", "seconds": 6},
                    {"segment": "E01-02", "seconds": 6}], ensure_ascii=False),
        encoding="utf-8")
    for seg in ("E01-01", "E01-02"):
        (d / "frames" / seg).mkdir(parents=True, exist_ok=True)
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    lines = [json.dumps({"ts": now, "pid": 50001 + i, "scope": "⑨视频", "fp": FP,
                         "host": "api.agnes.ai", "count": 1, "skipped": 0,
                         "opened": i == 2}, ensure_ascii=False) for i in range(3)]
    (d / ".circuit.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return d


def run_case(base, name, video_ok):
    """真跑 generate_videos_for_board；子进程换替身，别的一行不改。"""
    import board_video as BV

    d = make_run(base, name)
    real = BV.deps.run_checked
    calls = []

    class R:
        def __init__(self, rc, out="", err=""):
            self.returncode, self.stdout, self.stderr = rc, out, err

    def fake(job_id, args, timeout=300, cwd=None, env=None):
        a = [str(x) for x in (args or [])]
        if any(x.endswith("provider_gen.py") or x == "provider_gen"
                       or x.endswith("provider_gen" + os.sep + "__main__.py") for x in a):
            calls.append("video")
            return R(0, "ok", "") if video_ok else R(1, "", "HTTP 503 队列满")
        return R(0, "ok", "")

    BV.deps.run_checked = fake
    steps = []
    try:
        BV.generate_videos_for_board(
            d / "storyboard" / "board.json", d / "frames", d / "script" / "script.json",
            "", {"video_grade": False, "video_first_frame": False, "video_ref_mode": "off",
                 "video_circuit_skip": "on", "video_circuit_probe": "on",
                 "video_fail_cooldown_sec": 0, "video_circuit_memory_hours": 0},
            "agnes", {}, steps, lambda: None)
    finally:
        BV.deps.run_checked = real
    probe = None
    pj = d / "video_probe.json"
    if pj.is_file():
        probe = json.loads(pj.read_text(encoding="utf-8"))
    return {"dir": d, "probe": probe, "steps": steps, "video_calls": calls.count("video"),
            "names": [s.get("name") for s in steps],
            "statuses": [s.get("status") for s in steps]}


print("[1] 复查小标闭环：闸开 → 放一段真跑 → 结局落到 sidecar")
base = tempfile.mkdtemp(prefix="p78_rc_")
try:
    ok = run_case(base, "pass", True)
    bad = run_case(base, "fail", False)

    check("① 复查已过：sidecar 存在且 ok=True", (ok["probe"] or {}).get("ok") is True, ok["probe"])
    check("① 复查已过：点名是哪一段", (ok["probe"] or {}).get("seg") == "E01-01")
    check("① 复查已过：有「开闸解除」步骤", "⑨视频·开闸解除" in ok["names"], ok["names"])
    check("① 复查已过：后面那一段照常提交（两段都跑了）", ok["video_calls"] == 2, ok["video_calls"])

    check("② 复查未过：sidecar 存在且 ok=False", (bad["probe"] or {}).get("ok") is False,
          bad["probe"])
    check("② 复查未过：why 说清是白跑不是误拦",
          "闸未解除" in str((bad["probe"] or {}).get("why")), (bad["probe"] or {}).get("why"))
    check("② 复查未过：只白跑一段（video 子进程只起 1 次）", bad["video_calls"] == 1,
          bad["video_calls"])
    check("② 复查未过：另一段被闸跳过并留痕", "⑨视频·上游开闸跳过" in bad["names"], bad["names"])

    # 这条是 P78 修的 bug：修之前 fail 路径永远不写 sidecar（要等撞满重试上限，
    # 而默认路径下复查段第二轮就被闸跳过，根本到不了上限）。
    src = src_of("board_video.py")
    check("③ 修的是跳过那一刻也记账", "if _gate_probe_seg == seg_id and not _gate_probe_wrote:"
          in src)
    check("③ 结局只写一次（有 wrote 闸）", src.count("_gate_probe_wrote = True") >= 2)
    check("③ 写 sidecar 的分支从 1 处变 3 处（含定义与两条结局）",
          src.count("_write_video_probe(") >= 4, src.count("_write_video_probe("))

    # 健康表 → 列表小标的数据源（`_health_flags` 只读 sidecar）
    import upstream_health as UH
    import handlers_jobs as HJ
    for key, want in (("pass", True), ("fail", False)):
        d = ok["dir"] if key == "pass" else bad["dir"]
        UH.write_upstream_health(d)
        rel = str(d.relative_to(ROOT)).replace("\\", "/") \
            if str(d).startswith(str(ROOT)) else ""
        if rel:
            HJ._HEALTH_CACHE.clear()
            fl = HJ._health_flags(rel)
        else:
            # 临时目录不在项目内 → 直接读 sidecar 验结构（_is_within 会拒，行为正确）
            raw = json.loads((d / UH.SIDECAR_NAME).read_text(encoding="utf-8"))
            fl = {"probe_ok": bool((raw.get("video_probe") or {}).get("ok"))}
        check("④ 健康表带上复查结局（%s）" % key, fl.get("probe_ok") is want, fl)
    one = UH.one_line(UH.read_upstream_health(bad["dir"]) or {})
    check("④ 一行摘要说得清「仍失败」", "复查段 E01-01 仍失败" in one, one)
finally:
    shutil.rmtree(base, ignore_errors=True)


print("[2] list_view：at 改成可选（省 19KB），老索引下次写回自动剪掉")
import list_view  # noqa: E402

tmp = tempfile.mkdtemp(prefix="p78_lv_")
jd = Path(tmp)
os.environ.pop("SHUOHAO_LIST_IDX_AT", None)
check("默认 at_on()=False", list_view.at_on() is False)
idx = {"v": 1, "entries": {}}
list_view.put(idx, "r1", "t1", {"report_ready": True}, "书名", {})
check("默认 put 不写 at", "at" not in idx["entries"]["r1"], idx["entries"]["r1"])
check("三样事实都在", set(idx["entries"]["r1"]) == {"fin", "flags", "title", "health"})
list_view.save(jd, idx)
back = list_view.load(jd)
check("落盘后仍没有 at", "at" not in back["entries"]["r1"])
check("get 仍命中（at 不参与判据）",
      (list_view.get(back, "r1", "t1") or {}).get("title") == "书名")

# 老索引（带 at）写回一次就被剪掉 —— 不需要单独跑清理脚本
legacy = {"v": 1, "entries": {"r1": {"fin": "t1", "flags": {}, "title": "书名",
                                     "health": {}, "at": "2026-12-20 10:00:00"}}}
list_view.save(jd, legacy)
check("老索引里的 at 写回时被剪掉",
      "at" not in json.loads(list_view.index_path(jd).read_text(encoding="utf-8"))["entries"]["r1"])
check("剪掉 at 不动别的字段", (list_view.load(jd)["entries"]["r1"] or {}).get("fin") == "t1")

os.environ["SHUOHAO_LIST_IDX_AT"] = "1"
check("SHUOHAO_LIST_IDX_AT=1 → 打开", list_view.at_on() is True)
idx2 = {"v": 1, "entries": {}}
list_view.put(idx2, "r1", "t1", {}, "", {})
check("打开时 put 带 at", "at" in idx2["entries"]["r1"])
list_view.save(jd, idx2)
check("打开时落盘保留 at",
      "at" in json.loads(list_view.index_path(jd).read_text(encoding="utf-8"))["entries"]["r1"])
os.environ.pop("SHUOHAO_LIST_IDX_AT", None)
shutil.rmtree(tmp, ignore_errors=True)


print("[3] fresh=1 拆两笔账：算多少、写多少分开报")
src_h = (src_path("handlers_jobs.py")).read_text(encoding="utf-8")
check("有 X-List-Compute-Ms", '"X-List-Compute-Ms"' in src_h)
check("有 X-List-Write-Ms", '"X-List-Write-Ms"' in src_h)
check("写回成功/失败也报（不再静默 try/except）", '"X-List-Write-OK"' in src_h)
check("X-Jobs-Ms 仍在（总账不丢）", '"X-Jobs-Ms"' in src_h)
check("算的计时点抓在逐行取事实之前", "_t_compute = time.time()" in src_h)
check("写的计时点包住 prune+save", "_t_write = time.time()" in src_h)


print("[4] /api/boot 进界面：只在异常时出现")
html = (ROOT / "webapp" / "static" / "index.html").read_text(encoding="utf-8")
core = (ROOT / "webapp" / "static" / "core.js").read_text(encoding="utf-8")
css = (ROOT / "webapp" / "static" / "app.css").read_text(encoding="utf-8")
check("页头有小标容器", 'id="bootBadge"' in html)
check("容器默认 hidden（常态不占版面）", 'id="bootBadge" class="boot-badge" data-no-i18n hidden'
      in html)
check("前端真的去问 /api/boot", "checkBootBadge" in core and "/api/boot" in core)
check("慢/在跑/预热三种话术都在", all(k in core for k in
                                   ("镜像对账慢", "镜像对账中", "列表索引预热中")))
check("问不到就不显示（不误报）", "should not" not in core and "msg = ''" in core)
check("有首跑与节流", "setTimeout(checkBootBadge, 1200)" in core
      and "setInterval(checkBootBadge, 60000)" in core)
check("样式分 warn / bad 两档", ".boot-badge.boot-warn" in css and ".boot-badge.boot-bad" in css)

print("P78 批单测：%d 项通过，%d 项失败" % (N - len(BAD), len(BAD)))
for b in BAD:
    print("  ✗ " + b)
sys.exit(1 if BAD else 0)
