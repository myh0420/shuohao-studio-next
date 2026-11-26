# -*- coding: utf-8 -*-
"""自测：_distribute_beats 的台词感知切分（dialogue-fit 根因修复）。

背景：分镜 seed 按拍号把 1..B 均分成 n 个 cut，不看台词密度。真实 E06 里
beat16(3.3s)+beat17(7.3s，两句不同说话人) 被均进同一 cut = 10.6s，超过
dialogue_ceiling=10 → dialogue-fit 门失败，而该场 31 拍只用了 20 镜，本可拆开。
修法：给每拍台词秒数，均分若有超载段则用 DP 在同样 n 段内重划分，最小化最大负载。

不启动服务、不联网、不改任何文件。
"""
import sys
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
sys.path.insert(0, str(ROOT / "webapp"))
from board import _distribute_beats  # noqa: E402

_fail = 0


def check(label, cond, detail=""):
    global _fail
    print(("PASS " if cond else "FAIL ") + label + (("  " + detail) if detail else ""))
    if not cond:
        _fail += 1
    return bool(cond)


def load(bounds, secs):
    return [round(sum(secs[a - 1:b]), 1) for a, b in bounds]


def continuous(bounds, B):
    return (len(bounds) > 0 and bounds[0][0] == 1 and bounds[-1][1] == B
            and all(bounds[i][1] + 1 == bounds[i + 1][0] for i in range(len(bounds) - 1))
            and all(a <= b for a, b in bounds))


def main():
    # 1. 无 secs：完全保持原均分（向后兼容）
    base = _distribute_beats(10, 3)
    check("无 secs 走原均分", base == [(1, 3), (4, 6), (7, 10)], str(base))

    # 2. 有 secs 但无超载：不重排（避免无谓改动拍号归属）
    secs = [1.0] * 10
    check("无超载保持原均分", _distribute_beats(10, 3, secs, 10) == base)

    # 3. 均分超载 → DP 消除，且段数/连续性不破
    secs = [0, 0, 0, 0, 0, 0, 0, 0, 3.3, 7.3]  # 末段 [7,10]? 10拍3段→[1,3][4,6][7,10]，末段 10.6 超载
    b = _distribute_beats(10, 3, secs, 10)
    check("超载触发重排（不再是原均分）", b != base, str(b))
    check("重排后段数仍为 n", len(b) == 3)
    check("重排后连号不漏不重叠", continuous(b, 10))
    check("重排后每段台词 ≤ ceiling", all(x <= 10 + 1e-9 for x in load(b, secs)), str(load(b, secs)))
    check("长台词 3.3/7.3 被拆到不同段",
          not any(a <= 9 <= c and a <= 10 <= c for a, c in b), str(b))

    # 4. 单句本身就超 ceiling → 放弃重排（交回门提示，不硬切）
    big = [12.0] + [0.0] * 9
    b2 = _distribute_beats(10, 3, big, 10)
    check("单句超 ceiling 放弃重排", b2 == base, str(b2))

    # 5. n >= B：早返回保持原函数行为（调用点 N=min(N,total_beats) 保证不会真发生）
    b3 = _distribute_beats(3, 5)
    secs_b3 = [1.0, 1.0, 1.0]
    check("n>B 不崩且返回 n 段", len(b3) == 5)
    check("n>B 早返回与原均分一致", b3 == _distribute_beats(3, 5, secs_b3, 10))
    check("n==B 每拍一段", _distribute_beats(3, 3, secs_b3, 10) == [(1, 1), (2, 2), (3, 3)])

    # 6. 真实 E06 数据回归
    import json
    data = ROOT / "output/run-1794923340-b28621d1/storyboard/board.json"
    if data.exists():
        bd = json.loads(data.read_text(encoding="utf-8"))
        ep6 = next(e for e in bd["episodes"] if e["ep"] == 6)
        scn = next(s for s in ep6["seedScenes"] if s.get("sceneIndex") == 1)
        beats = scn["beats"]
        secs = [float(x.get("seconds", 0) or 0) if x.get("kind") == "line" else 0.0 for x in beats]
        B, n = len(beats), 20
        old = _distribute_beats(B, n)  # 无 secs = 原逻辑
        new = _distribute_beats(B, n, secs, 10)
        old_over = [x for x in load(old, secs) if x > 10]
        new_over = [x for x in load(new, secs) if x > 10]
        check("真实 E06 原均分确有超载段", bool(old_over), str(old_over))
        check("真实 E06 重排后无超载段", not new_over, str(load(new, secs)))
        check("真实 E06 段数仍 20", len(new) == 20)
        check("真实 E06 连号不漏", continuous(new, B))
        hit = [x for x in new if x[0] <= 17 <= x[1]]
        check("真实 E06 beat17 单独或轻负载成镜",
              bool(hit) and (secs[hit[0][0] - 1:hit[0][1]]) and load(hit, secs)[0] <= 10,
              "beat17 段=%s load=%s" % (hit, load(hit, secs)))
    else:
        print("SKIP 真实 E06 数据不存在:", data)

    print()
    if _fail:
        print("FAILED %d 项" % _fail)
        sys.exit(1)
    print("ALL PASS")


if __name__ == "__main__":
    main()
