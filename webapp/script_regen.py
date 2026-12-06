#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""单集 ⑤ 剧本重生（P3-4.3）。

为什么单独一个模块：
  - 全量 ⑤ 的修复链很长（fix-prose / fix-lines / fix-flow-cast / fix-char-ids /
    fix-gates / 时长裁剪补拍），单集重生成必须复用同一套确定性修复，否则重生的
    那一集又要走全量流水线才能过关；
  - 但单集重生又必须保证“只改目标集”，不能把其它集顺手重写。这里的做法是：
    生成前 snapshot 全部非目标集，生成 / 修复 / 校验后把非目标集原样搬回。
  - 生成失败（目标集落成 4 拍骨架）时整份 script.json 回滚，绝不用骨架覆盖旧稿。

边界：
  - 只写 script/script.json；不自动跑 ⑦/⑧/⑨；
  - 备份旧稿到 script/backups/，原子替换；
  - 不引框架、不新增常驻进程。
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import time
import uuid
from pathlib import Path

from app_state import NODE, SKILLS_DIR
from creative import (
    _extend_script_agnes,
    _fix_script_gates,
    _generate_script_agnes,
    _parse_overrun,
    _parse_shortfall,
    _script_validate,
    _trim_script_agnes,
)
from runlock import atomic_write_text


class ScriptRegenError(Exception):
    pass


