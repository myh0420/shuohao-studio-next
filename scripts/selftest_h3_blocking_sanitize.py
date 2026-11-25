"""H3 视频提示词人名脱敏自测（与 prompt-no-names 门配套）。

背景：上一轮把 blocking 塞进 h3Prompt，staging 走位句带角色名直接撞门。
修法：给 board.py 加 _sanitize_blocking_for_h3()，在进 h3Prompt 前脱敏；
board 段级 blocking 字段保留原名（Seedance / roll-call 仍用真名）。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "webapp"))


def make_seg(cuts=None, blocking=None):
    base = {
        "id": "E01-01",
        "blocking": blocking or '平安居左、如意居右，相向而立，间距约一臂。',
        "soundscape": "风声",
        "music": "无",
    }
    if cuts is None:
        cuts = [
            {"seconds": 5.0, "shot": "中景，两人对话", "camera": "fixed",
             "characters": ["平安", "如意"]},
            {"seconds": 4.0, "shot": "近景，平安侧脸", "camera": "static",
             "characters": ["平安"]},
        ]
    base["cuts"] = cuts
    return base


def main():
    from board import _build_h3_zh, _build_blocking, _sanitize_blocking_for_h3

    n_passed = 0
    n_fail = 0

    def check(label: str, got, want):
        nonlocal n_passed, n_fail
        ok = got == want
        if ok:
            n_passed += 1
        else:
            n_fail += 1
            print(f"✗ {label}\n  expect={want!r}\n  got   ={got!r}")

    # A. 模板走位句不含名字 —— _build_blocking 本身已是干净模板
    check("空名 → 无名字模板", _build_blocking([]), '空镜，无人物走位。')
    b1 = _build_blocking(["平安"])
    check("单名 → 无名字（含人物占位）", "人物" in b1 and "平安" not in b1, True)
    b2 = _build_blocking(["平安", "如意"])
    check("双名 → 无名字（含人物占位）", "人物" in b2 and "平安" not in b2 and "如意" not in b2, True)
    b3 = _build_blocking(["a", "b", "c"])
    check("三名 → 无名字（含人物占位）", "人物" in b3 and "a" not in b3, True)

    # B. staging 走位句 — 角色名替换为 人物 N
    orig = '玄衡叟居左、平安居右，相向而立，间距约一臂。'
    sanitized = _sanitize_blocking_for_h3(orig, ["玄衡叟", "平安"])
    check("staging 双主角——替换后无原名", "玄衡叟" not in sanitized and "平安" not in sanitized, True)
    check("staging 双主角——含人物占位", "人物" in sanitized, True)

    single_orig = '如意立于殿中，正面朝向镜头。'
    single_san = _sanitize_blocking_for_h3(single_orig, ["如意"])
    check("staging 单主角——替换后无原名", "如意" not in single_san, True)
    check("staging 单主角——含人物占位", "人物" in single_san, True)

    triple_orig = '执事长老居左、夺念死士（三名）围于右侧后方，三人呈扇形护持中间的人物。'
    triple_san = _sanitize_blocking_for_h3(triple_orig, ["执事长老", "夺念死士（三名）"])
    check("staging 含群演称呼——原称呼被替换", "执事长老" not in triple_san, True)

    # C. H3 整体输出不再含原始角色名
    seg = make_seg(blocking='平安居左、如意居右，相向而立，间距约一臂。')
    out = _build_h3_zh(seg, [], names=["平安", "如意"])
    check("h3Prompt 整段不含「平安」", "平安" not in out, True)
    check("h3Prompt 整段不含「如意」", "如意" not in out, True)
    check("h3Prompt 含人物占位", "人物" in out, True)

    # D. board 段级 blocking 原样保留（不进 H3 的那份）
    seg2 = make_seg(blocking='玄衡叟执手，面有忧色。')
    out2 = _build_h3_zh(seg2, [], names=["玄衡叟"])
    check("段级 blocking 仍存真名（出参不覆盖 board）", seg2["blocking"] == '玄衡叟执手，面有忧色。', True)
    check("进入 H3 的 blocking 已脱敏", "玄衡叟" not in out2, True)
    check("脱敏后仍有走位语义", "执手" in out2, True)

    # E. 空 blocking 不产生多余段落（传显式空字符串覆盖默认值）
    seg_empty = make_seg(blocking=None)
    seg_empty["blocking"] = ''
    out_empty = _build_h3_zh(seg_empty, [], names=["平安"])
    check("空 blocking 不含【人物关系与构图逻辑】",
          "【人物关系与构图逻辑】" not in out_empty,
          True)

    # F. 兼容既有调用方：_build_h3_zh(seg, lb) 仍正常（names=None 退化旧路径）
    seg_old = make_seg(blocking='空镜，无人物走位。')
    out_old = _build_h3_zh(seg_old, [])
    check("旧调用姿势（不传 names）不崩溃且保持走位语义",
          "空镜，无人物走位。" in out_old,
          True)

    print(f"\n通过 {n_passed} 项，失败 {n_fail} 项")
    sys.exit(0 if n_fail == 0 else 1)


if __name__ == "__main__":
    main()
