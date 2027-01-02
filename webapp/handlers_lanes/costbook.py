"""handlers_lanes/costbook.py — 成本账：窗口 / 离线并入 / 历史合并（P191 从 handlers_lanes.py 拆出）。

来源：webapp/handlers_lanes.py 原 L1768–L2460，逐字搬运。唯一改动是把 server 侧的裸名
（jobs / jobs_lock / PROJECT_ROOT / load_config / _json_safe / publish / _jr / _detaicache）
写成 `_deps.xxx`——测试打桩只有 deps 一处落点，拆包不会出现「各持一份副本」。
`tests/_src.py` 的 src_norm() 会把 `_deps.` 前缀剥掉再比，所以按原字面写的静态断言照旧成立。

⚠ 禁止重跑 .tmp/p191_split3.py：一次性迁移脚本，读切前快照；重跑会覆盖此后新增的业务。
"""

from pathlib import Path
import json
import os
import re
import shutil
import time
from .weighthist import _cost_path


def _baseline_last():
    """P131：最近一次两版并排的画质摘要（`logs/long-baseline.json`）。

    为什么不拿"这一条 run 的新片跟上一版比"：一条 run 目录里只留最后一次成片
    （`final/E01.mp4`），没有"上一版 mp4"这个位子——新片与旧片的 SSIM 缺旧片来源，
    算不出来就是算不出来，不能拿编码前后的帧图凑一个数糊上去。所以详情页挂的是
    `tests/lanes/long_baseline.py --compare` 那趟真并排（同一张表、两个参数、
    两版都留着 mp4）留下的摘要；没跑过就返回空，页面照实说"还没跑过"。
    """
    try:
        p = Path(__file__).resolve().parents[2] / "logs" / "long-baseline.json"
        d = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(d, dict):
            return {}
        rows = [r for r in (d.get("rows") or []) if isinstance(r, dict)]
        return {"ok": True, "when": d.get("when") or "",
                # doc 是跑脚本时写的绝对路，页面上不显示绝对路（也免得把本机目录带出去），
                # 只留个名字够人对上"是哪一次"。
                "src": Path(str(d.get("doc") or "")).name,
                "rows": rows}
    except Exception:
        return {}


def _median(sorted_vals):
    """有序数列的中位数（偶数个取中间两个的均值）。空数列给 None，不假装是 0。

    为什么不直接取平均：一条 3.0 秒的探针混进 15 秒级的整片里，平均值会被拉成
    12.x 秒这种"哪个都不是"的数；中位数只会说"这一档一般在 15 秒"。
    """
    try:
        vals = [float(v) for v in (sorted_vals or [])]
    except (TypeError, ValueError):
        return None
    if not vals:
        return None
    n = len(vals)
    mid = n // 2
    return vals[mid] if n % 2 else round((vals[mid - 1] + vals[mid]) / 2.0, 3)


# P139：中位数取哪一段。以前写死"近 5 条"，可桶里那条一年前的记录也算在里头——
# 换过机器、换过素材、换过编码参数之后，"这一档一般 25 秒"就可能是一年前的 25 秒。
_COST_WINS = {"n5": ("n", 5), "n10": ("n", 10), "d3": ("d", 3)}


def cost_window(win):
    """"n5" / "n10" / "d3" → (模式, 数量)。不认识的退回 n5，不抛。"""
    return _COST_WINS.get(str(win or "n5").strip().lower(), ("n", 5))


