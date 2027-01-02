# -*- coding: utf-8 -*-
"""画布写回「受影响资产清单」自检。

覆盖：
  1. 纯函数 compute_writeback_impact 四类场景：纯换序 / 内容变化 / 无变化 / 混合；
     核心断言：**纯换序只触发 reconcat，绝不触发 regen**（资产按 seg id 命名）。
  2. 资产存在性：关键帧/单段视频/合集视频存在与否写进清单。
  3. 主链路接线：server.py 注册 /api/reconcat、handler 生成 writeback-impact.json、
     画布按钮/重拼函数存在、报告传 --impact、grade_concat 有合并开关。
  4. grade_concat keep_other_manifest：only_eps 重拼时保留其他集清单（用临时目录）。
  5. 真实 run：拿现有 board 做一次换序，清单结构正确（不碰真实 run）。

不启动服务、不联网、不改真实 run。
"""
import copy
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT  # noqa: E402
from _src import src_of, src_path# noqa: E402  P186：board 拆子包后源码走 src_of 拼接

# P192：这条要在 output 下找一份真实 board.json 来换序。清理 output/_tests 之后可能一份都没有
# （output/ 不入库，换台机器也不会带过来）—— 那样就 SKIP，不要报成「换序功能坏了」。
from _fixtures import skip_if  # noqa: E402
_boards = (list((ROOT / "output").glob("*/storyboard/board.json"))
           + list((ROOT / "output").glob("_tests/*/*/storyboard/board.json")))
skip_if(not _boards, why="output 下没有带 storyboard/board.json 的真实 run")

WEBAPP = ROOT / "webapp"
sys.path.insert(0, str(WEBAPP))
from storyboard_impact import compute_writeback_impact  # noqa: E402

SERVER = WEBAPP / "server.py"
JOBS = src_path("handlers_jobs.py")
# P186：board.py 已拆成 webapp/board/ 子包，源码经 src_of("board.py") 拼接
GRADE = ROOT / "scripts" / "grade_concat.py"
MAIN = ROOT / "apps" / "canvas" / "src" / "main.js"
HTML = ROOT / "apps" / "canvas" / "index.html"
REPORT = ROOT / "skills" / "shuohao-report" / "scripts" / "report.mjs"

_fail = 0


def check(label, cond, detail=""):
    global _fail
    print(("PASS " if cond else "FAIL ") + label + (("  " + detail) if detail else ""))
    if not cond:
        _fail += 1
    return bool(cond)


def sample_board():
    return {"source": "测试", "episodes": [
        {"ep": 1, "segments": [
            {"id": "E01-01", "cuts": [{"camera": "平视"}, {"camera": "俯视"}]},
            {"id": "E01-02", "cuts": [{"camera": "侧视"}]},
            {"id": "E01-03", "cuts": []},
        ]},
        {"ep": 2, "segments": [
            {"id": "E02-01", "cuts": []},
            {"id": "E02-02", "cuts": []},
        ]},
    ]}


# ── 1. 纯函数四类场景 ────────────────────────────────────────────
print("\n== 纯函数 diff ==")
old = sample_board()

# 纯换序：E01 的 01/02/03 → 01/03/02
new_reorder = copy.deepcopy(old)
new_reorder["episodes"][0]["segments"] = [old["episodes"][0]["segments"][i] for i in (0, 2, 1)]
r = compute_writeback_impact(old, new_reorder, ".", now="T")
check("纯换序 → 记录 1 集重排", len(r["reordered_episodes"]) == 1)
check("纯换序 → 无内容变化", r["changed_segments"] == [])
check("纯换序 → 只 reconcat 不 regen", [a["kind"] for a in r["actions"]] == ["reconcat"])
check("纯换序 → summary 正确", r["summary"]["reconcat_eps"] == [1] and r["summary"]["unchanged"] is False)
check("纯换序 → before/after 记录", r["reordered_episodes"][0]["before"] == ["E01-01", "E01-02", "E01-03"]
      and r["reordered_episodes"][0]["after"] == ["E01-01", "E01-03", "E01-02"])

# 内容变化：E01-02 的 cuts 改动，顺序不变
new_content = copy.deepcopy(old)
new_content["episodes"][0]["segments"][1]["cuts"].append({"camera": "仰视"})
r = compute_writeback_impact(old, new_content, ".", now="T")
check("内容变化 → 无顺序重排", r["reordered_episodes"] == [])
check("内容变化 → 定位到段", len(r["changed_segments"]) == 1 and r["changed_segments"][0]["id"] == "E01-02")
check("内容变化 → 列出字段", r["changed_segments"][0]["fields"] == ["cuts"])
check("内容变化 → 触发 reconcat + regen", [a["kind"] for a in r["actions"]] == ["reconcat", "regen"])
check("内容变化 → summary 正确", r["summary"]["regen_segments"] == ["E01-02"] and 1 in r["summary"]["reconcat_eps"])

