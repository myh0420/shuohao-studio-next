#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P184 从 codev.py 拆出的应用补丁：changed items / 字段比对 / v00 目标 / 编辑日志

拆出原因：codev.py 到 3457 行、68 个函数，改一处要翻半本书；C6 一个函数就 561 行。
按函数级依赖图（0 个强连通分量）切成 core / gate / edit / render / prev / cost / steps
七块，本文件是 edit 块。函数体与原文件逐字一致，只是搬了位置。

依赖 core、gate。对外统一由 codev.py 门面 re-export，`from lanes.codev import xxx` 一行不用改。
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import codev_plan
import codev_render
import publish
from pipeline import Step

from .core import (  # noqa: F401  P184 拆分后按依赖图引用
    _gate_log,
)
from .gate import (  # noqa: F401  P184 拆分后按依赖图引用
    _nosplit_block,
)

def _log_migrations(out, mig):
    """把这次迁移记进独立账（P101）。

    C1 的步骤文本每轮都会被下一轮的文本覆盖，问"这张表历史上被改过几次、具体改了什么"
    就永远只有一个答案。独立账跨轮累积，只留最近 40 次——迁移是异常路径，攒到几十次
    说明表本身该重写了。
    """
    try:
        out = Path(out)
        mp = out / "migrations.json"
        try:
            mj = json.loads(mp.read_text(encoding="utf-8")) or {}
        except Exception:
            mj = {}
        items = list(mj.get("items") or [])
        try:
            rnd = int((json.loads((out / "gate.json").read_text(encoding="utf-8"))
                       or {}).get("round") or 0)
        except Exception:
            rnd = 0
        items.append({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "round": rnd,
                      "n": len(mig), "notes": list(mig)[:12]})
        publish.atomic_write_json(mp, {"v": 1, "items": items[-40:]})
        # P102：迁移这件事也要进门的账。两份账各记一份，等于同一件事有两个出处，
        # 导出的那一份永远少一条——P98 的白名单漏键就是这么来的。
        try:
            _gate_log(out, "migrate", n=len(mig), notes=list(mig)[:4],
                      why="dur/text/v", note="源表越界值写回")
        except Exception:
            pass
        return items[-40:]
    except Exception:
        return []


# ── 就地改一镜（P94）────────────────────────────────────────────────────
def _same_field(a, b):
    """页面把"这一镜现在是什么"原样提回来，不能算改。

    前端那张改表每个格子都填着现值，点"改这一镜"会把关键文字和时长一起提上来；
    不先滤掉没变的，页面上就会出现"改好了（dur、title）"——其实只改了 title，
    重采范围也会被 dur 这个假改动带着走。数字按容差比（"4.8" 与 4.8 是同一件事）。
    """
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) < 1e-6
    if isinstance(a, str) and isinstance(b, (int, float)):
        try:
            return abs(float(a) - float(b)) < 1e-6
        except (TypeError, ValueError):
            return False
    if isinstance(a, (int, float)) and isinstance(b, str):
        return _same_field(b, a)
    if isinstance(a, (list, dict)) or isinstance(b, (list, dict)):
        return a == b
    return str(a if a is not None else "") == str(b if b is not None else "")


def _item_same(x, y):
    """两根柱算不算同一根（P106）：标签一样、值一样，就算没动。

    值的写法不统一（0.42 / "0.42" / "42%"），所以数字按容差比，其余按字面比。
    """
    if not isinstance(x, dict) or not isinstance(y, dict):
        return x == y

    def _v(d):
        for k in ("v", "value", "pct"):
            v = d.get(k)
            if v is not None and v != "":
                try:
                    s = str(v).rstrip("%").strip()
                    return ("n", float(s))
                except (TypeError, ValueError):
                    return ("s", str(v))
        return ("n", 0.0)

    def _lab(d):
        for k in ("k", "label", "name", "text"):
            if d.get(k) not in (None, ""):
                return str(d.get(k))
        return ""

    if _lab(x) != _lab(y):
        return False
    a, b = _v(x), _v(y)
    if a[0] == "n" and b[0] == "n":
        return abs(a[1] - b[1]) < 1e-6
    return a == b


