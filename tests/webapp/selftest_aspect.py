# -*- coding: utf-8 -*-
"""出片画幅（16:9 / 9:16 / 1:1）全链路自测。

背景（2026-12-18）：投稿包规格核对把硬伤摆出来了 —— 管线固定出 1280×720 横屏，
而抖音/红果漫剧要 1080×1920 竖屏，10 集全部「画幅不符」。根因是画幅在五处
硬编码分散：⑦ `--aspect 16:9`、⑧ `--size 1280x720` + 提示词写死「16:9 横画幅」、
⑨ 不传 aspect、animatic 默认 1280×720、⑫ 字幕 PlayRes 固定 1280×720。

修法是唯一真源 `scripts/aspect_util.py`，其余模块只调它；默认仍 16:9，
保证老配置 / 老 run 零变动。本自测锁住：
  [1] aspect_util 的尺寸 / 归一化 / 判定口径
  [2] ⑨ 提示词里的画幅用语随画幅变，16:9 逐字保持旧文本
  [3] ⑧ 关键帧命令带 --size/--aspect，⑨ 视频命令带 --aspect，⑦ 取 cfg
  [4] ⑫ 字幕竖屏收窄换行、放大字号、抬 MarginV
  [5] 配置链：config.json / _PIPELINE_CFG_KEYS / 表单 / 配置页 / 详情参数
  [6] 重 seed 走位不把 9:16 的 board 洗回 16:9

跑法：python tests/webapp/selftest_aspect.py
"""
import importlib.util
import json
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402
from _src import src_of  # noqa: E402  P186：board 拆子包后源码走 src_of 拼接

sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(WEBAPP))

import aspect_util as au  # noqa: E402

FAILS = []
OKS = []


def check(name, cond, detail=""):
    if cond:
        OKS.append(name)
        print("  ✓ %s" % name)
    else:
        FAILS.append(name)
        print("  ✗ %s%s" % (name, ("  —— " + detail) if detail else ""))


