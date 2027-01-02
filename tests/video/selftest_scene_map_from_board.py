# -*- coding: utf-8 -*-
"""⑨ 参考图三件套（关键帧 / 人物定妆 / 场景）必须真的组得起来（2026-12-16 报障回归）。

现场两处断链：
  1) `_assemble_ref_list` 组图之后，场景图始终缺席 —— board 现行结构里
     `episodes[].segments[].sceneIndex` 是段上字段，`sceneId` 只在 `cuts[].sceneId`，
     旧代码只读 `episodes[].scenes`，映射为空 → 场景图永远找不到；
  2) 真实 ⑨ 分支里角色图取自 `seg["cuts"]`，而此时 `seg` 是 export 出的
     `seedance-manifest` 条目（`cuts` 是**数字**），直接迭代抛
     `TypeError: 'int' object is not iterable`，整步被 except 吞成一行 error。

判据：
  [1] scene_map_from_board 认旧结构（episodes[].scenes）
  [2] scene_map_from_board 认现行结构（segments[].sceneIndex + cuts[].sceneId）
  [3] 段上直接带 sceneId 时优先，不必下探 cuts
  [4] 未知 sceneId / 缺 art.json → 不编造映射，返回空表
  [5] 段缺 sceneIndex 时跳过，不抛异常
  [6] _assemble_ref_list：顺序「关键帧→人物定妆→场景」
  [7] _assemble_ref_list：超上限先砍人物图，关键帧与场景必保
  [8] 结构锁：⑨ 角色/场景信息必须从 _board_segs 取（不得再迭代 manifest 的 cuts）

用法：python tests/video/selftest_scene_map_from_board.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT  # noqa: E402

sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # tests/（P187：让 _src 可 import）
from _src import src_of  # noqa: E402  P187：拆包后按碎片拼回原文件文本
import board_video as board  # noqa: E402

passed = 0
failures = []


def check(cond, label, detail=""):
    global passed
    if cond:
        passed += 1
    else:
        failures.append("%s %s" % (label, detail))


ART = {"scenes": [{"id": "S01", "name": "档案科"},
                  {"id": "S02", "name": "公寓"},
                  {"id": "S03", "name": "咖啡馆"}]}


def test_old_board():
    b = {"episodes": [{"scenes": [{"sceneIndex": 1, "sceneId": "S01"},
                                 {"sceneIndex": 2, "sceneId": "S02"}],
                       "segments": []}]}
    got = board.scene_map_from_board(b, ART)
    check(got == {1: "档案科", 2: "公寓"}, "旧结构 scenes → 映射", str(got))


def test_new_board():
    b = {"episodes": [{"segments": [
        {"id": "E01-01", "sceneIndex": 1,
         "cuts": [{"sceneId": "S01", "characters": ["C01"]}]},
        {"id": "E01-02", "sceneIndex": 2,
         "cuts": [{"sceneId": "S02"}]},
    ]}]}
    got = board.scene_map_from_board(b, ART)
    check(got == {1: "档案科", 2: "公寓"}, "现行结构 segments+cuts → 映射", str(got))


def test_segment_scene_id():
    b = {"episodes": [{"segments": [{"sceneIndex": 3, "sceneId": "S03", "cuts": []}]}]}
    got = board.scene_map_from_board(b, ART)
    check(got == {3: "咖啡馆"}, "段上 sceneId 优先", str(got))


def test_unknown_and_missing():
    b = {"episodes": [{"segments": [{"sceneIndex": 9, "cuts": [{"sceneId": "S99"}]}]}]}
    check(board.scene_map_from_board(b, ART) == {}, "未知 sceneId → 空表（不编造）")
    check(board.scene_map_from_board(b, {}) == {}, "空 art → 空表")
    check(board.scene_map_from_board({"episodes": [{"segments": [{"id": "E01-01"}]}]}, ART) == {},
          "段缺 sceneIndex → 跳过")


def test_no_index_error():
    # 回归点：旧实现直接迭代 seg["cuts"]，manifest 里是 int → TypeError
    b = {"episodes": [{"segments": [{"sceneIndex": 1, "cuts": 1}]}]}
    try:
        got = board.scene_map_from_board(b, ART)
        ok = got == {}
    except Exception as e:  # noqa: BLE001
        ok = False
        got = repr(e)
    check(ok, "cuts 为数字不抛异常", str(got))


def test_assemble_order():
    refs = board._assemble_ref_list("kf.png", ["c1.png", "c2.png"], "sc.png", 6)
    check(refs == ["kf.png", "c1.png", "c2.png", "sc.png"], "顺序 关键帧→人物→场景", str(refs))
    check(board._assemble_ref_list("", ["c1.png"], "sc.png", 6) == ["c1.png", "sc.png"],
          "无关键帧时人物在前")
    check(board._assemble_ref_list("kf.png", [], "", 6) == ["kf.png"], "只有关键帧")


def test_assemble_trim():
    chars = ["c1.png", "c2.png", "c3.png"]
    refs = board._assemble_ref_list("kf.png", chars, "sc.png", 3)
    check("sc.png" in refs, "截断时场景必保", str(refs))
    check("kf.png" not in refs, "人物+场景吃满时限 → 关键帧让位", str(refs))
    check(len(refs) == 3, "截断到上限", str(refs))
    refs4 = board._assemble_ref_list("kf.png", chars, "sc.png", 2)
    check(len(refs4) == 2 and refs4[-1] == "sc.png", "上限 2 时保场景+首个角色", str(refs4))
    # 去重保序：同一张图重复给也只算一次
    refs_dup = board._assemble_ref_list("kf.png", ["kf.png", "c1.png"], "c1.png", 6)
    check(refs_dup == ["kf.png", "c1.png"], "去重保序", str(refs_dup))


def test_structure_lock():
    src = src_of("board_video.py")
    check("_bseg = _board_segs.get(seg_id) or {}" in src,
          "⑨ 角色图取自 board 段（_bseg），不再迭代 manifest 的 cuts")
    check("for _cut in _cuts:" in src, "迭代归一后的 _cuts 列表")
    check("_scene_name_by_idx = scene_map_from_board(_bp, _art)" in src,
          "场景映射统一走 scene_map_from_board")


def main():
    test_old_board()
    test_new_board()
    test_segment_scene_id()
    test_unknown_and_missing()
    test_no_index_error()
    test_assemble_order()
    test_assemble_trim()
    test_structure_lock()
    if failures:
        print("✗ %d 项失败：" % len(failures))
        for f in failures:
            print("  -", f)
        return 1
    print("✓ %d 项自测全部通过" % passed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
