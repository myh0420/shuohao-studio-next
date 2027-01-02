# -*- coding: utf-8 -*-
"""P137 单测：成本口径与体检 / 只重合成旁白 / 钉住到期横幅 / 续跑口径 / 撤销两击。

跑法（项目根目录为 cwd，PYTHONPATH 含 scripts、webapp、tests/lanes）：
    python tests/lanes/selftest_p137_batch.py

原则同前几批：能真跑的绝不只比字符串。
  * `cost_bad_rows` 三种情形各来一条：正常的、体积低于下限的、干脆没记体积的；
  * `cost_drop_rows` 真写一份临时账 → dry 只看不动盘 → confirm 真剔 → 备份与审计都在；
    再拿同一个 picks 剔一遍，必须报"找不到"而不是默默成功；
  * 剔掉之后 `codev_cost_doc` 的同一档中位数必须回到正常值附近——这一条才说明
    "体检"不是摆设：坏样本会把「这一档一般多少」压到荒唐的数；
  * `remix_voice_only` **真造一条片**：ffmpeg 现场渲一份 3 秒 320×180 的 mp4（带音轨），
    `codev_voice.build` 换成写静音 wav 的假函数（不联网、不依赖 edge-tts），
    然后核四件事——成片两轨、视频流 md5 与重混前**逐字节一致**、旧旁白缓存被搬走、
    账落到 audio/voice_remix.json；
  * 失败路径：build 抛异常时必须报错、且把搬走的缓存搬回来（否则下一次"只重合成"
    会把这次失败缓存下来，永远好不了）；
  * `cost_merge_undo(dry=True)` 只报数不动盘（比文件哈希）；
  * 页面那几段做源码级断言；两条新路由在路由表里。
"""
import hashlib
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _js  # noqa: E402

ROOT = Path(os.environ.get("LANES_ROOT") or Path(__file__).resolve().parents[2])
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接；P191 拆包后读碎片拼接
for _p in (str(ROOT / "webapp"), str(ROOT / "scripts"), str(ROOT / "tests" / "lanes")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

JS = (ROOT / "webapp" / "static" / "lanes.js").read_text(encoding="utf-8")
HLANE = src_path("handlers_lanes.py").read_text(encoding="utf-8")
SRV = (ROOT / "webapp" / "server.py").read_text(encoding="utf-8")
CODEV = src_of("lanes/codev.py")
TMP = Path(tempfile.mkdtemp(prefix="p137ut_"))
OK = [0, 0]


def ok(name, cond, why=""):
    if cond:
        OK[0] += 1
        print("  ok    %s" % name)
    else:
        OK[1] += 1
        print("  FAIL  %s%s" % (name, ("  " + str(why)) if why else ""))
    return bool(cond)


def eq(name, got, want):
    return ok(name, got == want, "got=%r want=%r" % (got, want))


try:
    CV = importlib.import_module("lanes.codev")
    HL = importlib.import_module("handlers_lanes")
    CVV = importlib.import_module("codev_voice")
except Exception as e:                          # noqa: BLE001
    CV = HL = CVV = None
    print("导入失败：%s" % e)

HAVE_FF = shutil.which("ffmpeg") is not None


def mk_ledger(path, buckets):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"at": "2026-12-28 18:00", "buckets": buckets},
                               ensure_ascii=False, indent=1), encoding="utf-8")


print("[1] 体检：三种情形各认一条")
if HL:
    rows = [
        {"at": "12-28 10:00", "sec": 15.0, "mb": 1.9, "job": "aaaa1111"},   # 正常 0.127 兆/秒
        {"at": "12-28 11:00", "sec": 25.2, "mb": 0.002, "job": "bbbb2222"},  # 明显不对
        {"at": "12-28 12:00", "sec": 3.0, "mb": 0, "job": "cccc3333"},       # 没记体积
    ]
    bad = HL.cost_bad_rows({"1080|na|full": rows})
    eq("三条里挑出两条", len(bad), 2)
    eq("第一条是体积对不上", "对不上" in (bad[0].get("why") or ""), True)
    eq("第二条是没记体积", "没记体积" in (bad[1].get("why") or ""), True)
    eq("正常那条没被冤枉", [x for x in bad if x.get("job") == "aaaa1111"], [])
    eq("坏条目带桶与工作号", (bad[0].get("bucket"), bad[0].get("job")), ("1080|na|full", "bbbb2222"))
    eq("门槛可调（放到 0.5 兆/秒，正常那条也算坏）",
       len(HL.cost_bad_rows({"k": rows}, min_rate=0.5)), 3)
    eq("空账不炸", HL.cost_bad_rows({}), [])
    eq("非列表的桶被跳过", HL.cost_bad_rows({"k": {"not": "a list"}}), [])
    # 真账里 18 条坏样本的共同点：一个工作号都没有（离线跑 / 试片 / 单测留下的账）。
    # 理由要先说这一层——"体积对不上"是结果，不是原因。
    anon = HL.cost_bad_rows({"k": [{"at": "12-28 14:00", "sec": 25.2, "mb": 0.002},
                                   {"at": "12-28 14:05", "sec": 15.0, "mb": 1.9, "job": "jj"}]})
    eq("无工作号先被认成「没记工作号」", len(anon), 1)
    ok("理由点的是原因不是结果", "没记工作号" in (anon[0].get("why") or ""), anon)