def _changed_items(old_shot, new_shot):
    """这一改动的是第几根柱（P106，1 起）。

    为什么记这个：字段一级只能回答"在调 items"，落到柱号才能回答
    "22 次里 18 次都在磨第 3 根"——那说明那一镜的取景没定，不是数值手抖。
    柱数变了（多加/少一根）时，多出来或少掉的位置也算"动了"。
    """
    a = (old_shot or {}).get("items") or []
    b = (new_shot or {}).get("items") or []
    out = []
    for i in range(max(len(a), len(b))):
        x = a[i] if i < len(a) else None
        y = b[i] if i < len(b) else None
        if x is None or y is None:
            if not (x is None and y is None):
                out.append(i + 1)
            continue
        if not _item_same(x, y):
            out.append(i + 1)
    return out


def _item_val(d):
    """一根柱的值（P107）：数字优先，取不到就原样留着字面。

    `_item_same` 里那段是"比",这里是"报"——账上要写 0.42 → 0.44，
    所以能转数字就转，转不了就把原字面写进账，不编一个 0。
    """
    if not isinstance(d, dict):
        return None
    for k in ("v", "value", "pct"):
        v = d.get(k)
        if v is None or v == "":
            continue
        try:
            return round(float(str(v).rstrip("%").strip()), 3)
        except (TypeError, ValueError):
            return str(v)
    return None


def _item_label(d):
    if not isinstance(d, dict):
        return ""
    for k in ("k", "label", "name", "text"):
        if d.get(k) not in (None, ""):
            return str(d.get(k))[:12]
    return ""


def _item_deltas(old_shot, new_shot):
    """这一改把第几根柱从多少改到了多少（P107）。

    P106 只记"动了第 3 根"，事后想知道"那根试过哪些值"还得翻 `edit_src.json`。
    账里带上改前改后，一条时间线就能读出"这根柱一路 0.42 → 0.44 → 0.51"。
    多一根/少一根时缺的那侧写 None，页面上显示成「—」。
    """
    a = (old_shot or {}).get("items") or []
    b = (new_shot or {}).get("items") or []
    out = []
    for i in range(max(len(a), len(b))):
        x = a[i] if i < len(a) else None
        y = b[i] if i < len(b) else None
        if x is None and y is None:
            continue
        if x is not None and y is not None and _item_same(x, y):
            continue
        out.append({"i": i + 1,
                    "k": _item_label(y if y is not None else x),
                    "from": _item_val(x),
                    "to": _item_val(y)})
    return out


def _v00_targets(edit):
    """这条表里"要比的"帧号：每镜按抽点计划取的几个点（P108）。

    跟渲染判定用的是同一套取法（`codev_render.probe_plan` + `_pick`），
    否则会出现"存了 v00 的那一帧"和"门上说判不了的那一帧"不是同一帧。
    """
    out = []
    try:
        plan = codev_render.probe_plan(edit)
    except Exception:
        return out
    for i, r in enumerate(plan or []):
        if not isinstance(r, dict):
            continue
        try:
            f0 = int(r.get("f0") or 0)
            f1 = int(r.get("f1") or 0)
            want = int(r.get("want") or 0)
            # 直接用计划算好的步长——`_pick` 返回的 (步长, 点数) 不是帧号，
            # `count` 又是"补过末帧之后的点数"，拿它当 want 重算步长会得到另一批帧
            # （90 帧 / 4 点 → 步长 22 → 0,22,44,…，全是新帧，v00 就存错了地方）。
            step = int(r.get("step") or 0)
        except (TypeError, ValueError):
            continue
        if want <= 0 or f1 <= f0 or step < 1:
            continue
        idxs = list(range(f0, max(f0 + 1, f1), step))
        if want > 1 and (f1 - 1) >= f0:
            idxs.append(f1 - 1)
        for x in sorted(set(idxs)):
            try:
                out.append((i + 1, int(x)))
            except (TypeError, ValueError):
                continue
    return out


