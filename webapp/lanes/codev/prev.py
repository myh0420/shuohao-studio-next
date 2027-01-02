#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P184 从 codev.py 拆出的上一版与钉住：prev 清理/修剪/停靠、pin 读写、重混音频

拆出原因：codev.py 到 3457 行、68 个函数，改一处要翻半本书；C6 一个函数就 561 行。
按函数级依赖图（0 个强连通分量）切成 core / gate / edit / render / prev / cost / steps
七块，本文件是 prev 块。函数体与原文件逐字一致，只是搬了位置。

依赖 （无）。对外统一由 codev.py 门面 re-export，`from lanes.codev import xxx` 一行不用改。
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
from app_state import safe_unlink  # noqa: F401  P187 运行期安全删除


def _sibling_prev(job_dir, mp4_name, now=None, max_age_sec=86400.0):
    """在**同一个输出目录**下找别的任务留下的最近一份成片，用来当"上一版"。

    P132 现场：真机连提两次同一个 output_dir，两次都报"第一次出片"——因为每次
    `/api/run` 都新建一个任务目录，上一版成片留在**上一个**任务目录里，不是本条
    final/prev/ 里。照原判据，"出片后自动比上一版"对支路永远是死代码。
    这里退一步按"同一条片子=同一个输出目录"认人：只要 24 小时内、目录名不是自己、
    且 `final/<同名>` 还在，就把最近那份**复制**过来当 prev（复制不是挪：别人的产物
    不能因为我要比一次就消失）。
    """
    base = Path(job_dir).parent          # 任务目录的父 = 这次提交的输出目录
    best = None
    t_now = time.time() if now is None else float(now)
    try:
        me = Path(job_dir).resolve()
        for d in base.iterdir():
            if not d.is_dir():
                continue
            try:
                if d.resolve() == me:
                    continue
            except Exception:
                continue
            p = d / "final" / mp4_name
            try:
                if not p.is_file() or p.stat().st_size <= 0:
                    continue
                mt = p.stat().st_mtime
            except Exception:
                continue
            if (t_now - mt) > float(max_age_sec):
                continue
            if best is None or mt > best[1]:
                best = (p, mt, d.name)
    except Exception:
        return None
    return best


# P133：prev 留多久，交给表单定，不再写死在代码里。
# 三个口径都有人要：`off` 是"我只要片子，别占我一份体积"；`1h` 是 P132 的旧默认，
# 够同一天改两版时对着看；`manual` 是"这一版我要留着当参照，别给我清掉"。
# 天数给 30 天不是"永久"——成片会越攒越多，一个不封顶的留档迟早把盘吃满。
PREV_KEEP_MODES = {"off": 0.0, "1h": 3600.0, "manual": 86400.0 * 30}
PREV_KEEP_DEFAULT = "1h"


def prev_keep_sec(mode, fallback=3600.0):
    """口径 → 秒。认不出的口径按 fallback（表单一格填错不该让出片失败）。"""
    m = str(mode or "").strip().lower()
    if m in PREV_KEEP_MODES:
        return PREV_KEEP_MODES[m]
    try:
        return float(fallback)
    except (TypeError, ValueError):
        return 3600.0


def _prev_clean(final_dir):
    """把 final/prev/ 里的 mp4 清掉（空目录也一起收掉）。

    P135：钉住的那些不清——`off` 是"以后的版本别留"，钉是"这一份我要留着"。
    两者撞上时听钉的，返回 False 让调用方知道"没清干净"，别报成清完了。
    """
    pdir = Path(final_dir) / "prev"
    _pinned = _pinned_names(final_dir)
    _left = 0
    try:
        if pdir.is_dir():
            for p in pdir.glob("*.mp4"):
                if p.name in _pinned:
                    _left += 1
                    continue
                try:
                    safe_unlink(p)
                except Exception:
                    _left += 1
            if not _left:
                try:
                    pdir.rmdir()
                except Exception:
                    pass
        return _left == 0
    except Exception:
        return False


# P134：prev 目录到底占多少体积，以及"最多留几份"。
# 先说清一个事实：这条目录**堆不出十几份**——同一名字（E01.mp4 / preview.mp4）是
# 覆盖写，真机上最多同时存在两份（试片一份 + 整片一份）。所以这里的上限是兜底，
# 不是主戏：防的是"以后多出别的成片名（比如按集号命名）"那一天把盘吃满。
# 真正需要的是把体积报出来——一份 4K 整片 6 MB 级，两份就是 12 MB，
# 而页面上原来只写"留 30 天"，没人知道它占了多少。
PREV_KEEP_FILES = 3