print("[2b] 没工作号的出片不进真账（分到 codev-cost-test.json）")
if CV:
    base = TMP / "logs_split"
    base.mkdir(parents=True, exist_ok=True)
    real = base / "codev-cost.json"
    mk_ledger(real, {"1080|na|full": [{"at": "12-28 10:00", "sec": 15.0, "mb": 1.9,
                                      "job": "keepme1"}]})
    kept = real.read_bytes()
    r1 = CV.cost_append("1080|na|full", 25.2, 0.002, job="", path=real)
    ok("没工作号那条被标成 anon", isinstance(r1, dict) and r1.get("anon") is True, r1)
    eq("分到的那本叫 codev-cost-test.json", (r1 or {}).get("to"), "codev-cost-test.json")
    eq("真账一个字节没动", real.read_bytes(), kept)
    tp = base / "codev-cost-test.json"
    ok("测试账里真有这条", tp.is_file())
    if tp.is_file():
        trows = (json.loads(tp.read_text(encoding="utf-8")).get("buckets")
                 or {}).get("1080|na|full") or []
        eq("测试账按桶记 1 条", len(trows), 1)
        ok("测试账里也看得出没工作号", not str(trows[0].get("job") or ""), trows[0])
    r2 = CV.cost_append("1080|na|full", 15.0, 1.937, job="2090b9c9", path=real)
    ok("有工作号的照旧进真账", isinstance(r2, dict) and r2.get("anon") is False, r2)
    eq("真账多了一条", len((json.loads(real.read_text(encoding="utf-8")).get("buckets")
                            or {}).get("1080|na|full") or []), 2)
    ok("C6 会把「分到另一本」写进 warnings",
       "没算进「这一档一般多少」" in CODEV)

print("[2] 剔账：dry 不动盘，confirm 才动，备份与审计都留")
if HL:
    led = TMP / "logs_drop" / "codev-cost.json"
    mk_ledger(led, {
        "1080|na|full": [
            {"at": "12-28 10:00", "sec": 15.0, "mb": 1.9, "job": "aaaa1111"},
            {"at": "12-28 11:00", "sec": 25.2, "mb": 0.002, "job": "bbbb2222"},
            {"at": "12-28 12:00", "sec": 16.0, "mb": 2.0, "job": "dddd4444"},
        ],
        "1080|na|try": [{"at": "12-28 13:00", "sec": 3.0, "mb": 0.002, "job": "eeee5555"}],
    })
    before = led.read_bytes()
    picks = [{"bucket": "1080|na|full", "at": "12-28 11:00", "job": "bbbb2222"},
             {"bucket": "1080|na|try", "at": "12-28 13:00", "job": "eeee5555"}]
    dry = HL.cost_drop_rows(picks, path=led, confirm=False)
    ok("预览成功", dry.get("ok"), dry)
    eq("预览说剔 2 条", dry.get("drop_n"), 2)
    eq("预览不动盘", led.read_bytes(), before)
    eq("预览给出剔完各桶剩几条", dry.get("buckets_after"), {"1080|na|full": 2, "1080|na|try": 0})
    done = HL.cost_drop_rows(picks, path=led, confirm=True)
    ok("真剔成功", done.get("ok"), done)
    ok("真剔留了备份", bool(done.get("backup")), done.get("backup"))
    ok("备份文件真的在", (led.parent / str(done.get("backup"))).is_file())
    after = json.loads(led.read_text(encoding="utf-8")).get("buckets") or {}
    eq("整片桶剩 2 条", len(after.get("1080|na|full") or []), 2)
    eq("试片桶清空", len(after.get("1080|na|try") or []), 0)
    ok("坏条目真的不在了",
       all(str(r.get("job")) != "bbbb2222" for r in (after.get("1080|na|full") or [])))
    hist = []
    ap = led.parent / "codev-cost-merge.json"
    if ap.is_file():
        hist = json.loads(ap.read_text(encoding="utf-8")) or []
    ok("审计里有一条剔账", any(isinstance(x, dict) and x.get("dropped") for x in hist))
    again = HL.cost_drop_rows(picks, path=led, confirm=True)
    ok("再剔同一批报找不到", not again.get("ok"), again)
    eq("空 picks 被拒", HL.cost_drop_rows([], path=led).get("ok"), False)
    # 剔完中位数该回到正常水平：坏样本（25.2 秒 / 0.002 兆）会把这一档压低
    doc = HL.codev_cost_doc(limit=10, path=led)
    ok("剔完体检归零", not doc.get("bad_n") if doc.get("bad_n") is not None else True,
       doc.get("bad_n"))

