# -*- coding: utf-8 -*-
"""P161 单测：五套皮肤（各改一类结构信号）/ 换肤不刷新 / 颜色收进变量 /
`体检:` 前缀筛选 / 列表体检计数 / 批次面板带体检结论 / 门限按片型分档。

跑法（在项目根）：
    set PYTHONNOUSERSITE=1
    set PYTHONPATH=<root>\\scripts;<root>\\webapp;<root>\\webapp\\lanes;<root>\\tests\\lanes
    python tests\\lanes\\selftest_p161_batch.py
"""
import json
import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT / "tests"))
from _src import src_of, src_path      # noqa: E402  P184：codev.py 已拆成 7 个模块；P191 拆包后读碎片拼接
sys.path.insert(0, str(HERE))
for _p in (str(ROOT / "webapp"), str(ROOT / "webapp" / "lanes"), str(ROOT / "scripts")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

OK = [0, 0]
JS = src_of("static/lanes.js")
PANEL = (ROOT / "webapp" / "static" / "lanes_panel.js").read_text(encoding="utf-8")
HTML = (ROOT / "webapp" / "static" / "lanes.html").read_text(encoding="utf-8")
# P162：皮肤定义搬到共享的 skin.css、换肤脚本搬到共享的 skin.js（主站与支路共用一份）。
# 这一份单测量的是「皮肤这件事」本身，所以把三处文本并起来查，不假设它写在哪个文件里。
SKINCSS = (ROOT / "webapp" / "static" / "skin.css").read_text(encoding="utf-8")
SKINJS = (ROOT / "webapp" / "static" / "skin.js").read_text(encoding="utf-8")
SKIN_SRC = HTML + "\n" + SKINCSS + "\n" + SKINJS
MEDIA_SRC = (ROOT / "webapp" / "lanes" / "mediacheck.py").read_text(encoding="utf-8")
TALK_SRC = src_of("lanes/talk.py")
CODEV_SRC = src_of("lanes/codev.py")
HAND_SRC = src_path("handlers_lanes.py").read_text(encoding="utf-8")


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


def skin_block(name):
    """取某套皮肤的 CSS 块（从 `html[data-skin="x"]{` 到下一个顶层 `}`）。只取变量块本身
    用来查颜色，结构信号另查整段。P162 起这段在 skin.css，收尾的 `}` 不带缩进。"""
    i = SKIN_SRC.find('html[data-skin="%s"]{' % name)
    if i < 0:
        return ""
    j = SKIN_SRC.find("\n}", i)
    if j < 0:
        j = SKIN_SRC.find("\n  }", i)
    return SKIN_SRC[i:j if j > i else i + 900]


def skin_rules(name):
    """这套皮肤的所有规则（变量块 + 后面带 `html[data-skin="x"]` 前缀的覆盖规则）。"""
    pat = re.compile(r'html\[data-skin="%s"\]' % re.escape(name))
    hits = []
    for m in pat.finditer(SKIN_SRC):
        seg = SKIN_SRC[m.start():m.start() + 400]
        end = seg.find("}")
        hits.append(seg[:end + 1] if end > 0 else seg)
    return "\n".join(hits)


# ── 1. 五套皮肤都在，且每套都动了真结构（不是只换颜色）────────────────────
print("[1] 五套皮肤的结构信号")
# P162：又加了 comic（网点波普）与 ember（熔岩），一起量
SKINS = ["console", "film", "neon", "paper", "amber", "comic", "ember"]
SIG = {}                                    # 皮肤 -> (圆角, 投影/描边, 底纹, 字形)
for s in SKINS:
    blk = skin_block(s)
    rules = skin_rules(s)
    ok("%s 有变量块" % s, bool(blk))
    # 变量块里必须自己定义 --bg 与 --accent（否则等于没换主色）
    ok("%s 自己定义了底色与强调色" % s,
       ("--bg:#" in blk) and ("--accent:#" in blk))
    # 四类结构信号至少各有一处，且合起来不是"只有颜色"
    has_r = ("--r:" in blk) or ("border-radius" in rules)
    has_sh = ("box-shadow" in rules) or ("border-top:" in rules) or ("border-left:" in rules)
    has_pat = "--pattern:" in blk
    has_font = any(k in rules for k in ("font-family", "letter-spacing",
                                       "font-variant-numeric", "text-shadow",
                                       "border-bottom:2px", "border-bottom-width"))
    SIG[s] = (has_r, has_sh, has_pat, has_font)
    ok("%s 四类结构信号齐全（圆角/投影或描边/底纹/字形）" % s,
       all(SIG[s]), "r=%s sh=%s pat=%s font=%s" % SIG[s])

# 只换配色的判定：圆角值 + 底纹图种（网格 / 横纹 / 斜纹 / 纸面 / 扫描线）这一对
# 必须各套不同。要是六套都是 10px 圆角加一层径向光斑，那就是同一模板换色。
def _shape(name):
    blk = skin_block(name)
    r = re.search(r"--r:\s*([\d.]+px)", blk)
    pat = re.search(r"--pattern:\s*(.*)", blk)
    pats = (pat.group(1) if pat else "")
    kind = []
    if "repeating-linear-gradient(0deg" in pats:
        kind.append("竖网格")
    if "repeating-linear-gradient(90deg" in pats:
        kind.append("横网格")
    if "repeating-linear-gradient(180deg" in pats:
        kind.append("横纹")
    if "repeating-linear-gradient(135deg" in pats:
        kind.append("斜纹")
    if "repeating-linear-gradient" not in pats:
        kind.append("纸面淡光")
    return ((r.group(1) if r else "?"), "+".join(kind))


SHAPES = {s: _shape(s) for s in SKINS}
combos = set(SHAPES.values())
ok("圆角 + 底纹图种的组合互不重复（不是同一模板换色）", len(combos) >= 4,
   "combos=%d %s" % (len(combos), SHAPES))
ok("默认套也独立定义（P162 起不再是「什么都不改」，而是深空那套）",
   'html[data-skin="default"]{' in SKIN_SRC and "--r:12px" in skin_block("default"))
ok("共享皮肤层被两个页面都引了（同一套名字、同一份存储）",
   HTML.count("/static/skin.css") >= 1
   and (ROOT / "webapp" / "static" / "index.html").read_text(encoding="utf-8").count("/static/skin.css") >= 1)

# ── 2. 换肤：早执行脚本 / 切换条 / 不刷新 / 记住选择 ────────────────────────
print("[2] 换肤机制")
head_pos = HTML.find("localStorage.getItem('shuohao.skin')")
style_pos = HTML.find("<style>")
ok("早执行脚本在样式表之前（防首屏闪）", 0 <= head_pos < style_pos,
   "head=%d style=%d" % (head_pos, style_pos))
ok("有皮肤切换条 #skinBar", 'id="skinBar"' in HTML)
ok("切换只改 data-skin，不 reload",
   "document.documentElement.setAttribute('data-skin'" in SKINJS and "location.reload" not in SKINJS)
ok("选择写进 localStorage（新键 + 老键回落）",
   "localStorage.setItem(KEY" in SKINJS and "getItem(OLD)" in SKINJS)
ok("切换后广播 lanes:skin 事件（图表按变量重绘的入口）",
   "new CustomEvent('lanes:skin'" in SKINJS)

# ── 3. 硬编码颜色收尽：换皮肤时不该留一处旧色 ────────────────────────────
print("[3] 颜色收进变量")
# 允许出现的只有：变量定义行、注释行、以及皮肤色块按钮的两个主色常量
bad_lines = []
for i, line in enumerate(HTML.splitlines(), 1):
    if "rgba(57,194,215" not in line:
        continue
    s = line.strip()
    if s.startswith("/*") or s.startswith("--") or s.startswith("原来六处"):
        continue
    bad_lines.append((i, s[:60]))
eq("样式里没有残留的硬编码淡青", bad_lines, [])
ok("进度条用强调色变量", "linear-gradient(90deg,var(--accent-dim),var(--accent))" in HTML)
ok("主操作按钮跟皮肤（不再写死青绿渐变）",
   "linear-gradient(180deg,var(--accent),var(--accent-dim))" in HTML)
ok("主操作按钮字色也进变量", "color:var(--on-accent)" in HTML)
ok("运行中色在各皮肤里跟强调色", SKIN_SRC.count("--run:#") >= 8, "count=%d" % SKIN_SRC.count("--run:#"))
ok("冷成本条改用语义色变量（浅底皮肤下才读得清）",
   "'var(--ok)' : (/^可选/.test(v || '') ? 'var(--warn)' : 'var(--fg4)')" in JS)

# ── 4. `体检:` 前缀筛选：三种状态必须分开 ───────────────────────────────
print("[4] 体检前缀筛选")
ok("Q_PREFIXES 里有体检", "'体检': 'mv'" in JS)
ok("钉子提示里有体检", "['体检', '体检账那一栏" in JS)
ok("qPrefixHay 有 mv 分支", "if (k === 'mv')" in JS)
ok("没过分支带 bad/fail（不带「不通过」，那是「通过」的子串）",
   "'没过 bad fail" in JS and "不通过\\u0001" not in JS)
ok("未体检单独成一个状态，不并进通过",
   "'未体检 none unchecked 没量过'" in JS)
ok("体检账进了整条搜索串", "j.media_bad, j.media_note," in JS)

# 用 node 真跑一遍判定函数（不是只查字符串）：抽 jobHay/qTerms/qPrefixTerm/
# qPrefixHay/jobMatchQ 五个函数，喂三条不同状态的行，看筛出来的是哪几条。
JS_PROBE = r"""
const fs = require('fs');
const SRC = fs.readFileSync(process.argv[2], 'utf8');
// 只抽需要的四个函数体：按 "function 名字" 到下一次 "\n  function " 截断
function grab(name) {
  const i = SRC.indexOf('function ' + name + '(');
  if (i < 0) throw new Error('no ' + name);
  // P192：改成认「行首任意缩进的 function」——平铺后兄弟函数是 0 缩进，
  // 写死 '\n  function ' 会找不到边界，只能退回 i+2000 硬截，函数被切半。
  const m = /\n *function /.exec(SRC.slice(i + 5));
  const j = m ? i + 5 + m.index : -1;
  return SRC.slice(i, j > i ? j : i + 2000);
}
const code = [grab('jobHay'), grab('qTerms'), grab('qPrefixTerm'), grab('qPrefixHay'), grab('jobMatchQ')]
  // 抓下来的片段里可能已经带了一份 Q_PREFIXES（抽函数的边界是按下一个 function 切的），
  // 先剥掉再自己声明一份，否则 new Function 里会撞 const 重复声明。
  .map(s => s.replace(/^\s*const Q_PREFIXES[\s\S]*?;\s*$/m, ''))
  .join('\n')
  + '\nconst Q_PREFIXES = ' + JSON.stringify({"原因":"why","目录":"dir","标题":"title","状态":"st","画幅":"ar","体检":"mv"}) + ';'
  // jobHay / jobMatchQ 还依赖状态词表与 stOfWord：这两样只在"无前缀的状态词"那条路上用，
  // 这里查的全是带前缀的词，给两个空实现就够，不要为跑通一段去抄整张词表。
  + '\nconst Q_ST_WORDS = {}; const stOfWord = () => "";';
const F = new Function(code + '\nreturn {qPrefixHay:qPrefixHay, jobMatchQ:jobMatchQ};')();
const rows = [
  {id:'a1', title:'干净的片', media_ok:true,  media_bad:'',        media_note:'黑帧、静音都在门限里'},
  {id:'b2', title:'没声的片', media_ok:false, media_bad:'有 16.5 秒彻底没声', media_note:'有 16.5 秒彻底没声（占全片 100%）'},
  {id:'c3', title:'还没量的片'},
];
const q = process.argv[3];
const hit = rows.filter(r => F.jobMatchQ(r, q)).map(r => r.id);
const hay = F.qPrefixHay(rows[2], 'mv');
console.log(JSON.stringify({q:q, hit:hit, none_hay:hay}));
"""
with tempfile.TemporaryDirectory() as td:
    probe = Path(td) / "probe.js"
    probe.write_text(JS_PROBE, encoding="utf-8")
    # P192：lanes.js 已切成 12 片，node 探针要读「拼回后的整份」—— 落一个临时文件给它。
    jsjs = Path(td) / "lanes_all.js"
    jsjs.write_text(JS, encoding="utf-8")
    import subprocess
    r1 = subprocess.run(["node", str(probe), str(jsjs), "体检:没过"],
                        capture_output=True, text=True, encoding="utf-8")
    d1 = {}
    try:
        d1 = json.loads((r1.stdout or "").strip().splitlines()[-1])
    except Exception:
        d1 = {}
    eq("「体检:没过」只筛出挂了问题的那条", d1.get("hit"), ["b2"])
    r2 = subprocess.run(["node", str(probe), str(jsjs), "体检:通过"],
                        capture_output=True, text=True, encoding="utf-8")
    d2 = json.loads((r2.stdout or "{}").strip().splitlines()[-1] or "{}") if r2.stdout else {}
    eq("「体检:通过」只筛出干净的那条（未体检的不算通过）", d2.get("hit"), ["a1"])
    r3 = subprocess.run(["node", str(probe), str(jsjs), "体检:未体检"],
                        capture_output=True, text=True, encoding="utf-8")
    d3 = json.loads((r3.stdout or "{}").strip().splitlines()[-1] or "{}") if r3.stdout else {}
    eq("「体检:未体检」只筛出没量过的那条", d3.get("hit"), ["c3"])

# ── 5. 列表上那一句体检计数 ─────────────────────────────────────────────
print("[5] 列表体检计数")
ok("没勾行时报这一屏有几条体检没过", "条体检没过（搜「体检:没过」只看它们）" in JS)
ok("计数取的是筛出的行（不是全量）", "shown0.filter(function (j) { return j && j.media_bad; }).length" in JS)
ok("勾了行时仍然显示选中数（不抢原语义）", "hint.textContent = n ? ('选中 ' + n + ' 条')" in JS)

# ── 6. 批次面板带体检结论 ───────────────────────────────────────────────
print("[6] 批次面板")
ok("面板合并体检三格", "media_bad: row.media_bad || it.media_bad || ''" in PANEL)
ok("面板标题行点出「其中 N 条体检没过」", "其中 ' + n + ' 条体检没过" in JS)
ok("面板行尾挂体检没过标记", 'it.media_bad ? `<span class="bx bad"' in JS)

# ── 7. 门限按片型分档 ───────────────────────────────────────────────────
print("[7] 门限分档")
import mediacheck as MC                                      # noqa: E402

eq("三档都在", tuple(MC._PROFILES), ("talk", "codev", "short"))
eq("talk 档静音放宽到 4 秒", round(MC.load_cfg(force=True, profile="talk")["sil_long_bad"], 2), 4.0)
eq("codev 档黑帧收紧到 0.6 秒", round(MC.load_cfg(force=True, profile="codev")["black_bad"], 2), 0.6)
eq("short 档静音收紧到 1.5 秒", round(MC.load_cfg(force=True, profile="short")["sil_long_bad"], 2), 1.5)
eq("不带档名走默认值", round(MC.load_cfg(force=True)["sil_long_bad"], 2), 3.0)
eq("不认识档名回落默认且记一句 bad",
   (round(MC.load_cfg(force=True, profile="nope")["sil_long_bad"], 2), bool(MC.load_cfg(profile="nope")["bad"])),
   (3.0, True))
# 各档分别缓存，互不顶掉：连读三档后回头再读 talk 仍是 4.0
MC.load_cfg(profile="talk"); MC.load_cfg(profile="codev"); MC.load_cfg(profile="short")
eq("三档各缓存，互不顶掉", round(MC.load_cfg(profile="talk")["sil_long_bad"], 2), 4.0)

# 临时配置里测：顶层键压过分档、坏值逐键回落、文件不在也能用
_orig = MC.CFG_FILE
_orig_cache = dict(MC._CFG)
try:
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "media_check.json"
        f.write_text(json.dumps({
            "sil_long_bad": 9.0,
            "profiles": {"talk": {"sil_long_bad": 2.0}, "codev": {"black_bad": "坏值"}},
        }, ensure_ascii=False), encoding="utf-8")
        MC.CFG_FILE = f
        MC._CFG.clear()
        eq("分档压过顶层（否则顶层写满的公共值会把分档整个吃掉）",
           round(MC.load_cfg(force=True, profile="talk")["sil_long_bad"], 2), 2.0)
        c_cv = MC.load_cfg(force=True, profile="codev")
        eq("坏值回落默认", round(c_cv["black_bad"], 2), 0.8)
        ok("坏值记进 bad", any("black_bad" in x for x in c_cv["bad"]))
        eq("没写的档按默认", round(MC.load_cfg(force=True, profile="short")["shot_min"], 2), 1.6)
        MC.CFG_FILE = Path(td) / "nope.json"
        MC._CFG.clear()
        c_none = MC.load_cfg(force=True, profile="talk")
        eq("配置不在时也用得上", round(c_none["sil_long_bad"], 2), 3.0)
        eq("配置不在时 file 为 None", c_none["file"], None)
finally:
    MC.CFG_FILE = _orig
    MC._CFG.clear()
    MC._CFG.update(_orig_cache)

# 档名落进账里：同一部片换档重检，靠这个字段才不会自相矛盾
with tempfile.TemporaryDirectory() as td:
    rec = MC.write_record(td, {"exists": False}, {"ok": False, "problems": ["x"], "warnings": []},
                          cfg=MC.load_cfg(profile="codev"), profile="codev")
    saved = json.loads((Path(td) / "final_checks.json").read_text(encoding="utf-8"))
    eq("账里记了档名", saved.get("profile"), "codev")
    eq("账里的 cfg 也带档名", (saved.get("cfg") or {}).get("profile"), "codev")

# 接线点：两条支路各自按档量，重检接口按片型选档
ok("口播按 talk 档量", '_mc.load_cfg(profile="talk")' in TALK_SRC
   and '_mc.judge(_md, want_voice=True, cfg=_mcfg, profile="talk")' in TALK_SRC)
ok("代码视频试片走 short 档", '"short" if edit.get("preview_sec") else "codev"' in CODEV_SRC)
ok("重检接口按片型选档", 'prof = "short" if _ed.get("preview_sec") else "codev"' in HAND_SRC)
ok("列表带出档名", 'out["media_prof"]' in HAND_SRC)
ok("列表胶囊提示里带档名", "j.media_prof ? ('按 ' + j.media_prof + ' 档量；')" in JS)
ok("详情复量后写明按哪一档", "' · 按 ' + esc(String(d.profile)) + ' 档量'" in JS)
ok("复量结论回写列表那一条（不留两种说法）",
   "jj.media_bad = (jd.problems || []).slice(0, 2).join('；');" in JS
   and "try { renderLanes(); }" in JS)

# ── 收尾 ────────────────────────────────────────────────────────────────
print()
print("汇总：%d 项通过，%d 项失败" % (OK[0], OK[1]))
sys.exit(1 if OK[1] else 0)
