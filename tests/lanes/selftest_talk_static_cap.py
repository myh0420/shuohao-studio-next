# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""P53 单测：复用必须限长（HUD 是每帧都在变的），以及"字节相同"这条证据线。

为什么这批要单测两件事：

1. **连复制上限**。P52 的复用把底部进度条和右上时间码冻住了——因为 64×36 灰度
   指纹看不见那点像素，最长一段连复制 121 帧（4.0s），末端一次性跳过去。
   上限这个数一旦算错（比如按秒算成帧、或者根本没传给 JS），冻住的 bug 就会回来。
2. **字节相同 vs 像素相近**。灰度指纹会说"这两帧一样"，而字节能证明"这帧是复制的"。
   把两条线放在同一份报告里，才看得见"复用冻住了什么"。这条正是 P52 判据的漏洞。

逐条钉住：
  - 连续 3 帧字节相同 → identical_bytes=2（首帧没有可比对象）、longest_identical=3
  - 默认上限 = 0.2s × fps（30fps → 6 帧）；显式 -1 = 不限
  - JS / python / talk.py / 脚注 四处接线都在，且没退回 btoa 往返
  - 脚注真能拼出"连复制上限 N 帧（撞上限 M 次）"

直接跑：python tests/lanes/selftest_talk_static_cap.py
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path    # noqa: E402  P185：talk.py 已拆成 9 个模块；P191 拆包后读碎片拼接
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

import talk_frame_stats as FS          # noqa: E402

FAILS = []
CHECKS = [0]


def check(name, cond, detail=""):
    CHECKS[0] += 1
    if cond:
        print("  ok   %s" % name)
    else:
        print("  FAIL %s  %s" % (name, detail))
        FAILS.append(name)