def codev_cost_doc(limit=10, path=None, win="n5", kind=""):
    """P132：服务端成本账（`logs/codev-cost.json`）的读法。

    表单里的「比上次提交」原来只认浏览器 localStorage——换浏览器、换机器就丢，
    换个人接手更是从零开始。这份账由 C6 出片成功后追加，按「清晰度档|降噪档」分桶，
    每桶只留最近 10 次（账本不该无限长，理由同访问账）。
    返回 `{"has":bool, "buckets":{key:[{at,job,sec,mb}]}, "at":..., "last":{key:{...}}}`；
    文件缺/坏一律返回空壳，页面照实说"服务端还没有这一档的记录"。

    P136：`path` 只为单测能把账指向临时文件——真账是唯一那份历史，
    验证「建议值怎么算」不该拿它来改。不传就是原来的固定路径。
    """
    try:
        p = Path(path) if path else (Path(__file__).resolve().parents[2]
                                     / "logs" / "codev-cost.json")
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        d = None
    if not isinstance(d, dict):
        return {"has": False, "buckets": {}, "at": "", "last": {}}
    b = d.get("buckets") if isinstance(d.get("buckets"), dict) else {}
    # P140：账里混着整片和试片。P133 起第三段键已经把两者分进不同的桶，但同一个桶里
    # 仍可能同时有 40 秒的整片和 1 秒的探针——"这一档一般 20 秒"到底是哪种片子的 20 秒，
    # 光看桶名分不出来。这里给一个口径开关：只算整片 / 只算试片 / 都算。
    # 老账没记 `kind` 的按 `cost_kind(sec)` 现算——那是同一把尺子（`_TRY_SEC`），不是猜。
    try:
        from lanes import codev as _ckd
        _kf = _ckd.cost_kind
    except Exception:                            # noqa: BLE001
        _kf = lambda _x: "full"                 # noqa: E731
    _kind = str(kind or "").strip().lower()
    if _kind not in ("full", "try"):
        _kind = ""
    _kcount = {}
    out = {}
    for k, arr in b.items():
        if not isinstance(arr, list):
            continue
        rows = [r for r in arr if isinstance(r, dict) and r.get("sec") is not None]
        nf = nt = 0
        for r in rows:
            kk = str(r.get("kind") or "").strip().lower() or _kf(r.get("sec"))
            if kk == "try":
                nt += 1
            else:
                nf += 1
        if rows:
            _kcount[str(k)] = {"full": nf, "try": nt}
        if _kind:
            rows = [r for r in rows
                    if (str(r.get("kind") or "").strip().lower() or _kf(r.get("sec"))) == _kind]
        if rows:
            out[str(k)] = rows[-max(1, int(limit)):]
    last = {}
    for k, rows in out.items():
        r = rows[-1]
        # P134：`last` 原来是"桶里最后一条"，噪声大——一条 3 秒探针就能把
        # 「比上次提交多 28 秒」这种结论带偏（P133 已经见过探针数污染账本）。
        # 改成**同桶最近 5 条的中位数**，并把样本数写出来：n 就是"这个数是几条算出来的"，
        # 一条时它仍是那一条（页面照旧会说"还不好比快慢"），三条时就敢给数了。
        # 最后一条的真值仍然给，放在 `newest` 里——"最近一次到底多少"和
        # "这一档一般多少"是两个问题，不能只留一个。
        # P139：取哪一段交给页面定（近 5 条 / 近 10 条 / 近 3 天）。桶里最多 10 条，
        # 所以"近 10 条"就是把桶用满；"近 3 天"会把三天前的记录剔出去——那才是
        # 真正想问的"我最近这一档一般多少"，而不是"历史上这一档一般多少"。
        _mode, _amt = cost_window(win)
        _fb = False
        if _mode == "d":
            _cut = time.time() - _amt * 86400.0
            _win = [x for x in rows
                    if (_epoch_of_at(x.get("at")) is not None
                        and float(_epoch_of_at(x.get("at"))) >= _cut)]
            if not _win:
                # 三天里一条都没有：照实报最近那一条，别拿一个月前的数糊人
                _win = rows[-1:]
                _fb = True
        else:
            _win = rows[-max(1, int(_amt)):]
        _secs = sorted(float(x.get("sec") or 0) for x in _win)
        _mbs = sorted(float(x.get("mb") or 0) for x in _win)
        last[k] = {"sec": _median(_secs), "mb": _median(_mbs),
                   "at": r.get("at") or "", "job": r.get("job") or "",
                   "n": len(_win), "rows": len(rows), "win": str(win or "n5"),
                   "win_mode": _mode, "win_n": int(_amt), "fallback": _fb,
                   "newest": {"sec": r.get("sec"), "mb": r.get("mb"),
                              "at": r.get("at") or "", "job": r.get("job") or ""}}
    # P136：逐镜比预算这一格原来只有占位符 "90"。占位符不是依据——它是上一次
    # 谁随手填的数。这一条用真跑出来的账算一个建议值：把各桶条目里记着
    # `bms`/`bn`（逐镜那一段用了多少毫秒、比了几镜）的挑出来，算「每镜多少毫秒」
    # 的中位数，再乘本桶典型镜数，就是"按你的片子，全镜比一遍大概要多少秒"。
    # 只要 1 条就给（页面写明"只 1 条真跑"）：第一次跑完就能有个数，
    # 比让人从 90 猜强；样本越攒越准，`n` 就是它的可信度。
    _ssim = {"n": 0, "ms_per_shot": None, "shots": None, "suggest": None}
    _per, _shots = [], []
    for _k, _rows in out.items():
        for _r in _rows:
            try:
                _bm = int(_r.get("bms") or 0)
                _bn = int(_r.get("bn") or 0)
            except (TypeError, ValueError):
                continue
            if _bm > 0 and _bn > 0:
                # 只认"全比了"的那种：`bn < ball` 说明中途停手（预算不够 / 超时降级），
                # 那是"用满了上限"的数，不是"一镜要多久"的数——拿它算建议值，
                # 下一次的建议会越算越小，因为建议值自己把它压下去了。
                _ball = int(_r.get("ball") or 0)
                if _ball and _bn < _ball:
                    continue
                _per.append(_bm / float(_bn))
                _shots.append(_ball or _bn)
    if _per:
        _ssim["n"] = len(_per)
        _ssim["ms_per_shot"] = round(_median(sorted(_per)), 1)
        _ssim["shots"] = _median(sorted(_shots)) if _shots else None
        _sug = (_ssim["ms_per_shot"] / 1000.0) * float(_ssim["shots"] or 1) * 1.6
        # 1.6 是余量：中位数只说"一般"，而预算是"不许超"的那条线。上界 600 秒是
        # 因为再大就等于没设（真跑 40 秒 8 镜的片子，全镜比也就几秒到十几秒）。
        _ssim["suggest"] = int(max(5.0, min(600.0, round(_sug / 5.0) * 5.0)))
    # P137：账里混着"秒数和体积对不上"的条目。中位数是拿这些条目算的——
    # 一条"25 秒的片子只记 0.002 兆"混进来，读出来的"这一档一般多少兆"就废了。
    # 这里只做体检（列出可疑项与理由），删不删由人在页面上勾。
    _bad = cost_bad_rows(out)
    # P138：P137 起"没工作号的账"改写另一本（`logs/codev-cost-test.json`）。
    # 分开之后立刻会冒出一个新问题：人试完一条片，发现真账里没有它——以为记账坏了。
    # 所以真账这边要把另一本也报出来（条数与逐条），页面上一行小字交代它去了哪儿，
    # 顺带给两个动作：全部剔掉 / 并入真账（都要二次确认）。
    _anon = cost_anon_doc(limit=40)
    # P141：另一本账里"同桶同种片子"有几条。切到「只算试片」发现空时，
    # 页面要靠它把"在哪儿、有几条"说出来——不然那句话到此为止。
    _anon_k = cost_anon_kind_counts()
    return {"has": bool(_kcount), "buckets": out, "at": d.get("at") or "", "last": last,
            "ssim": _ssim, "bad": _bad, "bad_n": len(_bad), "anon": _anon,
            # P139：把"这次用的是哪一段"一起回去，页面才不用自己猜
            "win": str(win or "n5"), "wins": sorted(_COST_WINS.keys()),
            # P140：这次只算了哪一种片子。`kind_n` 是过滤前的计数——人切到「只看试片」
            # 发现空的时候，得能看见"这一档其实有 10 条，全在整片那头"。
            "kind": _kind, "kinds": ["", "full", "try"], "kind_n": _kcount,
            # P141：同一档的另一种片子，在离线账里有几条（按桶按 kinds 分）
            "elsewhere": {"by_bucket": _anon_k,
                          "n": sum(v["full"] + v["try"] for v in _anon_k.values())}}


