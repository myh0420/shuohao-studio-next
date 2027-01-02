# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P28 单测：① 整条轨没声音 = 失败；② 音色表从 edge-tts 拉。

① 的事由：P27 之前，"3 句一句都没出声"只报 warn，任务照样 done —— 一条没声音的
  片子被算作成功交付。现在 engine=edge-tts 且全部静音时，T2 记 fail、并往
  ctx.errors 里写一条（pipeline 只凭 errors 判任务失败），续跑也不会再沿用这份
  静音 voice.json。
② 的事由：UI 里 4 个硬编码音色，而 edge-tts 有几十个中文音色；拉不到时必须说清
  是"拉了缓存"还是"只有内置 4 个"，不能假装列表完整。

直接跑：python tests/lanes/selftest_t2_silent_and_voices.py
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "webapp"))

from lanes import talk as tl            # noqa: E402
import handlers_lanes as hl             # noqa: E402

_ok = _bad = 0


def check(label, cond, detail=""):
    global _ok, _bad
    if cond:
        _ok += 1
        print("  ok   %s" % label)
    else:
        _bad += 1
        print("  FAIL %s %s" % (label, detail))


def _write(p, obj):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    return p


def _voice_doc(engine="edge-tts", n=3, silent=0):
    return {"engine": engine, "silent_count": silent, "total_sec": 6.2,
            "sentences": [{"i": i + 1, "text": "第%d句" % (i + 1), "chars": 3,
                           "dur": 2.0, "silent": i < silent} for i in range(n)]}


class FakeCtx:
    """只实现 _t2_voice 真正用到的那几样。"""

    def __init__(self, out_dir, cfg=None, voice_doc=None):
        self.output_path = Path(out_dir)
        self.cfg = cfg or {}
        self.resume = True
        self.steps = []
        self.errors = []
        self.warnings = []
        self.notified = 0
        self.runs = []
        if voice_doc is not None:
            _write(self.output_path / "voice.json", voice_doc)

    def notify(self):
        self.notified += 1

    def run(self, name, args, timeout=300, beat=None, **kw):
        # P60：T2 现在带 beat= 埋点（句数/探针），假 Ctx 必须一起吞掉
        self.runs.append(list(args))
        # 真 context.run 会自己 append 一条 step（talk 之后再改它的 status）
        self.steps.append({"name": name, "status": "ok"})
        out = Path(args[args.index("--out") + 1])
        _write(out, self.next_doc)
        class R:
            returncode = 0
            stdout = ""
            stderr = ""
        return R()