# P135：prev 里可以「钉住这一版」。
# 起因是个真需求：改完一镜想留一版当参照图，可口径只有 off / 1h / manual 三档——
# 1h 太短（明天再开页面就没了），manual 是 30 天（为了留一版把整条口径拉到 30 天，
# 顺便把所有 prev 都留 30 天，盘上白占）。钉住是"点名留这一份"，与口径分层：
# 口径管"默认留多久"，钉只管"这一份到哪天"。
# 30 天是照 manual 的口径取的默认值，允许填 1–365。
PREV_PIN_DEFAULT_DAYS = 30
PREV_PIN_MAX_DAYS = 365


def _pin_path(final_dir):
    return Path(final_dir) / "prev" / "pin.json"


def prev_pin_read(final_dir):
    """读 prev/pin.json。返回 `{until, until_ts, at, names, expired, days_left}`。

    没有钉就返回 None（不是空壳：页面要能分清"没钉"与"钉了但过期"）。
    过期不删文件、不删 pin.json——过期只是"不再保护"，页面照实写"已过期"，
    别让人以为钉还在。算不出时间戳就按过期处理（宁可少保护一份，不可乱保护）。
    """
    p = _pin_path(final_dir)
    try:
        if not p.is_file():
            return None
        doc = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or doc.get("off"):
            return None
        ts = doc.get("until_ts")
        try:
            ts = float(ts) if ts is not None else None
        except (TypeError, ValueError):
            ts = None
        now = time.time()
        left = int((ts - now) // 86400) + (1 if ts and ts > now else 0) if ts else 0
        names = doc.get("names")
        return {"until": str(doc.get("until") or ""),
                "until_ts": ts, "at": str(doc.get("at") or ""),
                "names": [str(x) for x in (names if isinstance(names, list) else [])],
                "expired": bool(ts is None or ts <= now),
                "days_left": max(0, left)}
    except Exception:
        return None


def prev_pin_write(final_dir, days=None, off=False):
    """钉住 prev 里的这一版 / 解钉。

    `off=True` 或 `days<=0`：解钉（删 pin.json），返回 `{ok, pin: None}`。
    否则写 `{"until": "YYYY-MM-DD", "until_ts": …, "at": …, "names": [prev 里现存文件名]}`。
    `names` 一起记下来：钉的是"这一份"，不是"这个目录"——目录里以后进了新片子，
    不该顺手也被保护。
    """
    pdir = Path(final_dir) / "prev"
    p = _pin_path(final_dir)
    if off or (days is not None and float(days or 0) <= 0):
        try:
            if p.is_file():
                safe_unlink(p)
            return {"ok": True, "off": True, "pin": None}
        except Exception as e:
            return {"ok": False, "why": "解钉没成：%s" % str(e)[:100]}
    try:
        d = float(days if days is not None else PREV_PIN_DEFAULT_DAYS)
    except (TypeError, ValueError):
        d = float(PREV_PIN_DEFAULT_DAYS)
    d = max(1.0, min(float(PREV_PIN_MAX_DAYS), d))
    try:
        names = []
        if pdir.is_dir():
            names = sorted(x.name for x in pdir.glob("*.mp4") if x.is_file())
        if not names:
            return {"ok": False, "why": "prev 里还没有成片，没得钉"}
        ts = time.time() + d * 86400.0
        doc = {"until": time.strftime("%Y-%m-%d", time.localtime(ts)),
               "until_ts": ts,
               "at": time.strftime("%Y-%m-%d %H:%M:%S"),
               "names": names, "days": d}
        pdir.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        return {"ok": True, "off": False, "pin": prev_pin_read(final_dir)}
    except Exception as e:
        return {"ok": False, "why": "钉没写进盘：%s" % str(e)[:100]}


def _pinned_names(final_dir):
    """现在仍受保护的 prev 文件名集合。过期就不算（过期后不再挡清理）。"""
    doc = prev_pin_read(final_dir)
    if not doc or doc.get("expired"):
        return set()
    return set(doc.get("names") or [])


def prev_dir_stat(final_dir):
    """prev 目录的样子：几份、多少字节、各自什么时候。算不出来返回空壳（不编数）。"""
    pdir = Path(final_dir) / "prev"
    out = {"n": 0, "bytes": 0, "files": [], "cap": PREV_KEEP_FILES}
    try:
        if not pdir.is_dir():
            return out
        rows = []
        for p in pdir.glob("*"):
            try:
                # P135：pin.json 是钉的标记，不是一份成片。把它算进"N 份"里，
                # 页面上就会出现"1 份 / 最多留 3 份"却看不见任何片子的怪相。
                if p.name == "pin.json":
                    continue
                if not p.is_file():
                    continue
                st = p.stat()
            except Exception:
                continue
            rows.append({"name": p.name, "bytes": int(st.st_size),
                         "at": time.strftime("%Y-%m-%d %H:%M:%S",
                                             time.localtime(st.st_mtime)),
                         "_mt": st.st_mtime})
        rows.sort(key=lambda r: r["_mt"], reverse=True)
        for r in rows:
            r.pop("_mt", None)
        out["n"] = len(rows)
        out["bytes"] = sum(int(r["bytes"]) for r in rows)
        out["files"] = rows
        # P135：这一格一起带上钉的状态——页面那句「prev 现占 1.9 MB（1 份 / 最多留 3 份）」
        # 旁边要能直接看见「已钉到 2027-01-27」，否则"钉住了"只活在 pin.json 里。
        _pin = prev_pin_read(final_dir)
        out["pin"] = _pin
        out["pinned"] = sorted(_pinned_names(final_dir)) if _pin else []
    except Exception:
        pass
    return out


def _prev_trim(final_dir, keep=None):
    """prev 目录只留最近 `keep` 份（默认 3）。返回被删掉的名字列表。

    按 mtime 从新到旧留前 N 份；删不掉就记名字继续（盘上被别的程序占着不算错误）。
    清完如果目录空了就顺手收掉目录——留一个空 prev/ 会让人以为"留了东西"。

    P135：受钉保护的文件名排在"必留"里，不占 cap、也不被删。所以盘上可能是
    "3 份常规 + 1 份钉住"共 4 份。`pin.json` 不是 mp4，别把它当一份片子数。
    """
    try:
        cap = int(keep if keep is not None else PREV_KEEP_FILES)
    except (TypeError, ValueError):
        cap = PREV_KEEP_FILES
    pdir = Path(final_dir) / "prev"
    _pinned = _pinned_names(final_dir)
    gone = []
    try:
        if not pdir.is_dir():
            return gone
        rows = []
        for p in pdir.glob("*"):
            try:
                # P135：pin.json 是钉的标记，不是一份成片。它进了候选就会在某次
                # 清理里被当成"最旧的那份"删掉——钉就无声地失效了（prev 里只剩
                # 一份片子时尤其容易撞上）。跳过它。
                if p.name == "pin.json":
                    continue
                if p.is_file():
                    rows.append((p, p.stat().st_mtime))
            except Exception:
                continue
        rows.sort(key=lambda r: r[1], reverse=True)
        _free = [r for r in rows if r[0].name not in _pinned]
        for p, _mt in _free[cap:]:
            try:
                safe_unlink(p)
                gone.append(p.name)
            except Exception:
                pass
        try:
            if not any(pdir.iterdir()):
                pdir.rmdir()
        except Exception:
            pass
    except Exception:
        pass
    return gone


def stash_prev(final_dir, mp4_name, keep_sec=3600.0, now=None, job_dir=None, mode="1h"):
    """把上一版成片挪到 `final/prev/`，只为「这一版 vs 上一版」留一个 mp4 来源。

    P132 为什么要它：P131 的「并排画质」只能读长片基线那趟账——那是全局最近一次，
    不是这一条片自己的数。要按条比，就得让两版成片同时存在一小会儿。
    代价是一份 mp4 的体积，所以只留一版：prev 里的东西超过 keep_sec
    就当过期整目录清掉，下一次出片再放新的进去。挪动用同盘 `os.replace`（原子改名，
    不会出现"半个 mp4"）；挪不动就照实记一句，不许影响出片。

    P133：`mode` 是表单那条口径（off / 1h / manual）。`off` 时**连挪都不挪**——
    先清掉旧 prev 再照实说"口径是不留"，而不是"搬不过来"。人填了 off 却还在
    盘上看见一份对照片，会以为设置没生效；反之填了 manual 却一小时就被清掉，
    下次想翻参照图时会以为片子没出过。
    """
    cur = Path(final_dir) / mp4_name
    t_now = time.time() if now is None else float(now)
    _keep = prev_keep_sec(mode, keep_sec)
    _m = str(mode or "").strip().lower() or PREV_KEEP_DEFAULT
    if _keep <= 0:
        _cl = _prev_clean(final_dir)
        _why = "口径 off（出片即删）：这一版不留对照片"
        if not _cl:
            _why = "口径 off，但 prev 里有钉住的成片，按钉留下"
        return {"stashed": False, "why": _why,
                "keep_sec": 0.0, "keep_mode": "off", "cleaned": _cl,
                "pinned_left": sorted(_pinned_names(final_dir))}
    try:
        if not cur.is_file() or cur.stat().st_size <= 0:
            # P132 补：本条目录里没有旧片，就去同一个输出目录下找上一次出片（见
            # _sibling_prev）。找到就复制过来，账里写明是哪条任务、哪一刻，页面
            # 那行也跟着改成"vs 上一次出片"，不含糊成"上一版"。
            sib = _sibling_prev(job_dir, mp4_name, now=t_now) if job_dir else None
            if sib is None:
                return {"stashed": False, "why": "这条目录里还没有成片（第一次出片）"}
            src, mt, jid = sib
            pdir = Path(final_dir) / "prev"
            try:
                pdir.mkdir(parents=True, exist_ok=True)
                dst = pdir / mp4_name
                if dst.is_file():
                    safe_unlink(dst)
                shutil.copy2(str(src), str(dst))
                # P134：放进去之后整一下目录、量一下体积。账里要能答"prev 现在占多少"，
                # 否则"留 30 天"这句话在页面上永远只是一个口径，不是一个数。
                _trim = _prev_trim(final_dir)
                return {"stashed": True, "name": mp4_name, "bytes": dst.stat().st_size,
                        "keep_sec": _keep, "keep_mode": _m, "why": "",
                        "from_job": jid, "same_run": False,
                        "dir": prev_dir_stat(final_dir), "trimmed": _trim,
                        "from_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(mt))}
            except Exception as e:
                return {"stashed": False, "why": "上一次出片搬不过来：%s" % str(e)[:100]}
    except Exception as e:
        return {"stashed": False, "why": "看不了上一版：%s" % str(e)[:80]}
    pdir = Path(final_dir) / "prev"
    _pinned = _pinned_names(final_dir)
    try:
        if pdir.is_dir():
            olds = [p for p in pdir.glob("*.mp4") if p.is_file() and p.name not in _pinned]
            newest = max((p.stat().st_mtime for p in olds), default=None)
            if newest is None or (t_now - newest) > _keep:
                for p in olds:
                    try:
                        safe_unlink(p)
                    except Exception:
                        pass
                try:
                    if not any(pdir.iterdir()):
                        pdir.rmdir()
                except Exception:
                    pass
    except Exception:
        pass
    try:
        pdir.mkdir(parents=True, exist_ok=True)
        dst = pdir / mp4_name
        if dst.is_file():
            safe_unlink(dst)
        sz = cur.stat().st_size
        os.replace(str(cur), str(dst))
        _trim = _prev_trim(final_dir)
        return {"stashed": True, "name": mp4_name, "bytes": sz,
                "keep_sec": _keep, "keep_mode": _m, "why": "",
                "dir": prev_dir_stat(final_dir), "trimmed": _trim}
    except Exception as e:
        return {"stashed": False, "why": "上一版挪不动：%s" % str(e)[:100]}


def remix_voice_only(out_dir, voice=None, rate=None, loud=None, keep_prev=True):
    """只重合成旁白、重混一条音轨，画面原样拷贝（P137）。

    为什么要有这条：旁白掉了（音色填错 / 引擎连不上）之后，人要改的就一件事——
    把那一条轨重新做出来。可整条片子重跑要重渲全部帧（三镜十五秒约七十秒，
    八镜四十秒更长），而画面一个像素都没变。这条口只做三件事：重合成旁白、
    重混、把新音轨和旧视频流装回同一个 mp4（`-c:v copy`，不重编码画面）。

    两个容易踩的点，都在这条口里挡掉：
      * `audio/voice/sNN.mp3` 是"同句同音色不重合成"的缓存。换音色时它还在，
        build 会直接拿旧段拼轨——听起来就是"换了音色却没变"。所以先把它搬走。
      * 上一版成片要先挪进 `final/prev/`（与 C6 同一套口径），否则重混写回时
        旧片已经被盖掉，"没声的那一版"就再也找不回来了。
    """
    out = Path(out_dir)
    ed_p = out / "edit.json"
    if not ed_p.is_file():
        return {"ok": False, "why": "缺 edit.json，这条片子没有可念的表"}
    try:
        edit = json.loads(ed_p.read_text(encoding="utf-8"))
    except Exception as e:                       # noqa: BLE001
        return {"ok": False, "why": "edit.json 读不动：%s" % str(e)[:80]}
    total = float(edit.get("total_sec") or 0)
    if total <= 0:
        return {"ok": False, "why": "表上没写总时长"}
    final_dir = out / "final"
    mp4 = None
    for nm in ("E01.mp4", "preview.mp4"):
        # 1 KB 这条线只用来排掉"0 字节 / 半个文件"，不是"片子够不够大"——
        # 真片至少几百 KB，但试片/单测片可以小到几 KB，阈值定高了就成了"明明有片却说没有"。
        if (final_dir / nm).is_file() and (final_dir / nm).stat().st_size > 1024:
            mp4 = final_dir / nm
            break
    if mp4 is None:
        return {"ok": False, "why": "final/ 里没有成片，无从重混"}
    audio = out / "audio"
    bed = audio / "bed.wav"
    music = bed if (bed.is_file() and bed.stat().st_size > 44100) else (audio / "music.wav")
    if not (music.is_file() and music.stat().st_size > 44100):
        music = None
    t0 = time.time()
    seg = audio / "voice"
    moved = ""
    if seg.is_dir():
        moved = "voice_old-%s" % time.strftime("%Y%m%d-%H%M%S")
        try:
            seg.rename(audio / moved)
        except OSError:
            moved = ""
    import codev_voice as _cv
    vname = str(voice or _cv.VOICE_DEFAULT)
    vrate = str(rate or _cv.RATE_DEFAULT)
    try:
        vj = _cv.build(edit, audio, voice=vname, rate=vrate, fit=True)
    except Exception as e:                       # noqa: BLE001
        # 失败也要把旧缓存搬回来：不然下一次"只重合成"会把这段失败也缓存下来
        if moved:
            try:
                (audio / moved).rename(seg)
            except OSError:
                pass
        return {"ok": False, "why": "重合成失败：%s" % str(e)[:160],
                "voice": vname, "moved": moved}
    vwav = audio / "voice.wav"
    if not (vwav.is_file() and vwav.stat().st_size > 44100):
        return {"ok": False, "why": ((vj or {}).get("skipped") or "合成没出音（voice.wav 是空的）"),
                "voice": vname, "moved": moved}
    _farg, fc = _cv.mix_args(str(music) if music else None, str(vwav), total, loud)
    tmp = mp4.with_name(mp4.stem + ".remix.part.mp4")
    argv = ["-y", "-hide_banner", "-loglevel", "error", "-i", str(mp4)]
    if music is not None:
        argv += ["-i", str(music)]
    argv += ["-i", str(vwav), "-map", "0:v", "-c:v", "copy",
             _farg, fc, "-map", "[aout]", "-t", "%.3f" % max(total, 0.1),
             "-ar", str(_cv.RATE), "-ac", "2", "-movflags", "+faststart", str(tmp)]
    r = subprocess.run(["ffmpeg"] + argv, capture_output=True, text=True, timeout=900)
    if r.returncode != 0 or not tmp.is_file() or tmp.stat().st_size < 1024:
        try:
            safe_unlink(tmp)
        except OSError:
            pass
        return {"ok": False, "why": "重混没成：%s" % ((r.stderr or "").strip()[-200:] or "ffmpeg 退出 %s" % r.returncode),
                "voice": vname, "moved": moved}
    bytes_before = mp4.stat().st_size
    kept = ""
    if keep_prev:
        try:
            _pk = "manual"
            st = stash_prev(final_dir, mp4.name, keep_sec=prev_keep_sec(_pk),
                            job_dir=out, mode=_pk)
            kept = (st or {}).get("name") or ""
        except Exception:
            kept = ""
    try:
        os.replace(str(tmp), str(mp4))
    except OSError as e:
        return {"ok": False, "why": "写回成片失败：%s" % str(e)[:120], "voice": vname}
    doc = {"at": time.strftime("%Y-%m-%d %H:%M:%S"), "voice": vname, "rate": vrate,
           "mp4": mp4.name, "bytes_before": bytes_before, "bytes_after": mp4.stat().st_size,
           "lines_n": (vj or {}).get("n"), "speech_sec": (vj or {}).get("speech_sec"),
           "music": (music.name if music else ""), "moved_cache": moved, "kept_prev": kept,
           "ms": int((time.time() - t0) * 1000)}
    try:
        publish.atomic_write_json(audio / "voice_remix.json", doc)
    except Exception:
        pass
    doc["ok"] = True
    return doc
