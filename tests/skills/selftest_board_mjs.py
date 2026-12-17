#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分镜硬校验 + 看板自测（board.mjs，2026-12-17）

借鉴 omniailab-canvas-director 的四类结构性校验：
  ① 重复镜号 ② 缺失引用 ③ 时长合计 ④ 前后镜出入点
这里用最小夹具逐类击穿，并验证「干净分镜必须全过」——防止把告警写成硬错，
导致正常分镜也过不去。

覆盖：
  A. 干净分镜：四类全过，退出码 0；
  B. 段号重复 → dup-shot；
  C. cast 里没有的角色 → missing-ref；
  D. 段声明秒数与分镜合计不符 → duration；
  E. 镜头显式入点与累计不符 / 切跨场 → in-out；
  F. render 产出单文件 HTML（内嵌 DATA、无 __DATA__ 占位、含首帧/运动文案）。

纯本地、零网络、临时目录，不碰任何 run 产物。
"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT  # noqa: E402

BOARD_MJS = ROOT / "skills" / "novel-storyboard" / "scripts" / "board.mjs"
PASS = 0
FAIL = 0


def check(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
    else:
        FAIL += 1
        print("FAIL:", label)


CAST = {"characters": [{"id": "C01", "name": "甲"}, {"id": "C02", "name": "乙"}]}
ART = {"scenes": [{"id": "S01", "name": "演武台"}, {"id": "S02", "name": "后山"}], "props": []}
SCRIPT = {"params": {"tolerance": 0.15}, "episodes": [{"ep": 1, "targetSeconds": 10, "scenes": []}]}


def cut(sec=5, chars=None, scene="S01", **kw):
    d = {"seconds": sec, "sceneId": scene, "size": "wide", "camera": "Static Shot",
         "characters": chars or ["C01"], "props": [], "frame": "全景，演武台",
         "shot": "一名男子站在台前", "beats": [1, 1]}
    d.update(kw)
    return d


def board(segments):
    return {"source": "自测", "aspectRatio": "16:9", "episodes": [{"ep": 1, "segments": segments}]}


def seg(sid="E01-01", cuts=None, **kw):
    d = {"id": sid, "sceneIndex": 1, "blocking": "甲居左、乙居右",
         "soundscape": "风声", "music": "无",
         "cuts": cuts if cuts is not None else [cut(), cut(chars=["C02"])]}
    d.update(kw)
    return d


def run_case(tmp, name, data, args=()):
    p = Path(tmp) / f"{name}.json"
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    r = subprocess.run(
        ["node", str(BOARD_MJS), "check", str(p), "--json", *args],
        capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT))
    try:
        payload = json.loads(r.stdout)
    except Exception:
        payload = {"errors": [{"code": "parse", "detail": r.stdout + r.stderr}], "stats": {}}
    return r.returncode, payload


def codes(payload):
    return {e.get("code") for e in payload.get("errors") or []}


def main():
    check(BOARD_MJS.exists(), "board.mjs 存在")
    if not BOARD_MJS.exists():
        print(f"\n{PASS} 通过 / {FAIL} 失败")
        return 1

    with tempfile.TemporaryDirectory() as tmp:
        cast = Path(tmp) / "cast.json"
        art = Path(tmp) / "art.json"
        script = Path(tmp) / "script.json"
        cast.write_text(json.dumps(CAST, ensure_ascii=False), encoding="utf-8")
        art.write_text(json.dumps(ART, ensure_ascii=False), encoding="utf-8")
        script.write_text(json.dumps(SCRIPT, ensure_ascii=False), encoding="utf-8")
        common = ("--cast", str(cast), "--art", str(art), "--script", str(script))

        # A. 干净分镜
        rc, payload = run_case(tmp, "clean", board([seg()]), common)
        check(rc == 0 and not payload["errors"], "干净分镜四类全过（退出码 0）")
        check(payload.get("stats", {}).get("cuts") == 2, "统计镜数正确")

        # B. 段号重复
        rc, payload = run_case(tmp, "dup", board([seg("E01-01"), seg("E01-01")]), common)
        check(rc == 1 and "dup-shot" in codes(payload), "段号重复被 dup-shot 拦下")

        # B2. 显式镜号重复
        rc, payload = run_case(
            tmp, "dupno",
            board([seg("E01-01", [cut(shotNo=1), cut(chars=["C02"], shotNo=1)])]), common)
        check(rc == 1 and "dup-shot" in codes(payload), "显式镜号重复被 dup-shot 拦下")

        # C. 缺角色引用
        rc, payload = run_case(tmp, "missing", board([seg("E01-01", [cut(chars=["C09"])])]), common)
        check(rc == 1 and "missing-ref" in codes(payload), "cast 里没有的角色被 missing-ref 拦下")

        # D. 时长合计不符
        rc, payload = run_case(tmp, "duration", board([seg("E01-01", seconds=12)]), common)
        check(rc == 1 and "duration" in codes(payload), "段秒数与分镜合计不符被 duration 拦下")

        # E. 显式入点错 / 跨场
        rc, payload = run_case(
            tmp, "inout",
            board([seg("E01-01", [{**cut(), "in": 1}, cut(chars=["C02"], scene="S02")])]), common)
        check(rc == 1 and "in-out" in codes(payload), "入点不符 + 跨场被 in-out 拦下")

        # G. 表演/情绪层：只写标签 / 无身体细节 → acting-emotion
        rc, payload = run_case(
            tmp, "acting_label",
            board([seg("E01-01", [cut(acting="愤怒")])]), common)
        check(rc == 1 and "acting-emotion" in codes(payload), "只写情绪标签被 acting-emotion 拦下")

        # H. 表演层带角色真名 → acting-emotion
        rc, payload = run_case(
            tmp, "acting_name",
            board([seg("E01-01", [cut(acting="甲的手指收紧，甲肩背绷住")])]), common)
        check(rc == 1 and "acting-emotion" in codes(payload), "表演层出现角色名被 acting-emotion 拦下")

        # I. 合规的表演/情绪层：通过，且不再告警
        _ok = {"acting": "喉结动了一下，视线先落在对方手上再抬起",
               "emotion": "被当众点破，想稳住表情"}
        rc, payload = run_case(
            tmp, "acting_ok",
            board([seg("E01-01", [cut(**_ok), cut(chars=["C02"], **_ok)])]), common)
        check(rc == 0 and not payload["errors"], "可观察的表演 + 情绪因果通过")
        check(not payload.get("warns"), "填了表演层就不再提示缺层")

        # F. 看板渲染：单文件、内嵌数据、占位符已替换
        html = Path(tmp) / "board.html"
        src = Path(tmp) / "clean.json"
        r = subprocess.run(
            ["node", str(BOARD_MJS), "render", str(src), str(html), *common],
            capture_output=True, text=True, encoding="utf-8", cwd=str(ROOT))
        text = html.read_text(encoding="utf-8") if html.exists() else ""
        check(r.returncode == 0 and html.exists(), "render 产出 board.html")
        check("__DATA__" not in text and "const DATA=" in text, "数据已内嵌、无占位符")
        check("首帧提示词" in text and "运动提示词" in text, "看板含首帧/运动两栏")
        check("<script src=" not in text and "<link" not in text, "单文件离线（无外链脚本/样式）")

    print(f"\n{PASS} 通过 / {FAIL} 失败")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