def _frames_ext(out_dir, default="jpg"):
    """这段帧的实际扩展名（P108）。`edit.json` 里没有 ext 这个键，
    照它猜会把 .png 的帧当 .jpg 去找，v00 一个都存不下来。
    """
    try:
        d = json.loads((Path(out_dir) / "frames" / "frames.json").read_text(encoding="utf-8"))
        return str((d or {}).get("ext") or default)
    except Exception:
        return default


def _save_v00(out_dir, edit, ext="jpg"):
    """给每个比点帧存一份"原始版"v00（P108）。

    为什么要有 v00：`sample_prev` 里原来的 v01/v02 只存**被改表重采的那一帧**，
    而历史判不了的点多数是别的帧，于是「当时 vs 现在」永远缺左边那张。
    v00 的意思是"这一帧第一次渲出来长什么样"：只在第一次存，之后任何改表都不覆盖。
    存的位置和 vNN 同一目录、同一命名规则（`<镜>_p<帧>_v00.jpg`），
    `_cover_compare` 取最早一份当"当时"，正好取到它。
    """
    out = Path(out_dir)
    frames = out / "frames"
    prev = frames / "sample_prev"
    if not frames.is_dir():
        return 0
    n = 0
    for shot_no, idx in _v00_targets(edit):
        src = frames / ("%05d.%s" % (idx, ext))
        if not src.is_file():
            continue
        try:
            prev.mkdir(parents=True, exist_ok=True)
        except Exception:
            return n
        dst = prev / ("%05d_p%05d_v00.jpg" % (shot_no, idx))
        if dst.is_file():
            continue
        try:
            dst.write_bytes(src.read_bytes())
            n += 1
        except Exception:
            continue
    return n


def _log_edit(out_dir, entry, keep=50):
    """P128：改动日志（`edit_log.json`）。改了哪一镜、哪个字段、旧的是什么、什么时候。

    为什么要单立这份账：`edit.json` 只有 mtime，它能回答"改过没有"，回答不了
    "改了哪一镜的哪个字"。而后者才是重渲前要确认的（改了第 5 镜就不必重渲前 4 镜），
    以及隔几天回看"这条片子为什么少了一个数字"时唯一能查的东西。
    只留最近 `keep` 条：这是"最近的改动"，不是全量审计。
    """
    p = Path(out_dir) / "edit_log.json"
    rows = []
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        rows = list(d.get("items") or [])
    except Exception:
        rows = []
    rows.append(entry)
    rows = rows[-max(1, int(keep)):]
    try:
        publish.atomic_write_json(p, {"v": 1, "items": rows})
    except Exception:
        try:
            p.write_text(json.dumps({"v": 1, "items": rows}, ensure_ascii=False),
                         encoding="utf-8")
        except Exception:
            return []
    return rows


def read_edit_log(out_dir, limit=20):
    """读最近几条改动（详情页回溯用）。读不到回空表，不抛。"""
    try:
        d = json.loads((Path(out_dir) / "edit_log.json").read_text(encoding="utf-8"))
        items = list(d.get("items") or [])
        return items[-max(1, int(limit)):][::-1]
    except Exception:
        return []


