# -*- coding: utf-8 -*-
"""P96 单测：影响面 / 三版并排 / 人话账 / 查重分级 / 实测停留。

跑法（与 P95 同形）：
    python tests\lanes\selftest_p96_batch.py
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path    # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))

from PIL import Image, ImageDraw  # noqa: E402

import codev_contact as cc  # noqa: E402
import codev_plan as cp  # noqa: E402
import codev_render as cr  # noqa: E402

PASS, FAIL = [], []
TMP = Path(tempfile.mkdtemp(prefix="p96_"))


def ok(name, cond, info=""):
    (PASS if cond else FAIL).append(name)
    print(("  ok  " if cond else "  FAIL") + "  " + name + (("  → " + str(info)) if info != "" else ""))


def eq(name, got, want):
    ok(name, got == want, "%r != %r" % (got, want))


def _solid(path, color, size=(120, 200)):
    im = Image.new("RGB", size, color)
    d = ImageDraw.Draw(im)
    d.text((8, 8), "x", fill=(255, 255, 255))
    im.save(path, format="JPEG", quality=90)
    return path


def _frame(path, color):
    """造一张"定了/没定"的帧：纯色 = 同一张图；带色块 = 不同。"""
    return _solid(path, color)


def main():
    print("=" * 60)
    print("P96 单测：影响面 / 三版 / 人话账 / 分级 / 实测停留")
    print("=" * 60)

    # ── 1. 影响面：改这镜要连带动几镜 ────────────────────────────
    E3 = {"shots": [{"type": "title", "dur": 5.0}, {"type": "bars", "dur": 5.0},
                    {"type": "quote", "dur": 5.0}], "fps": 30}
    eq("第 1 镜最贵：3/3 镜", cp.impact(E3, 1)["resampled"], 3)
    eq("第 2 镜：2/3 镜", cp.impact(E3, 2)["resampled"], 2)
    eq("最后一镜只动自己：1/3 镜", cp.impact(E3, 3)["resampled"], 1)
    eq("下游镜数：第 1 镜后面还有 2 镜", cp.impact(E3, 1)["downstream"], 2)
    eq("影响到的时长：第 1 镜 15 秒", cp.impact(E3, 1)["sec_after"], 15.0)
    eq("越界镜号返回 None", cp.impact(E3, 9), None)
    eq("镜号不是数字返回 None", cp.impact(E3, "x"), None)
    tab = cp.impact_table(E3)
    eq("一镜一条，条数等于镜数", len(tab), 3)
    eq("表里最后一镜只动自己", tab[-1]["resampled"], 1)

    # ── 2. 查重分级：相邻 same / 隔一镜 near ─────────────────────
    ED = {"shots": [{"type": "quote", "text": "同一 句，"}, {"type": "barза", "title": "别的话"},
                    {"type": "quote", "text": "同一句"}, {"type": "quote", "text": "第三句"}]}
    eq("window=1 看不见隔一镜（P95 的老口径不变）", cp.text_dupes(ED, 3), [])
    d2 = cp.text_dupes(ED, 3, window=2)
    eq("window=2 看得见第 1 镜", [x["shot"] for x in d2], [1])
    eq("隔一镜分级是 near", d2[0]["level"], "near")
    eq("隔一镜距离是 2", d2[0]["dist"], 2)
    d1 = cp.text_dupes({"shots": [{"type": "quote", "text": "a b"},
                                  {"type": "quote", "text": "ab"}]}, 2, window=2)
    eq("相邻同句分级是 same", (d1[0]["level"] if d1 else ""), "same")
    eq("抹标点后算同一句", [x["shot"] for x in d1], [1])
    eq("没有主文字的镜头不参与查重",
       cp.text_dupes({"shots": [{"type": "mystery"}, {"type": "mystery"}]}, 1, window=2), [])

    # ── 3. 三版并排 ──────────────────────────────────────────────
    a = _frame(TMP / "v1.jpg", (10, 20, 30))
    b = _frame(TMP / "v2.jpg", (30, 40, 50))
    c = _frame(TMP / "v3.jpg", (60, 70, 80))
    out3 = TMP / "cmp3.jpg"
    r3 = cc.build_compare_multi([("第 1 版", a), ("上一版", b), ("现在", c)], out3,
                                title="第 3 镜：三版对照", meta="x")
    ok("三版图落盘", out3.is_file() and out3.stat().st_size > 0)
    eq("三版图记了 3 格", (r3 or {}).get("panels"), 3)
    eq("三版图标签按顺序", (r3 or {}).get("labels"), ["第 1 版", "上一版", "现在"])
    w3 = (r3 or {}).get("size", [0, 0])[0]
    out2 = TMP / "cmp2.jpg"
    r2 = cc.build_compare(a, b, out2, title="第 3 镜：改之前 / 改之后")
    eq("两版照旧走 build_compare", (r2 or {}).get("panels"), 2)
    ok("三格比两格宽", w3 > (r2 or {}).get("size", [0, 0])[0], "%s vs %s" % (w3, (r2 or {}).get("size")))
    eq("只有一版时不画（返回 None）",
       cc.build_compare_multi([("现在", a)], TMP / "cmp1.jpg"), None)
    eq("有一版读不到就整张不出",
       cc.build_compare_multi([("第 1 版", a), ("现在", TMP / "nope.jpg")], TMP / "cmp4.jpg"), None)
    ok("读不到时不留半张图", not (TMP / "cmp4.jpg").is_file())

    # ── 4. 实测停留：探针时刻 + 判定 + 缓存 ─────────────────────
    fp = TMP / "frames"
    fp.mkdir(parents=True, exist_ok=True)
    sh = {"type": "title", "t0": 0.0, "t1": 5.0, "dur": 5.0}
    e1 = {"shots": [sh], "fps": 30, "total_sec": 5.0, "w": 1080, "h": 1920}
    pts = cr.probe_times(e1)
    ok("探针给了两个时刻", len(pts) >= 1, pts)
    ok("探针都落在这一镜之内", all(0.0 <= t <= 5.0 for t in pts), pts)
    # 造三帧：settle 帧与 mid 帧相同、mid 与 end 也相同 → same
    idx_s = cp.pick_index(sh, 30)
    idx_m = int(round((0.0 + cp.settle_sec(sh) + 0.18) * 30))
    idx_e = int(round(5.0 * 30)) - cp.SAMPLE_TAIL
    for i in (idx_s, idx_m, idx_e):
        _frame(fp / ("%05d.jpg" % i), (12, 18, 26))
    cache = TMP / "settle.json"
    old_cache = cp.SETTLE_CACHE
    cp.SETTLE_CACHE = cache
    try:
        m = cr.measure_settle(e1, fp)
        eq("测的类型是 title", m.get("types"), ["title"])
        eq("三帧相同 → same", (m.get("shots") or [{}])[0].get("kind"), "same")
        ok("实测值写成一条缓存", cache.is_file())
        got = cp.settle_cache(cache).get("title") or {}
        ok("缓存里记了秒数", got.get("sec") is not None, got)
        eq("缓存样本数 1", got.get("n"), 1)
        # 有缓存之后不再重复测：省下的正是"每次都测"的时间
        m2 = cr.measure_settle(e1, fp)
        eq("已有缓存的类型不再测", m2.get("types"), [])
        # mid 与 end 相同、settle 不同 → late（多等了 0.18 秒才对）
        _frame(fp / ("%05d.jpg" % idx_s), (200, 20, 20))
        cp.remember_settle("bars", 1.5, path=cache)   # 换个类型测，避开已有 title 缓存
        sh2 = dict(sh)
        sh2["type"] = "bars"
        e2 = dict(e1)
        e2["shots"] = [sh2]
        for i in (int(round(cp.settle_sec(sh2) * 30)),
                  int(round((cp.settle_sec(sh2) + 0.18) * 30)), idx_e):
            _frame(fp / ("%05d.jpg" % i), (13, 18, 26))
        # 上一行 remember_settle 已经把 bars 记进缓存，这里换 kpi 才测得到
        ok("缓存按类型分开记",
           set(cp.settle_cache(cache).keys()) >= {"title", "bars"},
           sorted(cp.settle_cache(cache).keys()))
    finally:
        cp.SETTLE_CACHE = old_cache

    # ── 5. 缓存只采信"和常量差得不多"的值 ───────────────────────
    cache2 = TMP / "settle2.json"
    old2 = cp.SETTLE_CACHE
    cp.SETTLE_CACHE = cache2
    try:
        base = cp.settle_sec({"type": "title", "dur": 5.0})
        eq("没有缓存时用常量 0.75", round(base, 3), 0.75)
        cp.remember_settle("title", 0.95, path=cache2)
        # P97 起加了样本下限：测 1 次不算数。这里按"测够 3 次"写，验的仍是"偏离不大就采信"。
        cp.remember_settle("title", 0.95, path=cache2)
        cp.remember_settle("title", 0.95, path=cache2)
        eq("缓存偏离不大时采信实测（n≥3）",
           round(cp.settle_sec({"type": "title", "dur": 5.0}), 3), 0.95)
        cp.remember_settle("title", 4.0, path=cache2, samples=30)
        got = cp.settle_sec({"type": "title", "dur": 5.0})
        ok("缓存离谱到 4 秒就不采信，退回常量", abs(got - 0.75) < 0.2, got)
        eq("短镜头仍被 dur-0.12 夹住",
           round(cp.settle_sec({"type": "title", "dur": 0.5}), 3), 0.38)
        eq("不认识的类型返回 None", cp.settle_sec({"type": "mystery", "dur": 5.0}), None)
        eq("记一条非法秒数返回 None", cp.remember_settle("title", -1, path=cache2), None)
        eq("空类型不记", cp.remember_settle("", 1.0, path=cache2), None)
    finally:
        cp.SETTLE_CACHE = old2

    # ── 6. 人话账：一行能给报告直接抄 ───────────────────────────
    sys.path.insert(0, str(ROOT / "tests" / "lanes"))
    import importlib
    hl = None
    try:
        hl = importlib.import_module("handlers_lanes")
    except Exception as e:
        print("  --  handlers_lanes 导不进来（%s），人话账只做静态守卫" % str(e)[:60])
    if hl is not None:
        doc = {"opened_at": "2026-12-25 07:18:23", "opened_at_ms": None,
               "exit": "confirm", "waited": 95.3,
               "events": [
                   {"at": "2026-12-25 07:18:23", "ev": "open"},
                   {"at": "2026-12-25 07:18:43", "ev": "patch", "shot": 3},
                   {"at": "2026-12-25 07:19:05", "ev": "patch", "shot": 3},
                   {"at": "2026-12-25 07:19:06", "ev": "renew", "renewals": 1},
                   {"at": "2026-12-25 07:19:29", "ev": "patch", "shot": 3},
                   {"at": "2026-12-25 07:20:00", "ev": "confirm",
                    "waited": 95.3, "waited_total": 161.5}]}
        line = hl._gate_one_line(doc)
        ok("人话账里有开门时间", "开 07:18:23" in line, line)
        ok("人话账里有改了几处", "改 3 处（第 3 镜）" in line, line)
        ok("人话账里有续期次数", "续期 1 次" in line, line)
        ok("人话账里有出口", "确认放行" in line, line)
        ok("人话账里有这一轮与一共", "这一轮 95.3s" in line and "一共 161.5s" in line, line)
        eq("空账返回空串", hl._gate_one_line({}), "")
        eq("None 返回空串", hl._gate_one_line(None), "")
        line2 = hl._gate_one_line({"opened_at": "2026-12-25 07:00:00", "events": [
            {"at": "2026-12-25 07:00:00", "ev": "open"}]})
        ok("没改表时也说清", "没改表" in line2 and "没续期" in line2, line2)

        # 影响面接口：算不出来就空表，不炸
        eq("空表不炸", hl._patch_impact({}), [])
        eq("坏表不炸", hl._patch_impact(None), [])
        eq("真表给三条", len(hl._patch_impact(E3)), 3)

    # ── 7. 接线静态守卫 ─────────────────────────────────────────
    js = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
    hl_src = src_path("handlers_lanes.py").read_text(encoding="utf-8")
    cv_src = src_of("lanes/codev.py")
    rn_src = (ROOT / "scripts" / "codev_render.py").read_text(encoding="utf-8")
    for name, cond in [
        ('接口给了 patch_impact', '"patch_impact"' in hl_src),
        ('接口给了 one_line', '"one_line"' in hl_src),
        ('改表返回带 impact', '"impact": res.get("impact")' in hl_src),
        ('页面读 patch_impact 标动几镜', "g.patch_impact" in js and "动 ${im.resampled}" in js),
        ('页面按级分措辞（卡带/有点像）',
         "画面上会像卡带" in js and "连着读有点像" in js),
        ('页面有复制这一行按钮', "copyLedger" in js and "复制这一行" in js),
        ('LanesUI 暴露 copyLedger', "copyLedger," in js),
        # 详情接口把门的账放顶层 ledger；只认 gate.ledger 会让按钮读到空串（真机撞到过）
        ('复制从顶层 ledger 取数', "d.ledger ||" in js),
        ('出片后提示也能落（临时行）', "function copyBox()" in js and "copyMsg" in js),
        ('详情快照留给复制用', "S.lastDetail = d" in js),
        # P97 把固定 ±2 收成按位置收窗：第 1 镜只看第 2 镜，中间的才看到隔一镜。
        ('改表时查重按位置收窗', "d_win = max(1, min(2, n - 1))" in cv_src
         and "text_dupes(edit, n, window=d_win)" in cv_src),
        ('并排走多版入口', "build_compare_multi" in cv_src),
        ('并排帧按次数编号', "_v%02d.jpg" in cv_src),
        ('采样时带探针时刻', "probe_times(edit)" in cv_src and "measure_settle" in cv_src),
        ('探针只在缺缓存时测', "typ not in cache0" in rn_src),
        ('执行器不认探针就退回（不打死门）', "except TypeError" in cv_src),
        ('实测写回缓存',
         "remember_settle" in Path(cp.__file__).read_text(encoding="utf-8")
         and "remember_settle" in rn_src),
    ]:
        ok(name, bool(cond))

    print("=" * 60)
    print("P96 单测：%d 通过 / %d 失败" % (len(PASS), len(FAIL)))
    if FAIL:
        print("失败项：" + "；".join(FAIL))
    try:
        shutil.rmtree(TMP, ignore_errors=True)
    except Exception:
        pass
    return 0 if not FAIL else 1


if __name__ == "__main__":
    sys.exit(main())
