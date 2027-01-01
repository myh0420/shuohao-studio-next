"""R2 接触表：从 probe.json 的镜表抽帧拼一张总览图（P25 从 R1 里拆出来）。

为什么单列一步：接触表是拆片里唯一"人不看数、只扫一眼"的产物。
它坏了不会让任何一份 JSON 变得不可用，所以原来藏在 R1 里时——
删掉它自检只报 △、详情那栏缩略图空着、判据完全不看它。
拆成独立一步之后：删了它只有这一行变「缺」，点「↻ 重算这一步」也只补这一张图，
probe.json / pace_baseline.json 一个字都不动。

只读参考片与 probe.json，只写 probe/contact_sheet.jpg，不碰 probe.json（改它的 mtime
会把下游"画像比 probe 新"那条判据一起打翻）。

用法：
    python scripts/reverse_sheet.py output/x/probe.json --out output/x [--src 参考片]
                                   [--max 8] [--workers 4] [--json]
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reverse_probe as rp  # noqa: E402


def load_probe(path):
    p = Path(path)
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except Exception as e:
        raise SystemExit("probe.json 读不出来：%s（%s）" % (p, e))
    if not isinstance(doc, dict):
        raise SystemExit("probe.json 不是对象：%s" % p)
    return doc


def build(probe_path, out_dir=None, src=None, max_shots=rp.SHEET_MAX_SHOTS,
          workers=None, quiet=False):
    probe = load_probe(probe_path)
    out = Path(out_dir).resolve() if out_dir else Path(probe_path).resolve().parent
    sp = out / "probe" / "contact_sheet.jpg"
    sp.parent.mkdir(parents=True, exist_ok=True)
    shots = probe.get("shots") or []
    if not shots:
        raise SystemExit("probe.json 里没有镜表（shots 空），没东西可画")
    src_p = Path(src or probe.get("src") or "")
    if not src_p.is_file():
        raise SystemExit("参考片不存在：%s" % src_p)
    t0 = time.time()
    ok = rp.make_sheet(Path(src_p).resolve(), shots, sp,
                       max_shots=int(max_shots), workers=workers)
    if not ok:
        raise SystemExit("接触表生成失败（抽帧这一步没成功）")
    info = {"file": str(sp), "bytes": sp.stat().st_size,
            "shots": int((probe.get("shot_stats") or {}).get("count") or len(shots)),
            "drawn": min(len(shots), int(max_shots)),
            "sec": round(time.time() - t0, 2)}
    if not quiet:
        print("接触表：%s · %d 镜（画 %d 行）/ %.0fKB / %.1fs"
              % (sp.name, info["shots"], info["drawn"],
                 info["bytes"] / 1024.0, info["sec"]))
    return info


def main(argv=None):
    ap = argparse.ArgumentParser(description="从 probe.json 的镜表生成接触表")
    ap.add_argument("probe", help="probe.json 路径")
    ap.add_argument("--out", default="", help="产出目录（默认 probe.json 所在目录）")
    ap.add_argument("--src", default="", help="参考片（默认用 probe.json 里记的 src）")
    ap.add_argument("--max", type=int, default=rp.SHEET_MAX_SHOTS, help="最多画几镜，默认 8")
    ap.add_argument("--workers", type=int, default=0, help="并发抽帧数（0=按 CPU 自动）")
    ap.add_argument("--json", action="store_true", help="打印 JSON")
    a = ap.parse_args(argv)
    info = build(a.probe, a.out or None, a.src or None, a.max,
                 None if not a.workers else a.workers, quiet=a.json)
    if a.json:
        print(json.dumps(info, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
