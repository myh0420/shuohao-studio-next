#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""⑩ 反派落点检查：V2 / V3 的剧本版。

为什么需要它
  check_villains 读的是大纲 beats——一句话的摘要。它说「没有赢过主角的记录」，
  只能证明那句话里没写；真正决定成片的是 ② 写出来的 flow，那一层从来没人查过。
  实测同一份大纲，beats 写「灰袍老者重创平安」，② 演出来却是两个人站着说话、
  主角衣角都没破。所以两条判据必须在 flow 上重新判一次。

两个判据（确定性规则，不调模型）
  B1 中反派真的赢过（对应 V2）：至少一集、**同一场戏内**，L2 的称呼与失利词
     同时出现在 action 里。只看台词不算——「他很厉害」是形容，不是损失。
  B2 隐藏反派留过痕（对应 V3）：L4 的痕迹覆盖 ≥ min(3, 集数) 集。
     痕迹 = 本名/尾名，或「影子 / 背影」类代称且同一句带环境暗示
     （暗 / 幽 / 黑 / 远处 / 背后 / 雾）。光有「身影」两个字不算，那可能只是路人。

用法
  python scripts/check_villain_beats.py --run output/run-xxx
  python scripts/check_villain_beats.py --script <script.json> --outline <outline.json>
  python scripts/check_villain_beats.py --selftest

