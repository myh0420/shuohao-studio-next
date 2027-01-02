"""P36：原语层接线（lanes/media_bridge.py）单测。

这不是"原语能不能用"的测试（那是 P30 的 selftest_media.py），
而是**接线有没有偷偷改变判据**的测试：同一批样本，旧实现和新实现必须同一结论。

七组：
  1. 探针三态等价（好片 / 0 字节 / 假 mp4 / 截断片 / 纯音频 / 不存在）
  2. 掉回旧实现（原语不可用时 talk 仍能判）
  3. 响度量测等价（两个实现量同一条 mp3，5 个数一致）
  4. 第二名证人：好片放行、0 字节判坏、黑片判坏、缺文件判坏
  5. 证人不越权：短片长差 0.4s 只记 warn，不许推翻 _final_ok
  6. 边界：桥接层不持有任何并发对象、不碰 16 步管线
  7. 接线在位：talk.py 三处调用都在，且都有回退分支

跑法：
    PYTHONPATH=<root>\webapp;<root>\scripts <项目 python> tests\lanes\selftest_media_bridge.py
"""
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of  # noqa: E402  P185：talk.py 已拆成 9 个模块
sys.path.insert(0, str(ROOT / "webapp"))
sys.path.insert(0, str(ROOT / "scripts"))

from lanes import media_bridge as MB      # noqa: E402
from lanes import talk                     # noqa: E402

OUT = ROOT / "output" / "_tests" / "p36"
OUT.mkdir(parents=True, exist_ok=True)
SAMPLE = ROOT / "output" / "_tests" / "p33-src" / "E01_36s.mp4"
MP3 = ROOT / "output" / "_tests" / "p33-src" / "E01_tts.mp3"

_ok = 0
_bad = []
_cases = []


def check(label, cond, detail=""):
    global _ok
    if cond:
        _ok += 1
        print("  ok   %s" % label)
    else:
        _bad.append(label)
        print("  FAIL %s   %s" % (label, detail))


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error"] + list(args),
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