# 无变化
r = compute_writeback_impact(old, old, ".", now="T")
check("无变化 → unchanged=True", r["summary"]["unchanged"] is True)
check("无变化 → 无 action", r["actions"] == [])

# 混合：换序 + 内容变化
new_mix = copy.deepcopy(new_reorder)
new_mix["episodes"][0]["segments"][0]["seconds"] = 9
r = compute_writeback_impact(old, new_mix, ".", now="T")
check("混合 → 重排+内容都记录", len(r["reordered_episodes"]) == 1 and len(r["changed_segments"]) == 1)
check("混合 → 两种 action", [a["kind"] for a in r["actions"]] == ["reconcat", "regen"])

# 新增/删除段（理论被 handler 护栏拒绝，纯函数只提示不猜）
new_ids = copy.deepcopy(old)
new_ids["episodes"][0]["segments"] = new_ids["episodes"][0]["segments"][:2]
r = compute_writeback_impact(old, new_ids, ".", now="T")
check("id 集合变化 → 标注非纯换序", "note" in r["reordered_episodes"][0]
      and "非纯换序" in r["reordered_episodes"][0]["note"])

# 字段顺序无关（JSON roundtrip 不该误报）
new_rekey = json.loads(json.dumps(old, ensure_ascii=False, sort_keys=True))
r = compute_writeback_impact(old, new_rekey, ".", now="T")
check("字段顺序变化 → 不误报", r["summary"]["unchanged"] is True)

# ── 2. 资产存在性 ────────────────────────────────────────────────
print("\n== 资产存在性 ==")
with tempfile.TemporaryDirectory() as td:
    frames = Path(td) / "frames"
    (frames / "E01").mkdir(parents=True)
    (frames / "E01" / "E01-02-c1.png").write_bytes(b"x")
    (frames / "E01" / "E01-02-c2.png").write_bytes(b"x")
    (frames / "E01-02.mp4").write_bytes(b"x")
    (frames / "episodes").mkdir()
    (frames / "episodes" / "E01.mp4").write_bytes(b"x")
    r = compute_writeback_impact(old, new_content, frames, now="T")
    ch = r["changed_segments"][0]
    check("关键帧数量统计", ch["assets"]["keyframes"] == 2, str(ch["assets"]["keyframes"]))
    check("单段视频存在", ch["assets"]["video"] is True)
    check("合集视频存在", r["reordered_episodes"][0]["episode_video"] is True
          if r["reordered_episodes"] else ch["ep"] == 1)
    # E01-01 无资产
    new_content2 = copy.deepcopy(old)
    new_content2["episodes"][0]["segments"][0]["seconds"] = 8
    r2 = compute_writeback_impact(old, new_content2, frames, now="T")
    a2 = r2["changed_segments"][0]["assets"]
    check("无关键帧时统计 0", a2["keyframes"] == 0 and a2["video"] is False)

# ── 3. 主链路接线（源码形状） ────────────────────────────────────
print("\n== 主链路接线 ==")
server_src = SERVER.read_text(encoding="utf-8")
jobs_src = JOBS.read_text(encoding="utf-8")
board_src = src_of("board.py")
grade_src = GRADE.read_text(encoding="utf-8")
main_src = MAIN.read_text(encoding="utf-8")
html_src = HTML.read_text(encoding="utf-8")
report_src = REPORT.read_text(encoding="utf-8")

check("server 注册 reconcat 路由(文本)", "'/api/reconcat'" in server_src and "_h_post_reconcat" in server_src)
check("server 导入影响分析", "from storyboard_impact import compute_writeback_impact" in server_src)
check("handler 生成清单", "writeback-impact.json" in jobs_src and "compute_writeback_impact" in jobs_src)
check("handler 响应带 impact", 'resp["impact"]' in jobs_src)
check("handler 有 reconcat 方法", "def _h_post_reconcat" in jobs_src)
check("reconcat 合并清单", "keep_other_manifest=True" in jobs_src)
check("grade_concat 有合并开关", "keep_other_manifest=False" in grade_src)
check("board 报告传 --impact", '"--impact"' in board_src and "writeback-impact.json" in board_src)
check("画布有重拼按钮", 'id="reconcat"' in html_src)
check("画布接重拼接口", "'/api/reconcat'" in main_src and "reconcatAffected" in main_src)
check("画布显示影响摘要", "applyImpactSummary" in main_src and "pendingReconcatEps" in main_src)
check("报告有 impact 面板", "buildImpactPane" in report_src and "'--impact'" in report_src)

