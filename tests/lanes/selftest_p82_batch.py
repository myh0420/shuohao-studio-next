# -*- coding: utf-8 -*-
"""P82 单测：镜头 visual 字段 + 插画提示词装配（只读 run，不调模型）。

验收点：
1. 六套风格都有前缀和负面词，负面词必须带 text 类禁词；
2. visual 五个字段中文给人看、英文给模型，抽不到要有板型兜底并标注来源；
3. 拼出来的提示词里不能残留中文（出图模型吃英文，中英混排会把画面带偏）；
4. 覆盖率档位与挑选顺序可复现：同一条稿子跑两次，选中的镜头完全一致；
5. 对真实 run 的读取不写盘、不联网、不抛。

跑法：python tests/lanes/selftest_p82_batch.py
"""
import json
import os
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in (str(ROOT / "scripts"), str(ROOT / "webapp")):
    if p not in sys.path:
        sys.path.insert(0, p)
os.environ.setdefault("LANES_ROOT", str(ROOT))

PASS, FAIL = [], []


def ok(name, cond, detail=""):
    (PASS if cond else FAIL).append(name + ("" if cond else " | " + str(detail)))


def eq(name, got, want):
    ok(name, got == want, "got=%r want=%r" % (got, want))


import talk_visual as tv

RUN = ROOT / "output" / "run-1797739046-aad1668f"

# ── 1. 风格表 ────────────────────────────────────────────────────────
eq("六套风格", len(tv.STYLE_ART), 6)
for sid in ("mystery-dossier", "ink-wash", "isometric-scene", "editorial-paper", "neo-noir", "doc-film"):
    ok("风格 %s 存在" % sid, sid in tv.STYLE_ART)
    ok("风格 %s 有前缀和负面词" % sid,
       bool(tv.STYLE_ART[sid].get("prefix")) and bool(tv.STYLE_ART[sid].get("negative")))
    ok("风格 %s 负面词禁文字" % sid, "text" in tv.STYLE_ART[sid]["negative"])
eq("默认风格是悬疑档案", tv.DEFAULT_STYLE, "mystery-dossier")
eq("画幅两档", sorted(tv.AR_HINT), ["16:9", "9:16"])

# ── 2. 板型优先级 ────────────────────────────────────────────────────
eq("十二种板型都有优先级", len(tv.BOARD_PRIORITY), 12)
ok("钩子镜最该配画", tv.BOARD_PRIORITY["hook-title"] == max(tv.BOARD_PRIORITY.values()))
ok("数据镜最不该配画", tv.BOARD_PRIORITY["data-card"] == min(tv.BOARD_PRIORITY.values()))
ok("优先级：地点 > 人物 > 引文 > 主张",
   tv.BOARD_PRIORITY["place-map"] > tv.BOARD_PRIORITY["person-card"]
   > tv.BOARD_PRIORITY["quote-card"] > tv.BOARD_PRIORITY["claim-board"])
ok("兜底表每个板型都有中英两套字段",
   all(all(k in v and (k + "_en") in v for k in ("subject", "setting", "action", "mood"))
       for v in tv.BOARD_FALLBACK.values()))

# ── 3. 从文字抽字段 ──────────────────────────────────────────────────
v = tv.guess_visual("二〇一六年冬天，城西那间录音棚里只留了一台老式卡座。", "hook-title")
eq("抽到地点", v["setting"], "录音棚")
ok("地点英文是 studio", "studio" in v["setting_en"], v["setting_en"])
eq("抽到主体", v["subject"], "卡座")
ok("主体英文是 tape deck", "tape deck" in v["subject_en"], v["subject_en"])
ok("抽到情绪（冬）", v["mood"] == "冬" and "winter" in v["mood_en"], v["mood_en"])
eq("来源标记 text", v["from"], "text")
ok("钩子镜兜底不含人物", "people" in v["avoid"])

v2 = tv.guess_visual("这句话里没有任何场景词。", "stat-grid")
eq("抽不到就标 board", v2["from"], "board")
ok("兜底主体非空且是英文可用的", bool(v2["subject"]) and bool(v2["subject_en"]))
eq("stat-grid 落到 claim-board 兜底", v2["subject_en"], tv.BOARD_FALLBACK["claim-board"]["subject_en"])

# ── 4. 提示词装配 ────────────────────────────────────────────────────
prompt, neg = tv.build_prompt(v, "mystery-dossier", "16:9")
ok("提示词带风格前缀", prompt.startswith(tv.STYLE_ART["mystery-dossier"]["prefix"][:24]))
ok("提示词带英文地点", "an old recording studio" in prompt, prompt[:120])
ok("提示词带画幅提示", "16:9" in prompt)
ok("提示词不含中文", not re.search(r"[\u4e00-\u9fff]", prompt), re.findall(r"[\u4e00-\u9fff]+", prompt)[:4])
ok("负面词含 text", "text" in neg)
ok("负面词并入本镜 avoid", "people" in neg and "faces" in neg, neg)
ok("负面词不含中文", not re.search(r"[\u4e00-\u9fff]", neg))