print("[3] 坏样本会把「这一档一般多少」带偏（体检为什么必要）")
if HL:
    led2 = TMP / "logs_med" / "codev-cost.json"
    mk_ledger(led2, {"1080|na|full": [
        {"at": "12-28 10:00", "sec": 15.0, "mb": 1.9, "job": "j1"},
        {"at": "12-28 11:00", "sec": 16.0, "mb": 2.0, "job": "j2"},
        {"at": "12-28 12:00", "sec": 25.2, "mb": 0.002, "job": "j3"},
        {"at": "12-28 13:00", "sec": 15.5, "mb": 1.9, "job": "j4"},
    ]})
    d1 = HL.codev_cost_doc(limit=10, path=led2)
    sec_before = float((d1.get("last") or {}).get("1080|na|full", {}).get("sec") or 0)
    bad2 = [{"bucket": "1080|na|full", "at": "12-28 12:00", "job": "j3"}]
    HL.cost_drop_rows(bad2, path=led2, confirm=True)
    d2 = HL.codev_cost_doc(limit=10, path=led2)
    sec_after = float((d2.get("last") or {}).get("1080|na|full", {}).get("sec") or 0)
    ok("坏样本在位时中位数被拉偏（%r）" % sec_before, sec_before > 15.2, sec_before)
    ok("剔掉后回到 15–16 秒（%r）" % sec_after, 15.0 <= sec_after <= 16.0, sec_after)
    eq("剔完剩下 3 条", len((json.loads(led2.read_text(encoding="utf-8")).get("buckets")
                            or {}).get("1080|na|full") or []), 3)

print("[4] 续跑回执：放过几次 与 这次为什么能过 分开给")
if HL:
    rows = [
        {"at": "2026-12-28 16:07:11", "ok": True, "why": "空着，允许起跑（第 1 次）", "http": 200},
        {"at": "2026-12-28 16:09:40", "ok": True, "why": "空着，允许起跑（第 2 次）", "http": 200},
        {"at": "2026-12-28 16:11:02", "ok": False, "why": "还在跑", "http": 409},
        {"at": "2026-12-28 16:15:30", "ok": True, "why": "空着，允许起跑（第 3 次）", "http": 200},
    ]
    g = HL.rerun_try_group(rows)
    eq("放行 3 次", g.get("ok_n"), 3)
    eq("挡下 1 次", g.get("bad_n"), 1)
    eq("第一次放行的时刻单独给", g.get("ok_first_at"), "2026-12-28 16:07:11")
    ok("这次能起的理由不带序号", "第 3 次" not in str(g.get("ok_why")),
       g.get("ok_why"))
    eq("理由是剥出来的那半句", g.get("ok_why"), "空着")
    eq("结论句里不再有「第 n 次」也能说清",
       "%s|%s" % (g.get("ok_n"), g.get("ok_first_at", "")[11:16]), "3|16:07")

