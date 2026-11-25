"""一次性存量修复：把旧 board.json 里 h3Prompt 的角色名替换为「人物N」。

背景：2026-11-25 的 c0f4be6/70d1360 补丁修了生成器，但此前生成的旧 board.json
里的 h3Prompt 仍带真名。本脚本只做原地替换，不动 blocking / rollCall / cut.shot。

用法：
    python scripts/fix_h3_name_sanitization.py [--dry-run] [--run <run-dir>]
    python scripts/fix_h3_name_sanitization.py --all
    python scripts/fix_h3_name_sanitization.py                # 默认扫描 output/run-*
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 已知角色名清单：按长度降序排，长名前缀不会被短名截半
_CAST_NAMES_SORTED = sorted([
    "夺念死士（三名）",
    "夺念死士",
    "执法长老",
    "执事长老",
    "玄衡叟",
    "平安",
    "如意",
], key=lambda x: -len(x))


def sanitize_text(text: str) -> str:
    """对文本做角色名→人物N替换（与生产逻辑口径一致）。
    先长后短避免前缀截断；群演兜底 regex 同生产逻辑。
    """
    if not text:
        return text
    s = text
    for old in _CAST_NAMES_SORTED:
        s = s.replace(old, f"人物 N({old})")
    # 群演兜底
    groups = [
        "执事长老", "执法长老", "夺念死士", "弟子们", "弟子", "侍卫",
        "门人", "左右", "随从", "侍从", "众人",
    ]
    seen: set[str] = set()
    for g in groups:
        m = re.search(rf"{re.escape(g)}[,，、\s（(]", s)
        if m and g not in seen:
            seen.add(g)
            s = s.replace(g, "人物N")
    return s


def fix_board(board_file: Path, dry_run: bool) -> int:
    """修复单个 board.json。返回修复段数。"""
    text = board_file.read_text(encoding="utf-8")
    try:
        board = json.loads(text)
    except Exception as e:
        print(f"[ERROR] 无法解析 {board_file}: {e}")
        return 0
    fixed = 0
    changed = False
    for ep in board.get("episodes") or []:
        for seg in ep.get("segments") or []:
            h3 = seg.get("h3Prompt")
            if not h3:
                continue
            fresh = sanitize_text(h3)
            if fresh != h3:
                seg["h3Prompt"] = fresh
                fixed += 1
                changed = True
    if not changed:
        print(f"[OK]   {board_file.name}: 无需修改 ({fixed} 段)")
        return 0
    out_text = json.dumps(board, ensure_ascii=False, indent=2)
    if dry_run:
        # 仅打印摘要，不写盘
        sample_seg = next(
            (seg for ep in board.get("episodes", [])
             for seg in ep.get("segments", [])
             if seg.get("h3Prompt") != (text := None)),
            None,
        )
        print(f"[DRY]  {board_file.name}: 将修复 {fixed} 段 h3Prompt（未落盘）")
        return fixed
    board_file.write_text(out_text, encoding="utf-8")
    print(f"[FIX]  {board_file.name}: 修复 {fixed} 段 h3Prompt")
    return fixed


def main():
    ap = argparse.ArgumentParser(description="存量修复旧 board.json 的 h3Prompt 角色名")
    ap.add_argument("--dry-run", action="store_true", help="只展示不写盘")
    ap.add_argument("--run", metavar="RUN_DIR", help="指定单个 run 目录（相对或绝对）")
    ap.add_argument("--all", action="store_true", help="扫描所有 output/run-*")
    args = ap.parse_args()

    targets: list[Path] = []
    if args.run:
        p = Path(args.run)
        if not p.is_absolute():
            p = ROOT / p
        targets.append(p / "storyboard" / "board.json")
    elif args.all:
        targets = sorted(ROOT.glob("output/*/storyboard/board.json"))
    else:
        targets = sorted(ROOT.glob("output/run-*/storyboard/board.json"))

    if not targets:
        print("[INFO] 未发现 board.json，退出")
        sys.exit(0)

    total_fixed = 0
    for bf in targets:
        if bf.exists():
            total_fixed += fix_board(bf, dry_run=args.dry_run)
        else:
            print(f"[SKIP] {bf} 不存在")
    print(f"\n总计：{len(targets)} 个 board.json，修复 {total_fixed} 段 h3Prompt")
    sys.exit(0)


if __name__ == "__main__":
    main()
