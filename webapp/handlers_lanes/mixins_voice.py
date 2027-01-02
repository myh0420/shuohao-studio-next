"""handlers_lanes/mixins_voice.py — 配音草稿 / 试配链 / 导出 / 缩放 / 动作音试听（P191 从 handlers_lanes.py 拆出）。

来源：webapp/handlers_lanes.py 原 L9352–L10053，逐字搬运。唯一改动是把 server 侧的裸名
（jobs / jobs_lock / PROJECT_ROOT / load_config / _json_safe / publish / _jr / _detaicache）
写成 `_deps.xxx`——测试打桩只有 deps 一处落点，拆包不会出现「各持一份副本」。
`tests/_src.py` 的 src_norm() 会把 `_deps.` 前缀剥掉再比，所以按原字面写的静态断言照旧成立。

⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，读切前快照；重跑会覆盖此后新增的业务。
"""

from pathlib import Path
import hashlib
import json
import time
from . import deps as _deps
from .detail import _job_out_dir


class LanesVoiceMixin:
    """配音草稿 / 试配链 / 导出 / 缩放 / 动作音试听（P191）。

    方法体一字未改；`self` 的解析靠 __init__ 把六个 mixin 组合起来。
    """

    def _h_post_lanes_codev_draft(self, ctx):
        """POST /api/lanes/codev/draft（P123）

        一句大白话 → 一份**能过 C1 的剪辑表草稿**。

        边界（写在这里，因为这是最容易走歪的一处）：
          * 只回文本。不建任务、不落库、不写盘、不跑管线；
          * 人拿到草稿要自己贴进"剪辑表"再提交，那一步才过确认门；
          * 模型不在（没配 profile / 没 key）就回 503 并说清"手写表那条路不受影响"，
            绝不让"起草不了"看起来像"这支路坏了"。
        """
        body = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        topic = str(body.get("topic") or body.get("text") or "").strip()
        if not topic:
            self._send_json({"error": "先写一句要讲什么（topic）"}, 400)
            return
        import codev_draft as CD
        import llm as _llm
        spec = None
        why = ""
        try:
            spec = _llm._llm_spec()
        except Exception as e:                      # noqa: BLE001
            why = str(e)[:140]
        if not spec:
            self._send_json({"error": "没有可用的对话模型%s。起草要联网；"
                                      "手写剪辑表那条路一步没变，照旧能交片。"
                                      % (("（%s）" % why) if why else "")}, 503)
            return
        cfg = _deps.load_config() or {}

        def _chat(prompt):
            # 8000：一张 8 镜的表连同字段名大约 1.5k token，但模型常先写一段分析再给
            # JSON。给到 8k 是让"话多"不直接变成"截断"；真话多到 8k 还断，就靠
            # draft() 的第二趟（那趟只许输出 JSON）。
            return _llm._llm_chat(prompt, cfg, spec,
                                  max_tokens=int(body.get("max_tokens") or 8000),
                                  temperature=0.55, tries=2)

        # 改稿模式（P124）：`prev` 是上一版草稿（dict 或 JSON 文本），`tweak` 是
        # "这次只改哪一句"。两样缺一就按"从主题重新起草"走，绝不半开着拼。
        prev = body.get("prev")
        if isinstance(prev, str) and prev.strip():
            try:
                prev = json.loads(prev)
            except Exception:
                prev = None
        if not isinstance(prev, dict) or not prev.get("shots"):
            prev = None
        tweak = str(body.get("tweak") or "").strip()
        # P126：「只改这镜」。镜号由人点，不由模型猜——清单进 draft 的 pin，
        # 未被点名的镜整镜按上一版还原。这里只做清洗（1 起、去重、最多 3 个），
        # 越界的直接丢，绝不让一个不存在的镜号把整张表按回去。
        _pin = []
        for x in (body.get("touched") if isinstance(body.get("touched"), list) else []):
            try:
                v = int(str(x).strip())
            except (TypeError, ValueError):
                continue
            if v >= 1 and v not in _pin:
                _pin.append(v)
        _pin = sorted(_pin)[:3]
        t0 = time.time()
        try:
            res = CD.draft(topic, _chat,
                           brief=str(body.get("brief") or ""),
                           seconds=body.get("seconds") or CD.SEC_DEF,
                           shots=body.get("shots") or CD.SHOTS_DEF,
                           style=body.get("style"),
                           ar=str(body.get("ar") or "9:16"),
                           fps=body.get("fps") or None,
                           tries=int(body.get("tries") or 2),
                           prev=prev, tweak=tweak, pin=(_pin or None))
        except Exception as e:                      # noqa: BLE001
            self._send_json({"error": "起草失败：%s" % str(e)[:200]}, 502)
            return
        res["ms"] = int((time.time() - t0) * 1000)
        res["topic"] = topic
        res["model"] = spec.get("name") or spec.get("model_id") or "llm"
        if not res.get("ok"):
            res["note"] = ("这份草稿没过校验器，问题在 problems 里。按提示改一改要点再起草一次，"
                           "或者干脆手写表——两条路都能交片。")
            self._send_json(res, 200)
            return
        # 直接把可粘的表也带上：页面一个按钮就能填进"剪辑表"，不用人自己拼 JSON
        res["src"] = json.dumps(res["doc"], ensure_ascii=False, indent=1)
        res["note"] = (("按你那一句改完了：没被点名的镜头应当没动，逐镜对一遍再填表。"
                        if res.get("tweak") else
                        "草稿只在这次回话里，没建任务、没落盘。点「填进剪辑表」再提交，"
                        "那一步才会过门；改字照旧、逐镜照旧可查。"))
        self._send_json(res, 200)

    def _voice_chain(self, ctx, body, chain, raw_voice, rate):
        """连念 1–3 镜（P125）：逐镜念真句，句间留 80 毫秒，接成一条放。

        边界与单镜试听一致：音色要 edge-tts 认；每一镜要有字。多了一条判断——
        **念超镜长**要直接点名，因为连念的意义就是听出"哪一镜顶了"。
        """
        import codev_voice as _cv
        import voice_track as VT
        ed = body.get("edit")
        if isinstance(ed, str):
            try:
                ed = json.loads(ed)
            except Exception:
                ed = None
        if not isinstance(ed, dict):
            self._send_json({"error": "连念要带上剪辑表（edit），不然不知道念哪几句"}, 400)
            return
        wanted = []
        for x in chain:
            try:
                v = int(str(x).strip())
            except (TypeError, ValueError):
                continue
            if v >= 1 and v not in wanted:
                wanted.append(v)
        if not wanted:
            self._send_json({"error": "镜号得是从 1 起的整数，比如 [1,2,3]"}, 400)
            return
        if len(wanted) > 3:
            self._send_json({"error": "一次最多连念 3 镜（给了 %d 个）" % len(wanted)}, 400)
            return
        got = {int(r.get("i", -1)): r for r in _cv.lines_for(ed)}
        rows = []
        for n in wanted:
            r = got.get(n - 1)
            if not r:
                self._send_json({"error": "第 %d 镜没有要念的字（可能是空镜，或这一镜只放图）"
                                          % n}, 400)
                return
            segs = [str(x) for x in (r.get("segs") or []) if str(x).strip()]
            txt = ("，".join(segs) or str(r.get("text") or "")).strip()
            if not txt:
                self._send_json({"error": "第 %d 镜抽出来是空句" % n}, 400)
                return
            rows.append({"shot": n, "text": txt[:160],
                         "dur": round(float(r.get("dur") or 0), 2)})
        ok, vid = VT.voice_ok(raw_voice)
        if not ok:
            self._send_json({"error": "这个音色 edge-tts 不认：%s。%s"
                                      % (raw_voice or "（空）", VT.voice_why(raw_voice))}, 400)
            return
        d = Path(_deps.PROJECT_ROOT) / "output" / "_voice_try"
        d.mkdir(parents=True, exist_ok=True)
        t0 = time.time()
        parts = []
        segs_info = []
        fresh = 0
        for r in rows:
            key = hashlib.sha1(("%s|%s|%s" % (vid, rate, r["text"])).encode("utf-8")).hexdigest()[:10]
            one = d / ("%s_%s.mp3" % (vid.split("-")[-1].replace("Neural", "").lower(), key))
            if not (one.is_file() and one.stat().st_size > 8000):
                try:
                    _cv._synth(r["text"], one, vid, rate)
                except Exception as e:              # noqa: BLE001
                    self._send_json({"error": "第 %d 镜合成失败（edge-tts 要联网）：%s"
                                              % (r["shot"], str(e)[:160])}, 502)
                    return
                fresh += 1
            if not one.is_file() or one.stat().st_size <= 8000:
                self._send_json({"error": "第 %d 镜合成出来是空文件" % r["shot"]}, 502)
                return
            parts.append(one)
        ckey = hashlib.sha1(("|".join(str(p.name) for p in parts) + "|%d" % _cv.GAP_MS_DEFAULT)
                            .encode("utf-8")).hexdigest()[:10]
        dst = d / ("chain_%s.wav" % ckey)
        jr = _cv.join_clips(parts, dst, gap_ms=_cv.GAP_MS_DEFAULT)
        if not jr.get("ok"):
            self._send_json({"error": "接成一条时出错：%s" % (jr.get("err") or "")[:200]}, 502)
            return
        for r, sec in zip(rows, jr.get("segments") or []):
            _sec = float(sec or 0.0)
            _dur = float(r["dur"] or 0.0)
            over = round(max(0.0, _sec - _dur), 2)
            _txt = r["text"]
            n_ch = len(_txt)
            # P126：超了就给"砍几个字就装得下"的候选。
            # 字均时长用**这次真念出来的**那条算（秒/字取倒数），不用任何估算常数——
            # 同一句话换一把嗓子、换一档语速，字均时长能差两三成。
            # 留 3% 余量：句子变短后停顿占比会上升，按原来的字均时长刚好装满仍可能顶。
            _cps = (n_ch / _sec) if (_sec > 0 and n_ch) else 0.0
            _fit = n_ch
            if _cps > 0 and over > 0.05:
                _fit = int(_dur * _cps * 0.97)
                _fit = max(1, min(n_ch, _fit))
            _cut = n_ch - _fit
            segs_info.append({"shot": r["shot"], "sec": round(_sec, 2),
                              "dur": _dur, "over": over,
                              "text": _txt[:24], "chars": n_ch,
                              "cut_chars": _cut,
                              "trim": (_txt[:_fit] if _cut > 0 else "")})
        over_all = [x for x in segs_info if x["over"] > 0.05]
        # 回话里直接把"砍几个字"说出来：只有一句"超了 1.3 秒"，人还得自己猜要删多少。
        cut_bits = ["第 %d 镜砍 %d 个字就装得下（%d→%d 字）"
                    % (x["shot"], x["cut_chars"], x["chars"], x["chars"] - x["cut_chars"])
                    for x in over_all if x["cut_chars"] > 0]
        # 回话拼成一句人话（P126 拆成几行算，免得嵌三层括号把括号写歪）
        _cn = ("连念 %d 镜，中间各留 %d 毫秒（和成片一个值）。"
               % (len(segs_info), _cv.GAP_MS_DEFAULT))
        if over_all:
            _cn += ("其中第 %s 镜念超了镜长——真渲时会加语速，加到底还超就按镜长截。"
                    % "、".join(str(x["shot"]) for x in over_all))
            if cut_bits:
                _cn += "砍字建议：" + "；".join(cut_bits)
        else:
            _cn += "这几镜都装得下。"
        self._send_json({
            "ok": True, "voice": vid, "rate": rate,
            "url": "/api/output/output/_voice_try/%s" % dst.name,
            "sec": jr.get("sec"), "bytes": jr.get("bytes"),
            "gap_ms": _cv.GAP_MS_DEFAULT,
            "segments": segs_info,
            "shot": 0, "text": "；".join(r["text"] for r in rows)[:200],
            "fresh": fresh,
            "cached": fresh == 0,
            "ms": int((time.time() - t0) * 1000),
            "note": _cn,
        }, 200)

    def _h_post_lanes_codev_voice_try(self, ctx):
        """POST /api/lanes/codev/voice-try（P123）

        听一耳朵再选音色：合成一句 3 秒左右的样音，落在
        `output/_voice_try/<音色+语速>.wav`，回一个能直接塞进 <audio> 的地址。

        为什么单独一个目录：它不属于任何任务（人是在**建任务之前**试听的），
        写进某个 run 目录就成了"无主产物"，清理与统计都会被它污染。
        文件名按"音色+语速"的短哈希命名，同一组合再试听就复用，不越攒越多。
        """
        body = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        raw_voice = str(body.get("voice") or "").strip()
        text = str(body.get("text") or "").strip() or "这是一段试音，用来听这个音色合不合适。"
        rate = str(body.get("rate") or "").strip() or "+0%"
        # 按镜念真句（P124）：给了镜号就从这张表里取那一镜真要念的字。试听要回答的
        # 是"这一镜念出来多长、会不会顶到镜长"，那句固定的试音回答不了这件事。
        # 镜号是 1 基（页面上一列从 1 数），内部 rows 的 i 是 0 基。
        try:
            shot_n = int(body.get("shot") or 0)
        except (TypeError, ValueError):
            shot_n = 0
        # 连念（P125）：`shots` 给 1–3 个镜号时，按顺序念这几镜、句间留 80 毫秒（与真渲
        # 同一个值），接成一条放给人听。单句只能验一句多长，连念才听得出节奏。
        chain = body.get("shots")
        if isinstance(chain, list) and chain:
            self._voice_chain(ctx, body, chain, raw_voice, rate)
            return
        shot_row = None
        if shot_n > 0:
            ed = body.get("edit")
            if isinstance(ed, str):
                try:
                    ed = json.loads(ed)
                except Exception:
                    ed = None
            if not isinstance(ed, dict):
                self._send_json({"error": "要念某一镜得把剪辑表一起带上（edit）"}, 400)
                return
            import codev_voice as _cvl
            got = {int(r.get("i", -1)): r for r in _cvl.lines_for(ed)}
            shot_row = got.get(shot_n - 1)
            if not shot_row:
                self._send_json({"error": "第 %d 镜没有要念的字（可能是空镜，或这一镜只放图）"
                                          % shot_n}, 400)
                return
            segs = [str(x) for x in (shot_row.get("segs") or []) if str(x).strip()]
            text = ("，".join(segs) or str(shot_row.get("text") or "")).strip()
            if not text:
                self._send_json({"error": "第 %d 镜抽出来是空句" % shot_n}, 400)
                return
            if len(text) > 160:
                text = text[:160]
        elif len(text) > 60:
            text = text[:60]
        import voice_track as VT
        ok, vid = VT.voice_ok(raw_voice)
        if not ok:
            self._send_json({"error": "这个音色 edge-tts 不认：%s。%s"
                                      % (raw_voice or "（空）", VT.voice_why(raw_voice))}, 400)
            return
        d = Path(_deps.PROJECT_ROOT) / "output" / "_voice_try"
        d.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha1(("%s|%s|%s" % (vid, rate, text)).encode("utf-8")).hexdigest()[:10]
        # 存 mp3 而不是 wav：edge-tts 吐出来的本来就是 mp3，硬改名成 .wav 会让
        # 读它的代码（wave 模块）当场判"这个文件不是 wav"。浏览器播 mp3 一样顺。
        dst = d / ("%s_%s.mp3" % (vid.split("-")[-1].replace("Neural", "").lower(), key))
        cached = dst.is_file() and dst.stat().st_size > 8000
        t0 = time.time()
        if not cached:
            try:
                import codev_voice as _cv
                _cv._synth(text, dst, vid, rate)
            except Exception as e:                  # noqa: BLE001
                self._send_json({"error": "合成失败（edge-tts 要联网）：%s" % str(e)[:180]}, 502)
                return
        if not dst.is_file() or dst.stat().st_size <= 8000:
            self._send_json({"error": "合成出来是空文件，换一句短点的试"}, 502)
            return
        dur = 0.0
        try:
            import codev_voice as _cv
            dur = _cv._dur(dst)
        except Exception:
            dur = 0.0
        self._send_json({"ok": True, "voice": vid, "rate": rate,
                         "url": "/api/output/output/_voice_try/%s" % dst.name,
                         "sec": round(dur, 2), "bytes": dst.stat().st_size,
                         "cached": bool(cached),
                         "shot": (shot_n if shot_row else 0),
                         "text": text,
                         "ms": int((time.time() - t0) * 1000),
                         "note": (("第 %d 镜的真句：%s。这一镜只有 %.1f 秒——念超了真渲时"
                                   "会自动加语速，加到底还超就按镜长截。"
                                   % (shot_n, text[:22], float(shot_row.get("dur") or 0)))
                                  if shot_row else
                                  ("听这一句再定。真渲片时按镜长还会自动挑语速，"
                                   "试听只是听音色，不代表最终快慢。"))}, 200)

    def _h_post_job_codev_export(self, ctx):
        """POST /api/job/<id>/codev/export（P123）

        导"分轨 + 清单"，不导剪映工程。

        为什么不敢直接写 `draft_content.json`：那个格式没有公开规范，凭记忆拼出来
        的工程在剪映里多半打不开——而"看起来导出成功、剪映里是空的"比"没这个按钮"
        更坏。所以这里给的是**剪映能照着摆的东西**：三条音轨的成品 wav + 一张
        按秒对齐的清单（镜号/起止/念的字/画面标题）+ 一段怎么摆的说明。
        真要一键工程，得先拿一份剪映自己导出的工程反解出 schema，那是另一批的事。

        产物落在 `<产出目录>/export/`，自包含（只读源文件，不改任何产物）。
        """
        import csv
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        if (job.get("lane") or "") != "codev":
            self._send_json({"error": "任务「%s」不是代码视频" % jid}, 400)
            return
        out_dir = _job_out_dir(job)
        if out_dir is None or not out_dir.is_dir():
            self._send_json({"error": "产出目录不存在", "job": {"id": jid}}, 400)
            return
        try:
            edit = json.loads((out_dir / "edit.json").read_text(encoding="utf-8"))
        except Exception as e:
            self._send_json({"error": "缺 edit.json（C1 还没跑成）：%s" % str(e)[:120]}, 400)
            return
        shots = edit.get("shots") or []
        if not shots:
            self._send_json({"error": "表里没有镜头"}, 400)
            return
        # 念法：优先 voice.json 的实际行（那是真念出来的），没有就回落 voice_text 覆盖表
        vlines = []
        try:
            vj = json.loads((out_dir / "audio" / "voice.json").read_text(encoding="utf-8"))
            vlines = vj.get("lines") or []
        except Exception:
            vlines = []
        said = {}
        for r in vlines:
            try:
                k = int(r.get("i"))
            except (TypeError, ValueError):
                continue
            said[k] = str(r.get("text") or "")
        ex = out_dir / "export"
        ex.mkdir(parents=True, exist_ok=True)
        rows = []
        for n, sh in enumerate(shots, 1):
            typ = sh.get("type") or ""
            head = str(sh.get("title") or sh.get("label") or sh.get("text") or "")
            rows.append({"shot": n, "type": typ,
                         "t0": round(float(sh.get("t0") or 0), 3),
                         "t1": round(float(sh.get("t1") or 0), 3),
                         "dur": round(float(sh.get("dur") or 0), 3),
                         "voice": said.get(n - 1, ""),
                         "head": head})
        # CSV（UTF-8-BOM：Excel 双击直接认出中文，不然是一片乱码）
        csv_p = ex / "timeline.csv"
        with csv_p.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["shot", "type", "t0", "t1", "dur", "voice", "head"])
            w.writeheader()
            for r in rows:
                w.writerow(r)
        _deps.publish.atomic_write_json(ex / "timeline.json", {
            "job": jid, "title": edit.get("title") or "",
            "total_sec": edit.get("total_sec"), "fps": edit.get("fps"),
            "size": [edit.get("w"), edit.get("h")],
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "tracks": {}, "shots": rows})
        # 三条音轨各自有没有、在哪：路径写相对产出目录的，挪目录也还认得
        tracks = {}
        for name, rel in (("配乐", "audio/music.wav"), ("音效（已叠进配乐）", "audio/sfx.wav"),
                          ("混好的底乐", "audio/bed.wav"), ("旁白", "audio/voice.wav"),
                          ("成片", "final/E01.mp4")):
            p = out_dir / rel
            if p.is_file():
                tracks[name] = {"rel": rel, "bytes": p.stat().st_size}
        tj = json.loads((ex / "timeline.json").read_text(encoding="utf-8"))
        tj["tracks"] = tracks
        _deps.publish.atomic_write_json(ex / "timeline.json", tj)
        guide = ["# 把这条片子的声音搬进剪映",
                 "",
                 "这条片子是程序逐帧画的，画面不在剪映里改（要改回去改剪辑表再渲）。",
                 "这里导的是**声音与时间点**，用来在剪映里换配音、换配乐、加片头片尾。",
                 "",
                 "## 先建一个 %d×%d 的序列" % (int(edit.get("w") or 1080), int(edit.get("h") or 1920)),
                 "",
                 "时长 %.2f 秒、%s fps，帧率不同会在导入时被重新采样。" % (
                     float(edit.get("total_sec") or 0), edit.get("fps") or 30),
                 "",
                 "## 三条轨怎么摆",
                 ""]
        guide.append("- **画面轨**：拖 `final/E01.mp4`（静音也行，先把画面长度定住）。")
        if "旁白" in tracks:
            guide.append("- **人声轨**：拖 `audio/voice.wav`，起点对齐 0 秒。它已经按镜起点排好，"
                         "不要再手动挪——挪了就和人嘴对不上了。")
        if "混好的底乐" in tracks:
            guide.append("- **配乐轨**：拖 `audio/bed.wav`（已含音效）。如果只想换音乐，"
                         "就拖 `audio/music.wav` 再自己加音效。")
        elif "配乐" in tracks:
            guide.append("- **配乐轨**：拖 `audio/music.wav`，起点对齐 0 秒。")
        guide += ["", "## 每一镜的时间点（按秒，和上面的轨一一对齐）", "",
                  "| 镜 | 类型 | 起 | 止 | 时长 | 画面标题 | 念的字 |",
                  "|---|---|---|---|---|---|---|"]
        for r in rows:
            guide.append("| %d | %s | %.2f | %.2f | %.2f | %s | %s |"
                         % (r["shot"], r["type"], r["t0"], r["t1"], r["dur"],
                            (r["head"] or "").replace("|", "/")[:24],
                            (r["voice"] or "（这镜不念）").replace("|", "/")[:40]))
        # 卡点时刻（P125）：配乐每次重拍落在第几秒。剪映里对卡点就靠这串数；
        # 老片子的 music.json 没有 hit_at，这段自动不出现（不写一张空表）。
        try:
            _mj = json.loads((out_dir / "audio" / "music.json").read_text(encoding="utf-8"))
        except Exception:                           # noqa: BLE001
            _mj = {}
        _hit = [float(x) for x in (_mj.get("hit_at") or [])
                if isinstance(x, (int, float))]
        if _hit:
            guide += ["", "## 配乐卡点落在第几秒", "",
                      "、".join("%.2f" % x for x in _hit)
                      + " 秒（每镜起点一次；时间条图里「卡点」那一行的竖线就是这些位置）"]
        guide += ["", "## 一次导不进来的话", "",
                  "剪映对 wav 采样率挑剔，本项目出的都是 44.1k 立体声 16bit，正常能读。",
                  "若提示不支持，先在剪映里新建空白工程再拖，别在「开始创作」首页直接拖。"]
        (ex / "导入说明.md").write_text("\n".join(guide) + "\n", encoding="utf-8")
        # 时间条图（P124）：清单是给"照着摆"的人逐行看的，图是给"哪一秒有几件事"
        # 一眼看的——换配乐时找卡点空档最用得上。画不出来只是少一张图，不让导出失败。
        png_why = ""
        try:
            import codev_export_art as _EA
            _EA.timeline_png(ex / "timeline.png", edit, rows, out_dir / "audio")
        except Exception as e:                      # noqa: BLE001
            png_why = "；时间条图没画出来（%s）" % str(e)[:60]
        files = sorted(p.name for p in ex.iterdir() if p.is_file())
        self._send_json({"ok": True, "job": {"id": jid},
                         "dir": str(ex), "rel": "export",
                         "files": files, "shots": len(rows),
                         "tracks": tracks,
                         "note": ("导出的是分轨 + 时间点清单，不是剪映工程文件。"
                                  "剪映的工程格式没有公开规范，凭记忆拼出来的工程多半打不开——"
                                  "所以这里只给照着摆就能用的东西。"
                                  + ("。timeline.png 是按秒画的时间条，四行分别是"
                                     "镜带 / 旁白 / 音效 / 卡点"
                                     if "timeline.png" in files else png_why))}, 200)

    def _h_post_job_codev_zoom(self, ctx):
        """POST /api/job/<id>/codev/zoom（P124）

        从成片里抽一帧、按归一化框裁一块**原像素**给人看。

        为什么不做"放大"：这一条要回答的是"4K 与 1080 到底差在哪"——插值放大出来的
        图和原片一样糊，看着还挺大，等于把问题盖住。所以这里只裁不缩放，回话里写明
        "这块在成片里占多少像素、来自多大的画幅"，清晰度自己一眼就能判。
        """
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        if (job.get("lane") or "") != "codev":
            self._send_json({"error": "任务「%s」不是代码视频" % jid}, 400)
            return
        out_dir = _job_out_dir(job)
        if out_dir is None or not out_dir.is_dir():
            self._send_json({"error": "产出目录不存在", "job": {"id": jid}}, 400)
            return
        mp4 = None
        for rel in ("final/E01.mp4", "final/preview.mp4"):
            p = out_dir / rel
            if p.is_file() and p.stat().st_size > 10000:
                mp4 = p
                break
        if mp4 is None:
            self._send_json({"error": "还没有成片可裁（先渲一条，试片也行）"}, 400)
            return
        try:
            edit = json.loads((out_dir / "edit.json").read_text(encoding="utf-8"))
        except Exception:
            edit = {}
        total = 0.0
        try:
            total = float(edit.get("total_sec") or 0)
        except (TypeError, ValueError):
            total = 0.0
        body = ctx.data if isinstance(getattr(ctx, "data", None), dict) else {}
        try:
            t = float(body.get("t")) if body.get("t") not in (None, "") else -1.0
        except (TypeError, ValueError):
            t = -1.0
        if t < 0:
            # 默认挑"片子过半一点"：那个位置多半正是一镜的中段，不会撞在转场上
            t = round(max(0.0, total * 0.55), 3) if total > 0 else 0.5
        if total > 0:
            t = max(0.0, min(total - 0.04, t))
        box = body.get("box")
        if not (isinstance(box, (list, tuple)) and len(box) == 4):
            box = [0.30, 0.36, 0.40, 0.26]
        try:
            box = [min(1.0, max(0.0, float(x))) for x in box]
        except (TypeError, ValueError):
            box = [0.30, 0.36, 0.40, 0.26]
        if box[2] < 0.05 or box[3] < 0.05 or box[0] + box[2] > 1.0 or box[1] + box[3] > 1.0:
            self._send_json({"error": "框不对：要 [x, y, 宽, 高] 四个 0–1 的数，宽高至少 0.05，别越界"}, 400)
            return
        import subprocess
        tmp_dir = out_dir / "_zoom"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        shot_png = tmp_dir / ("frame_%.2f.png" % t)
        try:
            r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "%.3f" % t,
                                "-i", str(mp4), "-frames:v", "1", str(shot_png)],
                               capture_output=True, text=True, timeout=180)
        except Exception as e:                      # noqa: BLE001
            self._send_json({"error": "抽帧失败：%s" % str(e)[:160]}, 502)
            return
        if not shot_png.is_file() or shot_png.stat().st_size <= 1000:
            self._send_json({"error": "抽帧失败：%s" % ((r.stderr or "")[:160] or "这段没有画面")}, 502)
            return
        try:
            from PIL import Image
            im = Image.open(shot_png)
            W, H = im.size
            x0 = int(round(box[0] * W))
            y0 = int(round(box[1] * H))
            w = max(8, int(round(box[2] * W)))
            h = max(8, int(round(box[3] * H)))
            x0 = min(x0, W - w)
            y0 = min(y0, H - h)
            crop = im.crop((x0, y0, x0 + w, y0 + h))
            dst_dir = out_dir / "zoom"
            dst_dir.mkdir(parents=True, exist_ok=True)
            tag = hashlib.sha1(("%.3f|%s" % (t, box)).encode("utf-8")).hexdigest()[:8]
            dst = dst_dir / ("%s_t%.2f_%s.png" % (jid if len(jid) <= 40 else jid[:40], t, tag))
            crop.save(dst)
        except Exception as e:                      # noqa: BLE001
            self._send_json({"error": "裁切失败：%s" % str(e)[:160]}, 502)
            return
        try:
            rel = dst.relative_to(_deps.PROJECT_ROOT).as_posix()
        except Exception:
            self._send_json({"error": "这块图不在输出目录里，没法给地址"}, 500)
            return
        # 整帧地址（P125）：页面上要看"框在画面的哪儿"就得有整帧，光给裁块图
        # 没法判断位置对不对——想挪框只能靠猜四个小数。
        try:
            frel = shot_png.relative_to(_deps.PROJECT_ROOT).as_posix()
        except Exception:                           # noqa: BLE001
            frel = ""
        self._send_json({"ok": True, "job": {"id": jid},
                         "t": round(t, 3), "box": [round(x, 3) for x in box],
                         "from": [W, H], "size": [w, h],
                         "url": "/api/output/%s" % rel,
                         "frame_url": ("/api/output/%s" % frel) if frel else "",
                         "mp4": mp4.name,
                         "note": ("这块 %d×%d 是从 %d×%d 成片里原样裁的，没有插值放大。"
                                  "同一块在 4K 片里应当有 4 倍像素——看着更细就对了。"
                                  % (w, h, W, H))}, 200)

    def _h_get_job_codev_sfx_sample(self, ctx):
        """GET /api/job/<id>/codev/sfx-sample（P126）

        列表行那个小喇叭：从这一片**已经落盘**的 `audio/sfx.wav` 里切 3 秒给人听。

        为什么不重算：列表行要的是"这套音效听起来是什么手感"，落盘的 wav 已经是
        这一次真实混出来的东西；重算一遍既慢又可能因为随机种子不同变成另一个声音，
        听完和片子对不上。所以这里只读、只切、只缓存。

        挑哪 3 秒：从 `events` 里第一个事件往前留 0.15 秒起算——动作音之间大多有
        静音垫着，从 0 秒起切经常切到一片空白，听的人会以为没声音。
        """
        jid = ctx.m.group(1)
        with _deps.jobs_lock:
            job = dict(_deps.jobs.get(jid) or {})
        if not job:
            self._send_json({"error": "任务不存在"}, 404)
            return
        out_dir = _job_out_dir(job)
        if out_dir is None or not out_dir.is_dir():
            self._send_json({"error": "产出目录不存在", "job": {"id": jid}}, 400)
            return
        try:
            p = out_dir / "audio" / "sfx.json"
            sj = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
        except Exception:                            # noqa: BLE001
            sj = None
        if not sj:
            self._send_json({"error": "这片还没生成过音效（C4 没跑到），没东西可试听"}, 400)
            return
        # P127：先认 `audio/sfx.wav`（音效层，只有动作音），再看账里写的那个名字。
        # P126 只按 `sfx.json["wav"]` 找，而那份账里写的是 `bed.wav`——于是"听这套套子的
        # 手感"实际听的是"底乐 + 音效"的合轨，动作音被底乐盖掉一层，判不出手感。
        wav, wav_kind = None, ""
        for name in ("sfx.wav", (sj.get("wav") or "").strip(), "bed.wav"):
            if not name:
                continue
            cand = out_dir / "audio" / name
            if cand.is_file() and cand.stat().st_size > 2000:
                wav = cand
                wav_kind = "音效层" if wav.name == "sfx.wav" else "底乐合轨"
                break
        if wav is None:
            self._send_json({"error": "音效账在，但 wav 文件不在了（清理过输出？）"}, 400)
            return
        evs = [e for e in (sj.get("events") or []) if isinstance(e, dict)]
        try:
            total = float(sj.get("sec") or 0)
        except (TypeError, ValueError):
            total = 0.0
        # P127：`?full=1` 听整条。既然整条 wav 就在盘上，再切一次纯属多余——
        # 直接把原文件地址给出去，秒数报真实的片长，事件数报全量。
        want_full = str(((ctx.qs or {}).get("full") or [""])[0]).strip().lower() in ("1", "true", "yes")
        if want_full:
            try:
                rel = wav.relative_to(_deps.PROJECT_ROOT).as_posix()
            except Exception:                        # noqa: BLE001
                self._send_json({"error": "音效文件不在输出目录里，没法给地址"}, 500)
                return
            if total <= 0:
                total = round(wav.stat().st_size / 32000.0, 1)   # 单声道 16 bit 约 32 kB/s
            self._send_json({"ok": True, "mode": "full", "job": {"id": jid},
                             "url": "/api/output/%s" % rel,
                             "at": 0.0, "sec": round(total, 2),
                             "kit": sj.get("kit") or "", "kit_why": sj.get("kit_why") or "",
                             "n": sj.get("n"), "n_in": len(evs), "made": False,
                             "wav_kind": wav_kind,
                             "note": ("这一片的%s，%s 秒、%d 个动作音，原样播，不重算。"
                                      % (wav_kind, ("%.1f" % total), len(evs)))}, 200)
            return
        at = 0.0
        if evs:
            try:
                at = max(0.0, float(evs[0].get("t") or 0) - 0.15)
            except (TypeError, ValueError):
                at = 0.0
        dur = 3.0
        if total > 0:
            if at > total - 0.6:
                at = max(0.0, total - dur)
            dur = min(dur, max(0.6, total - at))
        dst_dir = Path(_deps.PROJECT_ROOT) / "output" / "_sfx_try"
        try:
            dst_dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:                       # noqa: BLE001
            self._send_json({"error": "建临时目录失败：%s" % str(e)[:120]}, 500)
            return
        key = hashlib.sha1(("%s|%.2f|%d" % (jid, at, wav.stat().st_size)).encode("utf-8")).hexdigest()[:8]
        dst = dst_dir / ("%s_t%.2f_%s.wav" % (jid[:24], at, key))
        made = False
        if not dst.is_file() or dst.stat().st_size <= 1000 or dst.stat().st_mtime < wav.stat().st_mtime:
            import subprocess
            try:
                r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", "%.3f" % at,
                                    "-t", "%.3f" % dur, "-i", str(wav),
                                    "-acodec", "pcm_s16le", "-ac", "1", str(dst)],
                                   capture_output=True, text=True, timeout=60)
            except Exception as e:                   # noqa: BLE001
                self._send_json({"error": "切试听失败：%s" % str(e)[:160]}, 502)
                return
            if not dst.is_file() or dst.stat().st_size <= 1000:
                self._send_json({"error": "切试听失败：%s" % ((r.stderr or "")[:160] or "这段没声音")}, 502)
                return
            made = True
        try:
            rel = dst.relative_to(_deps.PROJECT_ROOT).as_posix()
        except Exception:                            # noqa: BLE001
            self._send_json({"error": "试听文件不在输出目录里，没法给地址"}, 500)
            return
        n_in = sum(1 for e in evs if at <= float(e.get("t") or 0) <= at + dur)
        self._send_json({"ok": True, "job": {"id": jid},
                         "url": "/api/output/%s" % rel,
                         "at": round(at, 2), "sec": round(dur, 2),
                         "kit": sj.get("kit") or "", "kit_why": sj.get("kit_why") or "",
                         "n": sj.get("n"), "n_in": n_in, "made": made,
                         "wav_kind": wav_kind,
                         "note": ("从第 %.1f 秒切了 %.1f 秒（%s），这段里有 %d 个动作音。"
                                  "是这一次混出来的原样，没有重算。"
                                  % (at, dur, wav_kind, n_in))}, 200)
