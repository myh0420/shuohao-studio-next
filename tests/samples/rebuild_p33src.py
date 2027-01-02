"""重建 output/_tests/p33-src 的共享样本 + p41 旋转夹具（P192 误删后修复）。

p33-src 是 6 条测试共用的**输入样本目录**（cut_parallel / cut_precheck / cut_reconcile /
cutlist / media_bridge / reverse_read），p41/rot 是 cut_parallel 的旋转夹具。
P192 按「7 天前」口径清理时按 mtime 把它们一并删了。

**关键约束：片长必须是 33.77 秒**。cutlist 断言 `abs(sum_dur - 33.77) < 0.05`、
cut_reconcile 断言 `near(src_dur, 33.766, 0.05)` —— 时长不对，这两条必红，
而它们要验的是剪辑单对账逻辑，不该为了样本去改断言。

做法：台词写长一点（12 个短句，40 秒左右），合成后用 ffmpeg **精确裁到 33.77 秒**，
E01_truth.txt 只写「33.77 秒内确实念完的前 10 句」—— 被裁断的那句不写进台词，
否则相似度会被自己拉低。

跑法（在项目根下）：`python tests/samples/rebuild_p33src.py`

路径全部从环境变量取，不写死本机目录：`LANES_ROOT`（缺省为本文件上溯两级）、
`FFMPEG`（缺省在 PATH 里找，找不到就报错退出）。
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(os.environ.get("LANES_ROOT") or Path(__file__).resolve().parents[2])
SRC = ROOT / "output" / "_tests" / "p33-src"
ROT = ROOT / "output" / "_tests" / "p41" / "rot"
TMP = ROOT / ".tmp" / "p192_rebuild"


def _tool(env_name, exe_name):
    """先看环境变量，再在 PATH 里找。找不到就明确报错，不猜目录。"""
    p = os.environ.get(env_name)
    if p:
        return Path(p)
    found = shutil.which(exe_name)
    if not found:
        sys.exit(f"找不到 {exe_name}：设环境变量 {env_name} 指向可执行文件，或把它放进 PATH")
    return Path(found)


FFMPEG = _tool("FFMPEG", "ffmpeg")
# 片长统一用 scripts/voice_track.py::_ffprobe_dur 读（ffprobe 路径由那个模块自己解决），
# 这里不再单独持一个 FFPROBE，免得 PATH 里有 ffmpeg 没 ffprobe 时脚本直接退出。

TARGET_SEC = 33.77
SENTENCES = [
    "二〇一六年冬天，城西那间录音棚里只留了一台老式录音机。",
    "磁带转起来的时候，电流声先响了三秒。",
    "他把音量推到最大，听见一段被剪掉的话。",
    "那句话很短，短到只够说一个名字。",
    "名字后面跟着一声很轻的呼吸。",
    "像有人在门后站着，一直等到录音结束。",
    "那天之后他把这盘磁带听了四十七遍。",
    "每一遍都在同一秒停住。",
    "老板说那盘带子本来不该留。",
    "留它的人第二天就辞了工。",
    "走之前他把带子放进抽屉最里面。",
]
TEXT = "".join(SENTENCES)
# 11 句都写进台词：rate 调到 +15% 让整段略长于 33.77 秒，再精确裁 ——
# 只截尾部不到 1 秒的余音，不会切掉整句，相似度不会因为「自己漏句」被拉低。
TRUTH = TEXT

sys.path.insert(0, str(ROOT / "scripts"))
import voice_track  # noqa: E402

SRC.mkdir(parents=True, exist_ok=True)
ROT.mkdir(parents=True, exist_ok=True)
TMP.mkdir(parents=True, exist_ok=True)

mp3 = TMP / "E01_tts_full.mp3"
if not mp3.is_file() or mp3.stat().st_size < 1000:
    dur = voice_track._synth_edge(TEXT, mp3, "zh-CN-YunxiNeural", rate="+15%")
    print("语音合成完成 %.2f 秒 → %s" % (dur, mp3))
else:
    print("语音已存在，复用 %s" % mp3)

# 音轨对齐到 TARGET_SEC：长了裁、短了补静音 —— 两条路都要，否则「时长差 0.1 秒」
# 会让 cutlist / cut_reconcile 那两条 < 0.05 的断言红，而它们验的是对账逻辑不是样本。
_full = voice_track._ffprobe_dur(str(mp3))
mp3_cut = TMP / "E01_tts_cut.mp3"
if _full > TARGET_SEC:
    subprocess.run([str(FFMPEG), "-y", "-v", "error", "-i", str(mp3),
                    "-t", "%.3f" % TARGET_SEC, "-c:a", "libmp3lame", "-b:a", "96k",
                    str(mp3_cut)], check=True, capture_output=True)
    how = "裁"
else:
    subprocess.run([str(FFMPEG), "-y", "-v", "error", "-i", str(mp3),
                    "-af", "apad", "-t", "%.3f" % TARGET_SEC,
                    "-c:a", "libmp3lame", "-b:a", "96k",
                    str(mp3_cut)], check=True, capture_output=True)
    how = "补静音"
dur_cut = voice_track._ffprobe_dur(str(mp3_cut))
print("原始 %.3f 秒 → %s到 %.3f 秒（目标 %.2f）" % (_full, how, dur_cut, TARGET_SEC))

out_mp4 = SRC / "E01_36s.mp4"
r = subprocess.run([
    str(FFMPEG), "-y", "-v", "error",
    "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30",
    "-i", str(mp3_cut),
    "-t", "%.3f" % TARGET_SEC,
    "-pix_fmt", "yuv420p", "-c:v", "libx264", "-crf", "30", "-preset", "veryfast",
    "-c:a", "aac", "-b:a", "96k",
    str(out_mp4),
], capture_output=True, text=True)
if r.returncode != 0:
    print("ffmpeg 失败：%s" % (r.stderr[-800:],))
    sys.exit(1)

import shutil
shutil.copyfile(mp3_cut, SRC / "E01_tts.mp3")
(SRC / "E01_truth.txt").write_text(TRUTH + "\n", encoding="utf-8")

# cut_parallel 的旋转夹具：**存储 1920×1080，靠 rotation=90 元数据显示成 1080×1920**。
# 这是 cut_parallel 三条断言点名的口径：
#   - probe 把存储尺寸另记一份（w_store=1920 / h_store=1080）；
#   - probe 对外报显示尺寸（rot=90 换位成 1080×1920）；
#   - 带旋转的源片强制套滤镜。
# 注意：**不能**用 transpose=1 真转像素 —— 那样存储尺寸会变成 720×1280（或 1080×1920），
# 且没有 rotation 元数据，三条断言全红。写元数据的开关是 `-display_rotation`，
# 它必须放在 `-i` 之前（作为输入选项），`-metadata:s:v:0 rotate=90` 在本机 ffmpeg 上不写 tkhd。
rot_mp4 = ROT / "rot90real.mp4"
rot_base = TMP / "rot_base.mp4"
subprocess.run([str(FFMPEG), "-y", "-v", "error",
                "-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30",
                "-t", "6", "-pix_fmt", "yuv420p",
                "-c:v", "libx264", "-crf", "30", "-preset", "veryfast",
                str(rot_base)], check=True, capture_output=True)
subprocess.run([str(FFMPEG), "-y", "-v", "error",
                "-display_rotation", "90", "-i", str(rot_base),
                "-c", "copy", str(rot_mp4)], check=True, capture_output=True)

print("片长 %.3f 秒" % voice_track._ffprobe_dur(str(out_mp4)))
for f in sorted(SRC.iterdir()) + [rot_mp4]:
    print("  %-22s %8.1f KB" % (str(f.relative_to(ROOT)), f.stat().st_size / 1024))
