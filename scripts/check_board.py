# -*- coding: utf-8 -*-
"""board.json ↔ 关键帧 ↔ 参考图 三方一致性检查（2026-12-19）

借 drama-skills 的 creator_markdown_check.py 思路，但不引入「多份 Markdown 即事实」：
本脚本**只读** board.json / agnes-prompt.json / 关键帧 PNG / cast.json，不改任何文件，
报错精确到段与镜，供 ⑦ 落盘后、⑨ 投产前跑一遍。

判据（B 系列，全部确定性、不调模型、零第三方依赖）：
  B1 段内 cut 时长：每个 cut 的 seconds ∈ [1, 10]，且合计 > 0
  B2 出片时长对账：|实际时长 - 规划合计| ≤ 0.6s（需 ffprobe；找不到就记 skipped，不算失败）
  B3 关键帧尺寸 == 画幅：16:9 → 1280×720，9:16 → 720×1280，短边按 720 推
  B4 出场角色覆盖：cuts[].characters 并集 → cast.json 的名字 → 必须出现在该段
     refs.images 的 `cast/<名字>/...` 路径里；该段没有任何 refs 时记 warn（可能是纯文生视频）
  B5 负向块：agnesPrompt 必须含且仅含一个「【不出现】」块，并且就在末尾
     （2026-12-19 采纳 awesome-seedance 铁律后新增，防回归）

用法：
  python scripts/check_board.py --run output/run-1797644660-711a6773
  python scripts/check_board.py --board <board.json> --frames <frames_dir> [--ffprobe <path>]
  python scripts/check_board.py --selftest
"""
import argparse
import json
import os
import re
import struct
import subprocess
import sys

NEG_MARK = "【不出现】"
# 单镜时长区间按**模型实际能力**定，不是按叙事理想定：
# 2026-12-19 实测 E01-13 规划 3s，出片 4.48s（差 1.48s）——agnes 视频最短就是 4 秒档，
# 分镜里写 1~3 秒的镜头一定是「规划时写了一部，出片时改了另一部」，必须在这一步拦掉。
CUT_SEC_MIN = 4
CUT_SEC_MAX = 10
DUR_TOLERANCE = 0.6
SHORT_SIDE = 720


# ── 基础读取 ──────────────────────────────────────────
def _png_size(path):
    """只读 PNG 头 24 字节拿宽高，不依赖 PIL。"""
    with open(path, "rb") as f:
        head = f.read(24)
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    w, h = struct.unpack(">II", head[16:24])
    return int(w), int(h)


def _expected_size(aspect, short=SHORT_SIDE):
    """按画幅与短边推目标尺寸：16:9 → 1280×720，9:16 → 720×1280。"""
    try:
        a, b = str(aspect or "16:9").split(":")
        a, b = float(a), float(b)
    except Exception:
        a, b = 16.0, 9.0
    if a >= b:
        return int(round(short * a / b)), int(short)
    return int(short), int(round(short * b / a))


def _cast_names(run_dir):
    """C03 → 角色名。缺 cast.json 时返回空表（B4 自动跳过）。"""
    p = os.path.join(run_dir, "characters", "cast.json")
    try:
        data = json.loads(open(p, encoding="utf-8").read())
    except Exception:
        return {}
    out = {}
    for c in data.get("characters") or []:
        cid, name = str(c.get("id") or ""), str(c.get("name") or "")
        if cid and name:
            out[cid] = name
    return out


def _cast_of(path):
    """从参考图路径取角色名：`cast/平安/default/x.png` → 平安。非 cast 图返回 None。"""
    p = str(path or "").replace("\\", "/")
    if p.startswith("cast/"):
        return p[5:].split("/")[0] or None
    if "/cast/" in p:
        return p.split("/cast/", 1)[1].split("/")[0] or None
    return None


def _ffprobe_duration(ffprobe, path):
    if not ffprobe or not os.path.exists(ffprobe):
        return None
    try:
        r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                            "-of", "csv=p=0", path],
                           capture_output=True, text=True, timeout=30)
        return float((r.stdout or "").strip())
    except Exception:
        return None


def _read_json(path):
    try:
        return json.loads(open(path, encoding="utf-8").read())
    except Exception:
        return None


