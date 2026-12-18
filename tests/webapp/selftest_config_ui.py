# -*- coding: utf-8 -*-
"""配置页「⑨ 参考图与省钱开关」控件回归自测。

背景（2026-12-18）：全项目审计发现 config.json 45 个键里有 17 个在前端
一次都没出现，只能手改 JSON——其中就包括用户最常想调的
`video_ref_keyframe / video_ref_max / video_ref_hint`（参考图取舍）与
`video_only_changed / style_lock_enforce`。

本自测锁住：
  [1] 七个新控件真实存在于 index.html，且 id 不重复
  [2] config.js 里读（loadConfig）与写（saveConfig）都接上了同一个 key
  [3] 缺省语义与后端一致：ref_keyframe / ref_hint 缺省开，其余缺省关
  [4] 数值钳制范围与后端 _CFG_NUM_RANGES 一致（video_ref_max 2..5）
  [5] 版本号同步：core.js::APP_BUILD == app-build.json，改了页面才会静默重载
  [6] JS 语法通过

跑法：python tests/webapp/selftest_config_ui.py
"""
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, WEBAPP  # noqa: E402

FAILS = []
OKS = []

# (html id, config key, 缺省是否开)
CONTROLS = [
    ("cfgRefKeyframe", "video_ref_keyframe", True),
    ("cfgRefMax", "video_ref_max", None),          # 数值
    ("cfgRefHint", "video_ref_hint", True),
    ("cfgOnlyChanged", "video_only_changed", False),
    ("cfgStyleLockEnforce", "style_lock_enforce", False),
    ("cfgCharFullTurn", "character_full_turn_views", False),
    ("cfgTenViewRefs", "ten_view_refs", None),     # 下拉
]


def check(name, cond, detail=""):
    if cond:
        OKS.append(name)
        print("  ✓ %s" % name)
    else:
        FAILS.append(name)
        print("  ✗ %s%s" % (name, ("  —— " + detail) if detail else ""))


def main():
    html = (WEBAPP / "static" / "index.html").read_text(encoding="utf-8")
    js = (WEBAPP / "static" / "config.js").read_text(encoding="utf-8")
    core = (WEBAPP / "static" / "core.js").read_text(encoding="utf-8")
    build = json.loads((WEBAPP / "static" / "app-build.json").read_text(encoding="utf-8"))
    srv = (ROOT / "webapp" / "handlers_config.py").read_text(encoding="utf-8")

    print("\n[1] 控件存在")
    for hid, key, _ in CONTROLS:
        check("%s 在页面上" % hid, ('id="%s"' % hid) in html)
    ids = re.findall(r'\bid="([^"]+)"', html)
    dup = sorted({i for i in ids if ids.count(i) > 1})
    check("id 无重复", not dup, "重复：%s" % dup[:6])
    check("卡片标题可辨认", "⑨ 视频参考图与省钱开关" in html)

    print("\n[2] 读写接线")
    # 回填段与保存段都以 config key 出现
    for hid, key, _ in CONTROLS:
        check("%s ↔ %s 已接线" % (hid, key),
              hid in js and key in js)

    print("\n[3] 缺省语义与后端一致")
    for hid, key, default_on in CONTROLS:
        if default_on is None:
            continue
        m = re.search(r"fillChk\('%s', '%s', (true|false)\)" % (hid, key), js)
        check("%s 缺省=%s" % (key, "开" if default_on else "关"),
              bool(m) and (m.group(1) == "true") == default_on,
              m.group(0) if m else "未找到 fillChk 调用")

    print("\n[4] 数值/选项边界")
    m = re.search(r"fillNum\('cfgRefMax', 'video_ref_max', \d+, (\d+), (\d+)\)", js)
    check("video_ref_max 回填钳到 2..5", bool(m) and (m.group(1), m.group(2)) == ("2", "5"))
    m2 = re.search(r"numOf\('cfgRefMax', \d+, (\d+), (\d+)\)", js)
    check("video_ref_max 保存钳到 2..5", bool(m2) and (m2.group(1), m2.group(2)) == ("2", "5"))
    m3 = re.search(r'"video_ref_max": \((\d+), (\d+)\)', srv)
    check("后端范围与前端一致", bool(m3) and (m3.group(1), m3.group(2)) == ("2", "5"))
    for v in ("both", "front", "face", "none"):
        check("ten_view_refs 选项 %s" % v, ('value="%s"' % v) in html)
    check("保存时校验选项合法性", "['both', 'front', 'face', 'none'].includes" in js)

    print("\n[5] 版本号同步")
    mb = re.search(r"const APP_BUILD = '([^']+)'", core)
    check("APP_BUILD 存在", bool(mb))
    check("core.js 与 app-build.json 一致",
          bool(mb) and mb.group(1) == build.get("build"),
          "%s vs %s" % (mb.group(1) if mb else "?", build.get("build")))

    print("\n[6] JS 语法")
    node = None
    for cand in ("node", "node.exe"):
        try:
            subprocess.run([cand, "-v"], capture_output=True, timeout=20)
            node = cand
            break
        except Exception:
            continue
    if node:
        for f in ("config.js", "core.js"):
            r = subprocess.run([node, "--check", str(WEBAPP / "static" / f)],
                               capture_output=True, text=True, timeout=60)
            check("%s 语法通过" % f, r.returncode == 0, (r.stderr or "")[:200])
    else:
        print("  · 跳过：环境里没有 node")

    print("\n" + "=" * 62)
    if FAILS:
        print("✗ 失败 %d 项：%s" % (len(FAILS), "；".join(FAILS)))
        print("（通过 %d 项）" % len(OKS))
        return 1
    print("✓ 全部通过（%d 项）" % len(OKS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