# P138：离线账（`logs/codev-cost-test.json`）在页面上的读法。
# 真账只认带工作号的记录；没有工作号的那些（离线跑 / 试片脚本 / 单测）现在写在这里。
# 它们照样能查——"我刚才那条试片跑了 3 秒 / 2 KB"这种事只有这里说得清。
def _cost_test_path(test_path=None):
    if test_path:
        return Path(test_path)
    return Path(__file__).resolve().parents[2] / "logs" / "codev-cost-test.json"


def cost_anon_doc(limit=40, test_path=None):
    """离线账的摘要：按桶数一遍 + 逐条（最新的在前，最多 limit 条）。不动盘。"""
    p = _cost_test_path(test_path)
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"has": False, "n": 0, "buckets": {}, "rows": [], "file": p.name}
    if not isinstance(d, dict):
        return {"has": False, "n": 0, "buckets": {}, "rows": [], "file": p.name}
    b = d.get("buckets") if isinstance(d.get("buckets"), dict) else {}
    cnt, rows = {}, []
    for k, arr in b.items():
        if not isinstance(arr, list):
            continue
        cnt[str(k)] = len(arr)
        for r in arr:
            if not isinstance(r, dict):
                continue
            rows.append({"bucket": str(k), "at": str(r.get("at") or ""),
                         "sec": r.get("sec"), "mb": r.get("mb"),
                         "job": str(r.get("job") or "")})
    rows.sort(key=lambda x: x["at"], reverse=True)
    return {"has": bool(cnt), "n": sum(cnt.values()), "buckets": cnt,
            "rows": rows[:max(1, int(limit))], "at": d.get("at") or "", "file": p.name}