只出报告、不阻断：退出码恒 0（参数错误除外）。报告写 <run>/qc/villain-beats.json。
"""

import argparse
import json
import re
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

try:
    from check_villains import LOSS_WORDS, HINT_WORDS, _aliases, loss_words_for
except Exception:                                    # 单文件运行时兜底
    LOSS_WORDS = ("重创", "重挫", "重伤", "受伤", "断裂", "断了", "断骨", "废", "吐血",
                  "血", "倒地", "跪", "失手", "输了", "落在下风", "压在")
    HINT_WORDS = ("第二人", "影子", "阴影", "轮廓", "身影")
    _STOP_ALIAS = {"弟子", "长老", "掌门", "宗主", "众人", "反派", "少年", "少女"}

    def _aliases(name):
        name = str(name or "").strip()
        out = {name} if name else set()
        if len(name) >= 4:
            tail = name[-2:]
            if tail not in _STOP_ALIAS:
                out.add(tail)
        return {x for x in out if len(x) >= 2}

    def loss_words_for(genre=None, cfg=None):
        return LOSS_WORDS

AMBIENT = ("暗", "幽", "黑", "远处", "背后", "雾", "阴影", "暗处", "深夜")
L4_MIN_CLUES = 3
L2_RE = re.compile(r"^\s*(?:【|\[)\s*L\s*2\s*(?:】|\])")
L4_RE = re.compile(r"^\s*(?:【|\[)\s*L\s*4\s*(?:】|\])")


def _ep_no(ep, idx):
    try:
        return int(ep.get("ep") or idx)
    except (TypeError, ValueError):
        return idx


def _scene_action(scene):
    """一场戏里的全部 action 文本（台词另算——它不能当损失证据）。"""
    return " ".join(str(f.get("action") or "")
                    for f in (scene.get("flow") or []) if isinstance(f, dict))


def check_beats(script, outline, loss_words=None):
    """返回 [{code, level, msg}]。script 读 flow，outline 只提供「谁是 L2/L4」+ 题材。

    loss_words 不传就按大纲 params.genre 从 config 的 villain_loss 段取：
    仙侠用「吐血/断骨」，都市用「破产/被开除」，各自成立。
    """
    chars = [c for c in ((outline or {}).get("characters") or []) if isinstance(c, dict)]
    _loss = loss_words or loss_words_for(((outline or {}).get("params") or {}).get("genre"))
    l2 = [c for c in chars if L2_RE.match(str(c.get("role") or ""))]
    l4 = [c for c in chars if L4_RE.match(str(c.get("role") or ""))]
    eps = [e for e in ((script or {}).get("episodes") or []) if isinstance(e, dict)]
    iss = []
    if not eps:
        return [{"code": "B0", "level": "info", "msg": "没有剧本集，跳过反派落点检查"}]

    # ── B1 中反派真的赢过 ──
    if l2:
        alias_sets = [_aliases(c.get("name")) for c in l2]
        hit_eps = []
        for idx, ep in enumerate(eps, 1):
            found = False
            for sc in (ep.get("scenes") or []):
                if not isinstance(sc, dict):
                    continue
                act = _scene_action(sc)
                if not act:
                    continue
                for al in alias_sets:
                    if al and any(a in act for a in al) and any(w in act for w in _loss):
                        found = True
                        break
                if found:
                    break
            if found:
                hit_eps.append(_ep_no(ep, idx))
        if not hit_eps:
            iss.append({"code": "B1", "level": "warn",
                        "msg": "中反派（%s）在剧本里一次都没真正赢过：同一场戏内找不到"
                               "「它出手 + 主角实际吃亏」的 action；威胁只活在台词里"
                               % "、".join(str(c.get("name")) for c in l2)})

    # ── B2 隐藏反派留过痕 ──
    if l4:
        alias = set()
        for c in l4:
            alias |= _aliases(c.get("name"))
        need = min(L4_MIN_CLUES, len(eps)) or 1
        got = set()
        for idx, ep in enumerate(eps, 1):
            epno = _ep_no(ep, idx)
            texts = []
            for sc in (ep.get("scenes") or []):
                if not isinstance(sc, dict):
                    continue
                for f in (sc.get("flow") or []):
                    if isinstance(f, dict):
                        texts.append(str(f.get("action") or ""))
                        texts.append(str(f.get("line") or ""))
            if any(a and a in t for t in texts for a in alias):
                got.add(epno)
                continue
            if any(any(h in t for h in HINT_WORDS) and any(w in t for w in AMBIENT)
                   for t in texts):
                got.add(epno)
        if len(got) < need:
            iss.append({"code": "B2", "level": "warn",
                        "msg": "隐藏反派（%s）只在 %d 集留过痕迹（需 ≥%d 集，目前是 %s 集）："
                               "揭底时观众无法回溯，反转会显得硬凑"
                               % ("、".join(str(c.get("name")) for c in l4), len(got), need,
                                  "、".join(str(x) for x in sorted(got)) or "无")})
    if not iss:
        iss.append({"code": "B1/B2", "level": "ok",
                    "msg": "中反派赢过、隐藏反派有痕，两条都过"})
    return iss


def _load(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def _find(run_dir, *cands):
    for c in cands:
        p = Path(run_dir) / c
        if p.exists():
            return p
    return None


def main():
    ap = argparse.ArgumentParser(description="反派落点在剧本里的检查（B1/B2）")
    ap.add_argument("--run", help="run 目录（自动找 script/script.json 与 outline/outline.json）")
    ap.add_argument("--script")
    ap.add_argument("--outline")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    a = ap.parse_args()
    if a.selftest:
        return _selftest()
    if a.run:
        sp = _find(a.run, "script/script.json", "script.json")
        op = _find(a.run, "outline/outline.json", "outline.json")
    else:
        sp, op = (Path(a.script) if a.script else None,
                  Path(a.outline) if a.outline else None)
    if not sp or not sp.exists():
        print("找不到 script.json（用 --run 或 --script）")
        return 2
    script = _load(sp)
    outline = _load(op) if (op and op.exists()) else {}
    iss = check_beats(script, outline)
    if a.json:
        print(json.dumps(iss, ensure_ascii=False, indent=2))
    else:
        for i in iss:
            mark = {"ok": "✓", "info": "·", "warn": "△", "error": "✗"}.get(i["level"], "·")
            print("%s %s %s" % (mark, i["code"], i["msg"]))
        bad = len([i for i in iss if i["level"] in ("warn", "error")])
        print("\n结果：%d 条告警" % bad)
    if a.run:
        try:
            qd = Path(a.run) / "qc"
            qd.mkdir(parents=True, exist_ok=True)
            (qd / "villain-beats.json").write_text(
                json.dumps({"script": str(sp), "issues": iss}, ensure_ascii=False, indent=2),
                encoding="utf-8")
        except Exception as e:
            print("报告写入失败（不影响结果）：%s" % e)
    return 0


def _selftest():
    """两个样例：一个该过、一个该两条都报。"""
    chars = [{"id": "C01", "name": "平安", "role": "男主", "tier": "lead"},
             {"id": "C04", "name": "灰袍老者", "role": "【L2】中反派"},
             {"id": "C05", "name": "界主", "role": "【L4】隐藏反派"}]
    ok_script = {"episodes": [
        {"ep": 1, "scenes": [{"flow": [{"action": "暗处一道幽光掠过，界主的意志压下来"}]}]},
        {"ep": 2, "scenes": [{"flow": [{"action": "灰袍老者一掌拍出，平安吐血倒地"}]}]},
        {"ep": 3, "scenes": [{"flow": [{"action": "深夜走廊，一道身影一闪而过"}]}]},
        {"ep": 4, "scenes": [{"flow": [{"action": "远处传来界主的声音"}]}]},
    ]}
    bad_script = {"episodes": [
        {"ep": 1, "scenes": [{"flow": [{"action": "两人对视，气氛凝重"}]}]},
        {"ep": 2, "scenes": [{"flow": [{"action": "灰袍老者站在高台上，众人皆知他很强"}]}]},
        {"ep": 3, "scenes": [{"flow": [{"action": "路面很干净"}]}]},
        {"ep": 4, "scenes": [{"flow": [{"action": "界主只在这一集露面"}]}]},
    ]}
    fails = []
    ok = check_beats(ok_script, {"characters": chars})
    if any(i["level"] == "warn" for i in ok):
        fails.append("合格样例被误报：%s" % ok)
    bad = check_beats(bad_script, {"characters": chars})
    codes = {i["code"] for i in bad if i["level"] == "warn"}
    if "B1" not in codes:
        fails.append("未报 B1（中反派没赢）")
    if "B2" not in codes:
        fails.append("未报 B2（隐藏反派留痕不足）")
    # 只有台词、action 没描述的，不算赢
    t = {"episodes": [{"ep": 1, "scenes": [
        {"flow": [{"speaker": "C04", "line": "灰袍老者已重创你"}, {"action": "平安站着"}]}]}]}
    if not any(i["code"] == "B1" for i in check_beats(t, {"characters": chars})):
        fails.append("台词里的「重创」被当成损失证据")
    # 现代题材：商战的「破产 / 被开除」也是实质损失，不能只认吐血断骨
    modern_script = {"episodes": [
        {"ep": 1, "scenes": [{"flow": [{"action": "暗处一道幽光掠过，老K的意志压下来"}]}]},
        {"ep": 2, "scenes": [{"flow": [{"action": "裴正签下最后一份文件，陆沉公司破产、"
                                                "被董事会当场开除，老K的影子在门口停了一秒"}]}]},
        {"ep": 3, "scenes": [{"flow": [{"action": "深夜走廊，老K的身影一闪而过"}]}]},
    ]}
    modern_chars = [{"id": "C01", "name": "陆沉", "role": "主角"},
                    {"id": "C04", "name": "裴正", "role": "【L2】竞对董事长"},
                    {"id": "C05", "name": "老K", "role": "【L4】幕后"}]
    if any(i["code"] == "B1" for i in check_beats(modern_script, {"characters": modern_chars})):
        fails.append("现代题材「破产/开除」被判成中反派没赢过")
    if fails:
        print("反派落点自测：%d 项失败" % len(fails))
        for f in fails:
            print("  ✗ " + f)
        return 1
    print("反派落点自测：%d 项通过，0 项失败" % 4)
    return 0


if __name__ == "__main__":
    sys.exit(main())
