"""P34：轻剪辑（lanes/cut.py + /api/job/<id>/cut）单测。

一条都不 mock ffmpeg：现场造一条 6 秒带音轨的源片，真跑 C1→C4，
再拿真产物（parts/、final/、bundle/edit.json）逐项对账。

跑法：
    PYTHONPATH=<root>\webapp;<root>\scripts <项目 python> tests\lanes\selftest_cut.py
"""
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from lanes import cut as C                      # noqa: E402
from lanes.context import build_lane_context    # noqa: E402

OUT = ROOT / "output" / "_tests" / "p34"
OUT.mkdir(parents=True, exist_ok=True)

_ok = 0
_bad = []
_cases = []


def check(label, cond, detail=""):
    global _ok
    if cond:
        _ok += 1
        print("  ok   %s" % label)
    else:
        _bad.append(label)
        print("  FAIL %s %s" % (label, detail))


def rec(name, **kw):
    _cases.append(dict(name=name, **kw))


def make_src(path, sec=6.0, audio=True, w=320, h=180):
    """造源片：左半蓝右半橙，颜色会随时间变，切出来的段肉眼能分清。"""
    args = [C._exe("ffmpeg"), "-y", "-hide_banner", "-v", "error",
            "-f", "lavfi", "-i", "color=c=0x224466:s=%dx%d:r=25:d=%.2f" % (w, h, sec)]
    if audio:
        args += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=%.2f" % sec]
    # -vf 必须放在所有输入之后：放前面会被当成下一个输入的解码选项（ffmpeg 直接退 -22）
    args += ["-vf", "drawbox=x=0:y=0:w=%d:h=%d:color=0xcc7733:t=fill,"
                    "drawbox=x=mod(t*60\\,w):y=0:w=24:h=%d:color=white:t=fill" % (w // 2, h, h)]
    args += ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p"]
    if audio:
        args += ["-c:a", "aac", "-b:a", "96k", "-shortest"]
    args += ["-movflags", "+faststart", str(path)]
    subprocess.run(args, capture_output=True, text=True, timeout=300)


def run_pipeline(out_dir, src, edits, text=None, cfg_extra=None, stop_before=None):
    cfg = {"cut_src": str(src), "cut_edits": edits}
    cfg.update(cfg_extra or {})
    ctx = build_lane_context("cut", text if text is not None else str(src), str(out_dir), cfg)
    for st in C.CUT_PIPELINE:
        if stop_before and st.name == stop_before:
            break
        st.run(ctx)
        if ctx.errors:
            break
    return ctx


def plan_of(out_dir):
    try:
        return json.loads((Path(out_dir) / "plan.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def main():
    t0 = time.time()
    tmp = Path(tempfile.mkdtemp(prefix="p34_"))
    try:
        # ── 1. 剪辑单解析（纯函数，先把边界问清）─────────────────
        r, e = C.parse_edits("0-3.2\n7.8-12\n20.4-end", 33.766)
        check("解析：三种写法都认（秒 / 分:秒 / end）",
              e == "" and len(r) == 3 and r[2]["end"] == 33.766, (r, e))
        check("解析：段长算对（13.366）", abs(r[2]["dur"] - 13.366) < 1e-6, r[2])
        r2, e2 = C.parse_edits("0:01.5-0:02.5", 10)
        check("解析：分:秒 转成 1.5–2.5", e2 == "" and abs(r2[0]["start"] - 1.5) < 1e-9, (r2, e2))
        r3, e3 = C.parse_edits("0-1,1-2,2-3", 10)
        check("解析：逗号分隔三条", e3 == "" and len(r3) == 3, (r3, e3))
        _, e4 = C.parse_edits("5-3", 10)
        check("解析：结束早于开始 → 拒", "结束不晚于开始" in e4, e4)
        _, e5 = C.parse_edits("0-20", 10)
        check("解析：越界 → 拒（报片长）", "超出片长" in e5, e5)
        _, e6 = C.parse_edits("0-1\n0.5-2", 10)
        check("解析：重叠 → 拒", "重叠" in e6, e6)
        _, e7 = C.parse_edits("0-0.05", 10)
        check("解析：太短 → 拒", "太短" in e7, e7)
        _, e8 = C.parse_edits("从头到尾", 10)
        check("解析：看不懂 → 拒并说清哪条", ("看不懂" in e8) or ("不是数字" in e8), e8)
        _, e9 = C.parse_edits("   ", 10)
        check("解析：空单 → 拒", "空" in e9, e9)
        r10, e10 = C.parse_edits("5-8\n0-2", 10)
        check("解析：乱序会按时间排好、重新编号",
              e10 == "" and [x["i"] for x in r10] == [1, 2] and r10[0]["start"] == 0, r10)
        rec("parse", ok=len(r), rejected=[bool(e4), bool(e5), bool(e6), bool(e7), bool(e8)])

        # ── 2. 真跑一条：6 秒源片切 3 段 ─────────────────────────
        src_dir = tmp / "src"
        src_dir.mkdir()
        src = src_dir / "S01.mp4"
        make_src(src, 6.0, audio=True)
        check("源片造出来了", src.is_file() and src.stat().st_size > 10000, src)
        mi = C._probe(src)
        check("源片有视频轨 + 音轨", mi["has_video"] and mi["has_audio"], mi)
        check("源片时长 ≈ 6s", abs(mi["dur"] - 6.0) < 0.2, mi["dur"])

        out1 = tmp / "run1"
        ctx = run_pipeline(out1, src, "0-2\n2-4\n4-end")
        pl = plan_of(out1)
        check("C1–C4 全部跑完且没 error", not ctx.errors, ctx.errors[:2])
        check("plan.json 落住了", bool(pl), pl)
        check("三段都切出来了", len([r for r in pl.get("ranges", []) if r.get("file")]) == 3,
              [r.get("file") for r in pl.get("ranges", [])])
        check("源目录零写入被判定为 True", pl.get("src_zero_write") is True,
              pl.get("src_zero_write"))
        check("C4 记录的源目录指纹和 C1 一致",
              (pl.get("src_fp") or {}).get("digest") == (pl.get("src_fp_after") or {}).get("digest"))

        fin = out1 / "final" / "E01.mp4"
        fi = C._probe(fin) if fin.is_file() else {}
        check("成片存在且不是 0 字节", fin.is_file() and fin.stat().st_size > 10000,
              fin.stat().st_size if fin.is_file() else 0)
        check("成片有视频轨", bool(fi.get("has_video")), fi)
        check("成片带着音轨（源片有就丢不得）", bool(fi.get("has_audio")), fi)
        check("成片时长 ≈ 源片 6s", abs(float(fi.get("dur") or 0) - 6.0) < 0.35, fi.get("dur"))
        check("三本账：实得之和 ≈ 成片",
              abs(sum(float(r.get("actual_dur") or 0) for r in pl["ranges"])
                  - float(fi.get("dur") or 0)) < 0.35,
              (sum(float(r.get("actual_dur") or 0) for r in pl["ranges"]), fi.get("dur")))

        ej = json.loads((out1 / "bundle" / "edit.json").read_text(encoding="utf-8"))
        check("edit.json 段数与成品一致", len(ej.get("ranges") or []) == 3, len(ej.get("ranges") or []))
        check("edit.json 每段都带 sha256",
              all(len(x.get("sha256") or "") == 32 for x in ej["ranges"]))
        check("bundle/parts 三份片段都在",
              len(list((out1 / "bundle" / "parts").glob("*.mp4"))) == 3)
        check("cutlist.txt 三行", len((out1 / "bundle" / "cutlist.txt")
                                      .read_text(encoding="utf-8").strip().splitlines()) == 3)
        check("edit.json 里 want/actual 两本账都在",
              "sum_want_dur" in ej and "sum_actual_dur" in ej,
              (ej.get("sum_want_dur"), ej.get("sum_actual_dur")))
        rec("run", plan=pl["final"], parts=len(pl["ranges"]),
            want=ej.get("sum_want_dur"), actual=ej.get("sum_actual_dur"))

        # ── 3. 交付自检：合格时 ok ───────────────────────────────
        steps = []
        C.checks_cut(steps, out1)
        row = steps[-1]
        check("自检：合格 → ok", row["status"] == "ok", row)
        check("自检：把三本账写进 stdout（不是只说一句通过）",
              "成片" in (row.get("stdout") or "") and "段" in (row.get("stdout") or ""), row)

        # ── 4. 撒谎点：片段被截断成 0 字节，自检必须喊 ───────────
        victim = out1 / "parts" / pl["ranges"][1]["file"]
        bak = victim.read_bytes()
        victim.write_bytes(b"")
        steps2 = []
        C.checks_cut(steps2, out1)
        row2 = steps2[-1]
        check("自检：片段 0 字节 → 不是 ok", row2["status"] != "ok", row2)
        check("自检：说清是哪一段坏了", "2" in (row2.get("stderr") or ""), row2)
        victim.write_bytes(bak)

        # ── 5. 撒谎点：成片被换成别的（时长对不上），自检必须喊 ──
        fin_bak = fin.read_bytes()
        subprocess.run([C._exe("ffmpeg"), "-y", "-hide_banner", "-v", "error",
                        "-f", "lavfi", "-i", "color=c=black:s=320x180:r=25:d=1.0",
                        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                        str(fin)], capture_output=True, timeout=120)
        steps3 = []
        C.checks_cut(steps3, out1)
        row3 = steps3[-1]
        check("自检：成片时长对不上 → warn/fail", row3["status"] in ("warn", "fail"), row3)
        check("自检：把差值写出来", "差" in (row3.get("stderr") or ""), row3)
        fin.write_bytes(fin_bak)

        # ── 6. 源目录被写了一个字节：零写入必须判 False ──────────
        out2 = tmp / "run2"
        run_pipeline(out2, src, "0-1\n1-2", stop_before="C4 素材包")
        (src_dir / "intruder.txt").write_text("x", encoding="utf-8")
        C._c4_pack(_ctx_for(out2))
        pl2 = plan_of(out2)
        check("零写入：源目录多一个文件 → False", pl2.get("src_zero_write") is False,
              pl2.get("src_zero_write"))
        steps4 = []
        C.checks_cut(steps4, out2)
        check("零写入：自检把这条列进问题里",
              "源目录" in (steps4[-1].get("stderr") or ""), steps4[-1])
        (src_dir / "intruder.txt").unlink()

        # ── 7. 剪辑单不合格：C1 就停，不产半截 ───────────────────
        out3 = tmp / "run3"
        # 真 Runner 不会在 C1 fail 后停下（它是按 Step 顺序走完的），所以这里也不停：
        # 要验的正是"后面三步会不会抛 FileNotFoundError 把真因埋掉"。
        cfg3 = {"cut_src": str(src), "cut_edits": "0-2\n1-3"}
        ctx3 = build_lane_context("cut", str(src), str(out3), cfg3)
        for st3 in C.CUT_PIPELINE:
            st3.run(ctx3)
        names = [s.get("name") for s in ctx3.steps]
        check("坏单：C1 标 fail", ctx3.steps and ctx3.steps[0]["status"] == "fail", ctx3.steps[:1])
        check("坏单：一条 error 说清重叠", any("重叠" in x for x in ctx3.errors), ctx3.errors)
        check("坏单：C2 一行是 skip（进不去，也不假装切过）",
              any(str(s.get("name")).startswith("C2") and s.get("status") == "skip"
                  for s in ctx3.steps), [s.get("name") for s in ctx3.steps])
        check("坏单：没有 parts 产物",
              not list((out3 / "parts").glob("*.mp4")) if (out3 / "parts").is_dir() else True)
        check("坏单：plan.json 没落（免得下轮误读）", not (out3 / "plan.json").exists())
        # 一次把错说全：越界和重叠同时在，别让用户改一版再被拒一版
        _, e10 = C.parse_edits("0-2\n1-3\n40-50", 33.766)
        check("坏单：越界与重叠一起报（不只报第一个）",
              ("超出片长" in e10) and ("重叠" in e10), e10)
        tail = [s for s in ctx3.steps if str(s.get("name") or "").startswith(("C2", "C3", "C4"))]
        check("坏单：后面三步是 skip 不是 fail（不刷一堆假故障）",
              len(tail) == 3 and all(s.get("status") == "skip" for s in tail), tail)
        check("坏单：后面三步不再抛 FileNotFoundError",
              not any("FileNotFoundError" in str(s.get("stderr") or "") for s in ctx3.steps),
              [s.get("stderr") for s in tail])

        # ── 8. 无音轨源片：能剪，且不能因为"没音轨"被判失败 ──────
        silent = src_dir / "S02_silent.mp4"
        make_src(silent, 3.0, audio=False)
        out4 = tmp / "run4"
        ctx4 = run_pipeline(out4, silent, "0-1.5\n1.5-end")
        pl4 = plan_of(out4)
        check("无音轨：跑完没 error", not ctx4.errors, ctx4.errors[:2])
        check("无音轨：成片也没有音轨（并且不算问题）",
              (pl4.get("final") or {}).get("has_audio") is False, pl4.get("final"))
        steps5 = []
        C.checks_cut(steps5, out4)
        check("无音轨：自检 ok", steps5[-1]["status"] == "ok", steps5[-1])

        # ── 9. 源片不存在 / 目录不存在：温和失败 ────────────────
        out5 = tmp / "run5"
        ctx5 = run_pipeline(out5, tmp / "nope.mp4", "0-1")
        check("不存在：C1 fail 且说清路径", ctx5.steps[0]["status"] == "fail"
              and "不存在" in (ctx5.steps[0].get("stderr") or ""), ctx5.steps[0])
        ctx6 = run_pipeline(tmp / "run6", src_dir, "0-1")
        check("给的是目录：C1 fail 且说清", ctx6.steps[0]["status"] == "fail"
              and "目录" in (ctx6.steps[0].get("stderr") or ""), ctx6.steps[0])

        # ── 10. 没有 plan 的自检不能假装通过 ─────────────────────
        steps6 = []
        C.checks_cut(steps6, tmp / "nowhere")
        check("无 plan：自检 fail（不是 skip）", steps6[-1]["status"] == "fail", steps6[-1])

        # ── 11. 取消态：自检 skip，不判产物 ─────────────────────
        steps7 = [{"name": "C3 拼成片", "status": "cancelled"}]
        C.checks_cut(steps7, out1)
        check("取消：自检 skip 且带原因", steps7[-1]["status"] == "skip"
              and "取消" in (steps7[-1].get("stderr") or ""), steps7[-1])

        # ── 12. 注册表契约 ───────────────────────────────────────
        from lanes import registry as R
        spec = R.get("cut")
        check("注册表：cut 存在且启用", R.exists("cut") and R.enabled("cut"), spec["label"])
        check("注册表：四步流水线", len(R.steps_for("cut")) == 4,
              [s.name for s in R.steps_for("cut")])
        check("注册表：checks 能解析到函数", callable(R.checks_for("cut")))
        check("注册表：预建 parts/final/bundle 三个子目录",
              set(spec["dirs"]) == {"parts", "final", "bundle"}, spec["dirs"])
        check("注册表：默认剪辑单为空（不替用户编）",
              spec["default_cfg"].get("cut_edits") == "", spec["default_cfg"])

        report = {
            "ok": _ok, "fail": len(_bad), "failed": _bad,
            "cases": _cases, "sec": round(time.time() - t0, 1),
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        (OUT / "selftest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2),
                                           encoding="utf-8")
        print("\n%d 项通过 / %d 项失败 · %.1fs" % (_ok, len(_bad), time.time() - t0))
        if _bad:
            print("失败项：" + "；".join(_bad))
        return 0 if not _bad else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _ctx_for(out_dir):
    """给"只重跑 C4"那一步用的上下文（C1 已跑过，cfg 可空）。"""
    return build_lane_context("cut", "", str(out_dir), {})


if __name__ == "__main__":
    sys.exit(main())
