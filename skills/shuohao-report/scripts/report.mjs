#!/usr/bin/env node
/**
 * report.mjs —— 把 novel 系列各 skill 的报告合成一张单页，左侧导航切换。
 *
 * 定位：**组装器，不是第六个 skill**。它不 import 任何 skill 的代码，而是调各自的
 * `render --html` 拿产物再拼装。三条好处：
 *
 *   1. 六个 skill 一行不改，各自仍然独立可跑、可以单独拷走
 *   2. 各 skill 的加载逻辑（图存在才挂、ctx 组装、语言优先级）只有一份，不在这里重写
 *   3. 某个 skill 改了渲染，这里自动跟上，不会漂
 *
 * 合并要解决三件事，都在这个文件里做，不侵入 skill：
 *
 *   - **样式串味**：五份报告共用 57 个类名，其中 13 个同名不同定义（`.copy` `.kpis`
 *     `.badge` `.chip` …）。做法是给每份样式的每条选择器加作用域前缀。
 *     已量过：五份报告的 CSS 里**没有任何 `#id` 选择器**，所以只处理类与元素选择器。
 *   - **脚本串味**：各报告的脚本都是 `document.querySelector('.expo')` 这种全局查询。
 *     合成一页后只会命中第一个——五个导出按钮会全废。做法是给每份脚本套一层
 *     作用域代理，把查询限制在自己的 pane 内。
 *   - **图片路径**：各报告的图相对自己那份 json 的目录（`images/…`、`E01-01/f1.png`）。
 *     合成后要按输出文件的位置重算。
 *
 * 用法见 USAGE。
 */

import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync, readdirSync, statSync, writeFileSync } from 'node:fs';
import { basename, dirname, join, relative, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const skillsDir = process.env.SHUOHAO_SKILLS_DIR ? resolve(process.env.SHUOHAO_SKILLS_DIR) : resolve(here, '..', 'skills');

/**
 * 分镜面板的点名制三门开关：与生成链 board.py::_roll_call_assign_enabled 同一优先级
 * （cfg.roll_call_assign > env SHUOHAO_ROLL_CALL_ASSIGN > 默认开）。
 * 过去 report.mjs 调 novel-storyboard.mjs render 时不带这个开关，CLI 默认关 →
 * 报告里三门永远显示「未提供 --roll-call，本门未检」，即便生成链已真检且全绿。
 * 合成器不 import skill 代码，这里只读项目 webapp/config.json 的一个键，零副作用。
 */
export function rollCallArgsForReport(cfg = undefined, env = process.env) {
  let c = cfg;
  if (c === undefined) {
    try {
      c = JSON.parse(readFileSync(join(resolve(skillsDir, '..'), 'webapp', 'config.json'), 'utf8'));
    } catch {
      c = {};
    }
  }
  let v = c?.roll_call_assign;
  if (v === undefined || v === null) v = env?.SHUOHAO_ROLL_CALL_ASSIGN;
  if (v === undefined || v === null) return ['--roll-call'];
  const off = typeof v === 'boolean'
    ? !v
    : ['0', 'false', 'off', 'no', ''].includes(String(v).trim().toLowerCase());
  return [off ? '--no-roll-call' : '--roll-call'];
}

/* ------------------------------------------------------------------ */
/* 面板定义                                                            */
/* ------------------------------------------------------------------ */

/**
 * 顺序照流程图：大纲 → （角色 · 美术 · 剧本）→ 分镜。
 *
 * `needs` 是这份报告渲染时要一并喂进去的上游——合并器手上有全部路径，
 * 顺手传给各自的 render，用户不用自己拼一长串参数。分镜的 `--script`
 * 是硬前提（没有剧本它会直接报错），其余都是可选增强。
 *
 * `dir` 是端到端 demo 工作目录约定里对应的子目录名，`--from` 自动发现时用。
 */
export const PANES = [
  {
    id: 'outline',
    skill: 'novel-outline',
    flag: '--outline',
    dir: 'outline',
    label: '大纲',
    labelEn: 'Outline',
    hint: '改编结构与分集',
    hintEn: 'Adaptation & episodes',
    needs: [],
  },
  {
    id: 'characters',
    skill: 'novel-characters',
    flag: '--cast',
    dir: 'characters',
    label: '角色',
    labelEn: 'Characters',
    hint: '画像与设定图',
    hintEn: 'Profiles & sheets',
    needs: [],
  },
  {
    id: 'art',
    skill: 'novel-art',
    flag: '--art',
    dir: 'art',
    label: '美术',
    labelEn: 'Art',
    hint: '场景与道具',
    hintEn: 'Scenes & props',
    needs: ['--cast'],
  },
  {
    id: 'script',
    skill: 'novel-script',
    flag: '--script',
    dir: 'script',
    label: '剧本',
    labelEn: 'Screenplay',
    hint: '场次、节拍、台词',
    hintEn: 'Scenes, beats, lines',
    needs: ['--outline', '--art', '--cast'],
  },
  {
    id: 'staging',
    skill: 'novel-staging',
    flag: '--staging',
    dir: 'staging',
    label: '站位',
    labelEn: 'Blocking',
    hint: '场景走位与机位',
    hintEn: 'Blocking & shots',
    needs: [],
  },
  {
    id: 'storyboard',
    skill: 'novel-storyboard',
    flag: '--storyboard',
    dir: 'storyboard',
    label: '分镜',
    labelEn: 'Storyboard',
    hint: '段、分镜、首帧',
    hintEn: 'Segments, cuts, frames',
    needs: ['--script', '--outline', '--art', '--cast'],
  },
  {
    id: 'qc',
    skill: 'character-qc',
    flag: '--qc',
    dir: 'frames',
    label: '漂移检测',
    labelEn: 'Drift QC',
    hint: '生成帧 vs 圣经卡',
    hintEn: 'Frame vs bible card',
    needs: [],
    isQC: true,
  },
  {
    id: 'video',
    skill: 'episodes',
    flag: '--video',
    dir: 'frames',
    label: '合集视频',
    labelEn: 'Compilation',
    hint: '分集合片与缺失片段',
    hintEn: 'Episodes & missing clips',
    needs: [],
    isVideo: true,
  },
  {
    id: 'final',
    skill: 'final',
    flag: '--final',
    dir: 'final',
    label: '成片',
    labelEn: 'Final cuts',
    hint: '配音、字幕与成片',
    hintEn: 'Voice, subtitles, cuts',
    needs: [],
    isFinal: true,
  },
];

/* ------------------------------------------------------------------ */
/* 拆文档                                                              */
/* ------------------------------------------------------------------ */

/**
 * 把一份完整 HTML 文档拆成 { style, body, scripts, title }。
 *
 * 各报告都是 `<!doctype html><html><head><style>…</style></head><body>…</body></html>`
 * 这个固定形状，所以正则够用——不引入 DOM 解析器，这个仓库零依赖。
 */
export function splitDoc(html) {
  const styles = [...html.matchAll(/<style>([\s\S]*?)<\/style>/g)].map((m) => m[1]);

  // **只抠真正的 JavaScript**。各报告都用 `<script type="application/json" id="…-data">`
  // 内嵌自己那份源 JSON 给导出按钮读——那是数据不是脚本，必须原样留在正文里。
  // 抠错了会被当成代码执行，浏览器直接甩 `Unexpected token ':'`。
  const isJs = (attrs) => {
    if (/\bsrc=/.test(attrs)) return false;
    const type = (attrs.match(/\btype="([^"]*)"/) ?? [])[1];
    return !type || /^(text\/javascript|module|application\/javascript)$/i.test(type);
  };
  const SCRIPT_RE = /<script([^>]*)>([\s\S]*?)<\/script>/g;
  const scripts = [...html.matchAll(SCRIPT_RE)].filter((m) => isJs(m[1])).map((m) => m[2]);

  const bodyMatch = html.match(/<body[^>]*>([\s\S]*)<\/body>/);
  let body = bodyMatch ? bodyMatch[1] : html;
  // 正文里把 JS 剥掉（它们要单独套作用域），数据块留下
  body = body.replace(SCRIPT_RE, (whole, attrs) => (isJs(attrs) ? '' : whole));
  const title = (html.match(/<title>([\s\S]*?)<\/title>/) ?? [])[1] ?? '';
  return { style: styles.join('\n'), body, scripts, title };
}

/* ------------------------------------------------------------------ */
/* 样式加作用域                                                        */
/* ------------------------------------------------------------------ */

/**
 * 给一份样式表的每条选择器加上作用域前缀。
 *
 * 四种要特殊对待的：
 *   - `:root` / `html` / `body` → 直接换成作用域本身（自定义属性挂在 pane 上，
 *     pane 内部照常继承）
 *   - `@keyframes` → **整块原样保留**，里面的 `0%` `from` `to` 不是选择器
 *   - `@media` / `@supports` → 递归处理内部，`@` 行本身不动
 *   - 逗号分隔的选择器组 → 每一支各自加前缀
 */
export function scopeCss(css, scope) {
  // 先剥注释。规则之间的注释会被当成下一条选择器的一部分，而注释里的逗号会把
  // 选择器切断——实测 `/* episode overview: first three cards, … */` 就是这么
  // 变成一条选择器的。剥掉是最省事的解，合并产物里也不需要这些注释。
  const css2 = css.replace(/\/\*[\s\S]*?\*\//g, '');
  const out = [];
  let i = 0;

  const readBlock = (from) => {
    // 从 `{` 开始配对到对应的 `}`，返回结束位置（指向 `}` 之后）
    let depth = 0;
    for (let k = from; k < css2.length; k += 1) {
      if (css2[k] === '{') depth += 1;
      else if (css2[k] === '}') {
        depth -= 1;
        if (depth === 0) return k + 1;
      }
    }
    return css2.length;
  };

  while (i < css2.length) {
    const brace = css2.indexOf('{', i);
    if (brace < 0) { out.push(css2.slice(i)); break; }
    const head = css2.slice(i, brace).trim();
    const end = readBlock(brace);
    const inner = css2.slice(brace + 1, end - 1);

    if (/^@(keyframes|font-face|counter-style|property)/i.test(head)) {
      // 动画关键帧与字体声明整块原样搬，内部不是选择器
      out.push(`${head}{${inner}}`);
    } else if (/^@(media|supports|layer|container)/i.test(head)) {
      out.push(`${head}{${scopeCss(inner, scope)}}`);
    } else if (head.startsWith('@')) {
      out.push(`${head}{${inner}}`);
    } else {
      const scoped = head
        .split(',')
        .map((sel) => {
          const s = sel.trim();
          if (!s) return '';
          // 页面级选择器换成作用域本身：自定义属性与基础排版落在 pane 上
          if (/^(:root|html|body)$/.test(s)) return scope;
          if (/^(:root|html|body)\b/.test(s)) return s.replace(/^(:root|html|body)\b/, scope);
          // `*` 单独一支时不加空格，避免选中 pane 自己以外的东西时语义漂移
          return `${scope} ${s}`;
        })
        .filter(Boolean)
        .join(',');
      out.push(`${scoped}{${inner}}`);
    }
    i = end;
  }
  return out.join('\n');
}

/* ------------------------------------------------------------------ */
/* 正文加作用域                                                        */
/* ------------------------------------------------------------------ */

/**
 * 给正文里的 id 加前缀，并同步改掉引用它的地方。
 *
 * 已量过：五份报告跨文档重复的 id 有 9 个（`#ep-1`…`#ep-6`、`#sec-gates`、
 * `#sec-scenes`、`#sec-rhythm`）。不改的话页内锚点会跳到别的面板去。
 *
 * 一并改的引用点：`href="#…"`、`data-pane="…"`（大纲的图表/表格切换靠它跟
 * `p.id` 比对）、`aria-controls`、`for`。**脚本里的 id 字符串不用改**——
 * 作用域代理会在 `getElementById` 里自动补前缀。
 */
export function scopeHtml(body, prefix) {
  // 引用型 data-* 属性也要跟着改前缀。最典型的是角色报告：
  //   <button class="rost" data-target="p-平安"> … <article class="char" id="p-平安">
  //   脚本用 `a.id === btn.dataset.target` 决定显示谁。
  // 旧版只给 id 加了前缀（characters--p-平安），data-target 仍是 p-平安，
  // 合成页里点任何一个头像都匹配不上 → 角色详情整块空白。
  // 只在值确实指向本面板某个 id 时改写，避免误伤普通数据属性。
  const ids = new Set([...body.matchAll(/\bid="([^"]+)"/g)].map((m) => m[1]));
  const refAttr = (attr, val) => `${attr}="${ids.has(val) ? prefix + val : val}"`;
  return body
    .replace(/\bid="([^"]+)"/g, (_, id) => `id="${prefix}${id}"`)
    .replace(/\bhref="#([^"]+)"/g, (_, id) => `href="#${prefix}${id}"`)
    .replace(/\bdata-pane="([^"]+)"/g, (_, id) => `data-pane="${prefix}${id}"`)
    .replace(/\baria-controls="([^"]+)"/g, (_, id) => `aria-controls="${prefix}${id}"`)
    .replace(/\bfor="([^"]+)"/g, (_, id) => `for="${prefix}${id}"`)
    .replace(/\b(data-(?:target|id|for|controls|tab|panel|anchor|pane-id))="([^"]+)"/g,
      (m, attr, val) => refAttr(attr, val));
}

