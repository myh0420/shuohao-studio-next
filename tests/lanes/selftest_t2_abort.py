"""P29：T2 一句都没出声，就别再把 T3–T6 烧完。

P28 让"整条静音"变成任务失败，但流程照样渲了 186 帧、烧出一条 6 秒静音片：
90 秒里有 80 秒花在一条已知没声音的成片上。这一批给它一道闸门。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path    # noqa: E402  P185：talk.py 已拆成 9 个模块；P191 拆包后读碎片拼接
sys.path.insert(0, str(ROOT / "webapp"))

import lanes.talk as talk  # noqa: E402
import handlers_lanes as hl  # noqa: E402

_ok = 0
_bad = []


def check(label, cond, detail=""):
    global _ok
    if cond:
        _ok += 1
        print("  ok   %s" % label)
    else:
        _bad.append(label)
        print("  FAIL %s %s" % (label, detail))


class Ctx:
    def __init__(self, steps):
        self.steps = list(steps)
        self.notify = lambda: None


def st(name, status):
    return {"name": name, "status": status}


def main():
    print("① _t2_dead：只看 T2 的最后一条结论")
    check("T2 fail → 后面该停", talk._t2_dead(Ctx([st("T1 口播稿", "ok"), st("T2 语音轨", "fail")])))
    check("T2 ok → 不停", not talk._t2_dead(Ctx([st("T1 口播稿", "ok"), st("T2 语音轨", "ok")])))
    check("T2 skip → 不停（用户自己选的 stub/沿用）",
          not talk._t2_dead(Ctx([st("T2 语音轨", "skip")])))
    check("T2 warn → 不停（只有部分句静音）",
          not talk._t2_dead(Ctx([st("T2 语音轨", "warn")])))
    check("还没跑到 T2 → 不停", not talk._t2_dead(Ctx([st("T1 口播稿", "ok")])))
    check("空的 ctx 也不炸", not talk._t2_dead(Ctx([])))

    print("② 交付自检：别再复读「缺成片」")
    steps = [st("T1 口播稿", "ok"), st("T2 语音轨", "fail")]
    talk.checks_talk(steps, str(ROOT / "output" / "_tests" / "p29" / "none"))
    last = steps[-1]
    check("交付自检记成 skip", last["status"] == "skip", last)
    check("理由指向 T2", "T2" in (last.get("stderr") or ""), last)

    print("③ 闸门接在 T3–T6 四个函数里（P59 起加 T3.5，共五处），且都在动手之前")
    src = src_of("lanes/talk.py")
    check("_t2_dead 只定义一次", src.count("def _t2_dead(") == 1)
    check("五处闸门（T3/T3.5/T4/T5/T6）", src.count("if _t2_dead(ctx):") == 5,
          src.count("if _t2_dead(ctx):"))
    # T4/T5 不调 _begin（它们把 running 写在别处），这里按"第一步实质动作"定位：
    # 闸门必须排在这些动作前面，否则等于先干活再判断。
    marks = {
        "_t3_plan(ctx)": "_begin(ctx, name)",
        "_t35_align(ctx)": '_skip(ctx, name, "T2 一句都没出声，没有可对齐的声音"',
        "_t4_boards(ctx)": '_skip(ctx, name, "frames.json',
        "_t5_assemble(ctx)": '_skip(ctx, name, "final/E01.mp4',
        "_t6_check(ctx)": "_begin(ctx, name)",
    }
    for fn, first_act in marks.items():
        head = src.split("def " + fn, 1)[1][:4000]
        check("%s 的闸门早于第一步动作" % fn.split("(")[0],
              head.find("if _t2_dead(ctx):") >= 0
              and head.find("if _t2_dead(ctx):") < head.find(first_act), fn)
    check("T6 的闸门在 _begin 之前（否则会多一条 running→warn）",
          src.split('name = "T6 自检"', 1)[1][:400].find("if _t2_dead(ctx):")
          < src.split('name = "T6 自检"', 1)[1][:400].find("_begin(ctx"))

    print("④ 详情页：中止不能被说成「沿用」")
    note = "T2 一句都没出声，这一步没跑（省算力，别烧一条静音片）"
    marks = {"t1": "ok", "t2": "fail", "t3": "skip", "t4": "skip", "t5": "skip", "t6": "skip"}
    notes = {"t3": note, "t4": note, "t5": note, "t6": note}
    r = hl._reuse_summary(marks, notes, "talk")
    check("aborted 数到 4 步", r["aborted_count"] == 4, r["aborted_count"])
    check("沿用的是 0 步", r["count"] == 0 and not r["items"], r["items"])
    check("一句话里写「中止」不写「沿用」",
          "中止" in r["text"] and "沿用" in r["text"] and "那不是沿用" in r["text"], r["text"])
    check("真沿用 + 中止能并存", hl._reuse_summary(
        {"t1": "skip", "t2": "fail", "t3": "skip", "t4": "skip"},
        {"t1": "narration.json 比 input.txt 新，沿用不重写", "t3": note, "t4": note},
        "talk")["count"] == 1)

    print("\nALL PASS (%d checks)" % _ok if not _bad else "\nFAILED %d" % len(_bad))
    return 1 if _bad else 0


if __name__ == "__main__":
    sys.exit(main())