p916, _ = tv.build_prompt(v, "ink-wash", "9:16")
ok("9:16 用竖版提示", "vertical 9:16" in p916)
ok("换风格换前缀", "ink wash" in p916)
p_unknown, _ = tv.build_prompt(v, "不存在的风格", "16:9")
ok("未知风格回落默认，不抛", "cinematic still" in p_unknown)

h1 = tv.prompt_hash("mystery-dossier", prompt, neg)
eq("哈希 12 位", len(h1), 12)
ok("哈希是十六进制", re.fullmatch(r"[0-9a-f]{12}", h1) is not None)
eq("哈希稳定", h1, tv.prompt_hash("mystery-dossier", prompt, neg))
ok("换风格哈希变", h1 != tv.prompt_hash("ink-wash", prompt, neg))
ok("换提示词哈希变", h1 != tv.prompt_hash("mystery-dossier", prompt + ", extra", neg))

# ── 5. 真实 run 的规划 ───────────────────────────────────────────────
if RUN.exists():
    d = tv.plan_run(RUN, cover=0.3)
    eq("真实 run 八镜", d["n_shots"], 8)
    eq("0.3 档出 3 镜", d["n_draw"], 3)
    eq("选中的是三镜高优先级",
       sorted(r["id"] for r in d["shots"] if r["will_draw"]), ["s0001", "s0003", "s0004"])
    eq("0 档一镜不画", tv.plan_run(RUN, cover=0)["n_draw"], 0)
    eq("0.6 档出 5 镜", tv.plan_run(RUN, cover=0.6)["n_draw"], 5)
    # P110：默认张数上限 6 之后，「1.0 档全画」不再等于「全画 8 张」——
    # 覆盖率只是第一道闸，上限是第二道。所以这里分两句断：默认压到 6，显式不限才全画。
    eq("1.0 档被默认上限压到 6", tv.plan_run(RUN, cover=1.0)["n_draw"], 6)
    eq("1.0 档显式不限才全画 8", tv.plan_run(RUN, cover=1.0, max_n=0)["n_draw"], 8)
    ok("两次规划完全一致（顺序可复现）",
       json.dumps(tv.plan_run(RUN, cover=0.6), sort_keys=True)
       == json.dumps(tv.plan_run(RUN, cover=0.6), sort_keys=True))
    ok("每镜都有文字", all(r["text"] for r in d["shots"]))
    ok("文字抽到的镜头不少于 5 镜", d["n_from_text"] >= 5, d["n_from_text"])
    ok("每镜 visual 都有中英字段",
       all(r["visual"].get("setting") and r["visual"].get("setting_en") for r in d["shots"]))
    ok("每镜都有哈希", all(len(r["cache_key"]) == 12 for r in d["shots"]))
    ok("所有提示词都不含中文",
       not any(re.search(r"[\u4e00-\u9fff]", r["prompt"]) for r in d["shots"]))
    eq("画幅跟随 shot_plan（16:9）", d["ar"], "16:9")
    _t = Path(tempfile.mkdtemp(prefix="p82_"))
    try:
        w = tv.write_plan(RUN, out=_t / "vp.json", cover=0.3)
        ok("写出侧车文件", (_t / "vp.json").exists())
        eq("侧车可读回", json.loads((_t / "vp.json").read_text(encoding="utf-8"))["n_draw"], 3)
        ok("返回值带路径", str(w["out"]).endswith("vp.json"))
    finally:
        import shutil
        shutil.rmtree(_t, ignore_errors=True)
else:
    ok("真实 run 目录存在（跳过则说明样本被删了）", False, str(RUN))

# 空目录不抛
d0 = tv.plan_run(ROOT / "output" / "_tests" / "p82" / "not-exist")
eq("空 run 返回零镜", d0["n_shots"], 0)
eq("空 run 不画", d0["n_draw"], 0)

# 静态：这个模块不该联网、不该拉起子进程
_src = (ROOT / "scripts" / "talk_visual.py").read_text(encoding="utf-8")
ok("不 import 网络库", "import requests" not in _src and "urllib" not in _src)
ok("不拉起子进程", "subprocess" not in _src and "os.system" not in _src)
ok("不碰出图 provider", "provider_gen" not in _src)

print("=" * 60)
print("PASS %d / FAIL %d" % (len(PASS), len(FAIL)))
if FAIL:
    for f in FAIL:
        print("  ✗", f)
    sys.exit(1)
print("all good")
