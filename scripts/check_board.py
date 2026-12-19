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
# B6 开幕镜：本集第 1 段第 1 镜负责交代空间，用特写开场观众不知道人站在哪。
OPEN_BAD_SIZES = ("close", "close-up", "closeup", "extreme-close",
                  "extreme close", "extreme closeup", "extreme-closeup")
# B7 时长三段对照的容差：设定（用户填的单集秒数）→ 分镜规划 → 成片
TARGET_TOL = 0.15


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
def _ep_no(v):
    """集号归一："E01" / 1 / "1" 统一成 1。board 的 ep 是 "E01"，script 的是 1。"""
    m = re.search(r"\d+", str(v or ""))
    return int(m.group(0)) if m else None


def _target_seconds(run_dir):
    """每集设定时长（script.json 的 targetSeconds）。读不到返回 {}。"""
    d = _read_json(os.path.join(run_dir, "script", "script.json")) or {}
    out = {}
    for ep in d.get("episodes") or []:
        n = _ep_no(ep.get("ep"))
        try:
            sec = float(ep.get("targetSeconds") or 0)
        except (TypeError, ValueError):
            sec = 0
        if n and sec:
            out[n] = sec
    return out


def check_board(board_path, frames_dir, ffprobe=None):
    """返回 issues 列表：{level, code, seg, msg}。level ∈ error/warn/skipped。"""
    issues = []

    def add(level, code, seg, msg):
        issues.append({"level": level, "code": code, "seg": seg, "msg": msg})

    board = _read_json(board_path)
    if not isinstance(board, dict):
        add("error", "B0", "-", "board.json 读不出来或不是对象：%s" % board_path)
        return issues

    # frames 的上一级就是 run 根（output/run-xxx/frames → output/run-xxx）。
    # 早前这里多剥了一层，run_dir 落到 output/，cast.json 与 script.json 一直读不到，
    # B4 只能做「有没有 cast 图」的粗判，B7 则完全静默。
    run_dir = os.path.dirname(os.path.abspath(frames_dir))
    aspect = board.get("aspectRatio") or "16:9"
    want_w, want_h = _expected_size(aspect)
    names = _cast_names(run_dir)

    targets = _target_seconds(run_dir)
    for ep in board.get("episodes") or []:
        _segs = ep.get("segments") or []
        _first_sid = str((_segs[0] or {}).get("id") or "") if _segs else ""
        for seg in _segs:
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

            # B6 开幕镜：本集第 1 段第 1 镜不用特写（要交代空间与人物站位）
            if sid and sid == _first_sid and cuts:
                _sz = str((cuts[0] or {}).get("size") or "").strip().lower()
                if _sz in OPEN_BAD_SIZES:
                    add("warn", "B6", sid,
                        "本集第 1 镜是特写（%s）：开幕镜应先交代空间，用远景/全景/中景"
                        % (cuts[0].get("size") or _sz))

    # B7 时长三段对照：设定（script.targetSeconds）/ 分镜规划 / 已出片
    # 分列的意义：只报一个数时，分不清「导演规划短了」还是「模型出片短了」。
    for ep in board.get("episodes") or []:
        epno = _ep_no(ep.get("ep"))
        t = targets.get(epno) or 0.0
        if not epno or not t:
            continue
        plan, real = 0.0, 0.0
        for seg in ep.get("segments") or []:
            for c in seg.get("cuts") or []:
                try:
                    plan += float(c.get("seconds") or 0)
                except (TypeError, ValueError):
                    pass
            mp4 = os.path.join(frames_dir, str(seg.get("id") or "") + ".mp4")
            if os.path.exists(mp4):
                d = _ffprobe_duration(ffprobe, mp4)
                if d:
                    real += d
        tag = "E%02d" % epno
        if plan and abs(plan - t) / t > TARGET_TOL:
            add("warn", "B7", tag,
                "设定 %.0fs / 分镜规划 %.0fs（%+.0f%%，容差 ±%.0f%%）"
                % (t, plan, (plan - t) / t * 100, TARGET_TOL * 100))
        if real and abs(real - t) / t > TARGET_TOL:
            add("warn", "B7", tag,
                "设定 %.0fs / 成片 %.1fs（%+.0f%%）"
                % (t, real, (real - t) / t * 100))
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

    # B6/B7：特写开场 + 设定时长与规划偏离（这一段放最后，会改写 board/新增 script）
    os.makedirs(os.path.join(tmp, "script"), exist_ok=True)
    json.dump({"episodes": [{"ep": 1, "targetSeconds": 40}]},
              open(os.path.join(tmp, "script", "script.json"), "w", encoding="utf-8"),
              ensure_ascii=False)
    b6 = json.loads(json.dumps(good))
    b6["episodes"][0]["segments"][0]["cuts"][0]["size"] = "extreme-close"
    json.dump(b6, open(os.path.join(tmp, "storyboard", "board.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    iss3 = check_board(os.path.join(tmp, "storyboard", "board.json"), frames)
    codes3 = {i["code"] for i in iss3}
    ck("B6" in codes3, "能抓特写开场")
    ck("B7" in codes3, "能抓设定时长与规划偏离（40s 设定 vs 8s 规划）")
    ck(_ep_no("E01") == 1 and _ep_no(3) == 3, "集号归一")
    ck(_target_seconds(tmp) == {1: 40.0}, "读到设定时长")

    # 非特写开场不应误报 B6；设定与规划一致时不报 B7
    b6["episodes"][0]["segments"][0]["cuts"][0]["size"] = "full"
    json.dump(b6, open(os.path.join(tmp, "storyboard", "board.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    json.dump({"episodes": [{"ep": 1, "targetSeconds": 8}]},
              open(os.path.join(tmp, "script", "script.json"), "w", encoding="utf-8"),
              ensure_ascii=False)
    codes4 = {i["code"] for i in check_board(os.path.join(tmp, "storyboard", "board.json"), frames)}
    ck("B6" not in codes4, "全景开场不误报 B6")
    ck("B7" not in codes4, "设定与规划一致时不报 B7")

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