def apply_patch(out_dir, jid, shot_no, fields, by="api", cfg=None):
    """门还停着的时候，改源表里的一镜，然后只重采"受影响的那几镜"。

    什么叫受影响：镜头在时间轴上首尾相接，改了第 3 镜的时长，第 4 镜往后的
    `t0/t1` 全都会移；而第 1、2 镜的绝对时间没动，它们那一帧就是同一帧。
    所以规则只有一条——**改动位之前的镜复用，改动位及之后的镜重采**。

    为什么改的是 `edit_src.json` 而不是 `edit.json`：后者是算出来的（t0/t1、
    帧数、points 归一化都在里面），改它等于手工拼时间轴，校验器就被绕过去了。
    """
    out = Path(out_dir)
    src_p = out / "edit_src.json"
    old_p = out / "edit.json"
    if not old_p.is_file():
        return {"ok": False, "problems": ["缺 edit.json（C1 没跑成），没有可改的表"]}
    if not src_p.is_file():
        return {"ok": False, "problems": ["缺 edit_src.json（源表没落盘），不改动"]}
    old = json.loads(old_p.read_text(encoding="utf-8"))
    try:
        doc = json.loads(src_p.read_text(encoding="utf-8"))
    except Exception as e:
        return {"ok": False, "problems": ["源表不是合法 JSON（%s）" % str(e)[:80]]}
    # 先把"原样提回来"的字段滤掉：只留真的变了的，重采范围才不会被假改动带着走。
    try:
        n = int(shot_no)
    except (TypeError, ValueError):
        return {"ok": False, "problems": ["shot 要写镜号（从 1 开始）"]}
    shots_now = list(doc.get("shots") or [])
    cur = shots_now[n - 1] if 1 <= n <= len(shots_now) else None
    fields = dict(fields or {})
    if isinstance(cur, dict):
        fields = {k: v for k, v in fields.items() if not _same_field(cur.get(k), v)}
    if not fields:
        # 一个字都没改：不重采、不重拼、不动门。回一句实话比假装改了一下好。
        try:
            total_sec = old.get("total_sec")
            frames = old.get("frames")
        except Exception:
            total_sec, frames = None, None
        return {"ok": True, "noop": True, "problems": [], "applied": {},
                "shot": n, "resampled": [], "reused": len(shots_now), "ms": 0,
                "total_sec": total_sec, "frames": frames}
    doc2, applied, problems = codev_plan.patch_source(doc, shot_no, fields)
    if doc2 is None:
        return {"ok": False, "problems": problems}
    # 重建用旧表自己的画幅/帧率/风格/试片长度：改一个字不该顺手把整条片子的
    # 画幅换掉。试片长度按"已经截出来的那条有多长"给，重截一次结果一样。
    try:
        pv = float(old.get("preview_sec") or 0)
    except (TypeError, ValueError):
        pv = 0.0
    try:
        edit = codev_plan.build(json.dumps(doc2, ensure_ascii=False),
                                ar=old.get("ar") or "9:16", fps=old.get("fps") or 30,
                                style=old.get("style"), preview=pv,
                                hud_h=old.get("hud_h_mode"),
                                # P123：改表重建必须继承倍率，否则 4K 片改一个字
                                # 会掉回 1080 基座——帧尺寸与已渲帧不一致，重渲必花屏。
                                scale=old.get("scale") or 1)
    except codev_plan.EditError as e:
        # 改完不成立：把校验器的话原样带回去，一个字都不改口径
        return {"ok": False, "problems": list(e.problems)}
    edit["estimate"] = codev_plan.estimate(edit)
    # P117：改表重建同样要带上这一片的"不收"名单，否则改一个字之后补词又回来了。
    _blk = _nosplit_block(out)
    if _blk:
        edit["nosplit_block"] = _blk
    publish.atomic_write_json(src_p, doc2)
    publish.atomic_write_json(old_p, edit)
    # P128：改动落账（改了哪一镜、哪个字段、旧→新）。写在重建成功之后、重采之前，
    # 这样即使后面重采失败，账上也留住"人到底改了什么"。
    try:
        _log_edit(out, {
            "at": time.strftime("%Y-%m-%d %H:%M:%S"), "by": by or "api",
            "shot": n, "patch": len(patches) + 1,
            "fields": {k: {"old": (cur.get(k) if isinstance(cur, dict) else None),
                           "new": v} for k, v in (applied or {}).items()},
            "total_sec": edit.get("total_sec"), "frames": edit.get("frames"),
        })
    except Exception:
        pass
    try:
        codev_render.build_html(edit, out)      # 场景页面跟着新表走，别留一张旧脸
    except Exception:
        pass
    # 门还停着 = 整段一帧都没渲、也没有成片：所以这里不存在"旧产物冒充新片"
    # 的问题，改动只影响采样表。改动位之前复用，改动位及之后重采。
    only = list(range(n - 1, len(edit.get("shots") or [])))
    sample_dir = out / "frames" / "sample"
    # P96：改这一镜会连带动几镜，要能当场说出来——"越靠前越贵"这件事，
    # 不写出来人只能靠猜，而猜错的代价是几十秒重采。
    imp = codev_plan.impact(edit, n)
    try:
        prev = json.loads((out / "contact.sample.json").read_text(encoding="utf-8"))
    except Exception:
        prev = {}
    patches = list(prev.get("patches") or [])
    patch_no = len(patches) + 1
    # P95：重采之前先把"改之前那一帧"另存一份。重采常常就落在同一个帧号上，
    # 覆盖完再想并排，得到的就是两张一模一样的图——那样的"对比"比没有更误导。
    # P96：这份另存的帧按"第几次改"编号（v01、v02…），这样"第一版 / 上一版 / 现在"
    # 才有三版可比；只留一份的话，改到第三版就只剩"上一版"了。
    old_shots = list(old.get("shots") or [])
    prev_copy = None
    prev_idx = None
    if 1 <= n <= len(old_shots):
        try:
            prev_idx = codev_plan.pick_index(old_shots[n - 1], old.get("fps") or 30)
        except Exception:
            prev_idx = None
    if prev_idx is not None:
        src_frame = sample_dir / ("%05d.jpg" % prev_idx)
        if src_frame.is_file():
            prev_dir = out / "frames" / "sample_prev"
            prev_dir.mkdir(parents=True, exist_ok=True)
            prev_copy = prev_dir / ("%05d_p%05d_v%02d.jpg" % (n, prev_idx, patch_no))
            try:
                shutil.copyfile(src_frame, prev_copy)
            except Exception:
                prev_copy = None
    # P108：顺手给**每个比点帧**补一份 v00。此刻 `frames/` 里还是改表前那一版，
    # 复制下来的就是真正的"当时"——晚了就被下面的重采覆盖掉了。
    try:
        _v00_n = _save_v00(out, old, _frames_ext(out))
    except Exception:
        _v00_n = 0
    t0 = time.time()
    try:
        # 必须 keep=True：逐帧器默认清空输出目录，不清就会把"没重采的那几镜"删掉，
        # 门上的表立刻出现"缺帧"——P94 真机第一次就撞上了（第 1、2 格凭空消失）。
        rinfo = codev_render.sample(edit, sample_dir, only=only, keep=True)
    except Exception as e:
        return {"ok": False, "problems": ["改表成功但重采失败（%s）" % str(e)[:160]],
                "applied": applied, "edit": edit}
    try:
        import codev_contact
        info = codev_contact.build(edit, sample_dir, out / "contact.sample.jpg")
    except Exception as e:
        return {"ok": False, "problems": ["改表成功但拼表失败（%s）" % str(e)[:160]],
                "applied": applied, "edit": edit}
    ms = int((time.time() - t0) * 1000)
    # 采样账与改动账都要留下：`sample_ms` 是"这一次重采花了多久"，
    # `sample_total_ms` 是"这条任务在门上累计花了多久"，`patches` 是改过的每一处。
    info["sample"] = rinfo
    info["sample_ms"] = ms
    # P106：改表可能改镜长/镜数，抽点计划要跟着重算——沿用上一版的计划就是
    # 拿旧镜长算出来的点数，去说"这一版抽几个点"。cfg 由接口层传进来，
    # 不传就按默认 40/2（与 C4 的默认值同一口径）。
    try:
        _pg = cfg or {}
        codev_render.set_probe_max(int(_pg.get("codev_probe_max") or 40))
        codev_render.set_probe_floor(int(_pg.get("codev_probe_floor") or 2))
    except Exception:
        pass
    try:
        info["probe_plan"] = codev_render.probe_plan(edit)
        info["probe_cap"] = codev_render.probe_cap(edit)
    except Exception as _pe:
        info["probe_plan"] = []
        info["probe_cap"] = {"error": str(_pe)[:120]}
    # P96：改表重拼的是采样表，不是"实测停留"这件事。把上次的实测结论带过来，
    # 否则第一次改表之后，"取帧位置有没有真的在动画走完处"的证据就没了。
    if prev.get("settle") is not None:
        info["settle"] = prev.get("settle")
    # P98：改表会把整张 json 重拼一遍，上一轮采样表留的档名（round/archive）得跟着带过来，
    # 否则门一改表，"和上一轮的采样表比一比"就断了——而那正是改完最想比的时候。
    for _k in ("round", "archive"):
        if prev.get(_k) not in (None, ""):
            info[_k] = prev.get(_k)
    info["sample_total_ms"] = int(prev.get("sample_total_ms")
                                  or prev.get("sample_ms") or 0) + ms
    est = edit.get("estimate") or codev_plan.estimate(edit)
    cost = {"sample_ms": info["sample_total_ms"],
            "est_full_sec": int(est.get("est_sec") or 0),
            "frames": int(edit.get("frames") or 0),
            "pct": (round(100.0 * info["sample_total_ms"] / 1000.0 / float(est["est_sec"]), 1)
                    if est.get("est_sec") else None)}
    # P95：改到第三、第四次，采样花掉的时间可能已经超过"整段预估"的四成。
    # 到这个数还不说，人就会一直改下去——而那时候"再改一镜"已经不省钱了。
    # 只提示，不替人按：有些片子就是要一镜一镜抠，那是他的判断。
    hint = ""
    if cost["pct"] is not None and cost["pct"] >= 40:
        cost["warn"] = True
        hint = ("采样已累计 %.1f 秒，占整段预估 %s%%（过了 40%%）：再改就不划算了，"
                "建议直接点确认让它烧整段" % (cost["sample_ms"] / 1000.0, cost["pct"]))
    info["cost"] = cost
    # P95：改完当场跟左右镜比一遍主文字。重复只提示、不拒改——排比是人的判断，
    # 工具只负责在点头之前把"这两镜画出来会像同一句"说出来。
    # P96：比对范围从"隔一镜"扩到"隔两镜"，并分两级：相邻的写"会像卡带"，
    # 隔一镜的写"有点像"。不分级的话，两类提示混在一起，人就开始无视它。
    try:
        # P97：窗口不再固定 2，而是"这一镜前面到底有几镜"决定——
        # 改第 1 镜没有"前面"可重，改第 3 镜最多比到第 1 镜。窗口开大了会报
        # 一堆"隔三镜同句"的噪音，开小了会漏掉真正像卡带的那一对。
        d_win = max(1, min(2, n - 1))
        dupes = codev_plan.text_dupes(edit, n, window=d_win)
    except Exception:
        dupes = []
    # P95：并排一张"改之前 / 改之后"。改完的采样表里只有"改之后"，
    # 人要在脑子里记住上一版才能判断这一改是变好还是变坏——这张图替人记住。
    # P96：改到第二次之后，人真正想比的是"最早那一版、上一版、现在"，出三格。
    cmp_info = None
    try:
        import codev_contact
        new_idx = codev_plan.pick_index((edit.get("shots") or [])[n - 1],
                                        edit.get("fps") or 30)
        new_frame = sample_dir / ("%05d.jpg" % new_idx)
        guarded = sorted(prev_dir.glob("%05d_p*_v*.jpg" % n)) if prev_dir.is_dir() else []
        items = []
        if guarded and guarded[0] != prev_copy:
            items.append(("第 1 版", guarded[0]))
        if prev_copy is not None:
            items.append(("上一版" if items else "改之前", prev_copy))
        items.append(("现在" if len(items) >= 1 and items[0][0] == "第 1 版" else "改之后",
                      new_frame))
        if prev_copy is not None and new_frame.is_file():
            cmp_info = codev_contact.build_compare_multi(
                items,
                out / ("patch_compare_%d_%d.jpg" % (n, patch_no)),
                title=("第 %d 镜：三版对照" % n) if len(items) > 2
                      else ("第 %d 镜：改之前 / 改之后" % n),
                # P97：这句话会被写进图片本身，出片之后再翻出来看就是"反话"。
                # 图只记事实（改了什么、重采哪几镜、几秒），门的状态交给页面去说。
                meta="改：%s · 重采第 %s 镜（共 %d 镜） · %.1f 秒"
                     % ("、".join(sorted(applied)),
                        "、".join(str(x + 1) for x in only), (imp or {}).get("total") or 0,
                        ms / 1000.0))
    except Exception:
        cmp_info = None
    patches.append({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "shot": n,
                    "fields": sorted(applied), "resampled": [x + 1 for x in only],
                    "ms": ms, "total_sec": edit.get("total_sec"),
                    "by": by,
                    "cmp": (cmp_info or {}).get("file") or "",
                    "cmp_panels": (cmp_info or {}).get("panels") or 0,
                    "dupes": [d["shot"] for d in dupes],
                    "impact": imp,
                    "cost_pct": cost.get("pct")})
    info["patches"] = patches
    publish.atomic_write_json(out / "contact.sample.json", info)

    # 让停在门上的那条线程知道"表变了"：它下一次轮询会刷新页面上的那句话。
    try:
        import job_runtime as _jr
        _jr._bump_gate_rev(jid, "改第 %d 镜（%s）" % (n, "、".join(sorted(applied))))
    except Exception:
        pass
    _gate_log(out, "patch", shot=n, fields=sorted(applied),
              resampled=[x + 1 for x in only], ms=ms,
              total_sec=edit.get("total_sec"), frames=edit.get("frames"),
              cmp=(cmp_info or {}).get("file") or "",
              dupes=[d["shot"] for d in dupes], cost_pct=cost.get("pct"),
              # P106：落到"第几根柱"。只写 items 的话，22 次改表看不出在磨哪一根。
              # P107：再带上改前改后（第几根 · 0.42→0.44），账上一眼能读出这一根试过什么。
              item_idx=_changed_items(
                  (old_shots[n - 1] if 1 <= n <= len(old_shots) else None),
                  ((edit.get("shots") or [])[n - 1]
                   if 1 <= n <= len(edit.get("shots") or []) else None)),
              item_delta=_item_deltas(
                  (old_shots[n - 1] if 1 <= n <= len(old_shots) else None),
                  ((edit.get("shots") or [])[n - 1]
                   if 1 <= n <= len(edit.get("shots") or []) else None)),
              # P99：账里带一句"改成了什么"。只写"镜 2 · 字段 items"的话，
              # 事后想知道当时改了啥还得去翻 edit_src.json——账就没法独立读懂。
              digest=codev_plan.patch_digest(applied, (edit.get("shots") or [])[n - 1], n,
                                             old=cur),
              by=by)
    try:
        from lanes import heartbeat as _hbk
        _hbk.mark_stage(out, "C3s 采样表", ev="note", patch="第%d镜" % n,
                        fields="、".join(sorted(applied)),
                        resampled="、".join(str(x + 1) for x in only), ms=ms)
    except Exception:
        pass
    return {"ok": True, "problems": problems, "applied": applied, "shot": n,
            "resampled": [x + 1 for x in only], "reused": n - 1, "ms": ms,
            "total_sec": edit.get("total_sec"), "frames": edit.get("frames"),
            "compare": cmp_info, "dupes": dupes, "cost": cost, "hint": hint,
            "patch_no": patch_no, "impact": imp, "edit": edit}