# P141：离线账按「桶 + 整片/试片」再数一遍。
# 用途只有一个：人切到「只算试片」发现真账里是空的，页面说"这一档不在这本账里"——
# 这句话到此为止，人接着要问的是"那它在哪"。那几条就在另一本账里（没工作号的那些），
# 这里提前数好，页面才能把"在哪、有几条"说出来，而不是让人自己去猜。
# 键是 `画幅|降噪|种类`（P133 起第三段），所以按前两段聚回来：
# 页面问的永远是"这一档（画幅+降噪）里整片几条、试片几条"，不是某一段键。
def cost_anon_kind_counts(test_path=None):
    """`{"画幅|降噪": {"full": n, "try": n}}`。读不动盘就返回空字典，不抛。"""
    p = _cost_test_path(test_path)
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}
    b = d.get("buckets") if isinstance(d, dict) and isinstance(d.get("buckets"), dict) else {}
    try:
        from lanes import codev as _ckd
        _kf = _ckd.cost_kind
    except Exception:                            # noqa: BLE001
        _kf = lambda _x: "full"                 # noqa: E731
    out = {}
    for k, arr in b.items():
        if not isinstance(arr, list):
            continue
        parts = str(k).split("|")
        kb = parts[2].strip().lower() if len(parts) >= 3 else ""
        base = ("|".join(parts[:2]) if len(parts) >= 3 else str(k))
        if kb in ("full", "try"):
            pass
        else:
            kb = ""
        for r in arr:
            if not isinstance(r, dict) or r.get("sec") is None:
                continue
            # 键上有种类就以键为准（P133 起的账就是这么分的）；老账没有第三段才按秒数现算
            kk = kb or str(r.get("kind") or "").strip().lower() or _kf(r.get("sec"))
            cell = out.setdefault(base, {"full": 0, "try": 0})
            if kk == "try":
                cell["try"] += 1
            else:
                cell["full"] += 1
    return {k: v for k, v in out.items() if v["full"] or v["try"]}


# P139：离线账里那一条，究竟是"哪一趟跑出来的"。
# 离线账只记了桶、时刻、秒、兆，没记工作号——于是"这条 25 秒的账是哪条片子"根本无从查起。
# 但产出目录的名字本身就带起跑时刻：`run-<epoch>-<工作号前 8 位>`。扫一层名字就能对上，
# 连 stat 都不用；对上之后再瞄一眼 final 里成片多大，人就能认出是自己的哪一条。
_RUN_DIR_RE = re.compile(r"^run-(\d{10,})-([0-9a-f]{6,})$")
_AT_FMT = "%Y-%m-%d %H:%M:%S"


def _epoch_of_at(at):
    """账里的时刻字符串 → epoch 秒。认"空格"和"T"两种写法，认不出给 None。"""
    s = str(at or "").strip().replace("T", " ")
    for fmt, n in ((_AT_FMT, 19), ("%Y-%m-%d %H:%M", 16)):
        try:
            return time.mktime(time.strptime(s[:n], fmt))
        except Exception:
            continue
    return None


def _run_dirs(root=None, cap=6000):
    """`output/` 一层里所有 run 目录（只解析名字，不 stat、不进子目录）。

    `cap` 是保护：这个目录常年几百个，真涨到几万个时宁可只对前面那批，
    也不能让"查一条账"变成扫全盘。
    """
    base = Path(root) if root else (Path(__file__).resolve().parents[2] / "output")
    out = []
    try:
        it = os.scandir(base)
    except OSError:
        return []
    try:
        for i, e in enumerate(it):
            if i >= int(cap):
                break
            try:
                if not e.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            m = _RUN_DIR_RE.match(e.name)
            if m:
                out.append({"name": e.name, "epoch": int(m.group(1)),
                            "job": m.group(2), "path": e.path})
    except OSError:
        return out
    finally:
        try:
            it.close()
        except Exception:
            pass
    return out