def _load(path, modname):
    spec = importlib.util.spec_from_file_location(modname, str(path))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def main():
    print("[1] 画幅口径（唯一真源）")
    check("16:9 720P = 1280x720", au.size_str("16:9", "720P") == "1280x720")
    check("16:9 1080P = 1920x1080", au.size_str("16:9", "1080P") == "1920x1080")
    check("9:16 720P = 720x1280", au.size_str("9:16", "720P") == "720x1280")
    check("9:16 1080P = 1080x1920", au.size_str("9:16", "1080P") == "1080x1920")
    check("1:1 720P = 1024x1024", au.size_str("1:1", "720P") == "1024x1024")
    check("全角冒号归一", au.norm("9：16") == "9:16")
    check("竖屏/横屏中文归一", au.norm("竖屏") == "9:16" and au.norm("横屏") == "16:9")
    check("空值回 16:9", au.norm("") == "16:9" and au.norm(None) == "16:9")
    check("乱值回 16:9", au.norm("4:3") == "16:9")
    check("is_vertical 只认竖屏", au.is_vertical("9:16") and not au.is_vertical("16:9")
          and not au.is_vertical("1:1"))
    check("from_board 读顶层 aspectRatio",
          au.from_board({"aspectRatio": "9:16"}) == "9:16"
          and au.from_board({}) == "16:9")
    # 比例判定：投稿包/交付规格用它核「实测是不是竖屏」
    check("ratio_ok 竖屏认 1080x1920", au.ratio_ok("9:16", 1080, 1920))
    check("ratio_ok 横屏不认竖屏文件", not au.ratio_ok("16:9", 1080, 1920))

    print("\n[2] ⑨ 提示词画幅用语")
    agn = _load(ROOT / "scripts" / "convert-to-agnes.py", "agn_aspect")
    legacy = "真人电影感，古装仙侠，写实画质，电影级调色，16:9 横画幅，"
    check("16:9 逐字保持旧文本（零扰动）",
          agn.video_style_prefix("仙侠古风", "xianxia-cinematic", "16:9") == legacy)
    v916 = agn.video_style_prefix("仙侠古风", "xianxia-cinematic", "9:16")
    check("9:16 含竖画幅用语", "9:16 竖画幅" in v916)
    check("9:16 不再出现 16:9", "16:9" not in v916)
    check("9:16 带构图与字幕安全区提示",
          "竖屏构图" in v916 and "字幕安全区" in v916)
    check("无题材时也用 9:16",
          "9:16 竖画幅" in agn.video_style_prefix("", "", "9:16"))
    check("题材/画风仍优先",
          "古装仙侠" in agn.video_style_prefix("仙侠古风", "", "9:16"))
    # 默认参数必须还是 16:9（老调用点不传 aspect）
    check("缺省参数仍是 16:9",
          agn.video_style_prefix("仙侠古风", "xianxia-cinematic") == legacy)

    print("\n[3] ⑦⑧⑨ 命令接线")
    bsrc = src_of("board.py")
    check("⑦ 分镜 --aspect 取 cfg",
          re.search(r'"--aspect",\s*_AU\.norm', bsrc) is not None
          or '--aspect", _asp' in bsrc or '_AU.norm(cfg.aspect_ratio)' in bsrc)
    check("⑦ 重 seed 走位跟已有 board 画幅",
          'aspectRatio") or "16:9"' in bsrc or "aspectRatio') or '16:9'" in bsrc)
    check("⑦ 重 seed 不再写死 16:9",
          '"--aspect", "16:9"' not in bsrc)
    check("⑧ 关键帧命令带 --size", '"--size"' in bsrc)
    check("⑧ 关键帧命令带 --aspect", '_kf_size' in bsrc or "--aspect" in bsrc)
    check("⑦ 拼 ⑨ 提示词时传 board 画幅",
          "board.get(\"aspectRatio\") or _c.get(\"aspect_ratio\")" in bsrc
          or "_style = video_style_prefix(" in bsrc)
    kf = (ROOT / "skills" / "character-refs" / "scripts" / "agnes_keyframes.py").read_text(encoding="utf-8")
    check("⑧ 脚本支持 --aspect", '"--aspect"' in kf or "'--aspect'" in kf)
    check("⑧ 提示词画幅取自 CANVAS", "_CANVAS_LINE" in kf and "CANVAS" in kf)
    # 收尾归一化必须跟 --size 同口径：曾写死 1280×720，竖屏出图被二次裁成横图
    check("⑧ 归一化按 --size（不再写死 16:9）",
          'normalize_to(t["out_png"], *parse_size(args.size))' in kf)
    check("⑧ 已无 normalize_16x9 调用", "normalize_16x9(" not in kf)
    check("⑧ 尺寸不符先本地归一而不是跳过",
          "_cur_sz != (_tw, _th)" in kf and "尺寸归一" in kf)
    kfm = _load(ROOT / "skills" / "character-refs" / "scripts" / "agnes_keyframes.py",
                "agnes_kf_aspect")
    check("parse_size 竖屏", kfm.parse_size("720x1280") == (720, 1280))
    check("parse_size 全角 ×", kfm.parse_size("720×1280") == (720, 1280))
    check("parse_size 非法回落", kfm.parse_size("") == (1280, 720)
          and kfm.parse_size("abc") == (1280, 720))
    bv = (WEBAPP / "board_video.py").read_text(encoding="utf-8")
    check("⑨ 视频命令带 --aspect", 'VIDEO_ASPECT' in bv and '"--aspect"' in bv)
    ps = (WEBAPP / "pipeline_steps.py").read_text(encoding="utf-8")
    check("⑦ stage 的 --aspect 来自 cfg", 'aspect_ratio' in ps and '_AU.norm' in ps)
    an = (ROOT / "scripts" / "animatic.py").read_text(encoding="utf-8")
    check("animatic 尺寸跟着 board 画幅", "aspect_util" in an or "aspectRatio" in an)

    print("\n[4] ⑫ 字幕画布")
    fin = _load(ROOT / "scripts" / "finalize.py", "finalize_aspect")
    cues = [{"text": "这是一句很长的台词用来测试竖屏换行宽度到底会不会溢出画面边缘", "start": 0, "end": 3}]
    h = fin.build_ass(cues, 10, 1280, 720)
    v = fin.build_ass(cues, 10, 720, 1280)
    check("横屏 PlayRes 仍是 1280x720",
          "PlayResX: 1280" in h and "PlayResY: 720" in h)
    check("竖屏 PlayRes 720x1280",
          "PlayResX: 720" in v and "PlayResY: 1280" in v)
    mh = re.search(r"Style: Default,[^,]+,(\d+),", h)
    mv = re.search(r"Style: Default,[^,]+,(\d+),", v)
    check("竖屏字号比横屏大",
          mh and mv and int(mv.group(1)) > int(mh.group(1)),
          "%s vs %s" % (mh.group(1) if mh else "?", mv.group(1) if mv else "?"))
    check("竖屏换行更窄（同句行数更多）",
          v.count("\\N") > h.count("\\N"),
          "h=%d v=%d" % (h.count("\\N"), v.count("\\N")))
    # MarginV 必须按字段位取（V4+ 第 22 个字段）。原来用 `,2,(\d+)` 正则，
    # 实际抓到的是 Alignment 后面的 MarginL，等于什么也没验到。
    def _margin_v(ass):
        for line in (ass or "").splitlines():
            if line.startswith("Style: Default,"):
                return int(line.split(",")[21])
        return -1

    check("竖屏 MarginV 抬高", _margin_v(v) >= 90, str(_margin_v(v)))
    check("无画面尺寸时回落 1280x720（老行为）",
          "PlayResX: 1280" in fin.build_ass(cues, 10))
    check("ffprobe_size 存在", callable(getattr(fin, "ffprobe_size", None)))

    print("\n[5] 配置链")
    cfg = json.loads((WEBAPP / "config.json").read_text(encoding="utf-8"))
    check("config.json 有 aspect_ratio", cfg.get("aspect_ratio") == "16:9")
    ex = json.loads((WEBAPP / "config.example.json").read_text(encoding="utf-8"))
    check("config.example.json 有 aspect_ratio", ex.get("aspect_ratio") == "16:9")
    ssrc = (WEBAPP / "server.py").read_text(encoding="utf-8")
    check("_PIPELINE_CFG_KEYS 放行 aspect_ratio",
          re.search(r'_PIPELINE_CFG_KEYS = \[[^\]]*"aspect_ratio"', ssrc, re.S) is not None)
    # 入站（_h_post_run 合并请求）与持久化（_sanitize_cfg）必须是同一份白名单。
    # 这两处曾各抄一份，aspect_ratio 只进了后者 → 表单选竖屏、cfg 仍是 16:9。
    hsrc = (WEBAPP / "handlers_jobs.py").read_text(encoding="utf-8")
    check("_h_post_run 按 _PIPELINE_CFG_KEYS 合并请求",
          "for k in _PIPELINE_CFG_KEYS:" in hsrc
          and "_normalize_lane_enum(k, data[k])" in hsrc
          and "cfg[k] = _v" in hsrc)
    check("入站与持久化共用同一份枚举规范",
          hsrc.count("_normalize_lane_enum(k, data[k])") >= 2
          and '_LANE_ENUM_CFG' in ssrc)
    check("_h_post_run 不再手抄键列表",
          'for k in ["default_episodes", "default_duration"' not in hsrc)
    check("handlers_jobs 导入 _PIPELINE_CFG_KEYS",
          "\n    _PIPELINE_CFG_KEYS,\n" in hsrc)
    idx = (WEBAPP / "static" / "index.html").read_text(encoding="utf-8")
    check("新建表单有 #aspectRatio", 'id="aspectRatio"' in idx)
    check("配置页有 #cfgAspectRatio", 'id="cfgAspectRatio"' in idx)
    check("两个下拉都有 9:16 选项", idx.count('value="9:16"') >= 2)
    # 新建任务里选横屏/竖屏要一眼看懂：选项只写横/竖（列窄不截断），尺寸放提示里
    check("新建表单选项区分横屏/竖屏/方图",
          "16:9 横屏" in idx and "9:16 竖屏" in idx and "1:1 方图" in idx)
    check("选项不再塞长平台说明（列窄会截断）",
          "（B站/西瓜/内部审片）" not in idx.split('id="aspectRatio"')[1].split("</select>")[0])
    check("新建表单有 #aspectHint 即时说明", 'id="aspectHint"' in idx)
    check("画幅下拉 onchange 触发提示", 'onchange="syncAspectHint' in idx)
    core = (WEBAPP / "static" / "core.js").read_text(encoding="utf-8")
    check("core.js 提示带三种像素尺寸",
          "1280×720" in core and "720×1280" in core and "1024×1024" in core)
    check("core.js 有 syncAspectHint", "function syncAspectHint()" in core)
    check("core.js 有画幅提示表", "ASPECT_HINTS = {" in core)
    check("竖屏提示含「别在原横屏任务上改画幅重跑」",
          "别在原横屏任务上改画幅重跑" in core and "旧成片与投稿包会被覆盖" in core)
    check("DOM 就绪也补一次提示", "DOMContentLoaded', syncAspectHint" in core)
    boot = (WEBAPP / "static" / "boot.js").read_text(encoding="utf-8")
    check("回填配置后同步提示", "syncAspectHint()" in boot)
    # 画幅必须排在第一行：新建任务最先要定的是成片规格，不是集数
    check("画幅排在制作参数第一行首位",
          idx.index('id="aspectRatio"') < idx.index('id="episodes"'))
    core = (WEBAPP / "static" / "core.js").read_text(encoding="utf-8")
    check("buildConfig 发 aspect_ratio", "aspect_ratio:" in core)
    check("续跑命中才覆盖 aspect_ratio", "_touched.has('aspectRatio')" in core)
    boot = (WEBAPP / "static" / "boot.js").read_text(encoding="utf-8")
    check("表单默认值取 cfg.aspect_ratio", "cfg.aspect_ratio" in boot)
    cjs = (WEBAPP / "static" / "config.js").read_text(encoding="utf-8")
    check("配置页回填 aspect_ratio", "cfgAspectRatio" in cjs and "cfg.aspect_ratio" in cjs)
    check("配置页保存 aspect_ratio", "cfg.aspect_ratio = aspEl.value" in cjs)
    jjs = (WEBAPP / "static" / "jobs.js").read_text(encoding="utf-8")
    check("详情参数渲染画幅行", "'画幅'" in jjs)
    rp = (WEBAPP / "run_params.py").read_text(encoding="utf-8")
    check("run_params 有 ASPECT_LABELS", "ASPECT_LABELS = {" in rp)
    check("run_params 出 aspect_ratio 字段", 'add("aspect_ratio", "画幅"' in rp)

    # 真值解析：真实产物优先，标签走 ASPECT_LABELS
    import run_params
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        (d / "storyboard").mkdir(parents=True)
        (d / "storyboard" / "board.json").write_text(json.dumps({
            "source": "t", "aspectRatio": "9:16",
            "episodes": [{"ep": 1, "segments": [{"id": "E01-01", "cuts": [{"seconds": 5}]}]}],
        }, ensure_ascii=False), encoding="utf-8")
        eff = run_params.effective(str(d), {"aspect_ratio": "16:9"})
        row = next((f for f in eff["fields"] if f["key"] == "aspect_ratio"), None)
        check("详情：产物 9:16 盖过任务记录的 16:9",
              row and row["value"] == "9:16",
              json.dumps(row, ensure_ascii=False) if row else "缺字段")
        check("详情：画幅标签可读", row and "竖屏" in str(row.get("display")),
              row and row.get("display"))

    print("\n[6] 默认行为不变")
    check("未传 aspect 的旧 run 仍按 16:9 出图",
          au.size_str(au.from_board({}), "720P") == "1280x720")

    print("\n" + "=" * 62)
    if FAILS:
        print("✗ 失败 %d 项 / 共 %d 项" % (len(FAILS), len(FAILS) + len(OKS)))
        for f in FAILS:
            print("   - %s" % f)
        return 1
    print("✓ 全部通过（%d 项）" % len(OKS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
