# -*- coding: utf-8 -*-
"""P162 单测：皮肤从「只有支路工作台有」变成「两个页面共用一份」，并把观感信号换成真结构。

用户这一批的原话有两层：一是"换肤只是支路吗？短视频（主站）没有这个功能？"，
二是"这几款皮肤也不是那么酷炫，还不如另一个项目的"。所以这一份单测量三件事：
1. 一份定义、两个页面共用（少一处就是这个产品两副面孔）；
2. 每套皮肤都有"光有来源、玻璃真做、数字有渐变"这些真信号，不是平涂换色；
3. 挂载点两种形态都在（顶栏有 #skinBar 用它，没有就往侧栏塞），点击不刷新。
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT / "scripts", ROOT / "webapp", ROOT / "webapp" / "lanes"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

OK = [0, 0]
ST = ROOT / "webapp" / "static"
CSS = (ST / "skin.css").read_text(encoding="utf-8")
JS = (ST / "skin.js").read_text(encoding="utf-8")
LANES = (ST / "lanes.html").read_text(encoding="utf-8")
SITE = (ST / "index.html").read_text(encoding="utf-8")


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


def block(name):
    """一套皮肤的变量块：从 html[data-skin="x"]{ 到收尾的 }（本文件里收尾不带缩进）。"""
    i = CSS.find('html[data-skin="%s"]{' % name)
    if i < 0:
        return ""
    j = CSS.find("\n}", i)
    return CSS[i:j if j > i else i + 1200]


NAMES = ["default", "console", "film", "neon", "paper", "amber", "comic", "ember"]

# ── 1. 一份定义、两个页面 ───────────────────────────────────────────────
print("[1] 共享皮肤层")
ok("skin.css 在", (ST / "skin.css").is_file())
ok("skin.js 在", (ST / "skin.js").is_file())
ok("八套都有变量块", all(block(n) for n in NAMES),
   [n for n in NAMES if not block(n)])
ok("支路工作台引了皮肤层", "/static/skin.css" in LANES and "/static/skin.js" in LANES)
ok("主站也引了同一份", "/static/skin.css" in SITE and "/static/skin.js" in SITE)
# 两页各用自己的变量名：一份皮肤必须两套都写，否则另一个页面换皮等于没换
missing = [n for n in NAMES
           if ("--surface:" not in block(n)) or ("--card:" not in block(n))]
eq("每套都把两页的变量名写全了（少一套就有一页不跟着换）", missing, [])
ok("支路工作台里已经不再内联皮肤块（不然就是两份定义）",
   'html[data-skin="neon"]{' not in LANES)

# ── 2. 首屏不闪 + 记住选择 + 键迁移 ─────────────────────────────────────
print("[2] 早执行与存储")
li_css = LANES.find("/static/skin.css")
sc_lanes = LANES.find("data-skin")
ok("支路工作台的极早脚本在样式之前（防首屏闪）", 0 <= sc_lanes < li_css,
   "script=%d css=%d" % (sc_lanes, li_css))
ok("主站的极早脚本也在皮肤样式之前",
   0 <= SITE.find("data-skin") < SITE.find("/static/skin.css"))
ok("两页的极早脚本都先读新键再回落老键",
   LANES.count("shuohao.skin") >= 1 and LANES.count("lanes.skin") >= 1
   and SITE.count("shuohao.skin") >= 1 and SITE.count("lanes.skin") >= 1)
ok("脚本里键名两处都写（换完两边都存）",
   "localStorage.setItem(KEY" in JS and "localStorage.setItem(OLD" in JS)
ok("老键只读不删（老标签页回来不会跳回默认）", "removeItem" not in JS)

# ── 3. 挂载点：顶栏 / 侧栏两种都认 ──────────────────────────────────────
print("[3] 挂载点")
ok("先找 #skinBar", "document.getElementById('skinBar')" in JS)
ok("没有就自己往侧栏塞一条", "querySelector('.sidebar')" in JS and "sidebar-skin" in JS)
ok("按钮由脚本生成（两页共用同一批，不各写一遍）", "createElement('button')" in JS)
ok("点一下只改 data-skin", "setAttribute('data-skin', id)" in JS)
ok("不刷新页面", "location.reload" not in JS and "location.href" not in JS)
ok("换完两个事件名都广播（老代码只听 lanes:skin）",
   "CustomEvent('shuohao:skin'" in JS and "CustomEvent('lanes:skin'" in JS)
ids = re.findall(r"\{ id: '([a-z]+)'", JS)
eq("脚本里的皮肤清单就是八套", ids, NAMES)

# ── 4. 观感信号：光有来源、玻璃真做、数字有渐变、动静只给活的 ────────────
print("[4] 观感信号")
ok("顶栏真做玻璃（saturate + blur）",
   "saturate(160%) blur(14px)" in CSS and "backdrop-filter:saturate(160%) blur(14px)" in CSS)
glow2 = [n for n in NAMES if block(n).count("radial-gradient") >= 2]
eq("每套至少两层径向光斑（光要有来源，不能均匀提亮）", glow2, NAMES)
ok("默认那套是三层的（两层冷光 + 一层把边缘压暗）",
   block("default").count("radial-gradient") >= 3)
tex = [n for n in NAMES if "repeating-linear-gradient" in block(n)]
ok("至少六套有真纹理（网格 / 横纹 / 斜纹 / 扫描线 / 网点）", len(tex) >= 6, tex)
ok("数字有专门一套渐变（仪表感的来源）", "--sk-num:linear-gradient(" in CSS)
ok("渐变字落到了真元素上（background-clip:text）",
   "background-clip:text" in CSS and "-webkit-background-clip:text" in CSS)
ok("卡片有顶部内高光（平涂色再准也像表格）",
   "inset 0 1px 0 rgba(255,255,255,.09)" in CSS or "inset 0 1px 0 rgba(255,255,255,.10)" in CSS)
ok("波普那套是硬投影贴纸（带色的投影，纯黑压在深底等于没有）",
   "box-shadow:6px 6px 0 0 #ff5fa2" in CSS)
ok("扫描光只给当前页签", ".lane-tab.on::after" in CSS and "@keyframes sk-scan" in CSS)
ok("侧栏当前项那道竖条会呼吸", "@keyframes sk-breathe" in CSS)
ok("品牌字是慢呼吸不是闪", "@keyframes sk-glow" in CSS and "5.2s" in CSS)
ok("尊重系统的减少动效设置", "prefers-reduced-motion:reduce" in CSS)
ok("每套的皮肤条选中环不靠固定色（换成什么皮都看得见）",
   ".skin-sw.on{box-shadow:0 0 0 2px rgba(0,0,0,.55),0 0 0 3px currentColor}" in CSS)

# ── 5. 收色：共享层里不该再出现某一套的写死主色 ──────────────────────────
print("[5] 颜色收进变量")
stray = []
# 先把 --pattern 的整段值剥掉：那是变量定义（多行），不是散落各处的写死色
flat = re.sub(r"--pattern:.*?;", "", CSS, flags=re.S)
for i, line in enumerate(flat.splitlines(), 1):
    if "rgba(57,194,215," not in line:
        continue
    s = line.strip()
    if s.startswith("/*") or s.startswith("--"):
        continue
    stray.append((i, s[:60]))
eq("共享层里没有散落的写死淡青（只有变量定义处出现）", stray, [])
ok("浅底那套的语义色单独压深了（深底用的黄绿搬到米白上会发虚）",
   "--ok:#2f7a4a" in block("paper") and "--err:#a03a34" in block("paper"))

# ── 6. 真机读数（有取证文件就核，没有就明说跳过）────────────────────────
print("[6] 真机读数")
ui = ROOT / "docs" / "P162" / "ui-p162-skins.json"
if ui.is_file():
    d = json.loads(ui.read_text(encoding="utf-8"))
    eq("八颗皮肤按钮都在", d.get("skinButtons"), 8)
    eq("主站也自己挂出了八颗（挂在侧栏里）",
       (d.get("site") or {}).get("buttons"), 8)
    ok("主站的皮肤条确实在侧栏内", bool((d.get("site") or {}).get("barInSidebar")))
    eq("支路工作台控制台零错误", len(d.get("consoleErrors") or []), 0)
    eq("主站控制台零错误", len(d.get("siteConsoleErrors") or []), 0)
    boots = {k: v.get("boot") for k, v in (d.get("laness") or {}).items() if isinstance(v, dict)}
    ok("换八套期间页面只加载过 0 次（一次都没刷新）",
       boots and set(boots.values()) == {1}, boots)
    names = {k: v.get("skin") for k, v in (d.get("laness") or {}).items() if isinstance(v, dict)}
    eq("八次点击每次的 data-skin 都是它自己", sorted(names.values()), sorted(NAMES))
    stored_at = {k: v.get("ls") for k, v in (d.get("laness") or {}).items() if isinstance(v, dict)}
    ok("每次点完存储里记的就是这一套（八次各记各的）",
       all(stored_at.get(k) == k for k in NAMES), stored_at)
    rs = {v.get("r") for v in (d.get("laness") or {}).values() if isinstance(v, dict)}
    ok("八套的圆角各不相同（0/2/4/6/12/14/16/18）", len(rs) >= 7, rs)
else:
    ok("（缺 docs/P162/ui-p162-skins.json，真机那几条跳过）", False, str(ui))

print("\n汇总：%d 项通过，%d 项失败" % (OK[0], OK[1]))
sys.exit(0 if OK[1] == 0 else 1)
