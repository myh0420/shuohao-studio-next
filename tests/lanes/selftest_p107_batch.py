# -*- coding: utf-8 -*-
"""P107 单测：缺账轮点名·柱级改前改后·当时vs现在·探活按钮·单点镜底纹·累计三段。

跑法（项目根目录为 cwd）：
    python tests/lanes/selftest_p107_batch.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))
os.environ.setdefault("LANES_ROOT", str(ROOT))

import codev_md  # noqa: E402
from lanes.codev import _item_deltas, _item_val, _item_label  # noqa: E402

MDS = (ROOT / "scripts" / "codev_md.py").read_text(encoding="utf-8")
JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HL = src_path("handlers_lanes.py").read_text(encoding="utf-8")
CVS = src_of("lanes/codev.py")

OK = [0, 0]


def ok(name, cond, detail=""):
    if cond:
        OK[0] += 1
        print("  ok    %s" % name)
    else:
        OK[1] += 1
        print("  FAIL  %s  %s" % (name, detail))


def eq(name, got, want):
    ok(name, got == want, "got=%r want=%r" % (got, want))


# ── 1. 柱级改前改后（_item_deltas）────────────────────────────────────
print("\n── 1. 柱级改前改后：第几根柱从多少改到多少 ──")
A = {"items": [{"k": "采样", "v": 0.42}, {"k": "续期", "v": 0.61}, {"k": "并排", "v": 0.55}]}
B = {"items": [{"k": "采样", "v": 0.44}, {"k": "续期", "v": 0.61}, {"k": "并排", "v": 0.58}]}
d = _item_deltas(A, B)
eq("两根柱动了就出两条", len(d), 2)
eq("第一条是第 1 根", d[0]["i"], 1)
eq("第 1 根改前 0.42", d[0]["from"], 0.42)
eq("第 1 根改后 0.44", d[0]["to"], 0.44)
eq("第 2 条是第 3 根", d[1]["i"], 3)
eq("标签跟着带出来", d[1]["k"], "并排")
eq("没动的那根不出现", [x["i"] for x in d], [1, 3])
eq("一模一样时不出条", _item_deltas(A, A), [])
eq("少一根时缺的那侧写 None",
   _item_deltas({"items": [{"k": "a", "v": 0.2}, {"k": "b", "v": 0.3}]},
                {"items": [{"k": "a", "v": 0.2}]}),
   [{"i": 2, "k": "b", "from": 0.3, "to": None}])
eq("多一根时新值写 None",
   _item_deltas({"items": [{"k": "a", "v": 0.2}]},
                {"items": [{"k": "a", "v": 0.2}, {"k": "c", "v": 0.7}]}),
   [{"i": 2, "k": "c", "from": None, "to": 0.7}])
eq("标签变了也算动（值没变也记）",
   _item_deltas({"items": [{"k": "采样", "v": 0.5}]},
                {"items": [{"k": "续期", "v": 0.5}]}),
   [{"i": 1, "k": "续期", "from": 0.5, "to": 0.5}])
eq("带百分号的值只去符号不换算（账是给人看的，不替人改单位）",
   _item_val({"v": "42%"}), 42.0)
eq("没有值就是 None（不编一个 0）", _item_val({"k": "空"}), None)
eq("标签取不到就是空串", _item_label({"v": 1}), "")

# ── 2. patch 事件真的把改前改后记进账 ────────────────────────────────
print("\n── 2. 改表事件带 item_delta ──")
ok("apply_patch 会算 item_delta", "item_delta=_item_deltas(" in CVS)
ok("item_delta 与 item_idx 用同一对镜头（不会记岔）",
   CVS.count("item_delta=_item_deltas(") == 1
   and CVS.index("item_idx=_changed_items(") < CVS.index("item_delta=_item_deltas("))
ok("白名单放了 item_delta（否则页面和导出都收不到）", '"item_idx", "item_delta"' in HL)

# ── 3. 账上一行读得出改前改后 ────────────────────────────────────────
print("\n── 3. 账上一行：第 1 根柱 1 次（0.42→0.44）──")
EV = [{"ev": "patch", "shot": 2, "fields": ["items"], "at": "2026-12-26 10:00:01",
       "item_idx": [1], "item_delta": [{"i": 1, "k": "采样", "from": 0.42, "to": 0.44}]},
      {"ev": "patch", "shot": 2, "fields": ["items"], "at": "2026-12-26 10:03:00",
       "item_idx": [3], "item_delta": [{"i": 3, "k": "并排", "from": 0.55, "to": 0.58}]}]
det = codev_md._patch_detail(EV)
line = codev_md._patch_line(det[2])
ok("写到了第 1 根柱", "第 1 根柱 1 次" in line, line)
ok("写到了改前改后", "0.42→0.44" in line, line)
ok("第 3 根柱也带值", "0.55→0.58" in line, line)
eq("_as_item_delta 认 list 写法", len(codev_md._as_item_delta(EV[0])), 1)
eq("_as_item_delta 认单 dict 写法",
   codev_md._as_item_delta({"item_delta": {"i": 2, "from": 1, "to": 2}}),
   [{"i": 2, "k": "", "from": 1, "to": 2}])
eq("坏写法不抛异常、当没记", codev_md._as_item_delta({"item_delta": "第 1 根"}), [])
ok("老账（只有 item_idx 没 delta）照旧能写，只是没有箭头",
   "0.42→0.44" not in codev_md._patch_line(
       codev_md._patch_detail([{"ev": "patch", "shot": 1, "fields": ["items"],
                                "item_idx": [1], "at": "2026-12-26 10:00:00"}])[1]))
eq("值取不到时箭头两侧写「—」",
   codev_md._fmt_v(None), "—")
eq("整数不带小数点", codev_md._fmt_v(1.0), "1")

# ── 4. 累计三段：真渲 / 续渲继承 / 一帧没渲的轮 ──────────────────────
print("\n── 4. 累计三段：缺账轮要点得出是哪几轮 ──")
R = [{"ev": "render", "total_frames": 465, "start_frames": 180, "_round": 1},
     {"ev": "render", "total_frames": 465, "start_frames": 0, "_round": 2},
     {"ev": "render", "total_frames": 465, "start_frames": 465, "_round": 4},
     {"ev": "render", "total_frames": 465, "start_frames": 285, "_round": 6}]
cum = codev_md._cum_stats(R, 465, 6)
eq("有渲染账的 4 轮", cum["rounds"], 4)
eq("真渲 = (465-180)+(465-0)+(465-465)+(465-285)", cum["rendered"], 285 + 465 + 0 + 180)
eq("续渲继承 = 各轮起渲之和", cum["copied"], 180 + 0 + 465 + 285)
eq("缺账轮点得出第 3、5 轮", cum["no_render"], [3, 5])
eq("缺账轮数", cum["no_render_n"], 2)
eq("门轮总数带出来", cum["rounds_total"], 6)
eq("不传门轮总数时不说缺账（历史老账无从判断）",
   codev_md._cum_stats(R, 465)["no_render"], [])
eq("全都有账时缺账列是空的",
   codev_md._cum_stats([{"ev": "render", "total_frames": 100, "start_frames": 0, "_round": 1},
                        {"ev": "render", "total_frames": 100, "start_frames": 0, "_round": 2},
                        {"ev": "render", "total_frames": 100, "start_frames": 0, "_round": 3}],
                       100, 3)["no_render"], [])
eq("没有轮次号的事件不硬算成第 0 轮",
   codev_md._cum_stats([{"ev": "render", "total_frames": 100, "start_frames": 0}],
                       100, 2)["no_render"], [1, 2])
ok("索引概览有「累计渲（三段）」行", "| 累计渲（三段） |" in MDS)
ok("索引写清「轮一帧没渲」", "轮一帧没渲" in MDS)
ok("构建时把门轮总数传进累计", "_cum_stats(_events, int(fmeta.get(\"frames\") or 0), rounds)" in MDS)
ok("接口按 gate.json 的 round 取门轮总数", "def _gate_rounds(" in HL)
ok("累计接口把门轮总数传进去", "codev_md._cum_stats(_evs, _ft, _gate_rounds(out))" in HL)

# ── 5. 当时 vs 现在：有旧快照才给图 ──────────────────────────────────
print("\n── 5. 当时 vs 现在：有旧快照才给图，没有就说没有 ──")
try:
    from PIL import Image
    HAS_PIL = True
except Exception:
    HAS_PIL = False
eq("当前环境有 Pillow（真机与单测都靠它出图）", HAS_PIL, True)

with tempfile.TemporaryDirectory() as td:
    out = Path(td)
    (out / "frames").mkdir()
    if HAS_PIL:
        Image.new("RGB", (108, 192), (20, 20, 20)).save(out / "frames" / "00090.jpg")
        n = codev_md._cover_compare(out, 90, "jpg", cur_grad=6.1, old_grad=0.0)
        eq("没有旧快照时不编图", n, "")
        (out / "frames" / "sample_prev").mkdir()
        Image.new("RGB", (108, 192), (10, 10, 10)).save(
            out / "frames" / "sample_prev" / "2_p00090_v01.jpg")
        n = codev_md._cover_compare(out, 90, "jpg", cur_grad=6.1, old_grad=0.0)
        eq("有旧快照就拼一张", n, "cover_compare_00090.png")
        ok("图真落盘了", (out / n).is_file())
        if (out / n).is_file():
            w, h = Image.open(out / n).size
            # 竖屏帧并排出来接近方形（两格 108 宽的帧 + 边距 + 标题带），
            # 所以不能断言"宽 > 高"，只能断言"两格都装下了"。
            ok("并排图两格都装下了（宽 ≥ 两倍单帧）", w >= 216, "%dx%d" % (w, h))
        eq("当前帧不在盘上就不拼（不拿缺帧硬画）",
           codev_md._cover_compare(out, 91, "jpg"), "")
ok("索引里写明「当时的图没留档」", "当时的图没留档" in MDS)
ok("并排图清单落盘给页面读", 'cover_compare.json' in MDS)
ok("接口把并排图清单端出去", '"cover_compare": _cover_cmp' in HL)
ok("页面读 cover_compare 摆缩略图", "Array.isArray(g.cover_compare)" in JS)

# ── 6. 探活按钮 + 上次探于 + 单点镜底纹（前端）────────────────────────
print("\n── 6. 探活能重跑、上次探于写在旁边、单点镜有底纹 ──")
ok("页面有「再探一次」按钮", "LanesUI.probeNow(" in JS and "🔍 再探一次" in JS)
ok("probeNow 挂在导出上（否则按钮点了报 undefined）", "    probeNow," in JS)
ok("重跑按上一趟同一批点（不换点验出另一个结论）",
   "S.lastProbe[jid] = { base: base, ext: ext, total: total, checked: checked }" in JS)
ok("探过就记时刻", "S.aliveAt[jid] = new Date().toLocaleTimeString" in JS)
ok("没探过照实说（不空着让人读成正常）", "这一屏还没探过" in JS)
ok("探完刷新那一行", "if (atEl && jid) atEl.textContent = aliveAtText(jid);" in JS)
ok("重复探不叠提示条（同一 id 先删再插）", "const old = $('probeNote');" in JS)
ok("单点镜加浅色底纹", "background:#1b2b3d" in JS)
ok("单点镜在轴上写明只有 1 点", "' · 1 点'" in JS)
ok("单点镜有悬浮说明（1 点证明不了中间没换）",
   "这一镜只抽了 1 个点：中间换没换看不出来" in JS)
ok("段底色只在 count===1 时上", "const onePt = Number(r.count) === 1;" in JS)
ok("累计带上写三段文案", "累计三段：真渲" in JS)
ok("缺账轮可点开", "没有渲染账（点开看是哪几轮）" in JS)
ok("缺账轮的那段文字说清为什么算不清", "没有留下渲染事件" in JS)
ok("门账里能展开看改了什么值", "改表改的是什么值（最近几条）" in JS)
ok("老账没记值时照实说、不补编", "那时候还没开始记改前改后，不补编" in JS)

# ── 7. 端到端拼一遍 md（缺账轮与改前改后都出现在成稿里）───────────────
print("\n── 7. 端到端：成稿里读得出缺账轮与改前改后 ──")
with tempfile.TemporaryDirectory() as td:
    out = Path(td)
    (out / "frames").mkdir()
    if HAS_PIL:
        Image.new("RGB", (108, 192), (20, 20, 20)).save(out / "frames" / "00030.jpg")
    edit = {"fps": 30, "w": 108, "h": 192, "total_sec": 6.0, "ar": "9:16",
            "style": "signal", "title": "P107",
            "shots": [{"type": "title", "dur": 6.0, "t0": 0.0, "t1": 6.0,
                       "items": [{"k": "采样", "v": 0.44}]}]}
    (out / "edit.json").write_text(json.dumps(edit, ensure_ascii=False), encoding="utf-8")
    (out / "frames" / "frames.json").write_text(json.dumps(
        {"frames": 180, "expect": 180, "ext": "jpg", "fps": 30, "total_sec": 6.0,
         "probe_plan": [{"shot": 1, "count": 1, "f0": 0, "f1": 180, "step": 179}],
         "codev": {"static": {"rendered": 180, "copied": 0}}}, ensure_ascii=False),
        encoding="utf-8")
    gate = {"round": 3, "exit": "timeout", "events": [
        {"ev": "patch", "shot": 1, "fields": ["items"], "at": "2026-12-26 10:00:00",
         "item_idx": [1], "item_delta": [{"i": 1, "k": "采样", "from": 0.42, "to": 0.44}]},
        {"ev": "render", "at": "2026-12-26 10:01:00", "total_frames": 180,
         "start_frames": 0},
        {"ev": "confirm", "at": "2026-12-26 10:02:00"}]}
    (out / "gate.json").write_text(json.dumps(gate, ensure_ascii=False), encoding="utf-8")
    body, card = codev_md.build(out)
    ok("成稿写到了改前改后", "0.42→0.44" in body, body[:200])
    ok("成稿写了三段累计", "累计渲（三段）" in body)
    ok("成稿点名缺账轮（gate.json 那份账属第 3 轮，第 1、2 轮没渲染账）",
       "第 1、2 轮" in body, [x for x in body.split("\n") if "累计渲" in x][:2])
    ok("成稿有卡片四行", len(card) >= 3, card)

print("\nP107 单测：%d 通过 / %d 失败" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)