def main():
    print("①-1 _voice_reusable：静音轨 / stub 轨不沿用")
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "voice.json"
        _write(out, _voice_doc("edge-tts", 3, 3))
        check("整条全静音 → 不沿用", tl._voice_reusable(out, "edge-tts") is False)
        _write(out, _voice_doc("stub", 3, 3))
        check("要 edge-tts、上次是 stub → 不沿用", tl._voice_reusable(out, "edge-tts") is False)
        _write(out, _voice_doc("edge-tts", 3, 1))
        check("只静 1 句 → 仍沿用（时间轴是对的）", tl._voice_reusable(out, "edge-tts") is True)
        _write(out, _voice_doc("stub", 3, 3))
        check("用户自己选 stub → 沿用", tl._voice_reusable(out, "stub") is True)
        check("文件不存在也不炸", tl._voice_reusable(Path(td) / "nope.json", "edge-tts") is True)

    print("①-2 T2 跑完之后的状态")
    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "r"
        d.mkdir(parents=True)
        (d / "narration.json").write_text("{}", encoding="utf-8")
        ctx = FakeCtx(d, {"talk_engine": "edge-tts"}, _voice_doc("stub", 3, 3))
        ctx.next_doc = _voice_doc("edge-tts", 3, 3)      # 这次还是全静音
        tl._t2_voice(ctx)
        st = ctx.steps[-1]
        check("T2 状态是 fail", st["status"] == "fail", str(st))
        check("errors 里记了一条（任务才会判失败）", len(ctx.errors) == 1, str(ctx.errors))
        check("文案说清『成片不会有声音』", "成片不会有声音" in st["stderr"], st.get("stderr"))
        check("上次是静音轨 → 这次真重跑了", bool(ctx.runs), str(ctx.runs))

    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "r"
        d.mkdir(parents=True)
        (d / "narration.json").write_text("{}", encoding="utf-8")
        ctx = FakeCtx(d, {"talk_engine": "edge-tts"}, _voice_doc("stub", 3, 3))
        ctx.next_doc = _voice_doc("edge-tts", 3, 2)      # 只挂 2 句
        tl._t2_voice(ctx)
        check("只挂 2 句 → warn 不是 fail", ctx.steps[-1]["status"] == "warn", str(ctx.steps[-1]))
        check("部分失败不进 errors", ctx.errors == [], str(ctx.errors))

    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "r"
        d.mkdir(parents=True)
        (d / "narration.json").write_text("{}", encoding="utf-8")
        ctx = FakeCtx(d, {"talk_engine": "stub"}, _voice_doc("stub", 3, 3))
        ctx.next_doc = _voice_doc("stub", 3, 3)          # 用户主动选了 stub
        tl._t2_voice(ctx)
        check("用户自己选 stub → 沿用估算轨（skip），不判失败",
              ctx.steps[-1]["status"] == "skip", str(ctx.steps[-1]))
        check("也不进 errors", ctx.errors == [], str(ctx.errors))

    with tempfile.TemporaryDirectory() as td:
        d = Path(td) / "r"
        d.mkdir(parents=True)
        (d / "narration.json").write_text("{}", encoding="utf-8")
        ctx = FakeCtx(d, {"talk_engine": "stub"}, None)   # 没有旧 voice.json → 必须跑
        ctx.next_doc = _voice_doc("stub", 3, 3)
        tl._t2_voice(ctx)
        check("自己选 stub 真跑一遍 → 只 warn", ctx.steps[-1]["status"] == "warn", str(ctx.steps[-1]))
        check("自己选 stub 不进 errors", ctx.errors == [], str(ctx.errors))

    print("①-6 失败步骤在「目录里有什么」那列不能显示成「—」")
    check("fail → 失败", hl._state_of({"t2": "fail"}, "t2", True) == "失败",
          hl._state_of({"t2": "fail"}, "t2", True))
    check("failed/error 也认", hl._state_of({"t2": "failed"}, "t2", True) == "失败"
          and hl._state_of({"t2": "error"}, "t2", True) == "失败")
    check("产物不在时「缺」优先", hl._state_of({"t2": "fail"}, "t2", False) == "缺")
    check("ok 仍是「重算」", hl._state_of({"t2": "ok"}, "t2", True) == "重算")

    print("② 音色表：live → 缓存 → 兜底")
    with tempfile.TemporaryDirectory() as td:
        cache = Path(td) / "voices.json"
        real_file, real_live = hl.voices._voices_cache_file, hl.voices._voices_live
        hl.voices._voices_cache_file = lambda: cache
        try:
            fake = [{"id": "zh-CN-YunxiNeural", "label": "云希 · 男声（zh-CN-YunxiNeural）",
                     "gender": "Male", "locale": "zh-CN", "recommended": True},
                    {"id": "zh-CN-liaoning-XiaobeiNeural", "label": "Xiaobei（zh-CN-liaoning-XiaobeiNeural）",
                     "gender": "Female", "locale": "zh-CN-liaoning", "recommended": False}]
            hl.voices._voices_live = lambda: (fake, "")
            d1 = hl._voices(refresh=True)
            check("第一次是 live", d1["source"] == "live", d1["source"])
            check("条数对", d1["count"] == 2, d1["count"])
            check("写了缓存", cache.is_file())
            d2 = hl._voices()
            check("第二次吃缓存", d2["source"] == "cache", d2["source"])
            check("缓存也带出处文案", "缓存于" in d2.get("text", ""), d2.get("text"))

            hl.voices._voices_live = lambda: (None, "URLError: 断网")
            d3 = hl._voices(refresh=True)
            check("在线失败但有缓存 → cache-stale", d3["source"] == "cache-stale", d3["source"])
            check("文案点名断网", "断网" in d3.get("text", ""), d3.get("text"))

            cache.unlink()
            d4 = hl._voices(refresh=True)
            check("没缓存没网 → fallback 4 个", d4["source"] == "fallback" and d4["count"] == 4,
                  "%s/%s" % (d4["source"], d4["count"]))
            check("兜底文案说『内置』", "内置 4 个" in d4.get("text", ""), d4.get("text"))
        finally:
            hl.voices._voices_cache_file, hl.voices._voices_live = real_file, real_live

    print("②-2 形状：4 个老音色保留说明，其余用「名字 · 性别」，都不塞 id")
    lb = hl._voice_label({"id": "zh-CN-YunxiNeural", "gender": "Male"})
    check("4 个老音色保留使用场景说明", lb == "云希 · 男声（沉稳叙述）", lb)
    lb2 = hl._voice_label({"id": "zh-CN-YunzeNeural", "gender": "Male",
                           "friendly": "Yunze"})
    check("没中文名的用 friendly + 性别", lb2 == "Yunze · 男声", lb2)
    # P120：港台这几个补了中文名，下拉里不该再显示英文 friendly
    lb2b = hl._voice_label({"id": "zh-HK-HiuMaanNeural", "gender": "Female",
                            "friendly": "HiuMaan"})
    check("补了中文名的走中文名 + 性别", lb2b == "曉曼 · 女声（粤语）", lb2b)
    lb3 = hl._voice_label({"id": "zh-CN-XiaochenNeural", "gender": "Female"})
    check("有中文名的用中文名 + 性别", lb3 == "晓辰 · 女声", lb3)
    check("label 里不出现 voice id（下拉太窄会被截断）",
          all("zh-" not in hl._voice_label(x) for x in
              ({"id": "zh-CN-YunxiNeural", "gender": "Male"},
               {"id": "zh-HK-HiuMaanNeural", "gender": "Female", "friendly": "HiuMaan"})))
    check("内置兜底都是中文 locale",
          all(x["locale"].lower().startswith("zh") for x in hl._VOICE_FALLBACK))

    print("\nALL PASS (%d checks)" % (_ok + _bad) if _bad == 0
          else "\nFAILED %d / %d" % (_bad, _ok + _bad))
    return 0 if _bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
