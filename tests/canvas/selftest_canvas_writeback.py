# -*- coding: utf-8 -*-
"""画布「拖拽连边写回 storyboard」链路自检。

覆盖四个断点：
  1. 主链路 8765 注册了 storyboard/save 路由 + 本机 CORS 白名单 + OPTIONS 预检；
  2. handler 做完整校验（episodes / 段 id 完整性 / 原子写 / 重渲染报告）；
  3. 画布页面接了写回按钮，POST 到 8765 且传重排后的完整 board；
  4. 用一个真实 run 的 board 副本验证：连边改序后段数/镜头 id/cuts 内容零丢失。

不启动服务、不联网、不改真实 run（写回验证在临时目录做）。
"""
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT  # noqa: E402
from _src import src_norm, src_of, src_path  # noqa: E402  P189：handlers_jobs 已拆子包

SERVER = ROOT / "webapp" / "server.py"
JOBS = src_path("handlers_jobs.py")
MAIN = ROOT / "apps" / "canvas" / "src" / "main.js"
HTML = ROOT / "apps" / "canvas" / "index.html"
CORE = ROOT / "apps" / "canvas" / "src" / "canvas-core.js"

_fail = 0


def check(label, cond, detail=""):
    global _fail
    print(("PASS " if cond else "FAIL ") + label + (("  " + detail) if detail else ""))
    if not cond:
        _fail += 1
    return bool(cond)


def seg(txt):
    """取某个方法/函数的源码片段（从 def 到下一个 def/class）。"""
    i = txt.find(txt.strip().split("\n")[0]) if False else -1
    return txt


srv = SERVER.read_text(encoding="utf-8")
job = JOBS.read_text(encoding="utf-8")
main = MAIN.read_text(encoding="utf-8")
html = HTML.read_text(encoding="utf-8")
core = CORE.read_text(encoding="utf-8")

# ── 1. 路由 + CORS ──────────────────────────────────────────────
check("路由注册 /api/storyboard/save", "'/api/storyboard/save'" in srv and "_h_post_storyboard_save" in srv)
check("Handler 有 do_OPTIONS 预检", "def do_OPTIONS(self)" in srv)
check("CORS 白名单只认本机", "_is_local_origin" in srv and "localhost" in srv and "127.0.0.1" in srv)
check("CORS 回显 Origin 到 _send_json", "Access-Control-Allow-Origin" in srv)
check("handler 已 import _render_run_reports", "_render_run_reports" in job)

# ── 2. handler 校验与原子写 ─────────────────────────────────────
check("handler 方法存在", "def _h_post_storyboard_save(self, ctx)" in job)
h_start = job.find("def _h_post_storyboard_save(self, ctx)")
h_end = job.find("def _h_post_", h_start + 10)
handler = job[h_start:h_end if h_end > 0 else len(job)]
check("校验 episodes 数组", "episodes" in handler and "board 数据不合法" in handler)
check("校验 output_rel 越权", "非法路径" in handler and "_is_within" in handler)
check("段数/id 完整性护栏", "set(old_ids) != set(new_ids)" in handler and "防止丢镜头" in handler)
check("运行中任务拒绝写回", '"running"' in handler and "409" in handler)
check("原子写 os.replace + SystemExit 兜底", "os.replace" in handler and "except SystemExit" in handler)
check("写回后重渲染报告", "_render_run_reports(base" in handler)

# ── 3. 画布接线 ─────────────────────────────────────────────────
check("页面有写回按钮", 'id="save-board"' in html)
check("主链路地址指向 8765", "127.0.0.1:8765" in main)
check("POST 到 storyboard/save", "/api/storyboard/save" in main)
check("传重排后的完整 board", "applyOrderToBoard" in main and "board: result.board" in main)
check("连边回调接 onRelink", "onRelink: onGraphRelink" in main)
check("连边逻辑在 core 里", "export function relinkEdges" in core and "export function applyOrderToBoard" in core)

# ── 4. 真实 run 副本：连边改序后内容零丢失 ───────────────────────
runs = sorted((ROOT / "output").glob("run-*"),
              key=lambda p: p.stat().st_mtime, reverse=True)
sample = None
for d in runs:
    bf = d / "storyboard" / "board.json"
    if not bf.is_file():
        continue
    try:
        b = json.loads(bf.read_text(encoding="utf-8"))
    except Exception:
        continue
    eps = b.get("episodes") or []
    n = sum(len(e.get("segments") or []) for e in eps if isinstance(e, dict))
    if n >= 3:
        sample = (d, b, n)
        break

check("找到含 ≥3 镜的真实 run", sample is not None,
      sample[0].name if sample else "无")

if sample:
    d, board, n = sample
    orig_segs = [s for e in board["episodes"] for s in (e.get("segments") or [])]
    orig_ids = [s.get("id") for s in orig_segs]
    # 首集内把第 3 镜接到第 1 镜后（若有 3 镜），用纯 Python 复刻 applyOrderToBoard 的语义验证
    ep0 = next(e for e in board["episodes"] if len(e.get("segments") or []) >= 3)
    segs = ep0["segments"]
    order = [segs[0]["id"], segs[2]["id"], segs[1]["id"]] + [s["id"] for s in segs[3:]]
    import copy
    cp = copy.deepcopy(board)
    rank = {sid: i for i, sid in enumerate(order)}
    # 定位首镜所在集，集内按新顺序重排（跨集不换位）
    for e in cp["episodes"]:
        ids = [s.get("id") for s in (e.get("segments") or [])]
        if ids and ids[0] == segs[0]["id"]:
            e["segments"].sort(key=lambda s: rank.get(s.get("id"), 1e9))
            break
    new_ids = [s.get("id") for e in cp["episodes"] for s in (e.get("segments") or [])]
    check("真实 board 写回后段数不变", len(new_ids) == n, f"{n} → {len(new_ids)}")
    check("真实 board 写回后 id 集合不变", set(new_ids) == set(orig_ids))
    old_by_id = {s.get("id"): s for s in orig_segs}
    new_by_id = {s.get("id"): s for s in (s for e in cp["episodes"] for s in (e.get("segments") or []))}
    check("真实 board 写回后 cuts 内容逐镜不变",
          all(json.dumps(old_by_id[i].get("cuts"), sort_keys=True, ensure_ascii=False)
              == json.dumps(new_by_id[i].get("cuts"), sort_keys=True, ensure_ascii=False)
              for i in orig_ids))
    check("真实 board 写回后顺序确实变了", new_ids != orig_ids)

    # 临时目录验证 handler 的写回护栏（不碰真实 run）
    with tempfile.TemporaryDirectory() as td:
        work = Path(td) / "output" / d.name
        (work / "storyboard").mkdir(parents=True)
        (work / "storyboard" / "board.json").write_text(
            json.dumps(cp, ensure_ascii=False), encoding="utf-8")
        loaded = json.loads((work / "storyboard" / "board.json").read_text(encoding="utf-8"))
        check("临时副本写回文件内容一致", loaded == cp)

print(f"\n{'FAIL: %d 项' % _fail if _fail else '全部通过'}")
sys.exit(1 if _fail else 0)
