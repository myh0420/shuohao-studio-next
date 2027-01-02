# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P23 单测：① 提交回执说清"这次沿用几步" ② 目录块与体检都有「会沿用/会重算」。

这一阶段的功能是**预测**，所以测的重点不是"字段在不在"，而是"预测和真跑对不对得上"：
上游一步要重算，下游必须跟着重算（真跑时上游产物会变新，下游判据必然失效）；
参数变了但判据不看参数时，必须点名"仍会沿用"，不能假装会重跑。

直接跑：python tests/lanes/selftest_lanes_predict.py
"""
from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P185：talk.py 已拆成 9 个模块；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

import handlers_lanes as hl               # noqa: E402

FAILS = []
CHECKS = [0]
SAMPLE = ROOT / ".tmp" / "p17" / "E01_36s.mp4"


def check(name, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("  ok   %s" % name)
    else:
        FAILS.append("%s %s" % (name, detail))
        print("  FAIL %s %s" % (name, detail))


def w(p, text="x"):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def talk_dir(td, with_mp4=True):
    """造一个"整条跑完"的口播目录（mtime 顺序：input < narration < voice < plan < frames < mp4）。"""
    import os
    import time
    out = Path(td)
    steps = [
        (out / "input.txt", "第一句。第二句。第三句。"),
        (out / "narration.json", json.dumps({"chars": 12, "sentences": [{}, {}, {}]})),
        (out / "voice.json", json.dumps({"total_sec": 36.09, "sentences": [{}, {}, {}]})),
        (out / "shot_plan.json", json.dumps({"ar": "9:16", "min_shot": 3.0, "max_shot": 14.0,
                                            "shots": [{"id": "s0001"}, {"id": "s0002"}]})),
        (out / "frames" / "frames.json", json.dumps({"mode": "pil", "frames": []})),
    ]
    for i, (p, txt) in enumerate(steps):
        w(p, txt)
        t = time.time() - 600 + i * 30
        os.utime(p, (t, t))
    w(out / "voice" / "full.m4a", "A" * 500)
    w(out / "talk_report.json", json.dumps({"ok": True}))
    if with_mp4 and SAMPLE.is_file():
        (out / "final").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SAMPLE, out / "final" / "E01.mp4")
        w(out / "final" / "E01.ass", "S")
        t = time.time() - 600 + len(steps) * 30
        os.utime(out / "final" / "E01.mp4", (t, t))
    return out


def rev_dir(td, src_name="src.mp4"):
    out = Path(td)
    real = w(out / src_name, "V")
    w(out / "probe.json", json.dumps({
        "src": str(real), "src_bytes": real.stat().st_size,
        "media": {"total_sec": 36.09, "w": 1920, "h": 1080, "fps": 30.0},
        "shot_stats": {"count": 11}, "shots": [{"i": i} for i in range(11)],
        # cut_sources 是 probe_ok 的必查项之一，夹具漏了它会被判"缺 cut_sources"
        "cut_sources": {"scene": 0, "diff": 10},
        # P26：切镜灵敏度进了 probe_ok 判据，夹具必须带 params.scene_tau
        "params": {"scene_tau": 0.30},
        "cuts": [], "silence": {}, "loudness": {}, "speech": {}}))
    w(out / "pace_baseline.json", json.dumps({
        "src": str(real), "shots": 11, "total_sec": 36.09,
        # lufs_target 在 pace_ok 的必查项里（口播侧要用它定响度）
        "advice": {"min_shot": 3.0, "max_shot": 8.0, "lufs_target": -14.4,
                   "rate_pct": 0, "talk_rate": "+0%"}}))
    # P25：接触表从 R1 里拆出来单独一步，夹具要有这张图（写在前两份之后＝比它们新）
    w(out / "probe" / "contact_sheet.jpg", "J" * 4096)
    import os, time
    now = time.time()
    os.utime(out / "probe.json", (now - 100, now - 100))
    os.utime(out / "pace_baseline.json", (now - 50, now - 50))
    return out, real


def rows(pred):
    return {r["key"]: r for r in pred["rows"]}


def main():
    print("① 口播预测：整条跑完 → 只有质检重算")
    with tempfile.TemporaryDirectory() as td:
        out = talk_dir(td)
        p = hl._predict("talk", out, {"talk_render": "pil"})
        r = rows(p)
        check("六步都有一行", len(p["rows"]) == 6, str([x["key"] for x in p["rows"]]))
        if SAMPLE.is_file():
            check("口播稿/语音轨/编排/图板/成片都预测沿用",
                  all(r[k]["action"] == "沿用" for k in ("t1", "t2", "t3", "t4", "t5")),
                  str({k: v["action"] for k, v in r.items()}))
        check("质检永远重算", r["t6"]["action"] == "重算")
        check("结论那句说清沿用几步", "沿用" in p["text"] or "全部重算" in p["text"], p["text"])

    print("② 口播预测：勾了强制重算 → 全部重算")
    with tempfile.TemporaryDirectory() as td:
        out = talk_dir(td)
        p = hl._predict("talk", out, {"talk_force": True, "talk_render": "pil"})
        check("六步全重算", all(x["action"] == "重算" for x in p["rows"]),
              str({x["key"]: x["action"] for x in p["rows"]}))
        check("结论说全部重算", "全部重算" in p["text"], p["text"])

    print("③ 口播预测：改了音色语速 → 预测仍会沿用（点参数变了）")
    with tempfile.TemporaryDirectory() as td:
        out = talk_dir(td)
        w(out / ".snapshots" / "aaa.json", json.dumps(
            {"jid": "aaa", "req": {"talk_voice": "zh-CN-YunjianNeural", "talk_rate": "+0%"}},
            ensure_ascii=False))
        prev, jid = hl._last_req(out)
        check("能从快照读出上次参数", prev.get("talk_voice") == "zh-CN-YunjianNeural", str(prev))
        check("上次任务号也读得到", jid == "aaa", jid)
        p = hl._predict("talk", out, {"talk_voice": "zh-CN-XiaoxiaoNeural", "talk_rate": "+25%",
                                      "talk_render": "pil", "_prev_req": prev})
        ch = {c["key"]: c for c in p["changes"]}
        check("音色变化被点名", "talk_voice" in ch, str(list(ch)))
        check("语速变化被点名", "talk_rate" in ch, str(list(ch)))
        check("变化带旧→新", ch.get("talk_rate", {}).get("from") == "+0%"
              and ch["talk_rate"]["to"] == "+25%", str(ch.get("talk_rate")))
        r = rows(p)
        if SAMPLE.is_file():
            check("预测仍说沿用（判据不看参数）", r["t2"]["action"] == "沿用", r["t2"]["action"])

    print("③b 渲染通道 auto：不算改参数，也别把「会沿用」说死")
    with tempfile.TemporaryDirectory() as td:
        out = talk_dir(td)
        ch = hl._param_changes({"talk_render": "auto"}, {"talk_render": "html"}, ["talk_render"])
        check("auto→html 不点名（auto 是没指定）", ch == [], str(ch))
        ch2 = hl._param_changes({"talk_render": "auto"}, {"talk_render": "auto"}, ["talk_render"])
        check("auto→auto 也不点名", ch2 == [], str(ch2))
        ch3 = hl._param_changes({"talk_render": "html"}, {"talk_render": "pil"}, ["talk_render"])
        check("html→pil 是真改动，要点名", len(ch3) == 1, str(ch3))
        p = hl._predict("talk", out, {"talk_render": "auto"})
        r4 = rows(p)["t4"]
        if (out / "frames" / "frames.json").is_file():
            check("要 auto 时 t4 带上「到跑的时候才解析」", "解析" in r4["note"], r4["note"])

    print("④ 口播预测：图板缺一张 → 不补（体检会 caution）")
    with tempfile.TemporaryDirectory() as td:
        out = talk_dir(td)
        (out / "frames" / "s0001.png").write_text("P")
        p = hl._precheck("talk", out, {"talk_render": "pil"})
        check("残缺判决（图板张数由另一条检查负责）", p["verdict"] in ("partial", "done"), p["verdict"])
        check("caution 一定是字符串（没有就给空串）",
              isinstance(p["predict"].get("caution"), str))

    print("⑤ 拆片预测：同一条片 → 沿用；换片 → 级联重算")
    with tempfile.TemporaryDirectory() as td:
        out, real = rev_dir(td)
        (out / "probe" / "contact_sheet.jpg").unlink()
        pz = hl._predict("reverse", out, {"reverse_src": str(real)})
        rz = rows(pz)
        check("接触表删了 → r2 缺", rz["r2"]["action"] == "缺", rz["r2"]["note"])
        check("其余两步照样沿用", rz["r1"]["action"] == "沿用" and rz["r3"]["action"] == "沿用",
              str({k: v["action"] for k, v in rz.items()}))

    with tempfile.TemporaryDirectory() as td:
        out, real = rev_dir(td)
        p = hl._predict("reverse", out, {"reverse_src": str(real)})
        r = rows(p)
        check("同一条片：R1 沿用", r["r1"]["action"] == "沿用", r["r1"]["note"])
        check("同一条片：R2 接触表沿用", r["r2"]["action"] == "沿用", r["r2"]["note"])
        check("同一条片：R3 画像沿用", r["r3"]["action"] == "沿用", r["r3"]["note"])
        check("「点了会连带谁」：r1 重探会拖下接触表与画像",
              p["down"]["r1"] == ["接触表", "节奏画像"], str(p["down"]))
        check("接触表重画不拖画像（它不碰 probe.json）", p["down"]["r2"] == [], str(p["down"]))
        check("结论说三步全沿用", "全部沿用" in p["text"], p["text"])

        other = w(Path(td) / "other.mp4", "V2")
        p2 = hl._predict("reverse", out, {"reverse_src": str(other)})
        r2 = rows(p2)
        check("换片：R1 重算", r2["r1"]["action"] == "重算", r2["r1"]["note"])
        check("换片：R2 跟着重算（级联）", r2["r2"]["action"] == "重算", r2["r2"]["note"])
        check("级联的理由写得出来", "上游" in r2["r2"]["note"], r2["r2"]["note"])

        p3 = hl._predict("reverse", out, {"reverse_src": str(Path(td) / "nope.mp4")})
        check("参考片不存在：R1 说明会失败",
              "会直接失败" in rows(p3)["r1"]["note"], rows(p3)["r1"]["note"])

        p4 = hl._predict("reverse", out, {"reverse_src": str(real), "reverse_force": True})
        check("强制重算：三步都重算", all(x["action"] == "重算" for x in p4["rows"]))

    print("⑤b 拆片接触表：删了只缺它一步；点它重算不连带画像")
    with tempfile.TemporaryDirectory() as td:
        out, real = rev_dir(td)
        p = hl._predict("reverse", out, {"reverse_src": str(real), "reverse_scene": 0.20,
                                         "_prev_req": {"reverse_scene": 0.30}})
        ch = p["changes"]
        # P26 起灵敏度已进 R1 判据，不再走"参数变了但判据不看"的提示
        check("灵敏度变化不再走参数提示", not any(c["key"] == "reverse_scene" for c in ch), str(ch))
        check("灵敏度变化 → R1 判重算", rows(p)["r1"]["action"] == "重算")
        check("理由里点名两档灵敏度",
              "0.30" in rows(p)["r1"]["note"] and "0.20" in rows(p)["r1"]["note"],
              rows(p)["r1"]["note"])
        check("下游接触表/画像跟着重算",
              rows(p)["r2"]["action"] == "重算" and rows(p)["r3"]["action"] == "重算")

    print("⑦ 级联函数本身")
    fake = [hl._pred_row("t3", "图形编排", "重算", ""), hl._pred_row("t4", "图板", "沿用", ""),
            hl._pred_row("t5", "成片", "沿用", ""), hl._pred_row("t6", "质检", "重算", "")]
    hl._cascade(fake, "talk")
    check("上游重算 → 下游转重算",
          [x["action"] for x in fake] == ["重算", "重算", "重算", "重算"],
          str([x["action"] for x in fake]))
    fake2 = [hl._pred_row("t4", "图板", "缺", ""), hl._pred_row("t5", "成片", "沿用", "")]
    hl._cascade(fake2, "talk")
    check("上游缺 → 下游重算", fake2[1]["action"] == "重算")
    # P25：级联要按判据的真实依赖走。接触表只写 jpg，不碰 probe.json，
    # 所以它重画不该把「pace 比 probe 新」的画像一起拖下来。
    fake3 = [hl._pred_row("r2", "接触表", "重算", ""), hl._pred_row("r3", "节奏画像", "沿用", "")]
    hl._cascade(fake3, "reverse")
    check("拆片：接触表重画不拖画像", fake3[1]["action"] == "沿用", str(fake3))
    fake4 = [hl._pred_row("r1", "探测切片", "重算", ""), hl._pred_row("r2", "接触表", "沿用", ""),
             hl._pred_row("r3", "节奏画像", "沿用", "")]
    hl._cascade(fake4, "reverse")
    check("拆片：重探参考片 → 接触表与画像都跟着重算",
          [x["action"] for x in fake4] == ["重算", "重算", "重算"], str(fake4))

    print("⑧ 体检把预测挂到每行 + 残缺与沿用冲突时 caution")
    with tempfile.TemporaryDirectory() as td:
        out = talk_dir(td)
        p = hl._precheck("talk", out, {"talk_render": "pil"})
        check("每行都带 next", all("next" in f for f in p["facts"]), str(p["facts"][:1]))
        check("next 是 沿用/重算/缺 之一",
              all(f["next"] in ("沿用", "重算", "缺", "") for f in p["facts"]),
              str([f["next"] for f in p["facts"]]))
        check("caution 字段存在", "caution" in p["predict"])
        # 造一个"残缺但判据仍会沿用"的目录：删掉成片
        (out / "final" / "E01.mp4").unlink()
        p2 = hl._precheck("talk", out, {"talk_render": "pil"})
        check("缺成片 → partial", p2["verdict"] == "partial", p2["verdict"])
        check("残缺 + 有沿用 → 必须 caution",
              p2["predict"]["caution"] and "不会被补" in p2["predict"]["caution"],
              p2["predict"].get("caution"))

    print("⑧b 只重跑某一步（P24）：force_step 只关那一步的判据")
    import types

    def ctx_of(**cfg):
        return types.SimpleNamespace(cfg=cfg, resume=True)

    from lanes import talk as tl, reverse as rv
    check("talk 认 t4", tl._force_step(ctx_of(talk_force_step="t4")) == "t4")
    check("talk 不认瞎写的键", tl._force_step(ctx_of(talk_force_step="t9")) == "")
    check("只点了一步时，整条 force 不算打开",
          tl._force(ctx_of(talk_force_step="t4")) is False)
    check("那一步自己认", tl._force(ctx_of(talk_force_step="t4"), "t4") is True)
    check("别的步照旧沿用", tl._force(ctx_of(talk_force_step="t4"), "t2") is False)
    check("整条 force 仍然压过单步",
          tl._force(ctx_of(talk_force=True, talk_force_step="t4"), "t2") is True)
    check("reverse 认 r1", rv._force_step(ctx_of(reverse_force_step="r1")) == "r1")
    check("reverse 认 r3（画像）", rv._force_step(ctx_of(reverse_force_step="r3")) == "r3")
    check("reverse 不认 r4", rv._force_step(ctx_of(reverse_force_step="r4")) == "")

    with tempfile.TemporaryDirectory() as td:
        out = talk_dir(td)
        base = {"talk_render": "pil"}
        p0 = hl._predict("talk", out, dict(base))
        check("不点单步：5 沿用 1 重算", p0["reuse"] == 5 and p0["redo"] == 1, p0["text"])
        p1 = hl._predict("talk", out, dict(base, talk_force_step="t4"))
        r = rows(p1)
        check("点了图板：t4 重算", r["t4"]["action"] == "重算", r["t4"]["note"])
        check("点了图板：成片级联重算", r["t5"]["action"] == "重算", r["t5"]["note"])
        check("点了图板：前面三步仍沿用",
              r["t1"]["action"] == "沿用" and r["t2"]["action"] == "沿用"
              and r["t3"]["action"] == "沿用", p1["text"])
        check("预测里记下单步键名", p1.get("force_step") == "t4" and p1.get("step_key") == "talk_force_step",
              str(p1.get("force_step")))
        check("结论句跟着改口", "重算 3 步" in p1["text"], p1["text"])

    print("⑨ 接线：回执 / 面板 / 详情")
    js = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
    py = src_path("handlers_lanes.py").read_text(encoding="utf-8")
    check("体检请求会带 params", "&params=" in js and "JSON.stringify(params)" in js)
    check("回执那句存在", js.count("function receiptNote") == 1)
    # talk / reverse 各一处，P34 的 cut 又一处，P89 的 codev 再一处：四条支路走同一句
    check("四条支路回执都调用它", js.count("+ receiptNote()") == 4, str(js.count("+ receiptNote()")))
    check("回执说「续跑」", "续跑" in js[js.index("function receiptNote"):js.index("function receiptNote") + 500])
    check("面板会画「会沿用」列", "'会' + esc(it.next)" in js)
    check("面板会画预测结论", '🔮 ${esc(p.predict.text)}' in js)
    check("面板会画 caution", "p.predict.caution" in js)
    check("详情页目录块也有预测", '🔮 照上次这套参数再跑一次' in js)
    check("拆片提交传了 reverse_src 给体检", "reverse_src: revPayload.reverse_src" in js)
    check("后端解析 params", '"params"' in py and "params 不是合法 JSON" in py)
    check("后端有 _predict 入口", "def _predict(lane, out_dir, params=None)" in py)
    check("后端有上次参数查询", "def _last_req(" in py)

    check("面板每行有「重算这一步」按钮", "data-fstep=" in js and "↻ 重算这一步" in js)
    check("按钮只给会沿用的行", "it.next === '沿用'" in js)
    check("gate 回对象（带 forceStep）", "forceStep: key" in js)
    check("口播提交写 talk_force_step",
          "const k = gate.stepKey || 'talk_force_step';" in js and "payload[k] = gate.forceStep;" in js)
    check("拆片提交写 reverse_force_step",
          "const k = gate.stepKey || 'reverse_force_step';" in js and "revPayload[k] = gate.forceStep;" in js)
    check("写完用带这一步的参数重取预测",
          js.count("{ [k]: gate.forceStep }") == 2, str(js.count("{ [k]: gate.forceStep }")))
    check("回执说「只重跑这一步」", "只重跑「" in js)
    check("talk.py 五处 skip 都认自己的 key",
          all(('_force(ctx, "%s")' % k) in src_of("lanes/talk.py")
              for k in ("t1", "t2", "t3", "t4", "t5")))
    _rv_src = (ROOT / "webapp" / "lanes" / "reverse.py").read_text(encoding="utf-8")
    check("reverse.py 三步各认 r1/r2/r3（接触表单独一步）",
          all(('_force_step(ctx) != "%s"' % k) in _rv_src for k in ("r1", "r2", "r3")))

    print()
    if FAILS:
        print("FAILED %d / %d" % (len(FAILS), CHECKS[0]))
        for x in FAILS:
            print("  -", x)
        return 1
    print("ALL PASS (%d checks)" % CHECKS[0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