# ── 主检查 ────────────────────────────────────────────
def check_board(board_path, frames_dir, ffprobe=None):
    """返回 issues 列表：{level, code, seg, msg}。level ∈ error/warn/skipped。"""
    issues = []

    def add(level, code, seg, msg):
        issues.append({"level": level, "code": code, "seg": seg, "msg": msg})

    board = _read_json(board_path)
    if not isinstance(board, dict):
        add("error", "B0", "-", "board.json 读不出来或不是对象：%s" % board_path)
        return issues

    run_dir = os.path.dirname(os.path.dirname(os.path.abspath(frames_dir)))
    aspect = board.get("aspectRatio") or "16:9"
    want_w, want_h = _expected_size(aspect)
    names = _cast_names(run_dir)

    for ep in board.get("episodes") or []:
        for seg in ep.get("segments") or []:
            sid = str(seg.get("id") or "")
            cuts = seg.get("cuts") or []
            if not sid:
                add("error", "B0", "-", "有 segment 缺 id")
                continue

            # B1 段内 cut 时长
            secs = []
            for i, c in enumerate(cuts, 1):
                try:
                    s = float(c.get("seconds"))
                except (TypeError, ValueError):
                    add("error", "B1", sid, "第 %d 镜 seconds 缺失或非数字" % i)
                    continue
                secs.append(s)
                if s < CUT_SEC_MIN or s > CUT_SEC_MAX:
                    add("error", "B1", sid,
                        "第 %d 镜 %.1fs 超出单镜区间 [%d, %d]" % (i, s, CUT_SEC_MIN, CUT_SEC_MAX))
            plan = sum(secs)

            # B2 出片时长对账
            mp4 = os.path.join(frames_dir, sid + ".mp4")
            if os.path.exists(mp4):
                real = _ffprobe_duration(ffprobe, mp4)
                if real is None:
                    add("skipped", "B2", sid, "找不到 ffprobe，跳过出片时长对账")
                elif plan > 0 and abs(real - plan) > DUR_TOLERANCE:
                    add("warn", "B2", sid,
                        "出片 %.2fs 与分镜合计 %.2fs 差 %.2fs（容差 %.1fs）"
                        % (real, plan, abs(real - plan), DUR_TOLERANCE))

            # B3 关键帧尺寸
            ep_dir = os.path.join(frames_dir, sid.split("-")[0] if "-" in sid else "")
            if os.path.isdir(ep_dir):
                for n in range(1, len(cuts) + 1):
                    kf = os.path.join(ep_dir, "%s-c%d.png" % (sid, n))
                    if not os.path.exists(kf):
                        continue
                    size = _png_size(kf)
                    if size is None:
                        add("error", "B3", sid, "关键帧 %s 不是可解析的 PNG" % os.path.basename(kf))
                    elif size != (want_w, want_h):
                        add("error", "B3", sid,
                            "关键帧 %s 尺寸 %d×%d ≠ 画幅 %d×%d"
                            % (os.path.basename(kf), size[0], size[1], want_w, want_h))

            # B4 出场角色覆盖
            want_ids = []
            for c in cuts:
                for cid in c.get("characters") or []:
                    if cid not in want_ids:
                        want_ids.append(cid)
            pj = _read_json(os.path.join(frames_dir, sid, "agnes-prompt.json")) or {}
            refs = pj.get("refs") or {}
            images = refs.get("images") or []
            cast_hits = sorted({n for n in (_cast_of(p) for p in images) if n})
            if want_ids and not images:
                add("warn", "B4", sid,
                    "本段有出场角色 %s 但没有任何参考图（纯文生视频，长相不可控）"
                    % "、".join(want_ids))
            elif want_ids and not cast_hits:
                add("error", "B4", sid,
                    "有 %d 张参考图但无一张来自 cast/（人物定妆没进参考图）：%s"
                    % (len(images), "、".join(want_ids)))
            else:
                miss = []
                for cid in want_ids:
                    nm = names.get(cid)
                    if not nm:
                        continue
                    if nm not in cast_hits:
                        miss.append("%s(%s)" % (nm, cid))
                if miss:
                    add("error", "B4", sid,
                        "出场角色未进参考图：%s；实际 cast 图=%s"
                        % ("、".join(miss), "、".join(cast_hits[:6])))

            # B5 负向块
            prompt = str(seg.get("agnesPrompt") or "")
            if prompt:
                cnt = prompt.count(NEG_MARK)
                if cnt == 0:
                    add("error", "B5", sid, "agnesPrompt 缺负向块（%s），可能是旧版拼装结果" % NEG_MARK)
                elif cnt > 1:
                    add("error", "B5", sid, "负向块出现 %d 次（应为 1 次）" % cnt)
                elif not prompt.rstrip().endswith("。"):
                    add("warn", "B5", sid, "负向块不在末尾（提示词结尾不是句号）")
    return issues


