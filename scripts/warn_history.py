# -*- coding: utf-8 -*-
"""P115：警告历史。把 output 下所有 codev_report.json 收成一条时间线。

为什么要这个：P114 把三条警告清成了 0，可"现在是 0"这件事本身看不出
"以前是 3、什么时候变 0、中间又冒过什么"。数字只落单次快照，回看就只剩回忆。
这里只做一件薄事：按出片时刻排一遍，逐条记 problems / warnings 的条数与文案。

用法：
    python scripts/warn_history.py            # 打印 + 落 output/_warn_history.json
    python scripts/warn_history.py --md       # 额外打印一段可贴进报告的表格
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(p):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _row(r, rel, src):
    m = r.get("metrics") or {}
    hud = m.get("hud") or {}
    loud = m.get("loud") or {}
    return {
        "at": str(r.get("at") or ""),
        "dir": rel,
        "src": src,
        "ok": bool(r.get("ok")),
        "problems_n": len(r.get("problems") or []),
        "warnings_n": len(r.get("warnings") or []),
        # P117：原文各留 5 条。只留条数的话，页面上一行"提醒 3"点不开、
        # 看不出是哪三条；全留又会让几百条账把时间线撑爆（一条提醒可能上百字）。
        "problems": list(r.get("problems") or [])[:5],
        "warnings": list(r.get("warnings") or [])[:5],
        "hud_verdict": hud.get("verdict"),
        "hud_warn_n": len(hud.get("warnings") or []),
        "hud_ruler": hud.get("probe_widths"),
        "loud_lufs": loud.get("lufs"),
        "loud_verdict": loud.get("verdict"),
    }


def collect(root=None, extras=None):
    """扫 output 下所有出片账；extras 是 [(标签, 路径)]，用来并入一次性验证跑。

    为什么要有 extras：有好几批的检查是拿临时目录跑的，账没落在 output 里，
    于是"当时有几条警告"就只剩报告里的一句话。这里允许把那种账显式并进来，
    并在行里标 src，不伪装成"盘上真有这条出片"。
    """
    root = Path(root or ROOT)
    rows = []
    for p in sorted((root / "output").glob("**/codev_report.json")):
        r = _read(p)
        if not isinstance(r, dict):
            continue
        try:
            rel = str(p.parent.relative_to(root))
        except ValueError:
            rel = p.parent.name
        rows.append(_row(r, rel, "output"))
    for label, path in (extras or []):
        d = _read(Path(path))
        if not isinstance(d, dict):
            continue
        if isinstance(d.get("after"), dict):          # {before, after} 那种前后对照账
            for tag in ("before", "after"):
                if isinstance(d.get(tag), dict):
                    rows.append(_row(d[tag], "%s·%s" % (label, tag), "extra"))
        else:
            rows.append(_row(d, label, "extra"))
    rows.sort(key=lambda x: (x["at"], x["dir"]))
    return rows


def table(rows):
    out = ["| 出片时刻 | 来源 | 目录末段 | 合格 | 问题 | 提醒 | 画面结论 | 尺子 | 响度 |",
           "|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        out.append("| %s | %s | %s | %s | %d | %d | %s | %s | %s |" % (
            r["at"] or "—", "盘上" if r["src"] == "output" else "一次性跑",
            r["dir"].replace("\\", "/").split("/")[-1][:20], "是" if r["ok"] else "否",
            r["problems_n"], r["warnings_n"],
            r["hud_verdict"] or "—", r["hud_ruler"] or "—",
            ("%.2f %s" % (r["loud_lufs"], r["loud_verdict"]))
            if r["loud_lufs"] is not None else "—"))
    return "\n".join(out)


def summary(rows):
    """给人看的一段话：最新一条、有没有出现过非零、全程最大值。"""
    if not rows:
        return "output 下还没有 codev_report.json。"
    last = rows[-1]
    dirty = [r for r in rows if r["warnings_n"] or r["problems_n"]]
    lines = ["共 %d 条记录，最新一条：%s（问题 %d、提醒 %d、画面 %s、尺子 %s）"
             % (len(rows), last["at"] or "—", last["problems_n"],
                last["warnings_n"], last["hud_verdict"] or "—",
                last["hud_ruler"] or "—")]
    if dirty:
        worst = max(dirty, key=lambda r: r["warnings_n"] + r["problems_n"])
        lines.append("出现过非零的 %d 条，最多的一条：%s·%s（%d 条）"
                     % (len(dirty), worst["at"] or "—", worst["dir"],
                        worst["warnings_n"] + worst["problems_n"]))
        nz = rows.index(dirty[-1])
        if nz < len(rows) - 1:
            lines.append("最后一次出现非零之后又跑了 %d 条，都是零"
                         % (len(rows) - 1 - nz))
    else:
        lines.append("这批账里全程零问题零提醒 —— 注意这只覆盖「留下账的那些跑」，"
                     "更早几批跑在临时目录、账没留，无法从这里复原。")
    return "\n".join(lines)


LEDGER = "output/_warn_history.json"


def append(root=None, report_path=None, cap=400):
    """P116：一次真跑收尾就把自己记进账，不再靠人记得手动跑脚本。

    只做追加，不重扫整个 output（重扫是 collect 的事，几十条账全遍历一遍没必要）。
    同一条（同目录、同时刻）已经在账里就不重复写——重开详情、再对一次账都会
    再调一次这里，写重了时间线上就会出现两条一模一样的记录。

    任何异常都吞掉：记账是收尾动作，不能因为账写不进去就让一条已经出好片的活儿
    在最后一步报错。
    """
    root = Path(root or ROOT)
    if not report_path:
        return False
    p = Path(report_path)
    r = _read(p)
    if not isinstance(r, dict):
        return False
    try:
        rel = str(p.parent.relative_to(root))
    except ValueError:
        rel = p.parent.name
    row = _row(r, rel, "output")
    dst = root / LEDGER
    doc = _read(dst) or {}
    rows = list(doc.get("rows") or []) if isinstance(doc, dict) else []
    for old in rows:
        if not isinstance(old, dict):
            continue
        if old.get("dir") == row["dir"] and old.get("at") == row["at"]:
            return False
    rows.append(row)
    rows.sort(key=lambda x: (str(x.get("at") or ""), str(x.get("dir") or "")))
    rows = rows[-cap:]
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.parent / (dst.name + ".part")
        tmp.write_text(json.dumps({"rows": rows, "n": len(rows)},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(dst)
    except Exception:
        return False
    return True


def rows_for(root=None, rel_dir="", meta=None):
    """P116：页面只关心"这一片"的几条，不是整条时间线。

    先看账里有没有、按目录末段匹配；账里没有（比如这一片还没跑完、或账被清过）
    就退回现读这一片的 codev_report.json，至少能把最近一条摆出来。

    P118：多给一个 `meta` 出口（可选，传个 dict 进去就地填），说明这几行到底是
    **从盘上全盘那条账里切出来的**（`from="ledger"`），还是**账里没有它、只好现读
    这一片的出片账**（`from="report"`）。页面要写"更早的 N 次也在账里"，就得先
    知道这 N 行是不是真在账里——不然那句话是替人猜的。
    顺带把全盘账的规模（`ledger_n` / `dirs_n`）交出去：页面能说清"这一片 3 次"
    放在"全盘 47 条 · 9 个目录"里是什么位置。
    """
    root = Path(root or ROOT)
    key = str(rel_dir or "").replace("/", "\\").strip("\\")
    doc = _read(root / LEDGER) or {}
    all_rows = [r for r in (doc.get("rows") or []) if isinstance(r, dict)]
    rows = [r for r in all_rows if str(r.get("dir") or "").replace("/", "\\") == key]
    from_where = "ledger"
    if not rows:
        from_where = "report"
        one = _read(root / rel_dir / "codev_report.json") if rel_dir else None
        if isinstance(one, dict):
            rows = [_row(one, rel_dir, "output")]
        else:
            from_where = "none"
    rows.sort(key=lambda x: str(x.get("at") or ""))
    if isinstance(meta, dict):
        meta["from"] = from_where
        meta["ledger_n"] = len(all_rows)
        meta["dirs_n"] = len({str(r.get("dir") or "") for r in all_rows})
        meta["ledger_at"] = str(doc.get("at") or "")
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--extra", action="append", default=[],
                    help="标签=路径，把一次性验证跑的账并进时间线（可多次）")
    ap.add_argument("--md", action="store_true")
    a = ap.parse_args(argv)
    root = Path(a.root or ROOT)
    extras = []
    for spec in a.extra:
        if "=" not in spec:
            continue
        label, path = spec.split("=", 1)
        extras.append((label.strip(), path.strip()))
    rows = collect(root, extras)
    dst = Path(a.out) if a.out else (root / "output" / "_warn_history.json")
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(json.dumps({"rows": rows, "n": len(rows)},
                              ensure_ascii=False, indent=1), encoding="utf-8")
    print(summary(rows))
    print("\n落盘：%s（%d 条）" % (dst.name, len(rows)))
    if a.md:
        print("\n" + table(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
