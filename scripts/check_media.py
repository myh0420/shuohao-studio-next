# -*- coding: utf-8 -*-
"""成片体检的单独入口（P159）。

T6 / C6 跑管线时会顺手调用 `lanes.mediacheck`；这个脚本是给「只有一条 mp4、
不想重跑整条管线」用的复检口——和 `scripts/check_talk.py <run_dir>` 同一个用意：
质检不该只能靠跑全流程才碰得到。

用法：
    python scripts/check_media.py <mp4>              # 人读
    python scripts/check_media.py <mp4> --json       # 落账
    python scripts/check_media.py <mp4> --no-voice   # 这条片本来就没旁白（纯配乐）

退出码：0 全过；1 有缺陷（problems 非空）；2 文件不在或环境跑不起来。
"""

import argparse
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _p in (str(_ROOT / "webapp"), str(_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from lanes import mediacheck  # noqa: E402


def main(argv=None):
    ap = argparse.ArgumentParser(description="成片体检：黑帧 / 静音段 / 音画差 / 低频长音")
    ap.add_argument("mp4", help="成片路径")
    ap.add_argument("--json", action="store_true", help="只输出 JSON（给账本读）")
    ap.add_argument("--no-voice", action="store_true", help="这条片本来就没有人声")
    ap.add_argument("--no-hum", action="store_true", help="跳过低频长音判定（更快）")
    a = ap.parse_args(argv)

    p = Path(a.mp4)
    if not p.is_file():
        sys.stderr.write("成片不在：%s\n" % p)
        return 2
    doc = mediacheck.probe(p, with_hum=not a.no_hum)
    v = mediacheck.judge(doc, want_voice=not a.no_voice)
    out = {"media": doc, "judge": v}
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print("文件：%s（%.1f MB）" % (doc["path"], (doc.get("bytes") or 0) / 1048576.0))
        print("时长：画面 %s / 声音 %s（差 %s）" % (
            doc.get("video_sec"), doc.get("audio_sec"), doc.get("av_diff")))
        print("黑帧：%d 段，共 %.2fs（最长 %.2fs）" % (
            doc["black"].get("n"), doc["black"].get("total"), doc["black"].get("longest")))
        print("静音：%d 段，共 %.2fs（最长 %.2fs）" % (
            doc["silence"].get("n"), doc["silence"].get("total"),
            doc["silence"].get("longest")))
        print("过零率 %s / 响度 %s → %s" % (
            doc["hum"].get("zcr"), doc["hum"].get("rms_db"),
            "低频长音" if doc["hum"].get("hum") else "有起伏"))
        print("结论：%s" % ("通过" if v["ok"] else "不合格"))
        for x in v["problems"]:
            print("  ✗ %s" % x)
        for x in v["warnings"]:
            print("  ! %s" % x)
    return 0 if v["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