# ── 自测（零依赖，合成用例） ──────────────────────────
def _selftest():
    import tempfile
    tmp = tempfile.mkdtemp(prefix="checkboard-")
    frames = os.path.join(tmp, "frames")
    os.makedirs(os.path.join(frames, "E01"), exist_ok=True)
    os.makedirs(os.path.join(frames, "E01-01"), exist_ok=True)
    os.makedirs(os.path.join(tmp, "characters"), exist_ok=True)
    os.makedirs(os.path.join(tmp, "storyboard"), exist_ok=True)

    # 100×100 的假 PNG（IHDR 手写）
    def fake_png(path, w, h):
        ihdr = struct.pack(">II", w, h) + b"\x08\x02\x00\x00\x00"
        with open(path, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + b"\x00" * 4)

    json.dump({"characters": [{"id": "C01", "name": "平安"}]},
              open(os.path.join(tmp, "characters", "cast.json"), "w", encoding="utf-8"),
              ensure_ascii=False)

    good = {
        "aspectRatio": "16:9",
        "episodes": [{"ep": "E01", "segments": [{
            "id": "E01-01",
            "cuts": [{"seconds": 4, "characters": ["C01"]},
                     {"seconds": 4, "characters": ["C01"]}],
            "agnesPrompt": "画风。\n走位。\n" + NEG_MARK + "字幕、水印。",
        }]}],
    }
    json.dump(good, open(os.path.join(tmp, "storyboard", "board.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    json.dump({"refs": {"images": ["frames/E01/E01-01-c1.png",
                                   "cast/平安/default/front-full.v1.png"]}},
              open(os.path.join(frames, "E01-01", "agnes-prompt.json"), "w", encoding="utf-8"),
              ensure_ascii=False)
    fake_png(os.path.join(frames, "E01", "E01-01-c1.png"), 1280, 720)
    fake_png(os.path.join(frames, "E01", "E01-01-c2.png"), 1280, 720)

    passed, fails = 0, []

    def ck(cond, label):
        nonlocal passed
        if cond:
            passed += 1
        else:
            fails.append(label)

    iss = check_board(os.path.join(tmp, "storyboard", "board.json"), frames)
    errs = [i for i in iss if i["level"] == "error"]
    ck(errs == [], "干净样例零 error，实际：" + str([e["code"] + ":" + e["msg"][:40] for e in errs]))

    # 坏样例：第三镜 12s、关键帧尺寸错、缺负向块、角色没进参考图
    bad = json.loads(json.dumps(good))
    seg = bad["episodes"][0]["segments"][0]
    seg["cuts"].append({"seconds": 12, "characters": ["C01", "C09"]})
    seg["agnesPrompt"] = "画风。\n走位。"
    json.dump(bad, open(os.path.join(tmp, "storyboard", "board.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    fake_png(os.path.join(frames, "E01", "E01-01-c3.png"), 720, 1280)
    # 把参考图换成「只有场景图」：C01 与 C09 都没进 cast/，B4 应报出来
    json.dump({"refs": {"images": ["frames/scenes/青阳宗演武台.png"]}},
              open(os.path.join(frames, "E01-01", "agnes-prompt.json"), "w", encoding="utf-8"),
              ensure_ascii=False)
    iss2 = check_board(os.path.join(tmp, "storyboard", "board.json"), frames)
    codes = {i["code"] for i in iss2 if i["level"] == "error"}
    msgs = " | ".join(i["msg"] for i in iss2)
    ck("B1" in codes, "能抓超长镜（12s）")
    ck("B3" in codes and "720×1280" in msgs, "能抓关键帧尺寸不符画幅")
    ck("B5" in codes, "能抓缺负向块")
    ck("B4" in codes and "C09" in msgs, "能抓出场角色未进参考图")
    ck(_expected_size("16:9") == (1280, 720), "16:9 推 1280×720")
    ck(_expected_size("9:16") == (720, 1280), "9:16 推 720×1280")
    ck(_expected_size("4:5") == (720, 900), "4:5 短边（宽）取 720 → 720×900")
    ck(check_board(os.path.join(tmp, "nope.json"), frames)[0]["code"] == "B0", "坏 board 报 B0")

    print("\n检查器自测：%d 项通过，%d 项失败" % (passed, len(fails)))
    for f in fails:
        print("  FAIL " + f)
    return 0 if not fails else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", help="run 目录（output/run-xxx），自动取 storyboard/board.json 与 frames/")
    ap.add_argument("--board")
    ap.add_argument("--frames")
    ap.add_argument("--ffprobe", default=os.environ.get("SHUOHAO_FFPROBE", ""))
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--json", action="store_true", help="输出 JSON（供流水线消费）")
    a = ap.parse_args()

    if a.selftest:
        sys.exit(_selftest())

    board = a.board
    frames = a.frames
    if a.run:
        board = board or os.path.join(a.run, "storyboard", "board.json")
        frames = frames or os.path.join(a.run, "frames")
    if not board or not frames:
        ap.error("需要 --run 或 --board + --frames")

    iss = check_board(board, frames, ffprobe=a.ffprobe or None)
    if a.json:
        print(json.dumps(iss, ensure_ascii=False, indent=2))
    else:
        errs = [i for i in iss if i["level"] == "error"]
        warns = [i for i in iss if i["level"] == "warn"]
        skips = [i for i in iss if i["level"] == "skipped"]
        for i in iss:
            mark = {"error": "✗", "warn": "△", "skipped": "·"}[i["level"]]
            print("%s %s %s %s" % (mark, i["code"], i["seg"], i["msg"]))
        print("\n结果：%d error / %d warn / %d skipped" % (len(errs), len(warns), len(skips)))
    sys.exit(0 if not any(i["level"] == "error" for i in iss) else 1)


if __name__ == "__main__":
    main()