def _src(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


# ── ① 字节相同这条线（真造 6 帧：3 张一模一样 + 3 张各不相同）──────────────
d = Path(tempfile.mkdtemp(prefix="p53cap_"))
img_dir = d / "html"
img_dir.mkdir(parents=True)
base = Image.new("RGB", (64, 36), (10, 20, 30))
for i in range(3):
    base.save(img_dir / ("%05d.jpg" % i), quality=90)
for i in range(3, 6):
    Image.new("RGB", (64, 36), (10 + i * 20, 20, 30)).save(
        img_dir / ("%05d.jpg" % i), quality=90)
(d / "frames.json").write_text(json.dumps({"fps": 30, "frames": []}), encoding="utf-8")
rep = FS.analyze(str(d))

check("字节相同帧数 = 2（首帧没有可比对象）", rep["identical_bytes"] == 2,
      str(rep["identical_bytes"]))
check("最长连复制 = 3 帧（含段首）", rep["longest_identical"] == 3,
      str(rep["longest_identical"]))
check("最长连复制秒数 = 2/30", abs(rep["longest_identical_sec"] - 0.07) < 1e-6,
      str(rep["longest_identical_sec"]))
check("字节相同百分比 = 2/6", abs(rep["identical_pct"] - 33.3) < 0.2,
      str(rep["identical_pct"]))
check("报告里有 identical_bytes 字段", "identical_bytes" in rep)
check("报告里有 longest_identical 字段", "longest_identical" in rep)

# 全不相同的目录：字节线必须是 0，别把"像素相近"混进来
d2 = Path(tempfile.mkdtemp(prefix="p53cap2_"))
i2 = d2 / "html"
i2.mkdir(parents=True)
for i in range(4):
    Image.new("RGB", (64, 36), (i * 60, 0, 0)).save(i2 / ("%05d.jpg" % i), quality=95)
rep2 = FS.analyze(str(d2))
check("四张各不同 → 字节相同 0", rep2["identical_bytes"] == 0, str(rep2["identical_bytes"]))
check("四张各不同 → 最长连复制 0", rep2["longest_identical"] == 0,
      str(rep2["longest_identical"]))

fs_src = _src("scripts/talk_frame_stats.py")
check("帧统计里 import hashlib（不然整条线静默变 0）", "import hashlib" in fs_src)
check("帧统计打印「逐帧字节相同」", "逐帧字节相同" in fs_src)

# ── ② 连复制上限：JS 侧 ─────────────────────────────────────────────────
js = _src("scripts/scene_render_pw.js")
check("JS 读 --max-copy", 'arg("max-copy"' in js)
check("JS 有连续复制计数 copiedRun", "copiedRun" in js)
check("JS 用 copiedRun < MAX_COPY 卡上限", "copiedRun < MAX_COPY" in js)
check("JS 记录撞上限次数 capped", "capped++" in js)
check("STATIC_REUSE 行带 max_copy", "max_copy: MAX_COPY" in js)
check("STATIC_REUSE 行带 capped", "capped," in js or "capped }" in js)
check("JS 里有 HUD 注释（说明为什么要限长）", "进度条" in js)
# P53 的指纹实现：页内直比，不再把 3KB base64 传回 Node
check("指纹在页面里算（__p53step）", "__p53step" in js)
check("指纹尺寸 32×18", "THUMB_W = 32" in js and "THUMB_H = 18" in js)
check("不再用 btoa 传指纹", "btoa(" not in js)
check("不再在 Node 侧解码指纹（Buffer.from(base64)）",
      "Buffer.from(b64" not in js)
check("截图走 CDP captureScreenshot", "Page.captureScreenshot" in js)
check("CDP 开了 optimizeForSpeed", "optimizeForSpeed: true" in js)
check("CDP 关掉视口外捕获", "captureBeyondViewport: false" in js)
check("有 --shot-cdp 回退开关", 'arg("shot-cdp"' in js)
check("有 --quality 传入", 'parseInt(arg("quality"' in js)

# ── ③ 连复制上限：python 渲染器 ─────────────────────────────────────────
th = _src("scripts/talk_render_html.py")
check("render() 收 max_copy", "max_copy: int = 0" in th)
check("默认上限按 0.2s 算", "fps * 0.2" in th)
check("传 --max-copy 给 JS", '"--max-copy"' in th)
check("传 --shot-quality 给 JS", '"--shot-quality"' in th)
check("截图通道默认走 playwright（CDP 实测只差 0.3%）",
      "shot_cdp: bool = False" in th and 'ap.add_argument("--shot-cdp", default="0"' in th)
check("有不限长的显式约定（max_copy < 0）", "max_copy < 0" in th)
check("timing.json 写 max_copy", '"max_copy": reuse.get("max_copy")' in th)
check("timing.json 写 capped", '"capped": reuse.get("capped")' in th)
check("timing.json 写截图单价", '"shot_per_ms"' in th)
check("timing.json 写指纹单价", '"thumb_per_ms"' in th)
check("timing.json 写截图通道", '"shot_cdp"' in th)

# ── ④ 连复制上限：服务侧 ────────────────────────────────────────────────
tk = src_of("lanes/talk.py")
check("talk.py 有 talk_max_copy", 'talk_max_copy' in tk)
check("talk.py 传 --max-copy", '"--max-copy"' in tk)
check("talk.py 传 --shot-cdp", '"--shot-cdp"' in tk)
check("t4 账里带 max_copy", '"max_copy"' in tk)
check("t4 账里带 capped", '"capped"' in tk)
check("t4 账里带截图单价", '"shot_per_ms"' in tk)

# ── ⑤ 脚注：真拼一遍 ───────────────────────────────────────────────────
import handlers_lanes as HL            # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="p53note_"))
(TMP / "frames").mkdir(parents=True)


def _write_t4(child, mode="html", probe_ms=1614.5, cached=False):
    (TMP / "frames" / "t4.json").write_text(json.dumps(
        {"mode": mode, "probe_ms": probe_ms, "probe_cached": cached,
         "wall_ms": 12066.6, "child": child}, ensure_ascii=False), encoding="utf-8")


CHILD = {"channel": "html", "import_ms": 192.1, "work_ms": 12000.0,
         "frames": 253, "per_frame_ms": 36.2, "loop_ms": 9150, "launch_ms": 1919,
         "rendered": 90, "copied": 163, "reuse_on": True,
         "draw_ms": 426, "thumb_ms": 1778, "shot_ms": 5300,
         "thumb_per_ms": 7.03, "shot_per_ms": 58.9, "shot_cdp": False,
         "thumb_px": 576, "max_copy": 6, "capped": 22}
_write_t4(dict(CHILD))
note = HL._t4_note({"output_dir": str(TMP)})
check("脚注有三段拆账（自付导入/起浏览器/渲帧）",
      "自付导入" in note and "起浏览器" in note and "渲帧" in note, note)
check("脚注写每帧毫秒", "每帧 36ms" in note, note)
check("脚注写复制比 163/253", "复制 163/253 帧" in note, note)
check("脚注写截图单价", "截图 59ms/次" in note, note)
check("cdp=False 时脚注不点名 CDP", "CDP" not in note, note)
check("脚注写指纹单价", "指纹 7ms/帧" in note, note)
check("脚注写指纹像素数", "576 像素页内比" in note, note)
check("脚注写连复制上限与撞上限次数",
      "连复制上限 6 帧（撞上限 22 次）" in note, note)

# 不限长的那一轮：脚注必须说清"不限"，而不是装作有上限
_write_t4(dict(CHILD, max_copy=-1, capped=0))
note2 = HL._t4_note({"output_dir": str(TMP)})
check("不限长时脚注写「连复制不限长」", "连复制不限长" in note2, note2)

# 真走 CDP 的那一轮：脚注点名通道，免得以后有人以为默认就是 CDP
_write_t4(dict(CHILD, shot_cdp=True))
note5 = HL._t4_note({"output_dir": str(TMP)})
check("cdp=True 时脚注点名 CDP optimizeForSpeed",
      "CDP optimizeForSpeed" in note5, note5)

# 复用关掉：不该出现"指纹"和"连复制"两笔，免得读者以为复用还在跑
_write_t4(dict(CHILD, reuse_on=False, copied=0, rendered=253, thumb_ms=0,
               thumb_per_ms=0, max_copy=0, capped=0))
note3 = HL._t4_note({"output_dir": str(TMP)})
check("复用关掉时不写指纹单价", "指纹" not in note3, note3)
check("复用关掉时不写连复制上限", "连复制" not in note3, note3)
check("复用关掉时说清「静帧复用关掉了」", "静帧复用关掉了" in note3, note3)

# 老账（P52 之前的 t4.json 没有单价字段）：脚注不能崩，也不能编数
_write_t4({"channel": "html", "import_ms": 180.0, "work_ms": 9000.0, "frames": 253,
           "per_frame_ms": 60.0, "loop_ms": 9000, "launch_ms": 2000,
           "rendered": 253, "copied": 0, "reuse_on": False})
note4 = HL._t4_note({"output_dir": str(TMP)})
check("老账没有单价字段也不崩", "每帧 60ms" in note4, note4)
check("老账不写截图单价", "截图 " not in note4, note4)

print()
if FAILS:
    print("FAILED %d / %d" % (len(FAILS), CHECKS[0]))
    for f in FAILS:
        print("  - %s" % f)
    sys.exit(1)
print("ALL PASS (%d checks)" % CHECKS[0])