def _mb_txt(v):
    if v is None:
        return "没找到成片"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "没找到成片"
    if f <= 0:
        return "没找到成片"
    return ("%.2f MB" % f) if f < 1 else ("%.1f MB" % f)


def _dir_film_mb(p):
    """这个目录里成片多大（只看 `final/` 一层，取最大的那个 mp4）。拿不到给 None。"""
    try:
        with os.scandir(Path(p) / "final") as it:
            best = 0
            for e in it:
                if not e.name.lower().endswith(".mp4"):
                    continue
                try:
                    best = max(best, e.stat().st_size)
                except OSError:
                    continue
            return round(best / 1048576.0, 3) if best else None
    except OSError:
        return None


def cost_where_trace(bucket="", at="", job="", root=None, window=300, wide=21600):
    # P142：这一趟扫了多少目录、用了多少毫秒。宽窗从 6 小时换到 7 天，代价翻几十倍，
    # 页面上要让人在换之前就看见代价，而不是换完等半秒。
    _t_ms0 = time.time()
    """P139：把一条离线账对回盘上的产出目录，回一句话说清"它是哪一趟跑出来的"。

    `hit` 三种：
      `job`  —— 账里其实记着工作号（少数老账有），直接指到那一条；
      `near` —— 按时刻对上了：那个时刻前后 `window` 秒里起过的跑；
      `none` —— 前后都没有起过跑，多半是单测 / 试片脚本写的（它们不落 run 目录）。
    只读名字与 `final/` 一层的文件名，不动任何账，也不写盘。

    P140：`none` 的时候人是没得到答案的——"5 分钟里没有"只说了近处没有。所以
    再用一个更宽的窗口（`wide`，默认 6 小时）找**最近的一趟**，放在 `widen` 里：
    "最近的一趟是 3 小时前起的"至少能让人把范围缩小到自己那几次试跑上。
    `widen` 只补一句，不改 `verdict`——原来那句话是"这件事怎么查都查不到"的证据。
    """
    t = _epoch_of_at(at)
    runs = _run_dirs(root)
    jid = str(job or "").strip().lower()
    cands = []
    if jid:
        for r in runs:
            if r["job"] == jid or r["name"].endswith("-" + jid):
                cands.append(dict(r, gap=0))
    if not cands and t is not None:
        for r in runs:
            gap = r["epoch"] - t
            if abs(gap) <= int(window):
                cands.append(dict(r, gap=gap))
    cands.sort(key=lambda x: (abs(x.get("gap") or 0), x["name"]))
    for c in cands[:3]:
        c["mb"] = _dir_film_mb(c["path"])
        c.pop("path", None)
    n = len(cands)
    widen = None
    if jid and n:
        c = cands[0]
        hit = "job"
        verdict = ("账里记着工作号 %s：就是 %s，成片 %s"
                   % (jid[:8], c["name"], _mb_txt(c.get("mb"))))
    elif n:
        c = cands[0]
        gap = int(c.get("gap") or 0)
        if abs(gap) <= 5:
            when = "同一秒起的"
        elif gap > 0:
            when = "晚 %d 秒起的" % gap
        else:
            when = "早 %d 秒起的" % (-gap)
        hit = "near"
        verdict = ("这个时刻前后 %d 分钟里起过一次跑：%s（%s），成片 %s"
                   % (max(1, int(window) // 60), c["name"], when, _mb_txt(c.get("mb"))))
        if n > 1:
            verdict += "；同一段里还有 %d 条，最接近的是它" % (n - 1)
    else:
        hit = "none"
        why = ("离线账里没有工作号，这个时刻前后 %d 分钟里也没有起过跑——"
               "多半是单测 / 试片脚本写的账：它们不走提交口，所以不落 run 目录"
               % max(1, int(window) // 60))
        if t is None:
            why = "这条账的时刻读不出来（%s），没法按时刻对目录" % (at or "空")
        verdict = why
        # P140：近处没有，不等于远处也没有。用宽窗找最近的一趟——人问"这是哪一趟"
        # 时，答案"最近的一趟是 4 小时前起的，那条账不是它"比"查不到"有用得多。
        # 只放在 `widen` 里补一句，不改 `verdict`：那句话是"怎么查都查不到"的证据。
        if t is not None and int(wide or 0) > 0:
            _nb = None
            for r in runs:
                gap = r["epoch"] - t
                if abs(gap) > int(wide):
                    continue
                if _nb is None or abs(gap) < abs(_nb.get("gap") or 0):
                    _nb = dict(r, gap=gap)
            if _nb:
                _nb["mb"] = _dir_film_mb(_nb["path"])
                _nb.pop("path", None)
                widen = _nb
    return {"hit": hit, "verdict": verdict, "bucket": str(bucket or ""),
            "at": str(at or ""), "job": jid, "at_ms": (None if t is None else int(t * 1000)),
            "n": n, "cands": cands[:3], "window": int(window), "scanned": len(runs),
            "widen": widen, "wide": int(wide or 0),
            "ms": round((time.time() - _t_ms0) * 1000.0, 1)}


# P137：成本账的体检线。一秒该有多少兆——1080 档实测约 0.13、4K 关降噪约 0.39。
# 取 0.01 做下限：低于它就不是"片子小"，而是"这条记录根本没记成"（实测过
# 25 秒的片记 0.002 兆，是某个中间片段的字节被当成了成片体积）。
COST_MB_PER_SEC_MIN = 0.01


def cost_bad_rows(buckets, min_rate=COST_MB_PER_SEC_MIN):
    """把账里"秒数与体积对不上"的条目挑出来（P137）。不动盘，只列。

    为什么要有这一步：这一档每次出片都追加一条，而中位数是拿整个桶算的。
    混进一条"25 秒 / 0.002 兆"，"这一档一般多少兆"就直接废掉；更糟的是它看起来
    像个合法读数（就是数字小），没人会怀疑。所以体检只说两件事：哪一条、为什么可疑。
    删不删交给人——账是唯一的历史，工具不该自己决定扔哪一条。
    """
    out = []
    for k, rows in (buckets or {}).items():
        if not isinstance(rows, list):
            continue
        for i, r in enumerate(rows):
            if not isinstance(r, dict):
                continue
            try:
                sec = float(r.get("sec") or 0)
                mb = float(r.get("mb") or 0)
            except (TypeError, ValueError):
                continue
            if sec <= 0:
                continue
            # P137：最先判"有没有工作号"。真账里 18 条坏样本一个工作号都没有——
            # 它们是离线跑 / 试片脚本 / 单测留下的账，成片只有个空壳。
            # 先看这一条，页面上的理由才说得准（"体积对不上"只是结果，不是原因）。
            if not str(r.get("job") or "").strip():
                why = "没记工作号（离线 / 试片 / 测试跑混进来的账）"
            elif mb <= 0:
                why = "没记体积（这条当不了中位数样本）"
            elif (mb / sec) < float(min_rate):
                why = "体积与秒数对不上：%.4f 兆/秒" % (mb / sec)
            else:
                continue
            out.append({"bucket": k, "i": i, "at": str(r.get("at") or ""),
                        "job": str(r.get("job") or ""), "sec": round(sec, 3),
                        "mb": round(mb, 4), "why": why})
    out.sort(key=lambda x: (x["bucket"], x["at"]))
    return out


def _bucket_medians(buckets):
    """每个桶的中位数（秒 / 兆）与条数。P139：并账前后各算一次，留进审计。

    为什么非要前后各算一次：并进来的是"当初没记工作号"的账，里面既可能有
    一条像样的正片，也可能是一条 2 KB 的空壳。并完"这一档一般多少"会怎么变，
    现在只有"挤掉几条"这一句——那句话答的是历史长度，不是读数。
    """
    out = {}
    for k, rows in (buckets or {}).items():
        vals = [r for r in (rows or []) if isinstance(r, dict) and r.get("sec") is not None]
        if not vals:
            continue
        out[str(k)] = {"n": len(vals),
                       "sec": _median(sorted(float(x.get("sec") or 0) for x in vals)),
                       "mb": _median(sorted(float(x.get("mb") or 0) for x in vals))}
    return out


def cost_absorb_rows(picks=None, confirm=False, test_path=None, real_path=None):
    """P138：把离线账里的条目并入真账。`confirm=False` 只回"要搬哪几条"。

    为什么需要这一步：P137 把"没工作号的账"分到另一本之后，那些账里也可能有
    值得留的真数据——比如早先命令行跑的一条 15 秒正片，只是当时没带工作号。
    一刀切"全部剔掉"是把有用的东西也扔了；所以给两条路：剔掉，或者并进来。
    并入要人点两次，理由和剔账一样：这是覆盖写，一次动账。

    去重键是（桶, 时刻, 工作号, 秒, 兆）。同一趟跑写两遍没有意义，
    而两份账本来就可能有"同一趟记了两处"的历史。并入后目标桶照旧只留最近 10 条，
    被挤掉的条数会写进回执——不吭声地把旧账顶掉，等于偷偷改历史。
    """
    from lanes import codev as _cvd
    keep = int(getattr(_cvd, "_COST_KEEP", 10) or 10)
    rp = _cost_path() if not real_path else Path(real_path)
    tp = _cost_test_path(test_path)
    try:
        rdoc = json.loads(rp.read_text(encoding="utf-8"))
    except Exception:
        rdoc = {}
    try:
        tdoc = json.loads(tp.read_text(encoding="utf-8"))
    except Exception:
        return {"ok": False, "why": "离线账读不出来（还没跑过离线 / 试片？）"}
    if not isinstance(tdoc, dict) or not isinstance(rdoc, dict):
        return {"ok": False, "why": "账不是一份对象"}
    tb = tdoc.get("buckets") if isinstance(tdoc.get("buckets"), dict) else {}
    rb = rdoc.get("buckets") if isinstance(rdoc.get("buckets"), dict) else {}
    want = None
    if picks:
        want = set()
        for x in (picks or []):
            if isinstance(x, dict):
                want.add((str(x.get("bucket") or ""), str(x.get("at") or ""),
                          str(x.get("job") or "")))
    move, miss, left = [], [], {}
    for k, rows in tb.items():
        if not isinstance(rows, list):
            left[k] = rows
            continue
        keep_rows = []
        for r in rows:
            key = (str(k), str((r or {}).get("at") or ""), str((r or {}).get("job") or ""))
            if want is not None and key not in want:
                keep_rows.append(r)
                continue
            move.append({"bucket": str(k), "at": key[1], "job": key[2],
                         "sec": (r or {}).get("sec"), "mb": (r or {}).get("mb")})
        left[k] = keep_rows
    if want is not None:
        got = set((m["bucket"], m["at"], m["job"]) for m in move)
        for w in want - got:
            miss.append({"bucket": w[0], "at": w[1], "job": w[2]})
    if not move:
        return {"ok": False, "why": "离线账里没有可并的条目", "miss": miss}
    # 去重 + 合并
    new_real, skip, squeezed = dict(rb), 0, 0
    for m in move:
        arr = new_real.get(m["bucket"]) if isinstance(new_real.get(m["bucket"]), list) else []
        dup = any(isinstance(x, dict)
                  and str(x.get("at") or "") == m["at"]
                  and str(x.get("job") or "") == m["job"] and not str(x.get("job") or "").strip()
                  and float(x.get("sec") or 0) == float(m["sec"] or 0)
                  and float(x.get("mb") or 0) == float(m["mb"] or 0)
                  for x in arr)
        if dup:
            skip += 1
            continue
        rec = {"at": m["at"], "job": m["job"], "sec": m["sec"], "mb": m["mb"]}
        if m.get("sec") is not None:
            try:
                rec["kind"] = _cvd.cost_kind(m.get("sec"))
            except Exception:
                rec["kind"] = ""
        before = len(arr)
        arr = (arr + [rec])[-keep:]
        squeezed += max(0, before + 1 - len(arr))
        new_real[m["bucket"]] = arr
    out = {"ok": True, "dry_run": not bool(confirm), "move_n": len(move) - skip,
           "skip_n": skip, "squeezed_n": squeezed, "will": move[:40], "miss": miss,
           "at": time.strftime("%Y-%m-%d %H:%M:%S"), "backup": "", "backup_test": "",
           "audit": "", "buckets_after": {k: (len(v) if isinstance(v, list) else 0)
                                          for k, v in new_real.items()},
           # P139：并之前 / 并之后各算一次中位数。带 `n` 是因为"3 条算的中位数"
           # 和"10 条算的中位数"不是一个东西——并完条数变了，读数变了也正常。
           "median_before": _bucket_medians(rb), "median_after": _bucket_medians(new_real)}
    if not confirm:
        return out
    try:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        if rp.is_file():
            bak = rp.parent / ("codev-cost.bak-%s.json" % stamp)
            shutil.copy2(str(rp), str(bak))
            out["backup"] = bak.name
        if tp.is_file():
            bakt = tp.parent / ("codev-cost-test.bak-%s.json" % stamp)
            shutil.copy2(str(tp), str(bakt))
            out["backup_test"] = bakt.name
        tmp = rp.with_name(rp.name + ".part")
        tmp.write_text(json.dumps({"v": 1, "buckets": new_real,
                                   "at": time.strftime("%Y-%m-%d %H:%M:%S")},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(str(tmp), str(rp))
        tmp2 = tp.with_name(tp.name + ".part")
        tmp2.write_text(json.dumps({"v": 1, "buckets": left,
                                    "at": time.strftime("%Y-%m-%d %H:%M:%S")},
                                   ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(str(tmp2), str(tp))
    except Exception as e:                       # noqa: BLE001
        return {"ok": False, "why": "写账失败：%s" % str(e)[:120]}
    try:
        ap = rp.parent / "codev-cost-merge.json"
        hist = []
        try:
            hist = json.loads(ap.read_text(encoding="utf-8")) or []
        except Exception:
            hist = []
        if not isinstance(hist, list):
            hist = []
        hist.append({"at": out["at"], "dry": False, "absorb": move[:40],
                     "backup": out["backup"], "backup_test": out["backup_test"],
                     # P140：挤掉几条、跳过几条也记下来。P139 只记了中位数前后，
                     # 翻历史时"这次并进来 8 条、挤掉 8 条旧的"这个数还得能从别处推，
                     # 而它是"这条历史到底动了多少"的唯一直接答案。
                     "move_n": out.get("move_n"), "squeezed_n": out.get("squeezed_n"),
                     "skip_n": out.get("skip_n"),
                     # P139：审计里也要有读数变化，否则翻账时只能看到"挤掉几条"
                     "median_before": out.get("median_before") or {},
                     "median_after": out.get("median_after") or {}})
        ap.write_text(json.dumps(hist[-40:], ensure_ascii=False, indent=1), encoding="utf-8")
        out["audit"] = ap.name
    except Exception:
        pass
    return out


# P140：账动过的历史。`logs/codev-cost-merge.json` 从 P135 起就在写，但页面上
# 一直没有出口——它的用途只有"翻账时核对"，而翻账恰恰是没有出口就做不到的事。
# 三种条目混在一份文件里（真的并过离线账 / 剔过坏条目 / 把旧键重新分桶），
# 这里统一成一行一条：什么时候、动的哪一种、动了几条、这一档一般从多少变成多少。
_MERGE_KIND_TXT = {"absorb": "并入离线账", "drop": "剔掉坏条目", "rebucket": "旧键重新分桶"}
_MERGE_AUDIT_NAME = "codev-cost-merge.json"


def cost_merge_hist(limit=20, path=None):
    """P140：账动过的历史（最新在上）。只读，不动盘。

    为什么值得单独做一个出口：账会变（并、剔、分桶），而"为什么这一档的数变了"
    是事后才问的问题。审计文件里记着每一笔，但那是 JSON，翻起来要开编辑器；
    这里只挑四个数出来：动了几条、挤掉几条、并前中位数、并后中位数。
    老条目没记挤掉几条（P139 之前没写这个字段）就留 None——页面不显示，不编造。
    """
    p = Path(path) if path else (
        Path(__file__).resolve().parents[2] / "logs" / _MERGE_AUDIT_NAME)
    try:
        hist = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        hist = None
    if not isinstance(hist, list):
        return {"has": False, "n": 0, "rows": [], "file": p.name}
    rows = []
    for e in hist:
        if not isinstance(e, dict):
            continue
        if isinstance(e.get("absorb"), list):
            kind, n = "absorb", len(e["absorb"])
        elif isinstance(e.get("dropped"), list):
            kind, n = "drop", len(e["dropped"])
        elif isinstance(e.get("plan"), list):
            kind = "rebucket"
            n = sum(int(x.get("n") or 0) for x in e["plan"] if isinstance(x, dict))
        else:
            continue
        rows.append({"at": str(e.get("at") or ""), "kind": kind,
                     "kind_txt": _MERGE_KIND_TXT.get(kind, kind), "n": n,
                     "squeezed_n": e.get("squeezed_n"),
                     "backup": str(e.get("backup") or ""),
                     "median_before": e.get("median_before") or {},
                     "median_after": e.get("median_after") or {}})
    rows.reverse()
    return {"has": bool(rows), "n": len(rows), "rows": rows[:max(1, int(limit))],
            "file": p.name}


# P142：列表行高也入账。骨架是"真数据回来之前先铺几行"，所以它的高度只能来自
# "这一路真行有多高"；而真行高会跟着内容变（带旁白标的行比纯标题行高一半），
# 写死 89 就永远只对得上四分之一。让页面每次画完量一次、记一笔，骨架按账取众数。
ROWEIGHT_KEEP = 6