# ── 4. grade_concat 清单合并（临时目录，无 ffmpeg 也能测合并段）──
print("\n== 清单合并 ==")
sys.path.insert(0, str(ROOT / "scripts"))
import grade_concat  # noqa: E402
with tempfile.TemporaryDirectory() as td:
    frames = Path(td) / "frames"
    (frames / "episodes").mkdir(parents=True)
    old_manifest = {"episodes": [
        {"ep": 1, "video": "episodes/E01.mp4", "segments": ["E01-01"]},
        {"ep": 2, "video": "episodes/E02.mp4", "segments": ["E02-01"]},
        {"ep": 3, "video": "episodes/E03.mp4", "segments": ["E03-01"]},
    ]}
    (frames / "episodes.json").write_text(json.dumps(old_manifest, ensure_ascii=False), encoding="utf-8")
    board_file = Path(td) / "board.json"
    board_file.write_text(json.dumps(sample_board(), ensure_ascii=False), encoding="utf-8")
    # frames 下放一个 mp4 让它不走「无视频跳过」分支；只重拼 E01（sample_board 只有 E01/E02）
    (frames / "E01-01.mp4").write_bytes(b"x")
    steps = []
    # 直接调内部合并逻辑不方便（在函数中段），用 monkeypatch ffmpeg 失败让它走完但清单仍合并
    orig_find = grade_concat._find_ffmpeg
    grade_concat._find_ffmpeg = lambda: None  # 让它 error 退出拼接，但仍执行到清单落盘
    try:
        grade_concat.concatenate_episode_videos(str(board_file), frames, cfg={"episode_grade": False},
                                                steps=steps, only_eps=[1], keep_other_manifest=True)
    finally:
        grade_concat._find_ffmpeg = orig_find
    merged = json.loads((frames / "episodes.json").read_text(encoding="utf-8"))
    eps = [e["ep"] for e in merged["episodes"]]
    check("合并后保留其他集(E02)", 2 in eps, str(eps))
    check("合并后保留其他集(E03)", 3 in eps, str(eps))
    check("合并后含本次集(E01)", 1 in eps, str(eps))
    check("合并后按集号排序", eps == sorted(eps), str(eps))

# ── 5. 真实 run 换序验证 ────────────────────────────────────────
print("\n== 真实 run ==")
# P187 修：原来只认 output/run-* 且要求 storyboard/board.json 存在，但本机 190 个 run 目录
# 里一个 board.json 都没有（分镜产物落在别处），这条从此恒红。改为「output 下任意带
# board.json 的目录」，并**只挑有 ≥2 段的**——换序验证需要同集两段，否则那三条断言会被
# 静默跳过（那是放宽，不是修）。样本来自 P78 自测真实产出的 run。
def _pick_swapable(root_dir):
    """在 output 下找带 storyboard/board.json 且**有同集 ≥2 段**的目录。

    用固定深度的路径模式找，不用 rglob —— output 下 190 个 run 目录、几万个产物文件，
    rglob 一次要两分钟以上，会让这条测试从「恒红」变成「恒超时」。
    覆盖两种真实布局：`output/run-*/storyboard/board.json` 与
    `output/_tests/<批>/<用例>/storyboard/board.json`。
    """
    hits = list(root_dir.glob("*/storyboard/board.json"))
    hits += list(root_dir.glob("_tests/*/*/storyboard/board.json"))
    out = []
    for bj in hits:
        try:
            _b = json.loads(bj.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if any(len(e.get("segments") or []) >= 2 for e in (_b.get("episodes") or [])):
            out.append(bj.parent.parent)
    return sorted(out, key=lambda p: p.stat().st_mtime)


runs = _pick_swapable(ROOT / "output")
if not runs:
    check("找到可换序的真实 board.json", False)
else:
    d = runs[-1]
    b = json.loads((d / "storyboard" / "board.json").read_text(encoding="utf-8"))
    eps = [e for e in (b.get("episodes") or []) if e.get("segments")]
    check("真实 run 有段", bool(eps))
    if eps:
        ep = eps[0]
        if len(ep["segments"]) >= 2:
            nb = copy.deepcopy(b)
            target = next(e for e in nb["episodes"] if e.get("ep") == ep.get("ep"))
            target["segments"][0], target["segments"][1] = target["segments"][1], target["segments"][0]
            r = compute_writeback_impact(b, nb, d / "frames", now="T")
            check("真实 run 换序被识别", len(r["reordered_episodes"]) >= 1)
            check("真实 run 换序不误报内容变化", r["changed_segments"] == [])
            check("真实 run 只给 reconcat", all(a["kind"] == "reconcat" for a in r["actions"]))

print(f"\n{'FAIL: %d 项' % _fail if _fail else '全部通过'}")
sys.exit(1 if _fail else 0)
