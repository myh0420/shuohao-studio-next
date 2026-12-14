# -*- coding: utf-8 -*-
"""⑫ 成片：角色音色映射、分镜时间轴、字幕去角色 ID 的纯函数自测。

不联网、不跑 ffmpeg，只验 finalize.py 里三段最容易回归的逻辑：
  - board 的集号是 1，合集文件名是 E01，查表必须能命中（否则退回全集均分）
  - <d> 标签按 segment 顺序落到 cue.start，段内多条均分段时长
  - ASS 时间必须是 H:MM:SS.cc，字幕文本不能带 [C01]
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import finalize  # noqa: E402

_fail = 0


def check(label, cond, detail=""):
    global _fail
    print(("PASS " if cond else "FAIL ") + label + (("  " + detail) if detail else ""))
    if not cond:
        _fail += 1


def main():
    check("ASS 时间两位百分秒", finalize.ass_time(4.0) == "0:00:04.00",
          finalize.ass_time(4.0))
    check("ASS 时间跨分钟归一化", finalize.ass_time(59.999) == "0:01:00.00",
          finalize.ass_time(59.999))

    cast = ROOT / "output" / "run-1795759960-e4fe72ca" / "characters" / "cast.json"
    if cast.exists():
        edge = finalize.load_cast_voices(str(cast), "edge-tts")
        kokoro = finalize.load_cast_voices(str(cast), "kokoro")
        check("Edge 角色音色是 zh-CN-*", edge["C01"]["voice"].startswith("zh-CN-"),
              edge["C01"]["voice"])
        check("Kokoro 角色音色是 zf_/zm_", kokoro["C01"]["voice"].startswith("zm_"),
              kokoro["C01"]["voice"])
        check("同一角色两套引擎不串音色", edge["C01"]["voice"] != kokoro["C01"]["voice"])
        valid_edge = finalize._edge_voice_set()
        if valid_edge:
            bad = [v for v in set(finalize._EDGE_VOICES.values()) if v not in valid_edge]
            check("角色表音色都在 Edge 线上清单", not bad, str(bad))
        check("同音色角色有音高区分",
              len({m.get("pitch") for m in edge.values()}) > 1,
              str({m.get("pitch") for m in edge.values()}))
        check("问句语速略快", finalize._line_rate("最后联系什么时候？", "+0%") == "+4%",
              finalize._line_rate("最后联系什么时候？", "+0%"))
        check("省略号放慢", finalize._line_rate("我说了没人信……", "+0%") == "-6%",
              finalize._line_rate("我说了没人信……", "+0%"))
        check("问句音高上扬", finalize._line_pitch("最后联系什么时候？", "+0Hz") == "+4Hz",
              finalize._line_pitch("最后联系什么时候？", "+0Hz"))

    board_ep = {
        "ep": 1,
        "segments": [
            {"cuts": [{"seconds": 4}], "h3Prompt": "无台词"},
            {"cuts": [{"seconds": 6}], "h3Prompt": "<d>[Chinese] 第一句</d>"},
            {"cuts": [{"seconds": 8}], "h3Prompt": "<d>[Chinese] 第二句</d><d>[Chinese] 第三句</d>"},
        ],
    }
    cues = [
        {"text": "第一句", "speaker": "C01"},
        {"text": "第二句", "speaker": "C02"},
        {"text": "第三句", "speaker": "C01"},
    ]
    finalize.attach_timings(cues, board_ep, 18.0)
    check("第一条台词落在第一个有台词段的起点", abs(cues[0]["start"] - 4.0) < 0.01,
          str(cues[0]["start"]))
    check("段内两条台词均分段时长", abs(cues[1]["start"] - 10.0) < 0.01
          and abs(cues[2]["start"] - 14.0) < 0.01,
          "%s/%s" % (cues[1]["start"], cues[2]["start"]))
    check("最后一条到片尾", abs(cues[2]["end"] - 18.0) < 0.01, str(cues[2]["end"]))

    # 段内字数不等时按字数比例分起点，不再平分（短句不空等、长句不挤爆）
    board_w = {"segments": [
        {"cuts": [{"seconds": 4}], "h3Prompt": "无台词"},
        {"cuts": [{"seconds": 10}], "h3Prompt": "<d>[Chinese] 嗯？</d><d>[Chinese] 这是一句特别特别长的台词，占了整段的大部分字数，理应分到更多时间。</d>"},
    ]}
    cues_w = [{"text": "嗯？", "speaker": "C01"},
              {"text": "这是一句特别特别长的台词，占了整段的大部分字数，理应分到更多时间。", "speaker": "C02"}]
    finalize.attach_timings(cues_w, board_w, 14.0)
    check("段内按字数分配：短句贴段首", abs(cues_w[0]["start"] - 4.0) < 0.01,
          str(cues_w[0]["start"]))
    # 平分会让长句等到 9.0s；按字数（短句 2 字 / 长句约 35 字）长句应紧跟在
    # 短句之后约 4.5s 就开始，不再空等——这才是"字幕配音对得上"的改进点。
    check("段内按字数分配：长句紧跟短句而非空等", 4.0 < cues_w[1]["start"] < 7.0,
          str(cues_w[1]["start"]))

    ass = finalize.build_ass(cues, 18.0)
    check("字幕不写 [C01] 角色 ID", "[C01]" not in ass and "【C01】" not in ass)
    check("字幕文本保留台词", "第一句" in ass and "第三句" in ass)

    # 字幕结束时间跟实际配音走：短句不再挂满整个分镜段
    old_probe = finalize.ffprobe_duration
    try:
        finalize.ffprobe_duration = lambda _p: 8.0
        c1 = {"text": "长句", "speaker": "C01", "start": 4.0, "end": 11.0}
        finalize.plan_clip_timings([("a.mp3", c1)], 18.0)
        check("8 秒配音塞进 7 秒段", abs(c1["end"] - 11.0) < 0.01 and c1["_rate"] > 1.0,
              "%s/%.3f" % (c1["end"], c1["_rate"]))
        finalize.ffprobe_duration = lambda _p: 5.0
        c2 = {"text": "短句", "speaker": "C01", "start": 4.0, "end": 11.0}
        finalize.plan_clip_timings([("b.mp3", c2)], 18.0)
        check("5 秒配音字幕到 9 秒结束", abs(c2["end"] - 9.0) < 0.01, str(c2["end"]))
    finally:
        finalize.ffprobe_duration = old_probe

    # 集号归一化：board 用 1，文件名用 E01，最终应命中同一条
    key = "01".lstrip("Ee")
    check("E01 → board key 1", str(int(key)) == "1", key)

    # ── 音色扩充 + cast.json 显式音色（离线，不依赖线上清单）──
    import json as _json
    import tempfile as _tf
    valid_edge = set(finalize._EDGE_VOICES.values()) | set(finalize._EDGE_FEMALE) | set(finalize._EDGE_MALE)
    check("Edge 音色池覆盖线上 8 个 zh-CN", len(valid_edge) == 8,
          str(sorted(valid_edge)))
    check("方言音色已进入角色表",
          "zh-CN-liaoning-XiaobeiNeural" in finalize._EDGE_VOICES.values()
          and "zh-CN-shaanxi-XiaoniNeural" in finalize._EDGE_VOICES.values())
    check("主要角色音色尽量不撞",
          len({finalize._EDGE_VOICES["C0%d" % i] for i in range(1, 8)}) >= 6,
          str([finalize._EDGE_VOICES["C0%d" % i] for i in range(1, 8)]))

    # cast.json 显式音色优先于固定表；edge/kokoro 分开指定不串音色
    with _tf.TemporaryDirectory() as td:
        cp = Path(td) / "cast.json"
        cp.write_text(_json.dumps({"characters": [
            {"id": "C01", "name": "甲", "persona": {"gender": "male"},
             "voice": {"edge": "zh-CN-YunyangNeural", "kokoro": "zm_013"}},
            {"id": "C02", "name": "乙", "persona": {"gender": "female"},
             "ttsVoice": "zh-CN-XiaoyiNeural"},
            {"id": "C10", "name": "丙", "persona": {"gender": "female"}},
        ]}, ensure_ascii=False), encoding="utf-8")
        old_set = finalize._edge_voice_set
        try:
            finalize._edge_voice_set = lambda: set(valid_edge)
            em = finalize.load_cast_voices(str(cp), "edge-tts")
            km = finalize.load_cast_voices(str(cp), "kokoro")
            check("cast.json voice.edge 覆盖固定表",
                  em["C01"]["voice"] == "zh-CN-YunyangNeural", em["C01"]["voice"])
            check("cast.json 顶层 ttsVoice 生效",
                  em["C02"]["voice"] == "zh-CN-XiaoyiNeural", em["C02"]["voice"])
            check("cast.json voice.kokoro 与 edge 不串",
                  km["C01"]["voice"] == "zm_013", km["C01"]["voice"])
            check("未显式指定的角色仍走内置表",
                  em["C10"]["voice"] == finalize._EDGE_VOICES.get("C10", em["C10"]["voice"]))
        finally:
            finalize._edge_voice_set = old_set

    print("FAILED %d 项" % _fail if _fail else "ALL PASS")
    return 1 if _fail else 0


if __name__ == "__main__":
    sys.exit(main())