def main():
    t0 = time.time()
    tmp = Path(tempfile.mkdtemp(prefix="p36_"))
    try:
        ok, why = MB.available()
        check("原语层可用（否则这套接线无从谈起）", ok, why)

        # ── 1. 探针三态等价 ─────────────────────────────────────
        good = SAMPLE
        empty = tmp / "empty.mp4"
        empty.write_bytes(b"")
        fake = tmp / "fake.mp4"
        fake.write_text("这不是视频", encoding="utf-8")
        trunc = tmp / "trunc.mp4"
        trunc.write_bytes(good.read_bytes()[:120000])     # 掐掉 moov
        audio_only = tmp / "a.mp3"
        shutil.copyfile(MP3, audio_only)

        cases = [("好片", good), ("0 字节", empty), ("假的 mp4", fake),
                 ("截断片", trunc), ("纯音频", audio_only), ("不存在", tmp / "nope.mp4")]

        def legacy_probe(p):
            """把桥接层关掉再问 talk —— 这才是"旧实现"，不能自己跟自己比。"""
            _orig = MB.probe_clip
            MB.probe_clip = lambda _p: None
            try:
                return talk._probe_video(p)
            finally:
                MB.probe_clip = _orig

        for label, p in cases:
            old = legacy_probe(p)
            new = MB.probe_clip(p)
            same = (old is None and new is None) or (
                isinstance(old, dict) and isinstance(new, dict)
                and bool(old.get("broken")) == bool(new.get("broken"))
                and int(old.get("packets") or 0) == int(new.get("packets") or 0))
            check("探针三态：%s 结论一致" % label, same,
                  "legacy=%r bridge=%r" % (old, new))
            _cases.append({"case": label, "legacy": old, "bridge": new})

        # 好片的具体数字也得一样（包数/帧折算时长）
        o, n = legacy_probe(good), MB.probe_clip(good)
        check("探针数字：包数一致", o["packets"] == n["packets"], (o, n))
        check("探针数字：sec 一致（都按 30fps 折算）",
              abs(o["sec"] - n["sec"]) < 1e-6, (o["sec"], n["sec"]))
        check("探针数字：dur 一致（±0.02s）", abs(o["dur"] - n["dur"]) < 0.02, (o["dur"], n["dur"]))

        # ── 2. 掉回旧实现 ──────────────────────────────────────
        fallback = legacy_probe(good)
        check("回退：原语不可用时 talk 走旧实现，结论不变",
              fallback and fallback["packets"] == o["packets"], fallback)
        _orig_avail = MB.available
        MB.available = lambda: (False, "模拟不可用")
        try:
            check("回退：available()=False 时 probe_clip 返回 None",
                  MB.probe_clip(good) is None)
            check("回退：available()=False 时 loudnorm_measured 返回 None",
                  MB.loudnorm_measured(MP3) is None)
            check("回退：available()=False 时证人不说话", MB.cross_check(good)[0] is None)
        finally:
            MB.available = _orig_avail

        # ── 3. 响度量测等价 ────────────────────────────────────
        m = MB.loudnorm_measured(MP3)
        check("响度：量出 input_i", m is not None and "input_i" in m, m)
        if m:
            # 旧实现的解析口径：直接跑那条 ffmpeg 再抓 JSON
            r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(MP3),
                                "-af", "loudnorm=I=-14.0:TP=-1.5:LRA=11.0:print_format=json",
                                "-f", "null", "-"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=180)
            blob = r.stderr or ""
            i, j = blob.find("{"), blob.rfind("}")
            old = json.loads(blob[i:j + 1])
            check("响度：input_i 与旧实现一致（±0.2）",
                  abs(float(old["input_i"]) - float(m["input_i"])) < 0.2,
                  (old["input_i"], m["input_i"]))
            check("响度：input_tp 一致（±0.3）",
                  abs(float(old["input_tp"]) - float(m["input_tp"])) < 0.3,
                  (old["input_tp"], m["input_tp"]))
            _cases.append({"case": "loudness", "old_i": old["input_i"], "new_i": m["input_i"]})
        # 无音轨的片子量不出响度 → 必须干净地说"没有音轨"，而不是编一个数
        noaudio = tmp / "silent.mp4"
        ffmpeg("-f", "lavfi", "-i", "color=c=black:s=320x240:d=2:r=30",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", str(noaudio))
        check("响度：无音轨返回 None（不编数）", MB.loudnorm_measured(noaudio) is None)

        # ── 4. 第二名证人 ─────────────────────────────────────
        v_ok, n_ok = MB.cross_check(good, want_dur=33.766)
        check("证人：好片放行（ok/warn，不是 bad）", v_ok in ("ok", "warn"), (v_ok, n_ok))
        v0, n0 = MB.cross_check(empty)
        check("证人：0 字节判坏", v0 == "bad", (v0, n0))
        vf, _ = MB.cross_check(fake)
        check("证人：假 mp4 判坏", vf == "bad", vf)
        vn, _ = MB.cross_check(tmp / "nope.mp4")
        check("证人：文件不存在判坏", vn == "bad", vn)
        black = tmp / "black.mp4"
        ffmpeg("-f", "lavfi", "-i", "color=c=black:s=320x240:d=4:r=30",
               "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "4",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(black))
        vb, nb = MB.cross_check(black)
        check("证人：整条黑片判坏", vb == "bad" and "黑帧" in (nb or ""), (vb, nb))

        # ── 5. 证人不越权 ─────────────────────────────────────
        # 4s 的片，期望 4.4s（差 0.4s）：_final_ok 会放行（<0.5），证人只能 warn
        short = tmp / "short.mp4"
        ffmpeg("-f", "lavfi", "-i", "color=c=0x224466:s=320x240:d=4:r=30",
               "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "4",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", str(short))
        v5, n5 = MB.cross_check(short, want_dur=4.4)
        check("不越权：0.4s 差只 warn 不 bad", v5 in ("ok", "warn"), (v5, n5))
        fok, fnote = talk._final_ok(short, 4.4)
        check("不越权：_final_ok 对这条仍判通过", fok is True, (fok, fnote))
        fok2, fnote2 = talk._final_ok(short, 8.0)
        check("不越权：真缺画面时 _final_ok 仍判失败", fok2 is False, (fok2, fnote2))
        fok3, fnote3 = talk._final_ok(empty, 4.0)
        check("原判据：0 字节仍判失败", fok3 is False, (fok3, fnote3))

        # ── 6. 边界 ───────────────────────────────────────────
        src = (ROOT / "webapp" / "lanes" / "media_bridge.py").read_text(encoding="utf-8")
        check("边界：桥接层不起线程/信号量",
              "threading" not in src and "Semaphore" not in src and "ThreadPool" not in src)
        check("边界：桥接层不碰 16 步管线（无 pipeline/drama 引用）",
              "pipeline" not in src.replace("16 步短剧管线", "") and "drama" not in src)
        check("边界：不落盘写文件（只有 Path 判断，无 open/write）",
              "open(" not in src and "write_text" not in src and "write_bytes" not in src)

        # ── 7. 接线在位 ───────────────────────────────────────
        tsrc = src_of("lanes/talk.py")
        check("接线：探针处调用 probe_clip", "_mb.probe_clip(p)" in tsrc)
        check("接线：探针处保留回退（返回 None 才落到旧实现）",
              "if _via is not None:" in tsrc)
        check("接线：响度处调用 loudnorm_measured", "_mb.loudnorm_measured(" in tsrc)
        check("接线：响度处保留单遍 loudnorm 回退",
              "退回单遍" in tsrc and '"loudnorm=I=%s:TP=%s:LRA=%s"' in tsrc)
        check("接线：T5 验真处调用第二名证人", "_mb.cross_check(" in tsrc)
        check("接线：证人不改原判据（原分支一个字没动）",
              "画面只到 %.1fs（应为 %.1fs）" in tsrc)
        # P185：talk.py 拆成子包后，切分器把原 import 块原样复制进每个子模块，
        # 于是「拼接源里 `from lanes import media_bridge` 恰好出现一次」这条天然不成立
        # （不是重复接线，是同一份 import 被九个文件各带一行）。
        # 断言意图不变，换成两条等价判据：
        #   a) 子包内每个模块至多一行（防真的重复接线）；
        #   b) 全仓除 talk 子包之外没有人 import 它（防散到 handlers / 其他支路）。
        talk_pkg = ROOT / "webapp" / "lanes" / "talk"
        dup = [p.name for p in sorted(talk_pkg.glob("*.py"))
               if p.read_text(encoding="utf-8").count("from lanes import media_bridge") > 1]
        stray = []
        scan = (list((ROOT / "webapp").glob("*.py"))
                + list((ROOT / "webapp" / "lanes").glob("*.py"))
                + list((ROOT / "webapp" / "lanes").glob("*/*.py")))
        for p in scan:
            if talk_pkg in p.parents:
                continue
            if "from lanes import media_bridge" in p.read_text(encoding="utf-8", errors="replace"):
                stray.append(p.relative_to(ROOT).as_posix())
        check("接线：只在 lanes 内（talk 子包唯一 import 点）", not dup and not stray)
        if dup or stray:
            print("    重复 %s / 越界 %s" % (dup, stray))

        report = {"ok": _ok, "fail": len(_bad), "failed": _bad, "cases": _cases,
                  "sec": round(time.time() - t0, 1),
                  "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        (OUT / "selftest-bridge.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print("\n%d 项通过 / %d 项失败 · %.1fs" % (_ok, len(_bad), time.time() - t0))
        if _bad:
            print("失败项：" + "；".join(_bad))
        return 0 if not _bad else 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
