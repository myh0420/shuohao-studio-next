#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""handlers_studio.py — 创作库（/lanes/studio）的 HTTP mixin。

为什么单开一个文件而不是塞进 handlers_lanes：
  handlers_lanes 已经 9400 行，形象库与模板库是**新增页面 + 新增只读接口**，
  出问题只需要删掉 server.py 里那 5 条路由 + 注入那一行就能整块回滚。

提供的接口：
  GET  /lanes/studio                  创作库页面（static/lanes_studio.html）
  GET  /api/lanes/persona             形象库清单（六套 + 缩略图与试片是否已生成）
  POST /api/lanes/persona/clip        生成一条形象试片（mp4，带音轨）
  GET  /api/lanes/templates           模板模型（骨架/视觉包/节奏 + 校验结果）
  GET  /api/lanes/templates/plan      按三元组 + 一句稿生成镜头计划（JSON，不渲）
"""
from __future__ import annotations

import json
from pathlib import Path

from server import PROJECT_ROOT

HERE = Path(__file__).resolve().parent
LIB = PROJECT_ROOT / "output" / "_persona"
# 门禁实验那段 4.176s 中文：同一份素材、同一个句子，当年 MuseTalk 嘴唇不张合，
# 现在拿它驱动形象库，两版放一起才叫对照。
DEFAULT_AUDIO = PROJECT_ROOT / "output" / "_tests" / "persona-gate-demo" / "in.wav"


def _persona_mod():
    from lanes import persona_lib
    return persona_lib


def _tpl_mod():
    from lanes import templates_model
    return templates_model


class Studio_Mixin:
    def _h_get_studio_page(self, ctx):
        """GET /lanes/studio —— 创作库页面。"""
        p = HERE / "static" / "lanes_studio.html"
        if not p.is_file():
            self._send_json({"error": "页面缺失"}, 500)
            return
        self._send_html(p.read_text(encoding="utf-8"))

    def _h_get_lanes_persona(self, ctx):
        """GET /api/lanes/persona —— 六套形象 + 现状。

        `ready` 是「缩略图在不在」，`clip` 是「试片在不在」：页面据此决定按钮写
        「看试片」还是「生成试片」，而不是点下去才 404。
        """
        PL = _persona_mod()
        out = PL.library()
        items = []
        for p in out["items"]:
            thumb = LIB / ("thumb_%s.png" % p["id"])
            clip = LIB / ("clip_%s.mp4" % p["id"])
            items.append({
                "id": p["id"], "name": p["name"], "note": p["note"],
                "face": p["face"], "hair": p["hair"], "glasses": p["glasses"],
                "accent": p["accent"], "coat": p["coat"],
                # 缩略图按需生成（img src 直连这条 URL），不做「先检查再给地址」
                "thumb": "/api/lanes/persona/thumb?id=%s" % p["id"],
                "clip": ("/api/output/output/_persona/clip_%s.mp4" % p["id"]) if clip.is_file() else "",
                "clip_bytes": clip.stat().st_size if clip.is_file() else 0,
            })
        out["items"] = items
        out["audio"] = DEFAULT_AUDIO.name if DEFAULT_AUDIO.is_file() else ""
        out["audio_sec"] = 4.176 if DEFAULT_AUDIO.is_file() else 0
        self._send_json(out)

    def _h_get_lanes_persona_thumb(self, ctx):
        """GET /api/lanes/persona/thumb?id= — 缩略图按需生成并缓存。

        缓存键只有 id：形象定义变了要手动删 output/_persona/thumb_*.png。
        之所以不做指纹：这张图 40KB、生成 60ms，页面每次刷新重画一遍反而更贵。
        """
        q = getattr(ctx, "qs", {}) or {}
        pid = str((q.get("id") or [""])[0] or "").strip()
        PL = _persona_mod()
        if pid not in PL.BY_ID:
            self._send_json({"error": "没有这个形象"}, 404)
            return
        LIB.mkdir(parents=True, exist_ok=True)
        f = LIB / ("thumb_%s.png" % pid)
        if not f.is_file():
            PL.draw_frame(PL.BY_ID[pid], 0.0, 0.55, 0.0, (360, 640)).save(f)
        self._send_file(f, "image/png")

    def _h_post_lanes_persona_clip(self, ctx):
        """POST /api/lanes/persona/clip {id} —— 渲一条试片（逐帧画 + ffmpeg 编码，十几秒）。

        同步做完再回话：这条链路只烧 Pillow 与 x264，没有外部模型，不存在「排很久」的问题；
        做成异步反而要页面再轮询一次，多一套状态。
        """
        d = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        pid = str(d.get("id") or "").strip()
        PL = _persona_mod()
        if pid not in PL.BY_ID:
            self._send_json({"ok": False, "why": "没有这个形象：%s" % pid}, 400)
            return
        if not DEFAULT_AUDIO.is_file():
            self._send_json({"ok": False, "why": "缺试片素材（门禁实验那段音频）"}, 400)
            return
        LIB.mkdir(parents=True, exist_ok=True)
        mp4 = LIB / ("clip_%s.mp4" % pid)
        try:
            r = PL.render_clip(pid, DEFAULT_AUDIO, mp4, size=(1080, 1920), fps=30,
                               tail_pause=1.0)
        except Exception as e:  # noqa: BLE001
            self._send_json({"ok": False, "why": "渲染失败：%s" % str(e)[:200]}, 500)
            return
        r["mp4"] = ""
        r["url"] = "/api/output/output/_persona/clip_%s.mp4" % pid
        r.pop("mouth_series", None)
        r["ok"] = True
        self._send_json(r)

    def _h_get_lanes_templates(self, ctx):
        """GET /api/lanes/templates —— 模板模型 + 静态校验。

        校验结果直接给页面：有问题就把问题列出来，而不是让一张套数好看的表假装没事。
        """
        TM = _tpl_mod()
        out = TM.library()
        out["validate"] = {"bad": TM.validate()}
        out["validate"]["ok"] = not out["validate"]["bad"]
        out["skeleton_detail"] = [
            {"id": s["id"], "name": s["name"], "family": s["family"], "mood": s["mood"],
             "beats": [{"board": b[0], "role": b[1], "weight": b[2]} for b in s["beats"]]}
            for s in TM.SKELETONS
        ]
        out["visual_detail"] = [
            {"id": v["id"], "name": v["name"], "bg": v["bg"], "fg": v["fg"],
             "accent": v["accent"], "texture": v["texture"]} for v in TM.VISUALS
        ]
        out["pace_detail"] = [{"id": p["id"], "name": p["name"], "sec": list(p["sec"]),
                               "note": p["note"]} for p in TM.PACES]
        self._send_json(out)

    def _h_get_lanes_templates_plan(self, ctx):
        """GET /api/lanes/templates/plan?skeleton=&visual=&pace=&text= —— 只出计划，不渲。"""
        q = getattr(ctx, "qs", {}) or {}
        g = lambda k, dflt="": str((q.get(k) or [dflt])[0] or dflt)  # noqa: E731
        TM = _tpl_mod()
        try:
            plan, meta = TM.build(g("skeleton", "short-punch"), g("visual", "cold-file"),
                                  g("pace", "mid"),
                                  g("text", "这一句还没填。"),
                                  total_sec=float(g("total", "0") or 0) or None)
        except Exception as e:  # noqa: BLE001
            self._send_json({"ok": False, "why": str(e)[:160]}, 400)
            return
        plan["ok"] = True
        plan["meta"] = meta
        self._send_json(plan)
