#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P73 批的单测：四件事各一组断言。

① ⑨ 派发前读账跳过（闸门）—— 已在 selftest_circuit_journal.py 里，这里只验接线；
② T6 进度条硬指标不再被 --no-pixel 顺手关掉（check_talk.run_checks 的 hud 开关）；
③ 竖屏条高按比例（hud_overlay.bar_height）+ capped/sec_forces 进任务列表行；
④ 上游健康表进报告顶部（renderHealth / --health / board.py 传参）。

跑法：
    python tests/lanes/selftest_p73_batch.py
"""
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT / "scripts", ROOT / "webapp", Path(__file__).resolve().parent):
    sys.path.insert(0, str(p))
from _src import src_of, src_path    # noqa: E402  P186：board 拆子包后源码走 src_of 拼接；P191 拆包后读碎片拼接

from _fixtures import need  # noqa: E402  P192：缺历史产物夹具就 SKIP，不当失败
need("output/_tests/p47/talkp54c", "output/_tests/p47/talkp53a", "output/_tests/p72/demo", why='p73 拿 talk 试片与 demo 健康表')

NODE = "node"
REPORT_MJS = ROOT / "skills" / "shuohao-report" / "scripts" / "report.mjs"

_ok = 0
_bad = []


def ck(name, cond, extra=""):
    global _ok
    if cond:
        _ok += 1
    else:
        _bad.append("%s %s" % (name, extra))


def src(rel):
    # P186：统一走 _src.src_of —— 已拆成子包/平铺碎片的模块要拼接后才能断言
    return src_of(rel)


# ── ② T6：hud 开关与 pixel 解耦 ────────────────────────────────────────────
ct = src("scripts/check_talk.py")
ck("② run_checks 收 hud 参数",
   "def run_checks(out_dir, pixel=True, quiet=False, hud=True" in ct)
ck("② HUD 判据用 hud 而不是 pixel", 'if media and hud and media.get("w"):' in ct)
ck("② 不再有 pixel and media 的旧判据", 'media and pixel and media.get("w")' not in ct)
ck("② CLI 有 --no-hud", '"--no-hud"' in ct)
ck("② CLI 把 hud 传进 run_checks", "hud=not a.no_hud" in ct)
ck("② 跳过要写明原因", 'metrics["hud"] = {"skipped": True, "why": "--no-hud"}' in ct)
ck("② 文本结论里有未检查一行", "进度条     未检查" in ct)

# 真跑一次：--no-pixel 之后 hud 仍然有数（用现成夹具，跳过字幕扫描）
FIX = ROOT / "output" / "_tests" / "p47" / "talkp54c"
if FIX.is_dir():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_talk.py"),
                        str(FIX), "--json", "--no-pixel"],
                       capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=900,
                       cwd=str(ROOT))
    try:
        rep = json.loads(r.stdout or "{}")
    except Exception:
        rep = {}
    hud = ((rep.get("metrics") or {}).get("hud") or {})
    ck("② --no-pixel 时进度条仍在量", hud.get("verdict") == "ok",
       "verdict=%r stderr=%s" % (hud.get("verdict"), (r.stderr or "")[-200:]))
    ck("② 量到的条宽接近帧宽", int(hud.get("width_max") or 0) > 1800, "max=%r" % hud.get("width_max"))
else:
    ck("② 夹具缺失（p47/talkp54c）", False)

# ── ③ 条高按比例 + 列表行的两个上限账 ────────────────────────────────────
import hud_overlay as ho  # noqa: E402

ck("③ 横屏 1080 仍是 4px", ho.bar_height(1080) == 4, "得 %r" % ho.bar_height(1080))
ck("③ 竖屏 1920 是 7px", ho.bar_height(1920) == 7, "得 %r" % ho.bar_height(1920))
ck("③ 720p 竖屏不低于下限", ho.bar_height(1280) == 4, "得 %r" % ho.bar_height(1280))
ck("③ 2.4k 竖屏 8px", ho.bar_height(2400) == 8, "得 %r" % ho.bar_height(2400))
ck("③ 未知高度回落下限", ho.bar_height(None) == 4 and ho.bar_height(0) == 4)
ck("③ 注释改成实测口径", "42.7%" in (ho.bar_height.__doc__ or ""))
ck("③ 注释不再宣称会被抹掉", "会被抹掉" not in (ho.bar_height.__doc__ or ""))

hl = src("webapp/handlers_lanes.py")
ck("③ 列表摘要读 frames/t4.json", '"frames" / "t4.json"' in hl)
ck("③ 摘要带 capped", '"capped": int(t4.get("capped") or 0)' in hl)
ck("③ 摘要带 sec_forces", '"sec_forces": int(t4.get("sec_forces") or 0)' in hl)
ck("③ 摘要带 reuse_on/hud_bar", '"reuse_on"' in hl and '"hud_bar"' in hl)

lj = src("webapp/static/lanes.js")
ck("③ 行上有复用撞上限徽标", "复用撞上限" in lj)
ck("③ 行上有整秒强制渲染徽标", "整秒强制渲染" in lj)
ck("③ 两个徽标只在非 0 时出现", "if (j.capped)" in lj and "if (j.sec_forces)" in lj)

# 真跑一次摘要：拿 p47/talkp53a（真撞过复用上限 22 次）当输入
try:
    import handlers_lanes as HL  # noqa: E402
    F53 = ROOT / "output" / "_tests" / "p47" / "talkp53a"
    if F53.is_dir():
        s = HL._talk_summary(F53)
        ck("③ 摘要从真账里读出 capped=22", s.get("capped") == 22, "capped=%r" % s.get("capped"))
        ck("③ 摘要里 sec_forces 是整数", isinstance(s.get("sec_forces"), int), str(s.get("sec_forces")))
        ck("③ 摘要带 reuse_on", s.get("reuse_on") is True, str(s.get("reuse_on")))
    else:
        ck("③ 夹具 talkp53a 缺失", False)
except Exception as e:  # noqa: BLE001
    ck("③ handlers_lanes 可导入", False, str(e))

# ── ④ 报告顶部健康表 ─────────────────────────────────────────────────────
rm = REPORT_MJS.read_text(encoding="utf-8")
ck("④ report.mjs 导出 renderHealth", "export function renderHealth" in rm)
ck("④ report.mjs 导出 healthRows", "export function healthRows" in rm)
ck("④ 有 --health 参数", "'--health'" in rm)
ck("④ 面板 id 与样式类", 'id="rp-health"' in rm and "rp-hl-t" in rm)
ck("④ 开闸状态有红标", "rp-hl-open" in rm)
ck("④ 子进程标记", "rp-hl-child" in rm)
ck("④ 空表给出一句说明", "未发生同因熔断" in rm)
ck("④ 面板挂在告警之前", rm.index("${healthHtml}") < rm.index("${renderAlerts("))
ck("④ 页面打开时再拉一次", "upstream_health.json" in rm and "rp-hl-b" in rm)
ck("④ 模板串里不留函数（JSON.stringify 会丢）", "openedNote:" not in rm)

bd = src("webapp/board.py")
ck("④ board 传 --health", '"--health"' in bd)
ck("④ board 检查文件存在再传", '_health_file.is_file()' in bd)

# 真跑 node：把 p72 demo 的健康表拍平成行
DEMO = ROOT / "output" / "_tests" / "p72" / "demo" / "upstream_health.json"
if DEMO.is_file():
    demo_path = str(DEMO).replace("\\", "/")
    code = (
        "import('%s').then(function(m){"
        "var fs=process.getBuiltinModule('fs');"
        "var j=JSON.parse(fs.readFileSync('%s','utf8'));"
        "var rows=m.healthRows(j);"
        "var html=m.renderHealth(j,'zh',{src:'upstream_health.json'});"
        "process.stdout.write(JSON.stringify({n:rows.length,first:rows[0],"
        "hasTable:html.indexOf('rp-hl-t')>=0,hasOpen:html.indexOf('rp-hl-open')>=0,"
        "hasChild:html.indexOf('rp-hl-child')>=0,len:html.length}));"
        "}).catch(function(e){process.stdout.write(JSON.stringify({err:String(e)}));});"
        % (REPORT_MJS.as_uri(), demo_path)
    )
    r = subprocess.run([NODE, "-e", code], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=180,
                       cwd=str(ROOT / "skills" / "shuohao-report"))
    try:
        o = json.loads((r.stdout or "").strip() or "{}")
    except Exception:
        o = {}
    ck("④ node 拍平出一行", o.get("n") == 1, "n=%r out=%r err=%r"
       % (o.get("n"), (r.stdout or "")[:200], (r.stderr or "")[-300:]))
    f = o.get("first") or {}
    ck("④ 行里带域与指纹", f.get("scope") == "⑨视频" and str(f.get("fp", "")).startswith("HTTP 503"),
       "first=%r" % f)
    ck("④ 行里认出子进程", f.get("child") is True and f.get("pids") == 3, "first=%r" % f)
    ck("④ 行里认出已开闸", f.get("opened") is True)
    ck("④ 渲染出表格/开闸标/子进程标",
       o.get("hasTable") and o.get("hasOpen") and o.get("hasChild"), str(o)[:200])
else:
    ck("④ p72 demo 健康表缺失", False)

# ── ① 闸门接线（细节在 selftest_circuit_journal）─────────────────────────
try:
    import circuit_journal as cj  # noqa: E402
    import tempfile
    import time as _t
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / ".circuit.jsonl"
        cj.note("⑨视频", "HTTP 503 · host:1", opened=True, path=p)
        d = cj.gate_decision("⑨视频", p, 900)
        ck("① 闸门读账能命中", d.get("skip") is True, str(d))
        ck("① 跨域不误伤", cj.gate_decision("③出图", p, 900).get("skip") is False)
        ck("① 关掉规则永不跳", cj.gate_decision("⑨视频", p, 900, enabled=False).get("skip") is False)
        ck("① 关掉规则时理由说明是关着", "off" in str(cj.gate_decision("⑨视频", p, 900, enabled=False)))
except Exception as e:  # noqa: BLE001
    ck("① circuit_journal 可导入", False, str(e))

bv = src("webapp/board_video.py")
ck("① board_video 用 gate_decision", "gate_decision" in bv)
ck("① 有 _gate_skipped 记账", "_gate_skipped" in bv)
ck("① 收尾写开闸跳过告警", "上游开闸跳过" in bv)
sv = src("webapp/server.py")
ck("① server 有 video_circuit_skip 键", '"video_circuit_skip"' in sv)
ck("① server 有 skip_window 键", '"video_circuit_skip_window"' in sv)

print("P73 批单测：%d 项通过，%d 项失败" % (_ok, len(_bad)))
for b in _bad:
    print("  ✗ " + b)
sys.exit(1 if _bad else 0)