/**
 * 把相对图片路径按输出文件的位置重算。
 *
 * 各报告的图相对各自 json 所在目录（角色是 `images/…`，分镜是 `E01-01/f1.png`）。
 * 合成一页之后，浏览器按合并文件的位置解析，不重算就全是断图。
 * `data:` 与绝对地址原样不动。
 */
export function rebaseAssets(text, fromDir, outDir) {
  const fix = (p) => {
    if (!p || /^(data:|https?:|file:|\/|#)/i.test(p)) return p;
    const rel = relative(outDir, resolve(fromDir, p)).split('\\').join('/');
    return rel || p;
  };
  return text
    // href 也要重算：QC 面板的缩略图点开看原图走 <a href>，不重算就跳到错目录。
    .replace(/(?<![-\w])(src|data-img|data-src|data-full|poster|href)="([^"]*)"/g, (m, attr, val) => `${attr}="${fix(val)}"`)
    // 内联样式与样式表里的 `url(...)`。角色报告的缩略图就走这条
    // （`style="background-image:url('images/…')"`），只查属性会漏掉它，
    // 表现是缩略图 404 但大图正常——很不好排查，所以两条路都覆盖。
    .replace(/url\(\s*(['"]?)([^'")]+)\1\s*\)/g, (m, q, val) => `url(${q}${fix(val)}${q})`);
}

/* ------------------------------------------------------------------ */
/* 脚本加作用域                                                        */
/* ------------------------------------------------------------------ */

/**
 * 给一份报告的脚本套上作用域。
 *
 * 各报告的脚本都写成 `document.querySelector('.expo')` 这种全局查询——合成一页
 * 之后只会命中第一个面板的那个，其余四个导出按钮直接失效。这里用一个 Proxy 把
 * `document` 换掉：查询类方法限制在自己的 pane 内，`getElementById` 顺手补上
 * id 前缀（所以脚本里的 id 字符串一个都不用改），其余属性与方法原样透传给真的
 * document（`createElement` 这些还要用）。
 *
 * 整段包在 IIFE 里，顺带隔离各报告的顶层 `const`——五份脚本里有重名的。
 */
export function scopeJs(js, paneId, prefix) {
  return `(function(){
var __root=window.document.getElementById(${JSON.stringify(paneId)});
if(!__root)return;
var __doc=window.document;
var document=new Proxy(__doc,{get:function(t,k){
  if(k==='querySelector')return function(s){return __root.querySelector(s);};
  if(k==='querySelectorAll')return function(s){return __root.querySelectorAll(s);};
  if(k==='getElementById')return function(id){
    return __root.querySelector('#'+(window.CSS&&CSS.escape?CSS.escape(${JSON.stringify(prefix)}+id):${JSON.stringify(prefix)}+id));
  };
  var v=t[k];
  return typeof v==='function'?v.bind(t):v;
}});
try{
${js}
}catch(e){console.error(${JSON.stringify(paneId)},e);}
})();`;
}

/* ------------------------------------------------------------------ */
/* 组装一个面板                                                        */
/* ------------------------------------------------------------------ */

/**
 * 把一份完整报告文档变成一个可以塞进外壳的面板。
 * 纯函数，不碰文件系统——自测直接喂 HTML 字符串就能验。
 */
export function makePane(html, { id, fromDir = '.', outDir = '.' } = {}) {
  const { style, body, scripts, title } = splitDoc(html);
  const paneId = `pane-${id}`;
  const prefix = `${id}--`;
  const scoped = rebaseAssets(scopeHtml(body, prefix), fromDir, outDir);
  return {
    id,
    paneId,
    title,
    css: rebaseAssets(scopeCss(style, `#${paneId}`), fromDir, outDir),
    html: scoped,
    js: scripts.filter((s) => s.trim()).map((s) => scopeJs(s, paneId, prefix)).join('\n'),
  };
}

/* ------------------------------------------------------------------ */
/* 外壳                                                                */
/* ------------------------------------------------------------------ */

const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

const SHELL_I18N = {
  zh: {
    kicker: '短剧制作报告',
    nav: '流水线',
    expandAll: '平铺全部',
    expandHint: '平铺之后 Cmd+F 能搜到所有面板',
    collapse: '回到分栏',
    empty: '没有任何一段的产出——至少要给一份 json',
    htmlLang: 'zh',
  },
  en: {
    kicker: 'Short-drama production report',
    nav: 'Pipeline',
    expandAll: 'Show all',
    expandHint: 'Showing all panes makes Cmd+F reach every section',
    collapse: 'Back to panes',
    empty: 'No stage produced anything — pass at least one json',
    htmlLang: 'en',
  },
};

/* ------------------------------------------------------------------ */
/* 执行告警面板                                                        */
/* ------------------------------------------------------------------ */

/**
 * 报告顶部常驻的「执行告警」面板。
 *
 * 以前告警只活在任务详情弹窗里，报告打开是一片全绿 —— 用户根本不知道
 * 哪一步没完全成功（用户原话：「生成步骤提示，但在报告里却没有这些警告」）。
 *
 * 数据来源是 run 目录下的 run-warnings.json（流水线每步状态变化就刷新）。
 * 报告渲染时的快照可能早于后续步骤（⑪合集 / ⑫成片 的告警是报告之后才产生的），
 * 所以面板还会在页面打开时再拉一次那个文件覆盖快照。
 */

const ALERT_SEVERITY = { fail: 3, error: 2, timeout: 2, warn: 1 };

const ALERT_I18N = {
  zh: {
    title: '执行告警',
    hint: '这些步骤没有完全成功',
    st: { warn: '警告', error: '错误', fail: '失败', timeout: '超时' },
  },
  en: {
    title: 'Run Alerts',
    hint: 'These steps did not fully succeed',
    st: { warn: 'WARN', error: 'ERROR', fail: 'FAIL', timeout: 'TIMEOUT' },
  },
};

/**
 * 渲染告警面板。**没有告警时也返回外壳**（带 hidden）——
 * 页面脚本发现服务端快照为空、但 run-warnings.json 里其实有告警时，
 * 需要一个已经存在的容器把它显示出来。
 */
export function renderAlerts(alerts, lang = 'zh', opts = {}) {
  const t = ALERT_I18N[lang] ?? ALERT_I18N.zh;
  const list = (Array.isArray(alerts) ? alerts : []).filter((a) => a && a.name);
  const src = opts.src || '';
  const rows = list
    .map((a) => {
      const st = String(a.status || 'warn').toLowerCase();
      const label = t.st[st] || st;
      const sev = ALERT_SEVERITY[st] || 1;
      const detail = a.detail ? `<span class="rp-al-d">${esc(a.detail)}</span>` : '';
      return `<li class="rp-al rp-al-s${sev}"><span class="rp-al-b">${esc(label)}</span>`
        + `<span class="rp-al-n">${esc(a.name)}</span>${detail}</li>`;
    })
    .join('\n');
  return `<div class="rp-alerts" id="rp-alerts" data-src="${esc(src)}"${list.length ? '' : ' hidden'}>
<div class="rp-al-hd"><span class="rp-al-ico">⚠</span><b>${esc(t.title)}</b>`
    + `<span class="rp-al-c">${list.length}</span><span class="rp-al-h">${esc(t.hint)}</span></div>
<ul class="rp-al-l" id="rp-al-l">
${rows}
</ul>
</div>`;
}

/* ------------------------------------------------------------------ */
/* 上游健康面板                                                        */
/* ------------------------------------------------------------------ */

/**
 * 报告顶部常驻的「上游健康」面板（P73）。
 *
 * 为什么要在报告里再放一份：熔断痕迹以前只在任务详情弹窗的「🧯 上游健康」
 * 块里可见（P71），而验收报告的人往往只打开 report.html —— 报告全绿、实际
 * 三次撞同一个 503 被开闸跳过，这种"报告看不出成本"的情况必须消掉。
 *
 * 数据来源：run 目录的 upstream_health.json（P71 落盘，P72 会并进子进程流水账）。
 * 与告警面板同理，报告渲染时的快照早于 ⑪/⑫ 这些后续步骤，页面打开时再拉一次覆盖。
 */

const HEALTH_I18N = {
  zh: {
    title: '上游健康',
    hint: '本次 run 里被同因熔断拦下的上游调用',
    scope: '上游域',
    fp: '指纹',
    hits: '同因',
    skipped: '拦下',
    state: '状态',
    opened: '已开闸',
    counting: '在计',
    // 这几条要进内联脚本，必须是纯字符串模板（函数会在 JSON.stringify 时被丢掉）
    childTpl: '子进程 ×%d',
    openedTpl: '开闸 %d 处',
    countingTpl: '%d 个指纹在计',
    childNoteTpl: '含子进程上报 %d 条',
    footerTpl: '生成于 %s',
    clean: '未发生同因熔断',
    cleanNote: '所有上游调用都按预期返回，没有触发熔断',
  },
  en: {
    title: 'Upstream Health',
    hint: 'Upstream calls tripped by same-cause breakers in this run',
    scope: 'Scope',
    fp: 'Fingerprint',
    hits: 'Hits',
    skipped: 'Blocked',
    state: 'State',
    opened: 'OPEN',
    counting: 'counting',
    childTpl: 'child ×%d',
    openedTpl: '%d open',
    countingTpl: '%d fingerprint(s) counting',
    childNoteTpl: '%d records from child processes',
    footerTpl: 'generated %s',
    clean: 'No same-cause trip',
    cleanNote: 'Every upstream call returned as expected',
  },
};

/** 把健康表拍平成行（各 scope 的 items 摊开），空表返回 []。 */
export function healthRows(health) {
  const scopes = (health && Array.isArray(health.scopes)) ? health.scopes : [];
  const rows = [];
  for (const s of scopes) {
    const items = Array.isArray(s.items) ? s.items : [];
    for (const it of items) {
      rows.push({
        scope: String(s.scope ?? s.label ?? '?'),
        fp: String(it.fp ?? '?'),
        hits: Number(it.count || 0),
        skipped: Number(it.skipped || 0),
        opened: !!it.opened,
        pids: Number(it.pids || 0),
        child: it.from === 'child',
        enabled: s.enabled !== false,
      });
    }
    // 有域但一个指纹都没有：也要留一行，否则"在监 N 个域全绿"这句话没人看得见
    if (!items.length) {
      rows.push({ scope: String(s.scope ?? s.label ?? '?'), fp: '', hits: 0, skipped: 0,
        opened: false, pids: 0, child: s.from === 'child', enabled: s.enabled !== false });
    }
  }
  return rows;
}

const fillTpl = (tpl, v) => String(tpl || '').replace('%d', String(v)).replace('%s', String(v));

function healthCounts(health, t) {
  if (!health || typeof health !== 'object') return '';
  const opened = Number(health.opened_total || 0);
  const buckets = Number(health.buckets_total || 0);
  if (opened) return fillTpl(t.openedTpl, opened);
  if (buckets) return fillTpl(t.countingTpl, buckets);
  return t.clean;
}

/**
 * 进度条判冻"口径"条（P77）。
 *
 * 为什么单独一条：判冻的窗口不是常量，是按台阶算出来的（台阶越小窗口越短，最短 2 帧）。
 * 报告页只写"冻帧 38%"而不写按什么尺子量的，看报告的人无法判断这个数可不可信 ——
 * 台阶不足 3px 时窗口已经退到 2 帧，"冻帧比例"就快变成两帧之差的噪声了。
 *
 * 数据来源：run 目录的 talk_report.json 的 metrics.hud（check_talk 落盘，含 params_line）。
 * 没有这份文件（没跑口播质检 / 老 run）时返回空串，不占版面。
 */
const HUD_I18N = {
  zh: {
    title: '进度条判冻口径',
    hint: '这条数是按这把尺子量的',
    label: '口径',
    frozen: '冻帧',
    weak: '口径偏弱：台阶不足 3px，窗口已退到 %d 帧，冻帧比例代表性不足',
    skipped: '本次未量进度条',
  },
  en: {
    title: 'Progress-bar freeze measurement',
    hint: 'what ruler produced this number',
    label: 'Ruler',
    frozen: 'Frozen',
    weak: 'Weak ruler: step < 3px, window already at 2 frames; ratio is low-confidence',
    skipped: 'progress bar not measured this run',
  },
};

export function renderHudBand(hud, lang = 'zh', opts = {}) {
  const t = HUD_I18N[lang] ?? HUD_I18N.zh;
  if (!hud || typeof hud !== 'object') return '';
  const line = String(hud.params_line || '');
  const skipped = !!hud.skipped;
  if (!line && !skipped) return '';
  const stepPx = Number(hud.step_px || 0);
  const weak = stepPx > 0 && stepPx < 3;
  const frozen = Number(hud.frozen_pct || 0);
  const verdict = String(hud.verdict || '');
  const src = opts.src || '';
  const chips = [];
  chips.push(`<span class="rp-hb-k">${esc(t.label)}</span>`
    + `<span class="rp-hb-v">${esc(line || t.skipped)}</span>`);
  if (verdict && verdict !== 'no_bar') {
    chips.push(`<span class="rp-hb-k">${esc(t.frozen)}</span>`
      + `<span class="rp-hb-n${frozen > 10 ? ' rp-hb-n-bad' : ''}">${frozen.toFixed(1)}%</span>`);
  }
  if (weak) {
    chips.push(`<span class="rp-hb-warn">${esc(fillTpl(t.weak, Number(hud.freeze_window || 2)))}</span>`);
  }
  return `<div class="rp-hudbar" id="rp-hud" data-src="${esc(src)}">`
    + `<span class="rp-hb-ico">📏</span><b>${esc(t.title)}</b>`
    + chips.join('')
    + `<span class="rp-hb-h">${esc(t.hint)}</span></div>`;
}

/** 从 <run>/talk_report.json 抽 metrics.hud；读不到返回 null。 */
function readHudParams(runDir) {
  if (!runDir) return null;
  const p = join(runDir, 'talk_report.json');
  try {
    if (!existsSync(p)) return null;
    const j = JSON.parse(readFileSync(p, 'utf8'));
    const hud = (j && j.metrics && j.metrics.hud) || null;
    return hud && typeof hud === 'object' ? hud : null;
  } catch {
    return null;
  }
}


export function renderHealth(health, lang = 'zh', opts = {}) {
  const t = HEALTH_I18N[lang] ?? HEALTH_I18N.zh;
  const src = opts.src || '';
  const rows = healthRows(health);
  const openedTotal = Number((health && health.opened_total) || 0);
  const buckets = Number((health && (health.buckets_total ?? rows.filter((r) => r.fp).length)) || 0);
  if (!rows.length && !buckets) return '';

  const body = rows.length
    ? rows.map((r) => {
      const state = r.opened
        ? `<span class="rp-hl-st rp-hl-open">${esc(t.opened)}</span>`
        : `<span class="rp-hl-st">${esc(r.enabled ? t.counting : 'off')}</span>`;
      const fp = r.fp
        ? esc(r.fp) + (r.child ? `<span class="rp-hl-child">${esc(fillTpl(t.childTpl, r.pids))}</span>` : '')
        : `<span class="rp-hl-dim">—</span>`;
      return `<tr class="rp-hl-r${r.opened ? ' rp-hl-trip' : ''}"><td>${esc(r.scope)}</td>`
        + `<td class="rp-hl-fp">${fp}</td><td class="rp-hl-n">${r.hits || '—'}</td>`
        + `<td class="rp-hl-n">${r.skipped || '—'}</td><td>${state}</td></tr>`;
    }).join('\n')
    : `<tr><td colspan="5" class="rp-hl-dim">${esc(t.cleanNote)}</td></tr>`;

  const child = Number((health && health.child_records) || 0);
  const at = String((health && health.generated_at) || '');
  const foot = [child ? fillTpl(t.childNoteTpl, child) : '', at ? fillTpl(t.footerTpl, at) : '']
    .filter(Boolean).join(' · ');

  return `<div class="rp-health" id="rp-health" data-src="${esc(src)}">
<div class="rp-hl-hd"><span class="rp-hl-ico">🩺</span><b>${esc(t.title)}</b>`
    + `<span class="rp-hl-c${openedTotal ? ' rp-hl-c-trip' : ''}">${esc(healthCounts(health, t))}</span>`
    + `<span class="rp-hl-h">${esc(t.hint)}</span></div>
<table class="rp-hl-t"><thead><tr><th>${esc(t.scope)}</th><th>${esc(t.fp)}</th>`
    + `<th class="rp-hl-n">${esc(t.hits)}</th><th class="rp-hl-n">${esc(t.skipped)}</th>`
    + `<th>${esc(t.state)}</th></tr></thead>
<tbody id="rp-hl-b">
${body}
</tbody></table>
${foot ? `<div class="rp-hl-f">${esc(foot)}</div>` : ''}
</div>`;
}

/* ------------------------------------------------------------------ */
/* 写回影响面板                                                        */
/* ------------------------------------------------------------------ */

/**
 * 画布连边写回后，常驻在报告顶部的「受影响资产」面板。
 *
 * 关键事实：关键帧/单段视频按 segment id 命名，纯改镜头顺序不影响它们；
 * 只有按 board 顺序拼接的「合集」必须重拼。改了镜头内容（cuts/对白/机位）的段，
 * 其关键帧+视频才要重出。面板把这个区别明确告诉用户，避免盲目全量重出。
 *
 * 数据是写回时落盘的 writeback-impact.json 快照（静态内联，file:// 双击可见）。
 * 没有清单 / 清单为空时不返回任何内容（不占用顶部空间）。
 */
const IMPACT_I18N = {
  zh: {
    title: '写回后待处理',
    reconcat: '需重拼合集',
    regen: '需重出关键帧/视频',
    reconcatWhy: '镜头顺序变了，合集按新顺序重拼即可；单段 mp4/png 不受影响',
    regenWhy: '镜头内容改了，对应段的关键帧与视频要重出',
    ep: '集',
    seg: '镜头',
    howto: '在画布点「重拼受影响集」处理合集；需重出的段用报告里的「重出」按钮。',
    clean: '所有受影响资产已处理',
  },
  en: {
    title: 'After write-back',
    reconcat: 'Reconcat episodes',
    regen: 'Regen keyframes/videos',
    reconcatWhy: 'Only shot order changed — reconcat; per-shot mp4/png are unaffected',
    regenWhy: 'Shot content changed — regen that segment\'s keyframes and video',
    ep: 'Ep',
    seg: 'Shot',
    howto: 'Use "Reconcat affected" on canvas; regen changed shots via report buttons.',
    clean: 'All affected assets handled',
  },
};

export function buildImpactPane(impact, lang = 'zh') {
  const t = IMPACT_I18N[lang] ?? IMPACT_I18N.zh;
  if (!impact || typeof impact !== 'object') return '';
  const actions = Array.isArray(impact.actions) ? impact.actions : [];
  const recon = actions.filter((a) => a && a.kind === 'reconcat');
  const regen = actions.filter((a) => a && a.kind === 'regen');
  if (!recon.length && !regen.length) return '';

  const epList = recon.map((a) => {
    const ep = Number.isInteger(a.ep) ? `E${String(a.ep).padStart(2, '0')}` : String(a.ep ?? '?');
    return `<span class="rp-im-chip">${esc(ep)}</span>`;
  }).join('');
  const segList = regen.map((a) => {
    const sid = String(a.segment || a.id || '?');
    const fields = Array.isArray(a.fields) && a.fields.length ? `（${esc(a.fields.join('/'))}）` : '';
    return `<span class="rp-im-chip rp-im-chip-seg">${esc(sid)}${fields}</span>`;
  }).join('');

  return `<div class="rp-impact" id="rp-impact">
<div class="rp-im-hd"><span class="rp-im-ico">↻</span><b>${esc(t.title)}</b></div>
${recon.length ? `<div class="rp-im-row">
  <span class="rp-im-label">${esc(t.reconcat)} <b>${recon.length}</b></span>
  <div class="rp-im-chips">${epList}</div>
  <div class="rp-im-why">${esc(t.reconcatWhy)}</div>
</div>` : ''}
${regen.length ? `<div class="rp-im-row">
  <span class="rp-im-label">${esc(t.regen)} <b>${regen.length}</b></span>
  <div class="rp-im-chips">${segList}</div>
  <div class="rp-im-why">${esc(t.regenWhy)}</div>
</div>` : ''}
<div class="rp-im-howto">${esc(t.howto)}</div>
</div>`;
}

/* ------------------------------------------------------------------ */
/* 工具入口（第⑧步静态产物互链）                                        */
/* ------------------------------------------------------------------ */

/**
 * 汇总报告左侧导航底部的「相关工具」入口。
 *
 * 方位检视器（staging/orientation-report.html）由第⑧步自动产出，是单文件全内联
 * 的静态报告，双击即看、不依赖 8765。以前它只有文件、没有任何 UI 入口——用户
 * 得自己去 run 目录里翻。这里在报告里挂一个相对链接：report.html 与 orientation
 * 同处一个 run 目录，浏览器按报告所在位置解析 `staging/...`，file:// 双击可用。
 *
 * 纯函数、零传参：调用方只给 outDir，函数自己探测文件是否存在。存在才返回链接，
 * 不存在返回空串（没跑第⑧步 / 旧 run 没有该产物时不占导航空间）。
 */
export function buildToolLinks(outDir, lang = 'zh') {
  const orient = resolve(outDir, 'staging', 'orientation-report.html');
  if (!existsSync(orient)) return '';
  const href = relative(outDir, orient).split('\\').join('/');
  const label = lang === 'en' ? 'Orientation' : '方位检视器';
  return `<a class="rp-tool" href="${esc(href)}" target="_blank" rel="noopener">🗺 ${esc(label)}</a>`;
}

/**
 * 外壳布局：左侧固定导航 + 右侧内容区。
 *
 * 只有当前面板显示，所以 Cmd+F 默认只搜得到当前这一份——这跟各报告「全部平铺
 * 可 Cmd+F」的设计主张是冲突的。所以留了「平铺全部」开关：按下之后所有面板同时
 * 显示，搜索恢复全局。默认分栏，因为五份加起来将近六十万字符，一次全渲染很沉。
 */
export function renderShell(panes, { title = '', lang = 'zh', subtitle = '', alerts = [], alertsSrc = '', healthHtml = '', hudHtml = '', impactHtml = '', toolLinks = '' } = {}) {
  const t = SHELL_I18N[lang] ?? SHELL_I18N.zh;
  const nav = panes
    .map(
      (p, i) => `<button class="rp-nv${i === 0 ? ' rp-on' : ''}" data-pane="${esc(p.paneId)}" type="button">
  <span class="rp-nv-i">${String(i + 1)}</span>
  <span class="rp-nv-t"><b>${esc(lang === 'en' ? p.meta.labelEn : p.meta.label)}</b><small>${esc(lang === 'en' ? p.meta.hintEn : p.meta.hint)}</small></span>
</button>`,
    )
    .join('\n');

  const body = panes
    .map((p, i) => `<section class="rp-pane${i === 0 ? ' rp-on' : ''}" id="${esc(p.paneId)}">${p.html}</section>`)
    .join('\n');

  return `<!doctype html>
<html lang="${t.htmlLang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>${esc(title)} · ${esc(t.kicker)}</title>
<style>
/* ---- 外壳。视觉语言跟各报告同一套：冷灰印张 + 铁锈红印记 ---- */
:root{
  --paper:#f6f6f4; --panel:#fff; --ink:#1a1a18; --ink-2:#44443f; --ink-3:#77776f;
  --rule:#d2d5d0; --rule-2:#c2c6bf; --seal:#8a3324; --seal-soft:#8a332412;
  --rail:248px;
}
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{
  background:var(--paper); color:var(--ink);
  font:14px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
  -webkit-font-smoothing:antialiased;
}
.rp-app{display:flex;align-items:flex-start;min-height:100vh}

/* ---- 左侧导航 ---- */
.rp-rail{
  position:sticky;top:0;flex:0 0 var(--rail);width:var(--rail);height:100vh;
  background:var(--panel);border-right:1px solid var(--rule);
  display:flex;flex-direction:column;padding:22px 14px 16px;
}
.rp-brand{padding:0 8px 16px;border-bottom:1px solid var(--rule);margin-bottom:14px}
.rp-brand h1{margin:0;font-size:19px;font-weight:650;letter-spacing:.02em;line-height:1.3}
.rp-brand p{margin:5px 0 0;font-size:11.5px;color:var(--ink-3);letter-spacing:.06em}
.rp-brand .rp-sub{margin-top:8px;font-size:11.5px;color:var(--ink-2);line-height:1.5}
.rp-navlab{padding:0 8px 8px;font-size:10.5px;letter-spacing:.14em;color:var(--ink-3);text-transform:uppercase}
.rp-nv{
  display:flex;align-items:center;gap:10px;width:100%;padding:9px 8px;margin-bottom:2px;
  border:0;border-radius:7px;background:transparent;cursor:pointer;text-align:left;
  color:var(--ink-2);font:inherit;transition:background .12s,color .12s;
}
.rp-nv:hover{background:#0000000a}
.rp-nv .rp-nv-i{
  flex:0 0 22px;height:22px;border-radius:5px;border:1px solid var(--rule-2);
  display:grid;place-items:center;font-size:11px;color:var(--ink-3);background:var(--paper);
}
.rp-nv .rp-nv-t{display:flex;flex-direction:column;min-width:0}
.rp-nv .rp-nv-t b{font-weight:600;font-size:13.5px;color:var(--ink)}
.rp-nv .rp-nv-t small{font-size:11px;color:var(--ink-3);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.rp-nv.rp-on{background:var(--seal-soft)}
.rp-nv.rp-on .rp-nv-i{background:var(--seal);border-color:var(--seal);color:#fff}
.rp-nv.rp-on .rp-nv-t b{color:var(--seal)}
.rp-railfoot{margin-top:auto;padding:12px 8px 0;border-top:1px solid var(--rule)}
.rp-allbtn{
  width:100%;padding:7px 10px;border:1px solid var(--rule-2);border-radius:7px;
  background:var(--panel);color:var(--ink-2);font:inherit;font-size:12px;cursor:pointer;
}
.rp-allbtn:hover{border-color:var(--seal);color:var(--seal)}
.rp-allbtn:focus-visible{outline:2px solid var(--seal);outline-offset:2px}
.rp-tool{
  display:block;width:100%;margin-top:6px;padding:7px 10px;border:1px solid var(--rule-2);
  border-radius:7px;background:var(--panel);color:var(--ink-2);font:inherit;font-size:12px;
  text-align:center;text-decoration:none;cursor:pointer;
}
.rp-tool:hover{border-color:var(--seal);color:var(--seal);background:var(--seal-soft)}
.rp-tool:focus-visible{outline:2px solid var(--seal);outline-offset:2px}
.rp-railfoot p{margin:8px 2px 0;font-size:10.5px;color:var(--ink-3);line-height:1.5}

/* ---- 内容区 ---- */
.rp-main{flex:1 1 auto;min-width:0}
.rp-pane{display:none}
.rp-pane.rp-on{display:block}
.rp-app.rp-all .rp-pane{display:block;border-bottom:1px solid var(--rule)}
.rp-app.rp-all .rp-rail .rp-nv{opacity:.55}

/* ---- 各报告原本自己撑满视口，塞进 pane 之后交给内容区控制宽度 */
.rp-pane{max-width:100%;overflow-x:auto}

/* ---- 执行告警面板：常驻在内容区顶部，不随面板切换消失 ---- */
.rp-alerts{
  margin:16px 18px 0;padding:10px 14px;border:1px solid var(--rule-2);
  border-left:4px solid var(--seal);border-radius:8px;background:var(--panel);
}
.rp-alerts[hidden]{display:none}
.rp-al-hd{display:flex;align-items:center;gap:8px;font-size:13px;color:var(--ink)}
.rp-al-hd b{font-weight:650}
.rp-al-ico{color:var(--seal);font-size:14px}
.rp-al-c{
  min-width:20px;padding:0 6px;border-radius:9px;background:var(--seal);color:#fff;
  font-size:11px;font-weight:700;text-align:center;line-height:18px;
}
.rp-al-h{font-size:11.5px;color:var(--ink-3)}
.rp-al-l{list-style:none;margin:8px 0 0;padding:0}
.rp-al{display:flex;align-items:baseline;gap:8px;padding:4px 0;border-top:1px solid var(--rule)}
.rp-al:first-child{border-top:0}
.rp-al-b{
  flex:0 0 auto;padding:1px 6px;border-radius:4px;font-size:10.5px;font-weight:700;
  background:#eef1ec;color:var(--ink-2);
}
.rp-al-s2 .rp-al-b,.rp-al-s3 .rp-al-b{background:var(--seal);color:#fff}
.rp-al-n{font-size:12.5px;color:var(--ink);font-weight:600}
.rp-al-d{flex:1 1 auto;font-size:12px;color:var(--ink-3);word-break:break-word}
@media print{.rp-alerts{break-inside:avoid}}

/* ---- 上游健康面板：报告顶上的一行"谁被关了闸"，与告警面板并列 ---- */
.rp-health{
  margin:16px 18px 0;padding:10px 14px;border:1px solid var(--rule-2);
  border-left:4px solid #2c6e8f;border-radius:8px;background:var(--panel);
}
.rp-hl-hd{display:flex;align-items:center;gap:8px;font-size:13px;color:var(--ink)}
.rp-hl-hd b{font-weight:650}
.rp-hl-ico{color:#2c6e8f;font-size:14px}
.rp-hl-c{font-size:11.5px;color:var(--ink-2);font-weight:600}
.rp-hl-c-trip{color:#8a3324}
.rp-hl-h{font-size:11.5px;color:var(--ink-3)}
.rp-hl-t{width:100%;border-collapse:collapse;margin-top:8px;font-size:12px}
.rp-hl-t th{
  text-align:left;font-weight:600;font-size:10.5px;letter-spacing:.08em;
  color:var(--ink-3);text-transform:uppercase;padding:0 8px 4px 0;border-bottom:1px solid var(--rule);
}
.rp-hl-t td{padding:4px 8px 4px 0;border-top:1px solid var(--rule);vertical-align:baseline}
.rp-hl-r.rp-hl-trip td{background:var(--seal-soft)}
.rp-hl-fp{word-break:break-all}
.rp-hl-n{white-space:nowrap;text-align:right;font-variant-numeric:tabular-nums}
th.rp-hl-n{text-align:right}
.rp-hl-st{font-size:10.5px;color:var(--ink-3)}
.rp-hl-open{
  padding:1px 6px;border-radius:4px;background:var(--seal);color:#fff;font-weight:700;
}
.rp-hl-child{
  margin-left:6px;padding:0 5px;border-radius:3px;background:#e7f0f5;color:#20566f;
  font-size:10px;font-weight:600;
}
.rp-hl-dim{color:var(--ink-3)}
.rp-hl-f{margin-top:6px;font-size:11px;color:var(--ink-3)}
@media print{.rp-health{break-inside:avoid}}

/* ---- 判冻口径条：一行说清"这把尺子"，免得冻帧比例成了没法核对的孤立数 ---- */
.rp-hudbar{
  margin:8px 18px 0;padding:8px 14px;border:1px solid var(--rule-2);border-radius:8px;
  background:var(--panel);display:flex;flex-wrap:wrap;align-items:baseline;gap:10px;
  font-size:12.5px;color:var(--ink);
}
.rp-hb-ico{color:#2c6e8f;font-size:14px}
.rp-hudbar b{font-weight:650;font-size:13px}
.rp-hb-k{font-size:10.5px;letter-spacing:.08em;color:var(--ink-3);text-transform:uppercase}
.rp-hb-v{font-variant-numeric:tabular-nums;color:var(--ink)}
.rp-hb-n{font-variant-numeric:tabular-nums;font-weight:650}
.rp-hb-n-bad{color:#8a3324}
.rp-hb-warn{
  padding:1px 7px;border-radius:4px;background:#fbeecd;color:#6b4a12;
  font-size:11px;font-weight:600;
}
.rp-hb-h{margin-left:auto;font-size:11px;color:var(--ink-3)}
@media print{.rp-hudbar{break-inside:avoid}}

/* ---- 写回影响面板：连边改序后，告诉用户哪些集要重拼 / 哪些段要重出 ---- */
.rp-impact{
  margin:12px 18px 0;padding:10px 14px;border:1px solid var(--rule-2);
  border-left:4px solid #2c6e8f;border-radius:8px;background:var(--panel);
}
.rp-im-hd{display:flex;align-items:center;gap:8px;font-size:13px;color:var(--ink)}
.rp-im-hd b{font-weight:650}
.rp-im-ico{color:#2c6e8f;font-size:14px}
.rp-im-row{display:flex;flex-wrap:wrap;align-items:baseline;gap:8px;margin-top:8px;padding-top:8px;border-top:1px solid var(--rule)}
.rp-im-row:first-of-type{border-top:0}
.rp-im-label{font-size:12.5px;color:var(--ink);font-weight:600;flex:0 0 auto}
.rp-im-label b{color:#2c6e8f}
.rp-im-chips{display:flex;flex-wrap:wrap;gap:5px;flex:1 1 240px}
.rp-im-chip{display:inline-block;padding:1px 8px;border-radius:5px;background:#e7f0f5;color:#20566f;font-size:11.5px;font-weight:600}
.rp-im-chip-seg{background:#f3ece3;color:#8a5a24}
.rp-im-why{flex:1 1 100%;font-size:11.5px;color:var(--ink-3)}
.rp-im-howto{margin-top:8px;font-size:11.5px;color:var(--ink-2)}
@media print{.rp-impact{break-inside:avoid}}

@media (max-width:900px){
  .rp-app{display:block}
  .rp-rail{position:static;width:auto;height:auto;flex:none;border-right:0;border-bottom:1px solid var(--rule)}
  .rp-railfoot{margin-top:12px}
}
@media print{
  .rp-rail{display:none}
  .rp-pane{display:block!important;break-after:page}
}

/* ---- 各面板自己的样式，已加作用域前缀 ---- */
${panes.map((p) => `/* ===== ${p.id} ===== */\n${p.css}`).join('\n')}
</style>
</head>
<body>
<div class="rp-app" id="rp-app">
  <nav class="rp-rail">
    <div class="rp-brand">
      <h1>${esc(title)}</h1>
      <p>${esc(t.kicker)}</p>
      ${subtitle ? `<div class="rp-sub">${esc(subtitle)}</div>` : ''}
    </div>
    <div class="rp-navlab">${esc(t.nav)}</div>
    ${nav}
    <div class="rp-railfoot">
      <button class="rp-allbtn" id="rp-allbtn" type="button">${esc(t.expandAll)}</button>
      ${toolLinks}
      <p>${esc(t.expandHint)}</p>
    </div>
  </nav>
  <main class="rp-main">
${healthHtml}
${hudHtml}
${renderAlerts(alerts, lang, { src: alertsSrc })}
${impactHtml}
${body}
  </main>
</div>
<script>
/* 执行告警面板：报告渲染时的快照可能早于后续步骤（⑪合集 / ⑫成片 的告警
   是报告之后才产生的），页面打开时再拉一次 run 目录里的 run-warnings.json 覆盖。
   file:// 直接打开时 fetch 会被浏览器拦掉，静默失败即可——静态快照仍在页面上。 */
(function(){
  var box=document.getElementById('rp-alerts');
  if(!box)return;
  var src=box.getAttribute('data-src');
  if(!src||!window.fetch)return;
  var ST=${JSON.stringify((ALERT_I18N[lang]??ALERT_I18N.zh).st)};
  var SEV={fail:3,error:2,timeout:2,warn:1};
  function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
  fetch(src,{cache:'no-store'}).then(function(r){return r.ok?r.json():null;}).then(function(j){
    if(!j||!j.warnings||!j.warnings.length)return;
    var ul=document.getElementById('rp-al-l');
    if(!ul)return;
    var html='';
    j.warnings.forEach(function(a){
      if(!a||!a.name)return;
      var st=String(a.status||'warn').toLowerCase();
      html+='<li class="rp-al rp-al-s'+(SEV[st]||1)+'"><span class="rp-al-b">'+esc(ST[st]||st)+'</span>'
        +'<span class="rp-al-n">'+esc(a.name)+'</span>'
        +(a.detail?'<span class="rp-al-d">'+esc(a.detail)+'</span>':'')+'</li>';
    });
    if(!html)return;
    ul.innerHTML=html;
    var c=box.querySelector('.rp-al-c');
    if(c)c.textContent=String(j.warnings.length);
    box.hidden=false;
  }).catch(function(){});
})();
</script>
<script>
/* 上游健康面板：与告警同理，⑨之后（⑪合集 / ⑫成片）才撞上的熔断，渲染快照里没有。
   页面打开时再拉一次 upstream_health.json 覆盖表格；file:// 打开被拦掉就静默失败。 */
(function(){
  var box=document.getElementById('rp-health');
  if(!box)return;
  var src=box.getAttribute('data-src');
  if(!src||!window.fetch)return;
  var T=${JSON.stringify((HEALTH_I18N[lang]??HEALTH_I18N.zh))};
  function esc(s){return String(s==null?'':s).replace(/[&<>"]/g,function(c){return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c];});}
  function tpl(x,v){return String(x||'').replace('%d',String(v)).replace('%s',String(v));}
  fetch(src,{cache:'no-store'}).then(function(r){return r.ok?r.json():null;}).then(function(j){
    if(!j||!j.scopes)return;
    var rows=[],opened=0,buckets=0,child=0;
    (j.scopes||[]).forEach(function(s){
      var items=s.items||[];
      items.forEach(function(it){
        rows.push({scope:s.scope||'?',fp:it.fp||'',hits:Number(it.count||0),
          sk:Number(it.skipped||0),open:!!it.opened,pids:Number(it.pids||0),
          child:it.from==='child',en:s.enabled!==false});
        if(it.fp)buckets++; if(it.opened)opened++;
      });
      if(!items.length)rows.push({scope:s.scope||'?',fp:'',hits:0,sk:0,open:false,pids:0,child:false,en:s.enabled!==false});
    });
    child=Number(j.child_records||0);
    var html='';
    rows.forEach(function(r){
      var st=r.open?('<span class="rp-hl-st rp-hl-open">'+esc(T.opened)+'</span>')
        :('<span class="rp-hl-st">'+esc(r.en?T.counting:'off')+'</span>');
      var fp=r.fp?(esc(r.fp)+(r.child?('<span class="rp-hl-child">'+esc(tpl(T.childTpl,r.pids))+'</span>'):''))
        :'<span class="rp-hl-dim">—</span>';
      html+='<tr class="rp-hl-r'+(r.open?' rp-hl-trip':'')+'"><td>'+esc(r.scope)+'</td>'
        +'<td class="rp-hl-fp">'+fp+'</td><td class="rp-hl-n">'+(r.hits||'—')+'</td>'
        +'<td class="rp-hl-n">'+(r.sk||'—')+'</td><td>'+st+'</td></tr>';
    });
    var tb=document.getElementById('rp-hl-b');
    if(tb&&html)tb.innerHTML=html;
    var c=box.querySelector('.rp-hl-c');
    if(c){
      c.textContent=opened?tpl(T.openedTpl,opened):(buckets?tpl(T.countingTpl,buckets):T.clean);
      c.className='rp-hl-c'+(opened?' rp-hl-c-trip':'');
    }
  }).catch(function(){});
})();
</script>
<script>
(function(){
  var app=document.getElementById('rp-app');
  var navs=[].slice.call(document.querySelectorAll('.rp-rail .rp-nv'));
  var panes=[].slice.call(document.querySelectorAll('.rp-main .rp-pane'));
  function show(id){
    navs.forEach(function(n){n.classList.toggle('rp-on',n.dataset.pane===id);});
    panes.forEach(function(p){p.classList.toggle('rp-on',p.id===id);});
    if(history.replaceState)history.replaceState(null,'','#'+id);
    window.scrollTo(0,0);
  }
  navs.forEach(function(n){n.addEventListener('click',function(){app.classList.remove('rp-all');show(n.dataset.pane);});});
  // 数字键 1–9 直接切面板
  document.addEventListener('keydown',function(e){
    if(e.metaKey||e.ctrlKey||e.altKey)return;
    var tag=(e.target&&e.target.tagName||'').toLowerCase();
    if(tag==='input'||tag==='textarea')return;
    var i=parseInt(e.key,10);
    if(i>=1&&i<=navs.length){app.classList.remove('rp-all');show(navs[i-1].dataset.pane);}
  });
  // 平铺：所有面板同时显示，Cmd+F 恢复全局
  var all=document.getElementById('rp-allbtn');
  var LBL={on:${JSON.stringify(t.collapse)},off:${JSON.stringify(t.expandAll)}};
  all.addEventListener('click',function(){
    var on=app.classList.toggle('rp-all');
    all.textContent=on?LBL.on:LBL.off;
  });
  // 深链：#pane-script 直接落到那一屏
  var h=(location.hash||'').replace(/^#/,'');
  if(h&&document.getElementById(h))show(h);
})();
</script>
${panes.map((p) => (p.js ? `<script>\n${p.js}\n</script>` : '')).filter(Boolean).join('\n')}
</body>
</html>`;
}

/* ------------------------------------------------------------------ */
/* CLI                                                                 */
/* ------------------------------------------------------------------ */

const USAGE = `report.mjs —— 把 novel 系列各 skill 的报告合成一张单页

  node scripts/report.mjs --from <demo目录> [--out report.html] [--lang zh|en]
  node scripts/report.mjs --outline o.json --cast c.json … [--out report.html]

  --from <目录>      按端到端 demo 工作目录约定自动发现：
                     outline/ characters/ art/ script/ storyboard/ frames/ 各取一份 json
                     （frames/ 里放 qc-results.json 会作为漂移检测面板）
  --outline <f>      单独指定某一段的 json，可与 --from 混用（显式的优先）
  --cast <f>
  --art <f>
  --script <f>
  --storyboard <f>
  --qc <f>           漂移检测结果（character-qc scan 产出的 results.json），不跑 render
  --video <f>        合集视频清单（⑪ 合集产出的 frames/episodes.json），出「合集视频」面板，不跑 render
  --final <f>        成片清单（⑫ 成片产出的 final/episodes.json），出「成片」面板，不跑 render
  --out <f>          输出路径，默认 report.html
  --lang zh|en       外壳与各报告的界面语言，默认 zh
  --title <s>        左上角标题，默认取第一份 json 的 source

  **给了哪几段就出哪几个面板**——只有角色就只有一个面板，六段齐全就是六个，
  有 frames/qc-results.json 就自动多出「漂移检测」面板，有 frames/episodes.json 就多出「合集视频」面板。
  各 skill 的 render 一行不改，仍然可以单独出各自的报告。`;

function flag(argv, name, fallback = null) {
  const i = argv.indexOf(name);
  return i >= 0 && argv[i + 1] && !argv[i + 1].startsWith('--') ? argv[i + 1] : fallback;
}

/** 在一个目录里找唯一一份看着像该段产出的 json（排掉报告与清单类文件）。 */
function findJson(dir, skill) {
  if (!existsSync(dir)) return null;
  // QC 面板特判：找 qc-results.json。PANES 里 dir='frames'，但流水线实际把
  // qc-results.json 写在 run 根 —— 两处都认，否则 --from 自动发现永远漏掉 QC 面板。
  if (skill === 'character-qc') {
    for (const f of [join(dir, 'qc-results.json'), join(dirname(dir), 'qc-results.json')]) {
      if (existsSync(f)) return f;
    }
    return null;
  }
  // 视频面板特判：找 episodes.json（⑪ 合集步骤产出的清单）
  if (skill === 'episodes') {
    const v = join(dir, 'episodes.json');
    if (existsSync(v)) return v;
    return null;
  }
  // 成片面板特判：找 final/episodes.json（⑫ 成片产出的清单）
  if (skill === 'final') {
    const v = join(dir, 'episodes.json');
    if (existsSync(v)) return v;
    return null;
  }
  const kind = skill.replace('novel-', '');
  const stem = kind === 'characters' ? 'cast' : kind;
  const files = readdirSync(dir)
    .filter((f) => f.endsWith('.json') && !/manifest|\.gates/i.test(f))
    .filter((f) => f.toLowerCase().includes(stem));
  return files.length ? join(dir, files[0]) : null;
}

/**
 * 从 run 目录扫出 QC 比对图：待检帧（frames/E01/xxx.png）与角色基准卡
 * （cast/<角色>/default/ten-view.v*.png，asset.json 的 name 才是真角色名）。
 * 抽成可注入 io 的纯函数，自测用内存 fs 就能验路径解析，不依赖真实 run。
 */
export function scanQCAssets(io, runDir) {
  const { existsSync: ex, readdirSync: rd, readFileSync: rf, statSync: st } = io;
  const frames = new Map();   // 文件名 → 相对 run 根的路径
  const bibles = new Map();   // 角色名 → 相对 run 根的路径
  const framesDir = join(runDir, 'frames');
  const castDir = join(runDir, 'cast');
  const walk = (d, depth) => {
    if (depth > 3 || !ex(d)) return;
    for (const e of rd(d, { withFileTypes: true })) {
      const p = join(d, e.name);
      if (e.isDirectory()) walk(p, depth + 1);
      else if (/\.(png|jpe?g|webp)$/i.test(e.name) && !/_thumb\.webp$/i.test(e.name)) {
        frames.set(e.name, relative(runDir, p).split('\\').join('/'));
      }
    }
  };
  try { walk(framesDir, 0); } catch { /* run 没出帧就不挂图 */ }
  try {
    if (ex(castDir)) {
      for (const e of rd(castDir, { withFileTypes: true })) {
        if (!e.isDirectory()) continue;
        const assetPath = join(castDir, e.name, 'asset.json');
        let name = e.name;
        try { name = JSON.parse(rf(assetPath, 'utf8')).name || e.name; } catch { /* 用目录名兜底 */ }
        const tvDir = join(castDir, e.name, 'default');
        if (!ex(tvDir)) continue;
        const files = rd(tvDir).filter((f) => /^ten-view\.v\d+\.png$/i.test(f));
        if (!files.length) continue;
        files.sort((a, b) => {
          let ta = 0, tb = 0;
          try { ta = st(join(tvDir, a)).mtimeMs; tb = st(join(tvDir, b)).mtimeMs; } catch { /* ignore */ }
          return (tb - ta) || (Number((b.match(/\d+/) || [0])[0]) - Number((a.match(/\d+/) || [0])[0]));
        });
        bibles.set(name, `cast/${e.name}/default/${files[0]}`);
      }
    }
  } catch { /* cast 没出卡就不挂图 */ }
  return { frames, bibles };
}

/**
 * 给一行 QC 结果算「待检帧 / 角色基准卡」两张图的相对路径。
 * 找不到就返回空串 —— 报告里宁可不挂图，也绝不挂断链图。
 */
export function qcRowImages(row, assets) {
  const frame = String(row?.frame || '').trim();
  const char = String(row?.charName || '').trim();
  return {
    frame: assets?.frames?.get(frame) || '',
    bible: char ? (assets?.bibles?.get(char) || '') : '',
  };
}

/**
 * 生成 QC 面板 HTML（漂移检测结果）。
 * results.json 格式：{ frame, charName, level, max, reasons, scores }[]
 */
export function buildQCPane(results, paneMeta, lang, runDir = '.') {
  const t = lang === 'en' ? {
    title: 'Drift QC',
    subtitle: 'Frame vs Bible Card Comparison',
    pass: 'PASS',
    warn: 'WARN',
    fail: 'FAIL',
    score: 'Score',
    reason: 'Reason',
    summary: 'Summary',
    chars: 'Characters',
  } : {
    title: '漂移检测',
    subtitle: '生成帧 vs 圣经卡比对',
    pass: '通过',
    warn: '警告',
    fail: '失败',
    score: '分数',
    reason: '证据',
    summary: '结论',
    chars: '角色',
  };

  // 颜色映射
  const levelColor = (level) => {
    if (level === 'pass') return '#2e9e4f';
    if (level === 'warn') return '#c08a00';
    if (level === 'fail') return '#c0392b';
    return '#888';
  };

  const assets = scanQCAssets({ existsSync, readdirSync, readFileSync, statSync }, runDir);
  const imgTag = (src, label) => src
    ? `<a href="${esc(src)}" target="_blank" rel="noopener" title="${esc(label)}">`
      + `<img class="qc-thumb" src="${esc(src)}" alt="${esc(label)}" loading="lazy"></a>`
    : '';

  const rows = results.map((r, i) => {
    const color = levelColor(r.level);
    const scoresHtml = DRIFT_DIMS.map((d) => {
      const s = r.scores?.[d.id];
      if (!s) return '';
      return `<tr><td>${esc(d.zh)}</td><td class="s${s.score}">${s.score}/5</td><td>${esc(s.note || '')}</td></tr>`;
    }).join('');

    const reasonsHtml = (r.reasons || []).length
      ? `<ul>${r.reasons.map((x) => `<li>${esc(x)}</li>`).join('')}</ul>`
      : '';

    const imgs = qcRowImages(r, assets);
    const imagesHtml = (imgs.frame || imgs.bible)
      ? `<div class="qc-imgs">${imgTag(imgs.frame, '待检帧 ' + r.frame)}`
        + `${imgTag(imgs.bible, '基准卡 ' + r.charName)}</div>`
      : '';

    return `<tr>
      <td rowspan="${DRIFT_DIMS.length + 1}"><b>${esc(r.frame)}</b><br><small>${esc(t.chars)}: ${esc(r.charName)}</small>${imagesHtml}</td>
      <td rowspan="${DRIFT_DIMS.length + 1}" style="text-align:center;font-size:18px;font-weight:700;color:${color}">${(r.level || '?').toUpperCase()}</td>
      ${scoresHtml}
    </tr>
    ${reasonsHtml ? `<tr><td colspan="3" class="reasons">${reasonsHtml}</td></tr>` : ''}
    ${r.summary ? `<tr><td colspan="3" class="summary">${esc(r.summary)}</td></tr>` : ''}`;
  }).join('');

  return `<!doctype html>
<html lang="${lang}">
<head>
<meta charset="utf-8">
<title>${esc(t.title)}</title>
<style>
body{font-family:system-ui,'Microsoft YaHei',sans-serif;margin:24px;background:#fafafa;color:#222}
h2{font-size:16px;margin-bottom:16px}
table{border-collapse:collapse;width:100%;background:#fff}
td,th{border:1px solid #e3e3e6;padding:6px 10px;font-size:13px}
.th{background:#f0f0f2;font-weight:600}
.s0{background:#eaf7ee}.s1{background:#e7f4ea}.s2{background:#fff6e0}
.s3{background:#ffe9cc}.s4{background:#ffd9cc}.s5{background:#ffccc0}
.reasons{color:#b03;font-size:12px}.summary{color:#555;font-style:italic}
.qc-imgs{display:flex;gap:6px;margin-top:6px;flex-wrap:wrap}
.qc-thumb{width:96px;height:96px;object-fit:cover;border:1px solid #d8d8dc;border-radius:4px;background:#f0f0f2;cursor:zoom-in}
</style>
</head>
<body>
<h2>${esc(t.title)} — ${esc(t.subtitle)}</h2>
<table>
<tr><th class="th">帧</th><th class="th">结论</th><th class="th">维度</th><th class="th">分数</th><th class="th">${esc(t.reason)}</th></tr>
${rows}
</table>
</body>
</html>`;
}

/**
 * 生成「合集视频」面板 HTML（直接读 ⑪ 合集步骤产出的 episodes.json）。
 * 与漂移检测面板同一套路：不走 skill render，report.mjs 自己出 HTML。
 *
 * episodes.json 结构：{ episodes: [{ ep, video, segments, missing }] }
 *   - video：相对 frames/ 的成片路径（如 episodes/E01.mp4），null = 该集没出片
 *   - missing：被跳过的缺失片段 id 列表
 * 视频文件相对路径由 rebaseAssets 按 fromDir(=frames) 重定位到输出目录。
 */
export function buildVideoPane(doc, paneMeta, lang) {
  const t = lang === 'en' ? {
    title: 'Compilation',
    subtitle: 'One full mp4 per episode, missing clips skipped',
    ep: (n) => `Episode ${n}`,
    missing: (ids) => `${ids.length} clip(s) skipped`,
    none: 'No clip video',
    empty: 'No compilation clips yet',
  } : {
    title: '合集视频',
    subtitle: '每集一条完整 mp4，缺失片段自动跳过',
    ep: (n) => `第 ${n} 集`,
    missing: (ids) => `跳过 ${ids.length} 个缺失片段`,
    none: '无片段视频',
    empty: '暂无成片视频',
  };
  const eps = Array.isArray(doc?.episodes) ? doc.episodes : [];

  const items = eps.map((m) => {
    const n = String(m.ep ?? '').padStart(2, '0');
    const label = t.ep(m.ep);
    if (!m.video) {
      const note = m.missing?.length ? ` · ${t.missing(m.missing)}` : '';
      return `<li><b>${label}</b>：<span class="miss">${esc(t.none)}</span><span class="meta">${note}</span></li>`;
    }
    const note = m.missing?.length ? ` · ${t.missing(m.missing)}` : '';
    return `<li><b>${label}</b><span class="meta">${note}</span>
      <video controls preload="metadata" src="${esc(m.video)}"></video></li>`;
  }).join('');

  const body = eps.length ? items : `<p class="empty">${esc(t.empty)}</p>`;

  return `<!doctype html>
<html lang="${lang}">
<head>
<meta charset="utf-8">
<title>${esc(t.title)}</title>
<style>
body{font-family:system-ui,'Microsoft YaHei',sans-serif;margin:24px;background:#fafafa;color:#222}
h2{font-size:16px;margin-bottom:16px}
ul{list-style:none;padding:0}
li{background:#fff;border:1px solid #e3e3e6;border-radius:10px;padding:14px;margin-bottom:16px}
video{width:100%;max-width:880px;border-radius:8px;margin-top:10px;background:#000;display:block}
.miss{color:#b00}.meta{color:#888;font-size:12px;margin-left:6px}.empty{color:#888}
</style>
</head>
<body>
<h2>${esc(t.title)} — ${esc(t.subtitle)}</h2>
<ul>
${body}
</ul>
</body>
</html>`;
}

/**
 * 生成「成片」面板 HTML（直接读 ⑫ 成片步骤产出的 final/episodes.json）。
 *
 * 与「合集视频」的区别：合集是 ⑪ 拼出来的无声/无字幕底片；成片是 ⑫ 加了
 * 角色配音、按分镜台词段对位、烧了字幕的最终 mp4。清单里 `audio` 为 false
 * 时明确标「静音」，避免再把静音版误当成配好音的成片。
 */
export function buildFinalPane(doc, paneMeta, lang) {
  const t = lang === 'en' ? {
    title: 'Final cuts',
    subtitle: 'Voice by character, subtitles aligned to storyboard lines',
    ep: (n) => `Episode ${n}`,
    audio: 'Audio', silent: 'Silent', dur: (s) => `${s}s`,
    empty: 'No final cuts yet',
  } : {
    title: '成片',
    subtitle: '按角色分配音色，字幕按分镜台词段定位',
    ep: (n) => `第 ${n} 集`,
    audio: '有声', silent: '静音', dur: (s) => `${s} 秒`,
    empty: '暂无成片',
  };
  const eps = Array.isArray(doc?.episodes) ? doc.episodes : [];
  const items = eps.map((m) => {
    const src = m.src || m.url || m.file || '';
    const rawEp = String(m.ep || String(m.file || '').split('_')[0] || '');
    const epNo = rawEp.replace(/^[Ee]0*/, '') || rawEp;
    const label = t.ep(epNo);
    const dur = Number(m.duration || 0);
    const hasAudio = m.audio === true;
    const meta = [
      dur > 0 ? t.dur(dur.toFixed(1)) : '',
      `<span class="${hasAudio ? 'ok' : 'warn'}">${esc(hasAudio ? t.audio : t.silent)}</span>`,
    ].filter(Boolean).join(' · ');
    if (!src) {
      return `<li><b>${esc(label)}</b>：<span class="warn">${esc(t.empty)}</span></li>`;
    }
    return `<li><b>${esc(label)}</b><span class="meta">${meta}</span>
      <video controls preload="metadata" src="${esc(src)}"></video></li>`;
  }).join('');
  const body = eps.length ? items : `<p class="empty">${esc(t.empty)}</p>`;

  return `<!doctype html>
<html lang="${lang}">
<head>
<meta charset="utf-8">
<title>${esc(t.title)}</title>
<style>
body{font-family:system-ui,'Microsoft YaHei',sans-serif;margin:24px;background:#fafafa;color:#222}
h2{font-size:16px;margin-bottom:16px}
ul{list-style:none;padding:0}
li{background:#fff;border:1px solid #e3e3e6;border-radius:10px;padding:14px;margin-bottom:16px}
video{width:100%;max-width:880px;border-radius:8px;margin-top:10px;background:#000;display:block}
.meta{color:#888;font-size:12px;margin-left:6px}
.ok{color:#128a4a}.warn{color:#b06000}.empty{color:#888}
</style>
</head>
<body>
<h2>${esc(t.title)} — ${esc(t.subtitle)}</h2>
<ul>
${body}
</ul>
</body>
</html>`;
}

const DRIFT_DIMS = [
  { id: 'face_shape', zh: '脸型骨相' },
  { id: 'features', zh: '五官' },
  { id: 'hair', zh: '发型发饰' },
  { id: 'costume', zh: '服装' },
  { id: 'accessory', zh: '标志性配饰' },
  { id: 'skin_makeup', zh: '肤色妆容' },
  { id: 'age_aura', zh: '年龄气质' },
  { id: 'build_posture', zh: '身材体态' },
];

function main(argv) {
  if (!argv.length || argv.includes('-h') || argv.includes('--help')) {
    console.log(USAGE);
    return;
  }
  const from = flag(argv, '--from');
  const outPath = resolve(flag(argv, '--out', 'report.html'));
  const outDir = dirname(outPath);
  const lang = flag(argv, '--lang', 'zh');

  // 路径来源：显式参数优先，其次从 --from 目录自动发现
  const paths = {};
  for (const p of PANES) {
    const explicit = flag(argv, p.flag);
    paths[p.flag] = explicit ? resolve(explicit) : from ? findJson(resolve(from, p.dir), p.skill) : null;
  }

  const chosen = PANES.filter((p) => paths[p.flag]);
  if (!chosen.length) throw new Error(`没有找到任何一段的产出。\n\n${USAGE}`);

  const panes = [];
  for (const p of chosen) {
    const jsonPath = paths[p.flag];
    let html;

    if (p.isQC) {
      // QC 面板：直接读 results.json 生成 HTML（character-qc report 的轻量版）
      try {
        const results = JSON.parse(readFileSync(jsonPath, 'utf8'));
        // run 根 = qc-results.json 所在目录；图片（frames/E*/…、cast/…）相对它解析，
        // makePane 的 rebaseAssets 再按输出文件位置重算，合成页里图就不会断。
        html = buildQCPane(results, p, lang, dirname(jsonPath));
      } catch (e) {
        console.error(`⚠️ QC 数据解析失败：${e.message}`);
        continue;
      }
    } else if (p.isVideo) {
      // 视频面板：直接读 ⑪ 合集步骤的 episodes.json 生成 <video> 列表
      try {
        const doc = JSON.parse(readFileSync(jsonPath, 'utf8'));
        html = buildVideoPane(doc, p, lang);
      } catch (e) {
        console.error(`⚠️ 视频数据解析失败：${e.message}`);
        continue;
      }
    } else if (p.isFinal) {
      // 成片面板：直接读 ⑫ 成片步骤的 final/episodes.json 生成 <video> 列表
      try {
        const doc = JSON.parse(readFileSync(jsonPath, 'utf8'));
        html = buildFinalPane(doc, p, lang);
      } catch (e) {
        console.error(`⚠️ 成片数据解析失败：${e.message}`);
        continue;
      }
    } else {
      const cli = join(skillsDir, p.skill, 'scripts', `${p.skill}.mjs`);
      const args = ['render', jsonPath, '--html', '--lang', lang];
      for (const need of p.needs) {
        // 上游有就带上；没有就不带，各 skill 自己会说明跳过了什么
        if (paths[need]) args.push(need, paths[need]);
      }
      // 分镜面板：demo 根目录下有 frames/ 就带上（关键帧图存在才挂，布局兼容 gen_frames_v3）
      if (p.id === 'storyboard') {
        const framesDir = resolve(dirname(jsonPath), '..', 'frames');
        if (existsSync(framesDir)) args.push('--frames', framesDir);
        args.push(...rollCallArgsForReport());
      }
      try {
        // cwd 定在 json 所在目录：各 skill 的图存在检查是相对那里做的
        html = execFileSync(process.execPath, [cli, ...args], {
          cwd: dirname(jsonPath),
          encoding: 'utf8',
          maxBuffer: 64 * 1024 * 1024,
          env: { ...process.env, NODE_OPTIONS: '' },
        });
      } catch (e) {
        const why = (e.stderr || e.message || '').trim().split('\n')[0];
        console.error(`⚠️ ${p.skill} 这一段没渲染出来，跳过：${why}`);
        continue;
      }
    }
    const pane = makePane(html, { id: p.id, fromDir: dirname(jsonPath), outDir });
    pane.meta = p;
    panes.push(pane);
  }

  if (!panes.length) throw new Error('每一段都没渲染成功，没有可合成的内容');

  const titleFlag = flag(argv, '--title');
  let title = titleFlag;
  if (!title) {
    const first = paths[chosen[0].flag];
    try {
      title = JSON.parse(readFileSync(first, 'utf8')).source ?? '';
    } catch { /* 读不出来就退回文件名 */ }
    if (!title) title = basename(first).replace(/[-_](cast|outline|art|script|storyboard)\.json$/i, '').replace(/\.json$/i, '');
  }

  const sub = panes.map((p) => (lang === 'en' ? p.meta.labelEn : p.meta.label)).join(lang === 'en' ? ' · ' : ' · ');

  // ── 执行告警 ──────────────────────────────────────────────────
  // 告警 sidecar 由流水线实时刷新（run-warnings.json）。渲染时先读一份快照，
  // 页面打开后还会再拉一次覆盖——报告渲染时还没发生的告警也能看到。
  const warningsFlag = flag(argv, '--warnings');
  let alerts = [];
  let alertsSrc = '';
  if (warningsFlag) {
    const wPath = resolve(warningsFlag);
    try {
      if (existsSync(wPath)) {
        const j = JSON.parse(readFileSync(wPath, 'utf8'));
        alerts = Array.isArray(j.warnings) ? j.warnings : [];
      }
    } catch (e) {
      console.error(`⚠️ 告警数据读取失败：${e.message}`);
    }
    // 相对 outDir 的路径，浏览器按 report.html 所在位置解析
    alertsSrc = relative(outDir, wPath).split('\\').join('/') || 'run-warnings.json';
  }

  // ── 上游健康表（P73）─────────────────────────────────────────
  // 与告警同一个位置、同一个时机：run 目录的 upstream_health.json。
  // 报告顶部放这张表，是为了让"只看报告"的人也知道这次 run 被关过闸。
  let healthHtml = '';
  const healthFlag = flag(argv, '--health');
  if (healthFlag) {
    const hPath = resolve(healthFlag);
    try {
      if (existsSync(hPath)) {
        const h = JSON.parse(readFileSync(hPath, 'utf8'));
        healthHtml = renderHealth(h, lang, {
          src: relative(outDir, hPath).split('\\').join('/') || 'upstream_health.json',
        });
      }
    } catch (e) {
      console.error(`⚠️ 上游健康表读取失败：${e.message}`);
    }
  }

  // ── 判冻口径条（P77）────────────────────────────────────────
  // 与健康表同源同位置：run 目录里的 talk_report.json（check_talk 落盘）。
  // 传 --hud 可显式指定；不传就在告警/健康表同一个 run 目录里找。
  let hudHtml = '';
  try {
    const hudFlag = flag(argv, '--hud');
    const runDir = hudFlag ? dirname(resolve(hudFlag))
      : healthFlag ? dirname(resolve(healthFlag))
        : warningsFlag ? dirname(resolve(warningsFlag)) : '';
    const hud = readHudParams(runDir);
    if (hud) {
      hudHtml = renderHudBand(hud, lang, {
        src: relative(outDir, join(runDir, 'talk_report.json')).split('\\').join('/'),
      });
    }
  } catch (e) {
    console.error(`⚠️ 判冻口径读取失败：${e.message}`);
  }

  // ── 写回影响清单 ─────────────────────────────────────────────
  // 静态快照内联进报告（file:// 双击也能看）。清单由画布写回 handler 落在
  // storyboard/writeback-impact.json；重拼后 action 会被清掉，重渲染即消失。
  let impactHtml = '';
  const impactFlag = flag(argv, '--impact');
  if (impactFlag) {
    const iPath = resolve(impactFlag);
    try {
      if (existsSync(iPath)) {
        const doc = JSON.parse(readFileSync(iPath, 'utf8'));
        impactHtml = buildImpactPane(doc, lang);
      }
    } catch (e) {
      console.error(`⚠️ 写回影响清单读取失败：${e.message}`);
    }
  }

  // ── 相关工具入口 ─────────────────────────────────────────────
  // 方位检视器由第⑧步同批产出，存在就在导航底部挂相对链接（file:// 双击可用）。
  const toolLinks = buildToolLinks(outDir, lang);

  writeFileSync(outPath, renderShell(panes, { title, lang, subtitle: sub, alerts, alertsSrc, healthHtml, hudHtml, impactHtml, toolLinks }));
  console.log(`✓ ${panes.length} 个面板 → ${relative(process.cwd(), outPath) || outPath}`);
  for (const p of panes) console.log(`    ${lang === 'en' ? p.meta.labelEn : p.meta.label}  ${p.title || ''}`);
  if (alerts.length) console.log(`    ⚠ 执行告警  ${alerts.length} 条`);
  if (healthHtml) console.log('    🩺 上游健康面板 已显示');
  if (hudHtml) console.log('    📏 判冻口径条 已显示');
  if (impactHtml) console.log('    ↻ 写回影响面板 已显示');
  if (toolLinks) console.log('    🗺 方位检视器入口 已挂载');
}

function isMainModule() {
  if (!process.argv[1]) return false;
  try {
    return resolve(process.argv[1]) === resolve(fileURLToPath(import.meta.url));
  } catch {
    return false;
  }
}

if (isMainModule()) {
  process.stdout.on('error', (e) => {
    if (e.code === 'EPIPE') process.exit(0);
    throw e;
  });
  try {
    main(process.argv.slice(2));
  } catch (error) {
    console.error(error instanceof Error ? error.message : error);
    process.exit(1);
  }
}
