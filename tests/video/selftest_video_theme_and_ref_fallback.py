#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""视频题材前缀 + 首帧回落回归自测（2026-11-28）

事故背景：run-1795759960-e4fe72ca 的 83 段视频 prompt 全部写死「古装仙侠」
前缀（题材实为都市现实悬疑），且上游 503 队列满被当成「不支持首帧」→
悄悄丢掉关键帧改文生视频。结果 8 段出片里 3 段变古装、1 段场景人物全错。

覆盖：
  A. video_style_prefix 按题材/look 生成，都市题材不再出现古装；
     未识别题材回中性前缀（不猜）。
  B. to_agnes_prompt / agnes_prompt_from_segment 接受 style 透传；
     CLI 有 --genre/--look。
  C. is_ref_unsupported_error 只认「明确拒绝首帧入参」，503/限流/超时/
     预算耗尽一律判否（首帧必须保留）。
  D. VideoProvider.generate 源码形状：非不支持类异常原样抛，不回落。

纯函数 + 源码形状，不联网、不改任何产物。
"""
import importlib.util
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS  # noqa: E402
from _src import src_of  # noqa: E402  P186：board 拆子包后源码走 src_of 拼接
sys.path.insert(0, str(SCRIPTS))

import provider_gen as pg  # noqa: E402

spec = importlib.util.spec_from_file_location("convert_to_agnes", str(SCRIPTS / "convert-to-agnes.py"))
agn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agn)

PASS = 0
FAIL = 0


def check(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("PASS " + label)
    else:
        FAIL += 1
        print("FAIL " + label)


def main():
    # ── A. 题材前缀 ──────────────────────────────────────────────
    city = agn.video_style_prefix("都市现实悬疑", "realistic-studio")
    check("古装" not in city and "现代都市" in city,
          "都市现实悬疑前缀带现代都市、不带古装：%s" % city)
    check("古装仙侠" in agn.video_style_prefix("仙侠古风", "xianxia-cinematic"),
          "仙侠题材仍出古装仙侠前缀")
    check("古装" in agn.video_style_prefix("", "xianxia-cinematic"),
          "题材缺失时 look 兜底仍生效")
    neutral = agn.video_style_prefix("", "")
    check("古装" not in neutral and "现代" not in neutral,
          "双空回中性前缀，不猜题材：%s" % neutral)
    check("古装" not in agn.video_style_prefix("未收录题材", "unknown-look"),
          "未收录题材不误判成古装")

    # ── B. style 透传 ────────────────────────────────────────────
    parsed = {"refs": {}, "shots": [], "blocking": "办公室", "soundscape": "", "music": ""}
    p_city = agn.to_agnes_prompt(parsed, style=city)
    p_xian = agn.to_agnes_prompt(parsed, style=agn.video_style_prefix("仙侠古风", ""))
    check(p_city.split("\n")[0] == city, "to_agnes_prompt 用传入的 style 前缀")
    check(p_xian.split("\n")[0] != p_city.split("\n")[0], "不同题材前缀确实不同")
    check("古装" not in agn.to_agnes_prompt(parsed).split("\n")[0],
          "不传 style 时默认中性，不再写死古装")
    seg = {"id": "E01-01", "sceneIndex": 1, "cuts": [
        {"size": "中景", "move": "固定镜头", "画面": "男子推门", "lines": []}
    ]}
    check("古装" not in agn.agnes_prompt_from_segment(seg, style=city).split("\n")[0],
          "段级 agnesPrompt 也按题材前缀")
    cli = (SCRIPTS / "convert-to-agnes.py").read_text(encoding="utf-8")
    check("'--genre'" in cli and "'--look'" in cli, "CLI 提供 --genre/--look")
    board_src = src_of("board.py")
    # P187 修：原来断言字面 `video_style_prefix(_genre, _look)` 存在，但实现从来不是这个写法
    # （episodes.py L204-212 是 getattr 探测 + 换行调用，第三个实参是画幅）。断言与实现
    # 长期不一致，一直是红的。按实现的真实形态验同样的语义：
    #   ① 先 getattr 探测能力（老版 convert-to-agnes 没有这个函数时不炸）
    #   ② 调用时真的把 _genre / _look 两个题材实参传进去（这才是「传进 prompt 链」）
    check('getattr(agn, "video_style_prefix"' in board_src,
          "board.py 探测 video_style_prefix 能力（老脚本无此函数时不炸）")
    check(re.search(r"_style\s*=\s*video_style_prefix\(\s*\n?\s*_genre\s*,\s*_look", board_src) is not None,
          "board.py 把本任务题材（_genre/_look）传进 prompt 链")

    # ── C. 首帧回落判据 ──────────────────────────────────────────
    temp_errs = [
        "上游视频队列已满（建议 30s 后重试）：HTTP 503: video_queue_full",
        "HTTP 重试耗尽: HTTP 503: video queue is full",
        "限流 503, retry later", "too many requests", "HTTP 429: quota",
        "生成预算耗尽（max-wait），停止重试", "需等待 45s 才能重试，预算仅剩 30s",
        "timed out", "网络错误后需等待", "HTTP 502 Bad Gateway",
    ]
    for e in temp_errs:
        check(not pg.is_ref_unsupported_error(RuntimeError(e)),
              "临时故障不回落首帧：%s" % e[:38])
    check(not pg.is_ref_unsupported_error(pg.QuotaExhausted("上游无可用模型")),
          "QuotaExhausted 永不回落首帧")
    check(not pg.is_ref_unsupported_error(None), "空异常不回落")
    unsupported = [
        "HTTP 400: unsupported parameter: first_frame",
        "HTTP 400: unknown parameter 'image'",
        "模型不支持首帧/参考图", "keyframe mode cannot set aspect_ratio",
    ]
    for e in unsupported:
        check(pg.is_ref_unsupported_error(RuntimeError(e)),
              "明确拒绝首帧入参才允许回落：%s" % e[:38])

    # ── D. provider 源码形状 ─────────────────────────────────────
    psrc = (SCRIPTS / "provider_gen.py").read_text(encoding="utf-8")
    seg_src = psrc[psrc.index("    def generate(self, prompt, duration, resolution, aspect):"):]
    seg_src = seg_src[:seg_src.index("    def _generate_with_key(")]
    check("if not is_ref_unsupported_error(e):" in seg_src and "raise" in seg_src,
          "generate() 非不支持类异常原样抛")
    check("首帧入参被上游拒绝" in seg_src, "回落日志改为准确措辞")
    check("首帧模式失败，回落文生视频" not in seg_src, "旧的宽泛回落日志已移除")

    print("\nFAILED %d 项" % FAIL if FAIL else "\nALL PASS (%d)" % PASS)
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    main()