def _read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _dump(path, obj):
    atomic_write_text(Path(path), json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def _ep_map(script):
    out = {}
    for e in (script.get("episodes") or []):
        if isinstance(e, dict):
            try:
                out[int(e.get("ep"))] = e
            except (TypeError, ValueError):
                continue
    return out


def _restore_others(script, old_map, target):
    for e in (script.get("episodes") or []):
        try:
            ep = int(e.get("ep"))
        except (TypeError, ValueError):
            continue
        if ep != target and ep in old_map:
            e.clear()
            e.update(copy.deepcopy(old_map[ep]))


def _run_cli(args, cwd):
    env = os.environ.copy()
    env["SHUOHAO_SKILLS_DIR"] = str(SKILLS_DIR)
    try:
        r = subprocess.run([NODE] + args, cwd=str(cwd), env=env,
                           capture_output=True, text=True, timeout=180)
        return r.returncode, ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
    except Exception as e:
        return 1, str(e)[:300]


def _cli_fix(script_file, outline_file, art_file, cast_file):
    """复用 ⑤ 的确定性修复端；失败不阻断，只返回提示。"""
    base = [str(SKILLS_DIR / "novel-script" / "scripts" / "novel-script.mjs")]
    cmds = [
        base + ["fix-prose", str(script_file), "--write"],
        base + ["fix-lines", str(script_file), "--write"],
        base + ["fix-flow-cast", str(script_file), "--write"],
        base + ["fix-char-ids", str(script_file), "--write"],
    ]
    if Path(outline_file).is_file():
        cmds[0] += ["--outline", str(outline_file)]
        cmds[2] += ["--outline", str(outline_file)]
        cmds[3] += ["--outline", str(outline_file)]
    if Path(art_file).is_file():
        cmds[0] += ["--art", str(art_file)]
    if Path(cast_file).is_file():
        cmds[3] += ["--cast", str(cast_file)]
    notes = []
    for cmd in cmds:
        rc, out = _run_cli(cmd, Path(script_file).parent.parent)
        if rc != 0:
            notes.append(out.splitlines()[-1][:160] if out else "exit %d" % rc)
    return notes


def regen_episode(output_dir, episode, cfg, llm_spec, steps, notify, should_stop=None):
    """重生单集剧本，保留其它集；返回 {ok, backup, warnings, validation}。

    调用方负责把它放进后台 job；本函数只做文件级工作，不登记 job / 不抢 run 锁。
    """
    base = Path(output_dir)
    script_file = base / "script" / "script.json"
    outline_file = base / "outline" / "outline.json"
    art_file = base / "art" / "art.json"
    cast_file = base / "characters" / "cast.json"
    if not script_file.is_file():
        raise ScriptRegenError("script/script.json 不存在")
    if not outline_file.is_file():
        raise ScriptRegenError("outline/outline.json 不存在")
    if not llm_spec:
        raise ScriptRegenError("需要先配置对话模型(llm_profile)")

    old = _read(script_file)
    old_map = _ep_map(old)
    if int(episode) not in old_map:
        raise ScriptRegenError("当前剧本没有第 %d 集" % int(episode))

    bdir = script_file.parent / "backups"
    bdir.mkdir(parents=True, exist_ok=True)
    bname = "script-ep%02d-%s-%s.json" % (int(episode), time.strftime("%Y%m%d-%H%M%S"),
                                          uuid.uuid4().hex[:6])
    bpath = bdir / bname
    shutil.copy2(str(script_file), str(bpath))

    step = {"name": "⑤剧本(单集重生 E%02d)" % int(episode), "status": "running",
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    steps.append(step)
    notify()

    try:
        ok, err = _generate_script_agnes(str(outline_file), str(script_file), cfg, llm_spec,
                                         should_stop=should_stop, only_eps=[int(episode)])
        if not ok:
            raise ScriptRegenError(err or "LLM 生成失败")
        cur = _read(script_file)
        cur_map = _ep_map(cur)
        target = cur_map.get(int(episode))
        if not target or target.get("_fallback") or not (target.get("scenes") or []):
            raise ScriptRegenError("第 %d 集生成失败，已回滚旧稿（不保留骨架）" % int(episode))
        # 任何后续修复都只允许改目标集：先生成后修复，最后再恢复一次非目标集。
        _restore_others(cur, old_map, int(episode))
        _fix_script_gates(cur, str(outline_file), None)
        _restore_others(cur, old_map, int(episode))
        _dump(script_file, cur)

        notes = _cli_fix(script_file, outline_file, art_file, cast_file)
        cur = _read(script_file)
        _restore_others(cur, old_map, int(episode))
        _dump(script_file, cur)

        # 时长闭环：只把目标集的 problems 喂给裁剪/补拍，函数内部按集配额执行。
        for _round in range(2):
            ok_v, val_txt = _script_validate(script_file, SKILLS_DIR, outline_file, art_file)
            if ok_v:
                break
            over = [p for p in _parse_overrun(val_txt) if int(p.get("ep", 0)) == int(episode)]
            under = [p for p in _parse_shortfall(val_txt) if int(p.get("ep", 0)) == int(episode)]
            if not over and not under:
                break
            progressed = False
            if over:
                fixed, _note = _trim_script_agnes(script_file, over, cfg, llm_spec)
                if fixed:
                    progressed = True
            if under:
                fixed, _note = _extend_script_agnes(script_file, under, cfg, llm_spec)
                if fixed:
                    progressed = True
            cur = _read(script_file)
            _restore_others(cur, old_map, int(episode))
            _fix_script_gates(cur, str(outline_file), None)
            _restore_others(cur, old_map, int(episode))
            _dump(script_file, cur)
            if not progressed:
                break

        # 收尾再跑一次确定性修复 + 终检；同样只保留目标集。
        notes += _cli_fix(script_file, outline_file, art_file, cast_file)
        cur = _read(script_file)
        _restore_others(cur, old_map, int(episode))
        _fix_script_gates(cur, str(outline_file), None)
        _restore_others(cur, old_map, int(episode))
        _dump(script_file, cur)
        ok_v, val_txt = _script_validate(script_file, SKILLS_DIR, outline_file, art_file)
        target = _ep_map(cur).get(int(episode)) or {}
        n_scenes = len(target.get("scenes") or [])
        n_beats = sum(len(s.get("flow") or []) for s in (target.get("scenes") or []))
        step["status"] = "ok" if ok_v else "warn"
        step["stdout"] = "第 %d 集已重生：%d 场 / %d 拍" % (int(episode), n_scenes, n_beats)
        if not ok_v:
            step["stderr"] = ("重生后第 %d 集仍有质量门未过：" % int(episode)
                              + "；".join(val_txt.splitlines()[-8:])[:500])
        if notes:
            step["stderr"] = (step.get("stderr", "") + "；确定性修复提示：" + "；".join(notes))[:600]
        step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        notify()
        return {"ok": True, "backup": str(bpath.relative_to(base)).replace("\\", "/"),
                "validation": val_txt if not ok_v else "", "episode": int(episode)}
    except Exception:
        # 失败回滚：旧稿原样恢复，避免“重生成失败 → 骨架覆盖旧稿”。
        try:
            _dump(script_file, old)
        except Exception:
            pass
        step["status"] = "error"
        step["stderr"] = "单集剧本重生失败，已回滚旧稿"
        step["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        notify()
        raise