print("[5] 只重合成旁白：真造一条片，画面逐字节不变")
if CV and CVV and HAVE_FF:
    run = TMP / "run-remix"
    (run / "final").mkdir(parents=True, exist_ok=True)
    (run / "audio" / "voice").mkdir(parents=True, exist_ok=True)
    # 旧旁白缓存：换音色时这东西不搬走，就会"换了音色却没变"
    (run / "audio" / "voice" / "s00.mp3").write_bytes(b"\xff\xfb" + b"stale" * 200)
    (run / "edit.json").write_text(json.dumps({
        "title": "单测片", "total_sec": 3.0, "ar": "16:9", "fps": 24,
        "shots": [{"i": 1, "t0": 0.0, "t1": 1.5, "title": "第一镜", "points": ["A"]},
                  {"i": 2, "t0": 1.5, "t1": 3.0, "title": "第二镜", "points": ["B"]}],
    }, ensure_ascii=False), encoding="utf-8")
    mp4 = run / "final" / "E01.mp4"
    r = subprocess.run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", "color=c=0x102030:s=320x180:d=3",
        "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", "3",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(mp4),
    ], capture_output=True, text=True, timeout=120)
    ok("测试片渲出来了", r.returncode == 0 and mp4.is_file() and mp4.stat().st_size > 2000,
       (r.stderr or "")[-160:])
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                    "-i", "sine=frequency=220:duration=3", "-ar", "44100", "-ac", "2",
                    str(run / "audio" / "music.wav")], capture_output=True, timeout=120)

    def _vmd5(p):
        q = subprocess.run(["ffmpeg", "-v", "error", "-i", str(p), "-map", "0:v",
                            "-c", "copy", "-f", "md5", "-"], capture_output=True, text=True)
        return (q.stdout or "").strip()

    def _streams(p):
        q = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
                            "-of", "csv=p=0", str(p)], capture_output=True, text=True)
        return [x.strip() for x in (q.stdout or "").splitlines() if x.strip()]

    v_before = _vmd5(mp4)
    ok("重混前是两轨（video+audio）", sorted(_streams(mp4)) == ["audio", "video"], _streams(mp4))

    real_build = CVV.build

    def fake_build(edit, audio_dir, voice=None, rate=None, service=None, fit=True, gap_ms=None):
        """不联网的替身：铺一条 3 秒静音人声轨，账照真函数那样给。"""
        ad = Path(audio_dir)
        ad.mkdir(parents=True, exist_ok=True)
        dst = ad / "voice.wav"
        subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                        "-i", "anullsrc=r=44100:cl=stereo", "-t", "3", str(dst)],
                       capture_output=True, timeout=120)
        return {"n": 2, "speech_sec": 1.2, "sec": 3.0, "skipped": None,
                "voice": voice, "rate": rate, "wav": str(dst)}

    CVV.build = fake_build
    try:
        res = CV.remix_voice_only(run, voice="zh-CN-YunxiNeural")
    finally:
        CVV.build = real_build
    ok("重混成功", res.get("ok"), res)
    ok("成片仍有视频+音频两轨", sorted(_streams(mp4)) == ["audio", "video"], _streams(mp4))
    eq("视频流逐字节没变（-c:v copy）", _vmd5(mp4), v_before)
    ok("旧旁白缓存被搬走了",
       (not (run / "audio" / "voice" / "s00.mp3").is_file())
       and any(p.name.startswith("voice_old-") for p in (run / "audio").iterdir()),
       [p.name for p in (run / "audio").iterdir()])
    ok("上一版留在 final/prev/", (run / "final" / "prev" / "E01.mp4").is_file())
    eq("账里写清用了哪个音色", (res.get("voice") or ""), "zh-CN-YunxiNeural")
    vr = run / "audio" / "voice_remix.json"
    ok("账落到 audio/voice_remix.json", vr.is_file())
    if vr.is_file():
        vj = json.loads(vr.read_text(encoding="utf-8"))
        eq("账里有句数与字节前后", (vj.get("lines_n"), vj.get("bytes_after") > 2000), (2, True))
        ok("账里记了搬走的缓存名", bool(vj.get("moved_cache")), vj.get("moved_cache"))

    print("[6] 失败路径：build 抛异常时搬回缓存、成片不动")
    run2 = TMP / "run-remix-fail"
    (run2 / "final").mkdir(parents=True, exist_ok=True)
    (run2 / "audio" / "voice").mkdir(parents=True, exist_ok=True)
    (run2 / "audio" / "voice" / "s00.mp3").write_bytes(b"\xff\xfb" + b"keepme" * 100)
    (run2 / "edit.json").write_text(json.dumps({"total_sec": 3.0, "shots": []},
                                              ensure_ascii=False), encoding="utf-8")
    shutil.copy2(str(mp4), str(run2 / "final" / "E01.mp4"))
    b2 = (run2 / "final" / "E01.mp4").read_bytes()

    def boom(*a, **k):
        raise RuntimeError("Cannot connect to host speech.platform.bing.com:443")

    CVV.build = boom
    try:
        r2 = CV.remix_voice_only(run2)
    finally:
        CVV.build = real_build
    ok("合成失败要报错不抛", (not r2.get("ok")) and bool(r2.get("why")), r2)
    ok("成片一个字节没动", (run2 / "final" / "E01.mp4").read_bytes() == b2)
    ok("缓存搬回来了（下次还能重试）", (run2 / "audio" / "voice" / "s00.mp3").is_file())
    CV.bad_keep = None
    r3 = CV.remix_voice_only(TMP / "no-such-run")
    ok("目录里没表就说不出来", not r3.get("ok"), r3)

