# -*- coding: utf-8 -*-
"""P87 单测：配置键对账、压暗到底就降级、进度条长度两个数。

三个要点，各对应本批一个真问题：

1. **配置键对账**：`lanes/*.py` 里读的键，只有两条路能进来（请求体白名单 /
   `config.json` 全局合并）。两条路都没有的键 = 写死常量，界面上永远调不动。
   P87 之前有 9 个这种情况（含 `talk_hud_bar` / `talk_bar_h` / `talk_static_reuse`）。
2. **压到最暗仍不过就降级**：0.85 还读不清的素材，贴上去就是糊字；
   退回纯色底，并在账上写"降级"而不是"没配图"。
3. **条长了对不对**：跳变与冻帧只说明"卡不卡"，一条只画到 60% 的条
   前两项全绿。补 `fill_pct`（末帧填充率）与 `rate_ratio`（推进速率 / 理论）。

跑法：python tests/lanes/selftest_p87_batch.py
"""
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path    # noqa: E402  P185：talk.py 已拆成 9 个模块；P191 拆包后读碎片拼接
for p in (str(ROOT / "scripts"), str(ROOT / "webapp")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.environ.setdefault("LANES_ROOT", str(ROOT))

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    (PASS if cond else FAIL).append(name + ("" if cond else " | " + str(detail)))


def eq(name, got, want):
    ok(name, got == want, "got=%r want=%r" % (got, want))


from PIL import Image
import talk_art
import talk_render
import talk_render_html
import check_talk
import cfg_audit

TMP = Path(tempfile.mkdtemp(prefix="p87_"))
try:
    # ── 1. 真项目对账：不许再有两个路都进不来的键 ─────────────────────
    rep = cfg_audit.audit(ROOT)
    ok("白名单解析出来了（判据可信）", bool(rep.get("whitelist")), rep.get("whitelist"))
    eq("两条路都进不来的键：空", rep.get("unreachable"), {})
    ok("对账结果 ok", rep.get("ok") is True, rep)
    ok("读到的键数量合理（>30）", (rep.get("used") or 0) > 30, rep.get("used"))
    # P87 之前这 9 个就是缺口，逐一钉住，防回退
    wl = cfg_audit.read_whitelist(ROOT)
    for k in ("talk_hud_bar", "talk_bar_h", "talk_max_copy", "talk_probe_ttl",
              "talk_static_reuse", "talk_static_diff", "talk_shot_quality",
              "talk_shot_cdp", "cut_workers", "talk_art_fallback"):
        ok("白名单收下 %s" % k, k in wl, sorted(wl)[:5])

    # 对账器自己在小样本上要能"抓出"缺口（不然它只是个永远说 ok 的摆设）
    fake = TMP / "fake"
    (fake / "webapp").mkdir(parents=True)
    (fake / "webapp" / "lanes").mkdir()
    (fake / "webapp" / "server.py").write_text(
        '_PIPELINE_CFG_KEYS = [\n    "alpha",\n]\n', encoding="utf-8")
    (fake / "webapp" / "lanes" / "x.py").write_text(
        'a = _cfg(ctx, "alpha")\nb = _cfg(ctx, "ghost")\nc = _cfg(ctx, "fromfile")\n',
        encoding="utf-8")
    (fake / "webapp" / "config.json").write_text('{"fromfile": 1}', encoding="utf-8")
    r2 = cfg_audit.audit(fake)
    eq("样本：只把 ghost 判成缺口", sorted(r2["unreachable"]), ["ghost"])
    ok("样本：config.json 里有的不算缺口", "fromfile" in r2["config_only"])
    ok("样本：ok 为 False", r2["ok"] is False)
    ok("样本：启动日志点名 ghost", "ghost" in cfg_audit.line(r2))
    # 自己扫自己会把自己文档里的示例键当缺口 → 必须跳过本文件
    ok("跳过 cfg_audit 自身", "cfg_audit.py" not in json.dumps(rep.get("unreachable") or {}))

    # ── 2. 压到最暗仍不过 → fallback ──────────────────────────────────
    white = Image.new("RGB", (960, 540), (250, 248, 240))
    white.save(TMP / "white.png")
    g_low = talk_art.resolve_scrim(TMP / "white.png", (960, 540), scrim=0.05, auto=False)
    eq("钉死 0.05：判为需要降级", g_low.get("fallback"), True)
    ok("钉死 0.05：带上门槛与实测值", g_low.get("need") == 4.5 and g_low.get("ratio") is not None,
       g_low)
    g_ok = talk_art.resolve_scrim(TMP / "white.png", (960, 540), scrim=0.85, auto=False)
    eq("钉死 0.85：达标就不降级", g_ok.get("fallback"), False)
    # 量不出来（例如 measure 恒返回 None）→ 不能判"降级"，那是拿"不知道"当"不合格"
    g_none = talk_art.resolve_scrim(TMP / "white.png", (960, 540), measure=lambda im: None)
    eq("量不出来：不降级", g_none.get("fallback"), False)

    # 渲染侧：降级时这一帧必须与"纯色底"逐字节一致，且账上写 fallback
    plan = {"ar": "16:9", "style_set": "mystery-dossier", "total_sec": 3.0,
            "shots": [{"id": "s0001", "board": "claim-board", "from_sentence": 1,
                       "to_sentence": 1, "in": 0.0, "out": 3.0, "dur": 3.0}]}
    ans = {"sentences": [{"i": 1, "text": "录音里只有电流声，和一段被剪掉的话。"}]}
    _styles = dict(talk_render.BUILTIN_STYLES)
    _extra = json.loads((ROOT / "webapp" / "lanes" / "styles_talk.json").read_text(encoding="utf-8"))
    for _k, _v in (_extra.get("styles") or {}).items():
        _styles.setdefault(_k, {}).update(_v)
    styles = _styles["mystery-dossier"]
    size = talk_render.SIZE["16:9"]
    shot = plan["shots"][0]
    fb_out = TMP / "fb.png"
    plain_out = TMP / "plain.png"
    _p1, m1 = talk_render.render_shot(shot, ans["sentences"][0]["text"], styles, size, 1, 1,
                                      fb_out, art=TMP / "white.png", art_scrim=0.05,
                                      art_fallback=True)
    eq("渲染：标记降级", m1.get("fallback"), True)
    eq("渲染：降级后 scrim 仍记试到的最后那档", m1.get("scrim"), 0.05)
    talk_render.render_one(shot, ans["sentences"][0]["text"], styles, size, 1, 1, plain_out)
    eq("渲染：降级帧 = 纯色底帧（逐字节）",
       fb_out.read_bytes(), plain_out.read_bytes())
    _p2, m2 = talk_render.render_shot(shot, ans["sentences"][0]["text"], styles, size, 1, 1,
                                      TMP / "noguard.png", art=TMP / "white.png",
                                      art_scrim=0.05, art_fallback=False)
    eq("关掉降级：仍然贴图（只记账）", m2.get("fallback"), True)

    # html 通道：同一个规矩
    data = talk_render_html.build_data(plan, ans, styles, size, 30, art={"s0001": TMP / "white.png"},
                                       art_scrim=0.05, auto_scrim=False, art_fallback=True)
    eq("html：降级镜不给背景", data["shots"][0]["art"], "")
    eq("html：每镜标 fallback", data["shots"][0]["art_fallback"], True)
    eq("html：顶层降级计数", data["art_fallback_n"], 1)
    data2 = talk_render_html.build_data(plan, ans, styles, size, 30,
                                        art={"s0001": TMP / "white.png"},
                                        art_scrim=0.05, auto_scrim=False, art_fallback=False)
    ok("html：关掉降级仍有背景", data2["shots"][0]["art"].startswith("data:image/jpeg"))
    eq("html：关掉时计数为 0", data2["art_fallback_n"], 0)

    # ── 3. 账上：降级要能一路被看见（frames.json → 质检 → 摘要 → 前端）──
    run = TMP / "run_fb"
    (run / "frames").mkdir(parents=True)
    (run / "frames" / "frames.json").write_text(json.dumps({
        "mode": "pil", "ar": "16:9", "size": [960, 540], "art_n": 2,
        "art": {"has": True, "n": 2, "scrim": 0.55, "auto": True, "fallback_n": 1,
                "scrims": [0.55, 0.65]},
        "frames": [{"id": "s0001", "file": "x", "art": True, "scrim": 0.55, "ratio": 12.0},
                   {"id": "s0002", "file": "y", "art": False, "art_fallback": True,
                    "scrim": None, "ratio": 3.9}],
    }, ensure_ascii=False), encoding="utf-8")
    artm = check_talk.check_art(run)
    eq("质检：降级镜数", artm.get("fallback_n"), 1)
    eq("质检：降级镜号", artm.get("fallback_ids"), ["s0002"])
    eq("质检：n_art 只数真带图的", artm.get("n_art"), 1)
    hl = __import__("handlers_lanes")
    s = hl._talk_summary(run)
    eq("摘要：art_fb 下发", s.get("art_fb"), 1)
    eq("摘要：art_n 取 frames.json", s.get("art_n"), 2)

    js = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
    ok("列表行有降级提示", "镜降级纯色底" in js and "j.art_fb" in js)
    ok("详情页有降级注记", "已退回纯色底" in js)

    # ── 4. 进度条"长度"两个数 ──────────────────────────────────────────
    ok("填充率下限是个比例", 0 < check_talk.HUD_FILL_MIN <= 1, check_talk.HUD_FILL_MIN)
    ok("速率下限是个比例", 0 < check_talk.HUD_RATE_MIN <= 1, check_talk.HUD_RATE_MIN)
    # 直接打 judge_hud：好片的两个数不该生警告
    good = {"verdict": "ok", "width_first": 10, "width_last": 1914, "width_max": 1914,
            "width_px": 1920, "fill_pct": 99.7, "rate_ratio": 1.01,
            "frozen_pct": 0.0, "frozen": 0, "frozen_cmp": 300, "frozen_max_pct": 10.0,
            "max_jump_px": 6, "max_jump_steps": 1.08, "step_px": 5.58,
            "fps": 30, "samples": 344, "stride": 1, "quant_px": 6.0,
            "freeze_window": 3, "frozen_thr_px": 8.37}
    probs, warns = check_talk.judge_hud(good)
    eq("好片：无 problem", probs, [])
    eq("好片：无 warning", [w for w in warns if "条" in w], [])
    # 只画到 60% 就停：跳变冻帧都正常，靠新指标抓
    short = dict(good, width_last=1152, fill_pct=60.0, rate_ratio=0.6)
    _p, w2 = check_talk.judge_hud(short)
    ok("半截条：报末帧没铺满", any("没铺满" in x for x in w2), w2)
    ok("半截条：报推进速率偏慢", any("比时间慢" in x for x in w2), w2)
    ok("半截条：仍然只 warn 不拦", _p == [], _p)

    # ── 5. 流水线开关与文案 ───────────────────────────────────────────
    tk = src_of("lanes/talk.py")
    ok("流水线传降级开关", '"--no-art-fallback", "1"' in tk)
    ok("T4 账收降级镜数", '"art_fallback_n"' in tk)
    ok("报告 info 写 hud 长度两项",
       '"hud_fill_pct"' in tk and '"hud_rate_ratio"' in tk)
    srv = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
    ok("启动横幅跑对账", "cfg_audit as _cfa" in srv)
    for k, rng in (("talk_bar_h", "(0.0, 60.0)"), ("talk_static_diff", "(0.0, 24.0)"),
                   ("talk_shot_quality", "(40.0, 100.0)"), ("cut_workers", "(0.0, 32.0)")):
        ok("%s 有区间收口" % k, '"%s": %s' % (k, rng) in srv, rng)

    # ── 6. 告警不该被"同一步"压成一条 ─────────────────────────────────
    # 真机 20048f89 暴露的：T6 有三条告警（抽稀 / 判冻口径 / 8 镜降级），
    # run-warnings.json 里只留下一条最长的那条，"8 镜没贴上图"直接消失。
    import run_warnings as rw
    got = rw.collect_warnings(
        [{"name": "T6 质检", "status": "warn", "stderr": "进度条按每 2 帧抽一次判定"}],
        ["T6 质检: 进度条按每 2 帧抽一次判定",
         "T6 质检: 有 8 镜插画压到最暗仍不过 4.5:1，已退回纯色底（s0001、s0002）",
         "T6 质检: 判冻口径偏弱：台阶仅 1.00px，窗口已退到 3 帧"])
    eq("三条不同告警都留下", len(got), 3)
    ok("降级那条没被吃掉", any("已退回纯色底" in (w.get("detail") or "") for w in got), got)
    ok("完全重复的那条不重来", sum(1 for w in got if "抽一次" in (w.get("detail") or "")) == 1, got)
    # 步骤 stderr 与自由文本只是截断不同 → 按同一件事处理，不生成第二行
    got2 = rw.collect_warnings(
        [{"name": "T4 图板渲染", "status": "warn",
          "stderr": "html 通道不可用（chrome 启动失败），已回落 Pillow 图板"}],
        ["T4 图板渲染: html 通道不可用（chrome 启动失败），已回落 Pillow 图板；本条不影响成片"])
    eq("同一件事不被说两遍", len(got2), 1)
    # 短尾巴（"已退回"）不该把长告警当成"已包含"而吃掉
    got3 = rw.collect_warnings(
        [{"name": "T6 质检", "status": "warn", "stderr": "已退回"}],
        ["T6 质检: 有 3 镜插画压到最暗仍不过 4.5:1，已退回纯色底"])
    ok("短尾巴不吞长告警", any("有 3 镜" in (w.get("detail") or "") for w in got3), got3)
    # 没有同名步骤的自由文本告警仍要补进来（老行为不能丢）
    got4 = rw.collect_warnings([], ["T3 图形编排: 节奏基线读取失败"])
    eq("无步骤时自由文本照样进账", len(got4), 1)
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print("=" * 60)
print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
for f in FAIL:
    print("  FAIL " + f)
print("all good" if not FAIL else "有失败项")
sys.exit(1 if FAIL else 0)