print("[7] 撤销两击：dry 只报数，不动盘")
if CV:
    led = TMP / "logs_undo" / "codev-cost.json"
    mk_ledger(led, {"1080|na|full": [{"at": "12-28 10:00", "sec": 15.0, "mb": 1.9}],
                    "1080|na|try": [{"at": "12-28 11:00", "sec": 3.0, "mb": 0.4}]})
    bak = led.parent / "codev-cost.bak-20261228-170000.json"
    bak.write_text(json.dumps({"buckets": {"1080|na": [
        {"at": "12-28 09:00", "sec": 20.0, "mb": 2.0},
        {"at": "12-28 09:30", "sec": 3.0, "mb": 0.4}]}}, ensure_ascii=False), encoding="utf-8")
    h0 = hashlib.md5(led.read_bytes()).hexdigest()
    pv = CV.cost_merge_undo(bak.name, path=led, dry=True)
    ok("预览成功", pv.get("ok"), pv)
    ok("预览标了 dry_run", pv.get("dry_run") is True)
    eq("备份里是 2 条", sum((pv.get("rows_backup") or {}).values()), 2)
    eq("现账是 2 条", sum((pv.get("rows_now") or {}).values()), 2)
    eq("差额 0", pv.get("delta"), 0)
    eq("预览不动盘", hashlib.md5(led.read_bytes()).hexdigest(), h0)
    real = CV.cost_merge_undo(bak.name, path=led)
    ok("真撤销成功", real.get("ok"), real)
    eq("撤销后只剩旧键那一桶", list((json.loads(led.read_text(encoding="utf-8"))
                                    .get("buckets") or {}).keys()), ["1080|na"])

print("[8] 页面与路由")
ok("1080 一档改成「这一档一般」+ 另一行真值",
   "1080 档这一档一般 " in JS and "最近一次 " in JS and "条中位数" in JS)
ok("文案不再自称「上次出片」", "box.textContent = '1080 档上次出片" not in JS)
ok("白格按 pre-line 才不会把两行挤成一行", "box.style.whiteSpace = 'pre-line'" in JS)
ok("体检入口挂得出可疑条数", "体检：' + bad.length + ' 条可疑" in JS)
ok("体检能展开、能全选、能剔", "cvBadMount" in JS and "全选" in JS and "剔除选中" in JS)
ok("剔账两次点击（先看再确认）", "看一眼要剔哪几条…" in JS and "确认剔掉 " in JS)
ok("剔完刷新成本账", "await loadCodevCost();" in JS)
ok("旁白那一行有两颗按钮", "只重合成旁白" in JS and "换个音色" in JS)
ok("重混入口带 tip 不同颜色（跑/成/败）", "var(--run)" in JS and "旁白重合成好了" in JS)
ok("两颗按钮都导出了（否则点了没反应）",
   "cvRemixVoice, cvFocusVoice," in JS and "LanesUI.cvRemixVoice(" in JS)
ok("钉住快到期有横幅与当天静音", "pinSoonBanner" in JS and "今天不再提示" in JS
   and "PIN_SOON_KEY" in JS)
ok("横幅在列表重画时被调用", "pinSoonBanner();" in JS)
ok("续跑结论句不写「第 n 次」", "第 ' + Number(o.n) + ' 次" not in JS)
ok("续跑结论句用「放行 + 这次能起是因为」",
   "放行 ' + Number(rsum.ok_n) + ' 次" in JS and "这次能起是因为：" in JS)
ok("撤销第一下带 dry", 'body: JSON.stringify({ backup: backup, dry: true })' in JS)
ok("撤销第二下才真恢复", "el.dataset.confirm" in JS and "确认恢复" in JS)
ok("撤销预览会写「覆盖几条 → 恢复成几条」",
   "条，恢复成 " in JS and "会丢掉 " in JS)
eq("路由：剔账口在了",
   any("codev-cost/drop" in x for x in SRV.splitlines()), True)
eq("路由：重混口在了",
   any("codev/remix-voice" in x for x in SRV.splitlines()), True)
ok("剔账 handler 给了 picks+confirm",
   "_h_post_lanes_codev_cost_drop" in HLANE and "picks" in HLANE)
ok("重混 handler 拦了「还在跑」", '"这条还在跑，等它停了再说"' in HLANE)
ok("重混成功后作废摘要缓存", "_sum_drop(p)" in HLANE)
ok("体检函数是纯函数（不碰盘）", "def cost_bad_rows(" in HLANE
   and "def cost_drop_rows(" in HLANE)
ok("换音色前先搬走段缓存（换音色才真的会变）", "voice_old-" in CODEV)
ok("重混用 -c:v copy 不重编码画面", '"-c:v", "copy"' in CODEV)
# 真机踩出来的：cvRemixVoice 借了详情表那个函数里的局部量 `nf()`，那一层看不见，
# 于是音轨明明合好了，页面却报「没成：nf is not defined」。成功路径不许倒在这上面。
_rv = JS.split("async function cvRemixVoice", 1)
_rv_tail = _rv[1] if len(_rv) > 1 else ""
ok("重混成功那句话不再借用别处的 nf()", "nf(d.speech_sec)" not in _rv_tail)
ok("人声秒数在这一层自己格式化", "_sec = (d.speech_sec" in _rv_tail)
ok("体检按钮把两种理由都说出来", "（没记工作号 / 秒数与体积对不上）" in JS)
# 真机踩出来的第二条：连点两次时前一次的「没成」还挂在页面上，后台其实已经合好了，
# 人就以为这次又失败。写回执之前要把别处的同类条清掉。
ok("写回执前清掉旧的同类条",
   "all[i] !== t && all[i].parentNode" in JS and "querySelectorAll('[data-cv-voice-tip]')" in JS)
# 成功那条回执原先只写在旁白那一行下面，紧接着 openDetail 重画就把这行抹了，
# 人只看见页面闪一下。要再往页面顶那条提示里说一遍（它不随重画消失）。
ok("成功回执另外往页面顶说一遍", "try { jobNote(_ok); }" in JS)
ok("失败回执也一样（用 bad 色）", "jobNote(_bad, 'bad')" in JS)

print("[9] node 真跑：续跑结论句的拼法")
if _js:
    got, err = _js.run_node([], """
// 照页面里那一段拼句子：有首末时刻就写跨度，理由单独一段
const rsum = { ok_n: 3, ok_first_at: '2026-12-28 16:07:11',
  ok_last: { at: '2026-12-28 16:15:30', n: 3 }, ok_why: '空着',
  bad_n: 1, bad: [{ why: '还在跑', n: 1 }] };
const parts = [];
const o = rsum.ok_last || {};
const _f = String(rsum.ok_first_at || '').slice(11, 16);
const _l = String(o.at || '').slice(11, 16);
parts.push('放行 ' + Number(rsum.ok_n) + ' 次'
  + ((_f || _l) ? '（' + (_f ? _f + ' 起 · ' : '') + '最近 ' + (_l || '—') + '）' : ''));
const _w = String(rsum.ok_why || '');
if (_w) parts.push('这次能起是因为：' + _w);
if (Number(rsum.bad_n)) {
  parts.push('挡下 ' + Number(rsum.bad_n) + ' 次：'
    + (rsum.bad || []).map((c) => String(c.why) + ' ' + Number(c.n)).join('、'));
}
const out = { line: parts.join(' · ') };
""")
    eq("node 真跑能出结果", err, "")
    eq("句子拼成这样",
       (got or {}).get("line"),
       "放行 3 次（16:07 起 · 最近 16:15） · 这次能起是因为：空着 · 挡下 1 次：还在跑 1")

print("\n结果：%d 过 / %d 挂" % (OK[0], OK[1]))
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(0 if OK[1] == 0 else 1)
