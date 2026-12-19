#!/usr/bin/env node
// novel-script 自测：不调模型、不花额度，只验确定性逻辑。
// 原则与仓库里其他 skill 一致：每道质量门都要有击穿用例——
// 证明它真的会拦，不是一个永远为真的假测试。

import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  DEFAULT_PARAMS,
  computeStats,
  fixGates,
  fixCharIds,
  fixFlowCast,
  fixLines,
  fixProse,
  gateReport,
  lineChars,
  overBy,
  paramsOf,
  renderHtml,
  renderMarkdown,
  sceneSeconds,
  seedFromOutline,
  slug,
  underBy,
  validateScript,
} from './novel-script.mjs';

const here = dirname(fileURLToPath(import.meta.url));
// 样例剧本是按旧口径 4.5 字/秒写的，而代码默认值 2026-12-19 起改为 3.2。
// 本文件里大量用例（全绿基线、浮点边界、逐门击穿）的期望值都是按 4.5 校准的，测的是
// 「门本身」而不是「样例质量」。所以 FIXTURE 显式钉住旧参数，让它们继续有效；
// 新默认口径的效果由下方 statsNew 单独验证（同一份剧本应被估得明显更长）。
const LEGACY_PARAMS = { charsPerSecond: 4.5, actionSeconds: 2.5, tolerance: 0.15 };
const FIXTURE_RAW = JSON.parse(readFileSync(join(here, '../examples/渡口-script.json'), 'utf8'));
const FIXTURE = { ...FIXTURE_RAW, params: LEGACY_PARAMS };
const OUTLINE = JSON.parse(readFileSync(join(here, '../references/test-fixtures/upstream/渡口-outline.json'), 'utf8'));
const ART = JSON.parse(readFileSync(join(here, '../references/test-fixtures/upstream/渡口-art.json'), 'utf8'));
const CAST = JSON.parse(readFileSync(join(here, '../references/test-fixtures/upstream/渡口-cast.json'), 'utf8'));
const CTX = { outline: OUTLINE, art: ART };

let passed = 0;
function ok(cond, label) {
  assert.ok(cond, label);
  passed += 1;
}
function eq(actual, expected, label) {
  assert.equal(actual, expected, `${label} — 期望 ${expected}，实际 ${actual}`);
  passed += 1;
}
const clone = (x) => structuredClone(x);
const gate = (doc, id, ctx = {}) => gateReport(doc, ctx).find((g) => g.id === id);

/* ---------------- 时长引擎 ---------------- */

eq(lineChars('你好，世界。'), 6, '标点算时间——停顿也是时间');
eq(lineChars('  你 好  '), 2, '空白不算字符');
eq(lineChars(''), 0, '空串为零');
eq(lineChars(null), 0, 'null 不崩');

const sc = {
  flow: [
    { action: '雾漫上来。' },
    { speaker: 'C01', line: '一二三四五六七八九' }, // 9 字 → 2 秒
    { action: '船离岸。' },
  ],
};
const sec = sceneSeconds(sc);
eq(sec.action, 5, '两个动作节拍 × 2.5 秒');
// 语速参数已改成 3.2（2026-12-19 实测校准），期望值按默认参数推导，不再写死 4.5 的旧结果。
eq(sec.dialogue, Math.round((9 / DEFAULT_PARAMS.charsPerSecond) * 10) / 10, '9 字 ÷ 默认语速');
eq(sec.total, Math.round((sec.action + sec.dialogue) * 10) / 10, '总时长 = 台词 + 动作');
eq(sceneSeconds({ flow: [] }).total, 0, '空节拍流为零秒');

eq(paramsOf({}).charsPerSecond, DEFAULT_PARAMS.charsPerSecond, '默认参数生效');
eq(paramsOf({ params: { charsPerSecond: 6 } }).charsPerSecond, 6, 'params 可覆盖语速');
eq(paramsOf({ params: { charsPerSecond: 6 } }).tolerance, DEFAULT_PARAMS.tolerance, '只覆盖给出的键');
eq(sceneSeconds(sc, { ...DEFAULT_PARAMS, charsPerSecond: 9 }).dialogue, 1, '语速参数参与计算');

/* ---------------- computeStats ---------------- */

// computeStats 的纯计算逻辑回归（口径已由顶部 FIXTURE 钉成旧值 4.5）。
const stats = computeStats(FIXTURE);
eq(stats.totals.episodes, 6, '样例全六集');
eq(stats.totals.scenes, 9, '样例九场');
eq(stats.totals.lines, 123, '样例台词句数');
ok(stats.totals.estSeconds > 600 && stats.totals.estSeconds < 750, '预估总时长在目标带附近');
eq(stats.totals.targetSeconds, 720, '目标秒数汇总');
ok(stats.episodes.every((e) => e.est >= 102 && e.est <= 138), '每一集都落在 ±15% 容差带内');
ok(stats.episodes[0].dialogueSeconds > 0 && stats.episodes[0].actionSeconds > 0, '台词与动作分开计秒');
eq(stats.sceneTable.length, 9, '场次总表九行');
eq(stats.sceneTable[0].sceneId, 'S02', '场次总表按出场顺序');
ok(stats.sceneTable[0].lineCount > 0, '场次表带台词句数');
eq(stats.castLines.length, 6, '台词本六个说话人（含画外音，含第 6 集才开口的更夫）');
ok(stats.castLines[0].count >= stats.castLines[stats.castLines.length - 1].count, '台词本按句数降序');
const voEntry = stats.castLines.find((c) => c.id === 'VO');
ok(voEntry, '画外音单独成组');
eq(voEntry.lines[0].ep, 1, '台词条目带集号');
ok(voEntry.lines[0].sceneId === 'S01', '台词条目带场景');

// 新默认口径对照：同一个 4.5 口径写成的剧本，按 3.2 估时会明显更长。
// 3.2 比 4.5 慢 40.6%，估算秒数应同比例上涨；证明参数确实生效、且方向正确。
const statsNew = computeStats(FIXTURE_RAW);
ok(statsNew.totals.estSeconds > stats.totals.estSeconds * 1.2,
  '新口径 3.2 会把同一份剧本估得明显更长（旧剧本因此会超时长，需重写台词密度）');

/* ---------------- 质量门：全绿基线 ---------------- */

// 基线用「样例自带的旧口径」回归十三道门的判定逻辑本身。
// 不这么钉的话，2026-12-19 把默认语速改成 3.2 后，这份按 4.5 写的老样例会被 duration 门
// 判超时长，「全绿基线」就成了一条与口径绑定的假绿灯——它测的应该是门，不是样例。
const BASE = { ...FIXTURE, params: LEGACY_PARAMS };
ok(gateReport(BASE, CTX).every((g) => g.ok), '样例带上游全部门通过（旧口径基线）');
ok(gateReport(BASE).every((g) => g.ok), '不带上游也全部通过（对账门跳过）');
eq(gateReport(BASE).length, 13, '十三道门');

/* ---------------- 质量门：逐门击穿 ---------------- */

// duration — 写超
{
  const doc = clone(FIXTURE);
  for (let i = 0; i < 30; i++) doc.episodes[0].scenes[0].flow.push({ action: `加戏第 ${i} 拍。` });
  const g = gate(doc, 'duration');
  ok(!g.ok, '写超时长被拦');
  ok(g.detail.includes('超'), '超时报得出秒数');
}
// duration — 写欠
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes = [doc.episodes[0].scenes[0]];
  const g = gate(doc, 'duration');
  ok(!g.ok, '写欠时长被拦');
  ok(g.detail.includes('欠'), '欠时报得出秒数');
}
// duration — 容差可配
{
  const doc = clone(FIXTURE);
  doc.params = { tolerance: 0.01 };
  ok(!gate(doc, 'duration').ok, '容差收紧到 1% 后原样例不再达标');
}
// duration — 浮点边界：100×1.15 在 IEEE754 里是 114.99999999999999，
// 估时 115.0 会被判「超 0 秒」（实测 90s 目标下报过「第 2 集超 0 秒（估 103.5s）」）。
// 展示精度 0.1 秒，差值 < 0.05 必须视为相等，否则修复链会为 0 秒空转一轮。
{
  const doc = clone(FIXTURE);
  const ep = doc.episodes[0];
  ep.targetSeconds = 100;
  const base = ep.scenes[0];
  ep.scenes = [{
    sceneId: base.sceneId,
    characters: base.characters || [],
    flow: Array.from({ length: 46 }, (_, i) => ({ action: `第 ${i} 拍。` })),
  }];
  const st = computeStats({ episodes: [ep], params: doc.params }).episodes[0];
  eq(st.est, 115, '边界样例估时 = 46 拍 × 2.5 = 115s');
  ok(100 * 1.15 < 115, '浮点上限确实比 115 小（这条就是当年误报的来源）');
  ok(overBy(115, 100 * 1.15) === 0, 'overBy 吃掉浮点噪声，不判超');
  ok(underBy(115, 100 * 0.85) === 0, 'underBy 吃掉浮点噪声，不判欠');
  ok(gate(doc, 'duration').ok, '边界样例不再被时长门误拦（不会报「超 0 秒」）');
}
// dialogue-density — 台词太少（动作一拍不加，只把台词清空）
// 这道门对付的就是「26 拍动作 + 44 字台词也能过时长门」的老毛病
{
  const doc = clone(FIXTURE);
  for (const sc of doc.episodes[0].scenes) {
    sc.flow = sc.flow.filter((b) => typeof b.action === 'string');
  }
  const g = gate(doc, 'dialogue-density');
  ok(!g.ok, '台词清空后密度门拦住');
  ok(g.detail.includes('台词只有'), '报出台词字数');
  ok(g.detail.includes('下限'), '报出下限，便于按缺口补台词');
}
// dialogue-density — 动作拍超上限
{
  const doc = clone(FIXTURE);
  const ep = doc.episodes[0];
  ep.scenes[0].flow.unshift(...Array.from({ length: 24 }, (_, i) => ({ action: `堆拍第 ${i} 拍。` })));
  const g = gate(doc, 'dialogue-density');
  ok(!g.ok, '动作拍超上限被拦');
  ok(g.detail.includes('拍，上限'), '报出动作拍数与上限');
}

// line-length
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ speaker: 'C03', line: '这句台词故意写得非常非常长，长到一口气根本读不完，纯粹为了击穿单句上限这道门而存在。' });
  const g = gate(doc, 'line-length');
  ok(!g.ok, '超长台词被拦');
  ok(g.detail.includes('字'), '报出字数');
}
// speaker
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ speaker: 'C99', line: '我不在这场里。' });
  ok(!gate(doc, 'speaker').ok, '不在本场的说话人被拦');
}
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ speaker: 'VO', line: '画外音不受本场人物限制。' });
  ok(gate(doc, 'speaker').ok, 'VO 合法');
}
// prose-char-id — 正文里混写角色 id（真实事故：E02/E08 写「C01与C02背靠背」，
// 同一场又写「如意咬紧牙关」，同一个人一会叫人名一会叫编号，下游提示词认不出）
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ action: 'C01与C03背靠背立于场中央。' });
  const g = gate(doc, 'prose-char-id', CTX);
  ok(!g.ok, '正文写角色 id 被拦');
  ok(g.detail.includes('C01'), '报出具体 id');
}
// prose-char-id — speaker 字段本来就该是 id，不算违规
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ speaker: 'C01', line: '走吧。' });
  ok(gate(doc, 'prose-char-id', CTX).ok, 'speaker 用 id 不误伤');
}
// prose-char-id — 编号形态不误伤（SC01／ABC01／C012）
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ action: '镜头切到SC01的航拍，C012号仓房起火。' });
  ok(gate(doc, 'prose-char-id', CTX).ok, '场景号／其它编号不误伤');
}
// prose-char-id — 修复端把人名换回去，一个字不改
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ action: 'C01与C03背靠背立于场中央。' });
  const { doc: out, fixed } = fixCharIds(doc, CTX);
  ok(fixed.length === 1, 'id 转人名落一次');
  const beat = out.episodes[0].scenes[0].flow.at(-1);
  ok(/^[^C]+与[^C]+背靠背/.test(beat.action) && !/C0\d/.test(beat.action), '正文里再没有 id');
  ok(gate(out, 'prose-char-id', CTX).ok, '转完本门过');
}
// prose-char-id — 拿不到名表就跳过（默认零副作用）
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ action: 'C01与C03背靠背立于场中央。' });
  ok(gate(doc, 'prose-char-id', { outline: null, cast: null }).ok, '无名表时本门跳过');
  const { fixed, unresolved } = fixCharIds(doc, { outline: null, cast: null });
  ok(fixed.length === 0 && unresolved.length === 1, '无名表时修复端如实报未修、不动文本');
}
// flow-cast — 动作文本里写了本场没登记的角色名
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ action: '岸上挑灯的更夫提灯从堤上走过。' });
  const g = gate(doc, 'flow-cast', CTX);
  ok(!g.ok, '动作里出现本场之外的角色名被拦');
  ok(g.detail.includes('更夫'), '报出串味的角色名');
}
// flow-cast — 两个角色名粘连成一个人（真实事故：执法长老玄衡叟）
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ action: '老周岸上挑灯的更夫大步走下石阶。' });
  const g = gate(doc, 'flow-cast', CTX);
  ok(!g.ok, '两个角色名粘连被拦');
  ok(g.detail.includes('粘连'), '报出粘连');
}
// flow-cast — 台词里提到别人是正常的，只扫 action
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ speaker: 'C03', line: '更夫那灯该添油了。' });
  ok(gate(doc, 'flow-cast', CTX).ok, '台词提到本场外的人不误伤');
}
// flow-cast — 常用词不误伤（如意算盘／平安无事）
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ action: '这如意算盘打得响，可惜没人接。' });
  doc.episodes[0].scenes[0].characters = ['C01', 'C03', 'C04'];
  ok(gate(doc, 'flow-cast', CTX).ok, '人名当普通词用时不误报');
}
// flow-cast — 拿不到名表就跳过（默认零副作用）
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ action: '岸上挑灯的更夫提灯从堤上走过。' });
  ok(gate(doc, 'flow-cast').ok, '没有 outline／cast 时本门跳过');
}
// flow-cast — 媒体语境里的名字不算串味（手机／屏幕／通话／视频／录音／回放时间码）
{
  // 真实事故：整本 6 处报警全是「人只出现在手机屏幕/视频/录音里」，不是真串味
  const cases = [
    ['他一把按住手机，屏幕亮着“陆行远”两个字，白光打在脸上。', '屏幕亮着名字'],
    ['电话接通，陆行远的声音从听筒传出，背景有些嘈杂。', '通话里的声音'],
    ['老周点开苏晓发来的视频，画面里陆行远抬起左手。', '视频画面里'],
    ['录音里陆行远的声音发颤。', '录音'],
    ['时间码跳到19:41，陆行远的身影从侧门内走出来。', '回放的时间码'],
  ];
  for (const [action, label] of cases) {
    const doc = clone(FIXTURE);
    doc.episodes[0].scenes[0].flow.push({ action });
    ok(gate(doc, 'flow-cast', CTX).ok, `媒体语境不误报：${label}`);
  }
}
// flow-cast — 媒体白名单只放「在载体里」，物理在场／离得远照样拦
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ action: '陆行远站在堤上，手里的灯笼晃了晃。' });
  ok(!gate(doc, 'flow-cast', CTX).ok, '纯物理在场的外来名照样拦');

  const far = clone(FIXTURE);
  far.episodes[0].scenes[0].flow.push({ action: '他把手机塞回口袋，转身看见陆行远正蹲在船头擦刀，刀身上全是水。' });
  ok(!gate(far, 'flow-cast', CTX).ok, '媒体词离命中点超过 6 字不放行');

  const lens = clone(FIXTURE);
  lens.episodes[0].scenes[0].flow.push({ action: '镜头拉远，陆行远站在空荡荡的堤口。' });
  ok(!gate(lens, 'flow-cast', CTX).ok, '「镜头」不算媒体载体（那是画框里在场的人）');

  const ownPhone = clone(FIXTURE);
  ownPhone.episodes[0].scenes[0].flow.push({ action: '陆行远的手机在桌上震动，屏幕亮起来。' });
  ok(!gate(ownPhone, 'flow-cast', CTX).ok, '「某人的手机」是物件在现场，不算媒体豁免');
}
// flow-cast — 粘连优先于媒体豁免（两个名字焊在一起一律算问题）
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ action: '手机里陆行远岸上挑灯的更夫挤在同一个画面。' });
  ok(!gate(doc, 'flow-cast', CTX).ok, '粘连时不被媒体语境放过');
}
// fix-flow-cast — 媒体语境的一拍不许动（否则会把手机里的名字改成在场的人）
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ action: '他一把按住手机，屏幕亮着“陆行远”两个字。' });
  const before = doc.episodes[0].scenes[0].flow.at(-1).action;
  const { fixed, unresolved } = fixFlowCast(doc, CTX);
  ok(fixed.length === 0, '媒体语境不算串味，不给修复动作');
  ok(!unresolved.some((u) => u.includes('陆行远')), '也不上报未修');
  eq(doc.episodes[0].scenes[0].flow.at(-1).action, before, '文本原样保留');
}
// fix-flow-cast — 粘连可确定性修掉，判不出该是谁的如实上报
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ action: '老周岸上挑灯的更夫大步走下石阶。' });
  doc.episodes[0].scenes[0].flow.push({ action: '岸上挑灯的更夫猛地抬头，眼里全是惊骇。' });
  const { fixed, unresolved } = fixFlowCast(doc, CTX);
  ok(fixed.length === 1, '粘连那一拍被确定性修掉');
  ok(fixed[0].edits.includes('删'), '粘连的处理是删掉外来名');
  const gluedBeat = doc.episodes[0].scenes[0].flow.find((b) => String(b.action ?? '').includes('大步走下石阶'));
  ok(!String(gluedBeat.action).includes('更夫'), '外来名已从那一拍消失');
  ok(unresolved.some((u) => u.includes('更夫')), '判不出该是谁的交回 LLM');
}
// fix-flow-cast — 本集角色漏登记进本场：补登记而非乱改字（真实事故 EP6 S01 赵凯）
// 大纲 EP1 的 characterIds 含 C02（陆行远），但 scene#0 的 cast 只有 C01/C03/C04；
// 动作里写出陆行远（物理在场、非粘连）→ 正确修法是把他补进本场 characters，一个字不改。
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ action: '走廊尽头陆行远迎面走来，两人擦肩而过。' });
  const before = doc.episodes[0].scenes[0].flow.at(-1).action;
  const castBefore = doc.episodes[0].scenes[0].characters.slice();
  const { fixed, unresolved } = fixFlowCast(doc, CTX);
  ok(fixed.length === 1 && fixed[0].edits.includes('补登记') && fixed[0].edits.includes('C02'),
    '走「补登记 C02」这条新路径，不碰动作文本');
  ok(doc.episodes[0].scenes[0].flow.at(-1).action === before, '动作一字未改（没把陆行远替换成陆行远之外的本场名）');
  ok(doc.episodes[0].scenes[0].characters.includes('C02'), 'C02 已补进本场人物');
  eq(doc.episodes[0].scenes[0].characters.length, castBefore.length + 1, '只补进这一个漏登记的角色');
  ok(gate(doc, 'flow-cast', CTX).ok, '补登记后本门转绿');
  ok(unresolved.length === 0, '本集角色不误报未修');
}
// fix-flow-cast — 补登记只认「本集 characterIds 里的角色」，别集角色照样交回 LLM
// 大纲 EP1 characterIds 不含 C05（更夫），把更夫写进 EP1 某场 → 不该补登记。
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ action: '岸上挑灯的更夫提灯走下石阶。' });
  const { fixed, unresolved } = fixFlowCast(doc, CTX);
  ok(!doc.episodes[0].scenes[0].characters.includes('C05'), '别集角色 C05 没有被补进本场');
  ok(unresolved.some((u) => u.includes('更夫')), '别集角色照旧交回 LLM 定夺');
}
// hook-cliff
{
  const doc = clone(FIXTURE);
  doc.episodes[0].hook = ' ';
  ok(!gate(doc, 'hook-cliff').ok, '空钩子被拦');
}
{
  const doc = clone(FIXTURE);
  delete doc.episodes[0].cliff;
  ok(!gate(doc, 'hook-cliff').ok, '缺结尾悬念被拦');
}
// hook-open — 钩子必须在全集前 3 拍内兑现（认领机制）
{
  const doc = clone(FIXTURE);
  delete doc.episodes[0].hookBeat;
  const g = gate(doc, 'hook-open');
  ok(!g.ok, '缺 hookBeat 被拦');
  ok(g.detail.includes('hookBeat'), '报出缺的字段');
}
{
  const doc = clone(FIXTURE);
  doc.episodes[0].hookBeat = [2, 1]; // 第 2 场第 1 拍 = 全集第 14 拍
  const g = gate(doc, 'hook-open');
  ok(!g.ok, '钩子落在第 14 拍被拦——冷开场是门不是建议');
  ok(g.detail.includes('第 14 拍'), '报出实际位置');
}
{
  const doc = clone(FIXTURE);
  doc.episodes[0].hookBeat = [9, 9];
  ok(gate(doc, 'hook-open').detail.includes('不存在'), '指向不存在的节拍被拦');
}
{
  const doc = clone(FIXTURE);
  doc.episodes[0].hookBeat = [2, 1];
  doc.params = { hookWindow: 20 };
  ok(gate(doc, 'hook-open').ok, '钩子窗口可按需放宽');
}
// has-action
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow = doc.episodes[0].scenes[0].flow.filter((b) => typeof b.line === 'string');
  const g = gate(doc, 'has-action');
  ok(!g.ok, '纯对白的场（广播剧）被拦');
  ok(g.detail.includes('S02'), '点名到场');
}
// action-prose
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ action: '老周说「坐稳了」，随即撑篙。' });
  ok(!gate(doc, 'action-prose').ok, '动作里混台词引号被拦');
}
// action-prose：画外音——场外嗓音引出的台词也要进 dialogue（真实事故：
// E08「一道从未出现过的苍老嗓音从天穹尽头滚滚传来——「够了。」」被当成画内文字漏放，
// 又因为「一道」被解析成「一」在说话，修复端判不出是谁、整条卡死）
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ action: '一道从未出现过的苍老嗓音从天穹尽头滚滚传来——「够了。」' });
  ok(!gate(doc, 'action-prose').ok, '画外嗓音引台词被拦');
  const { doc: out, fixed } = fixProse(doc, CTX);
  ok(fixed.length === 1, '画外音被搬出');
  const spoken = out.episodes[0].scenes[0].flow.filter((b) => b.line === '够了。');
  ok(spoken.length === 1 && spoken[0].speaker === 'VO', '画外音说话人记 VO，不是瞎安到某个人头上');
  ok(out.episodes[0].scenes[0].flow.some((b) => String(b.action ?? '').includes('苍老嗓音')),
    '「嗓音传来」那半句原样留在动作里');
  ok(gate(out, 'action-prose').ok, '搬完本门过');
}
// action-prose：数词不是说话人——「一道」「三声」里的道/声不能被当说话动词
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ action: '一道白光闪过，他低声说「走」' });
  const { doc: out, fixed } = fixProse(doc, CTX);
  ok(fixed.length === 1, '「一道」不干扰说话人解析');
  const spoken = out.episodes[0].scenes[0].flow.filter((b) => b.line === '走');
  ok(spoken.length === 1 && spoken[0].speaker !== 'VO', '真有人名时不许退化成 VO');
}
// action-prose：画内文字（新闻标题/屏幕字幕/招牌…）不该当台词拦
{
  const cases = [
    ['刷新手机，推送新闻标题赫然写着「记者陆沉涉嫌恶意炒作」', '新闻标题放行'],
    ['屏幕显示「请稍候」三字', '屏幕字幕放行'],
    ['招牌上写着「陆家旧货」', '招牌放行'],
    ['他低头看字条「三点钟，老地方」', '字条放行'],
    ['标题赫然写着「陆沉，涉嫌炒作」', '引号内含逗号不误伤'],
    ['他截图存盘，文件名改为「苏晓_声纹异常」', '文件名放行'],
    ['截屏存档至加密文件夹，命名为「神秘女人_疑似林玥」', '命名为放行'],
    ['文件命名为「异常路径_沈玉案」', '文件命名放行'],
    ['录音另存为「苏晓_七秒」', '另存为放行'],
  ];
  for (const [txt, name] of cases) {
    const doc = clone(FIXTURE);
    doc.episodes[0].scenes[0].flow.push({ action: txt });
    ok(gate(doc, 'action-prose').ok, `画内文字放行：${name}`);
  }
}
// action-prose：界面语境里的字（按钮名/搜索词/消息预览/内容对照）是画面文字，
// 不是谁在说话 → 放行。但只认「动作/语境 + 界面名词」的搭配，
// 孤立名词（「按钮」「关键词」）在真台词里会出现，不能放行。
{
  const cases = [
    ['鼠标悬停在「举报删除」按钮上，最终移开', '按钮名放行'],
    ['他点击「保存」', '按钮名放行'],
    ['输入关键词「嘉誉置业 中标公示」', '搜索关键词放行'],
    ['新消息预览：「你已经在怀疑了。」', '消息预览放行'],
    ['与开场那张相同：「不要碰那些替换过的纸」', '内容对照放行'],
  ];
  for (const [txt, name] of cases) {
    const doc = clone(FIXTURE);
    doc.episodes[0].scenes[0].flow.push({ action: txt });
    ok(gate(doc, 'action-prose').ok, `界面语境画内文字放行：${name}`);
  }
  // 反例：同样是「按钮 / 关键词 / 预览」，但引号里是人物说的话 → 必须照拦
  for (const txt of [
    '他说：「按那个红色的按钮。」',
    '她喊：「关键词找到了！」',
    '他开口：「按那个红色的按钮。」',
    '她低声说：「预览里什么都没有。」',
  ]) {
    const doc = clone(FIXTURE);
    doc.episodes[0].scenes[0].flow.push({ action: txt });
    ok(!gate(doc, 'action-prose').ok, `真台词含界面词仍拦：${txt.slice(0, 12)}…`);
  }
}
// action-prose【根治锁】：门与修复端共用「说话动词+说话人」正向判据，
// 不再穷举画内载体词表。以下是真实剧里出现过的 13 条（文件名/便签/按钮/提示框/
// 短信/回复/界面/张贴/淡字…），换任何小说都该按「无说话动词→画内文字」放行。
// 这组锁住的是「不依赖词表」这件事本身：删掉词表逻辑后它们仍然全过。
{
  for (const txt of [
    '文件名标注为「录音_001」',
    '镜头推进便签特写：纸上打印着一行黑字「不要碰那些替换过的纸」',
    '他打开电脑，点击「案件重查申请书」提交按钮',
    '屏幕弹出红色提示框：申请已被退回，审批意见栏显示「证据链不完整，不予立案」',
    '手机震动，陆沉低头看屏幕：一条来自未知号码的短信「少说话」',
    '陆沉回复「你是谁」，发送后对方立刻显示已读，却不再回复',
    '第一个窗口是档案管理系统，页面显示「权限已撤回」',
    '第三个窗口出现，是一段音频文件的播放界面，文件名标注为「20230412_审讯室备用录音」',
    '门锁着，门上贴着新张贴的「今日系统维护，暂停开放」告示',
    '黑色字迹下方逐渐浮现出另一行更淡的字：「他们在监控你的终端」',
    '他坐回位置，从口袋里掏出手机，翻看那条「少说话」的短信',
    '纸条上用钢笔写着三个字：「沈玉案」，字迹潦草但笔画有力',
    '手机再次震动，未知号码发来第二段文字：「他们知道你在找什么了，今晚别回家」',
  ]) {
    const doc = clone(FIXTURE);
    doc.episodes[0].scenes[0].flow.push({ action: txt });
    ok(gate(doc, 'action-prose').ok, `画内文字放行（无词表）：${txt.slice(0, 14)}…`);
  }
}
// action-prose：混合句里只要有真台词，仍必须拦（不能一句带展示词就整条放行）
{
  for (const txt of [
    '屏幕显示「请稍候」，老周说「走吧」',
    '新闻标题写着「陆沉获释」，他低声说「不可能」',
  ]) {
    const doc = clone(FIXTURE);
    doc.episodes[0].scenes[0].flow.push({ action: txt });
    ok(!gate(doc, 'action-prose').ok, `混合句含真台词仍拦：${txt.slice(0, 12)}…`);
  }
}
// action-prose：写在纸上的字是画内文字，不是谁在说话（书写类动词要放行）
{
  for (const txt of [
    '他抽出笔，在对比纸侧写下「主动替换」四个字',
    '她把结论写在便签上：「先按兵不动」',
    '陆沉在卷宗笔下添了一行：「陈敬山」',
    '胡二爷题写「渡口」两字',
    '账本上刻着「已结」',
    '他记下「三月五号」',
  ]) {
    const doc = clone(FIXTURE);
    doc.episodes[0].scenes[0].flow.push({ action: txt });
    ok(gate(doc, 'action-prose').ok, `书写类画内文字放行：${txt.slice(0, 12)}…`);
  }
}
// action-prose：画内文字的「引号级」豁免——命名类 / 宣读类
// 引号里是「画面上写着的东西」（文件名 / 宣读的文书），不是谁在说话 → 放行。
// 豁免只放过**它自己那一对引号**：同子句里的真台词照拦（引号级 ≠ 子句级）。
{
  for (const [txt, name] of [
    ['陆沉点开邮件，附件名为「七秒.wav」', '附件名'],
    ['文件名为「卷宗.pdf」', '文件名'],
    ['标题为「嘉誉案重启调查」', '标题'],
    ['刑警出示证件朗读：「我们是市公安局经侦支队，现依法对你采取强制措施。」', '宣读公文'],
  ]) {
    const doc = clone(FIXTURE);
    doc.episodes[0].scenes[0].flow.push({ action: txt });
    ok(gate(doc, 'action-prose').ok, `引号级画内文字放行：${name}`);
  }
  // 反例：同一个动词但引号里是口语短句 / 是真台词 → 必须照拦
  for (const txt of [
    '他朗读情书：「我爱你。」',            // 口语短句，不是公文体
    '陆沉说：「这个案子名为「杀人案」，你们知道吗？」', // 嵌套引号：外层是真台词
  ]) {
    const doc = clone(FIXTURE);
    doc.episodes[0].scenes[0].flow.push({ action: txt });
    ok(!gate(doc, 'action-prose').ok, `非画内文字仍拦：${txt.slice(0, 12)}…`);
  }
  // fix-prose 也不能把画内文字的引号搬进 dialogue（搬了音色和字数全错）
  {
    const doc = clone(FIXTURE);
    const sc = doc.episodes[0].scenes[0];
    sc.characters = ['C01', 'C03'];
    sc.flow.push({ action: '陆沉点开邮件，附件名为「七秒.wav」' });
    const before = JSON.stringify(sc.flow);
    const r = fixProse(doc, CTX);
    eq(r.fixed.length, 0, '画内文字不搬');
    eq(r.unresolved.length, 0, '画内文字不报未修');
    eq(JSON.stringify(sc.flow), before, '画内文字的动作原文一个字都不改');
  }
}

// fix-prose：确定性修复端——把混进动作的引号台词搬进 dialogue 字段
{
  const doc = clone(FIXTURE);
  const sc = doc.episodes[0].scenes[0];
  sc.characters = ['C01', 'C03'];
  sc.flow.push({ action: '老周说「船要翻了」' });
  const r = fixProse(doc, CTX);
  eq(r.fixed.length, 1, '搬出 1 处台词');
  eq(r.unresolved.length, 0, '说话人认得出就不报未修');
  const line = sc.flow.find((b) => typeof b?.line === 'string' && b.line === '船要翻了');
  ok(line, '台词落进了 dialogue 字段');
  eq(line.speaker, 'C03', '说话人按登记名对上（老周=C03）');
  ok(!sc.flow.some((b) => typeof b?.action === 'string' && b.action.includes('船要翻了')), '动作里不再有引号台词');
  ok(gate(doc, 'action-prose').ok, '搬完本门转绿');
}
// fix-prose：动作与台词同拍时，动作里剩下的画面描述要保住
{
  const doc = clone(FIXTURE);
  const sc = doc.episodes[0].scenes[0];
  sc.characters = ['C01', 'C03'];
  sc.flow.push({ action: '老周说「坐稳了」同时伸手去抓舵' });
  fixProse(doc, CTX);
  const act = sc.flow.find((b) => typeof b?.action === 'string' && b.action.includes('抓舵'));
  ok(act, '动作画面描述保住了');
  ok(!act.action.includes('坐稳了'), '引号台词不在动作里了');
  ok(sc.flow.some((b) => b?.line === '坐稳了'), '台词搬进了 dialogue');
}
// fix-prose：说话人判不出来就不动——如实报未修，不猜（猜错=台词安到别人头上）
// 新判据下「认不出」= 有说话动词引出台词、但说话人对不上本场人物表。
{
  const doc = clone(FIXTURE);
  const sc = doc.episodes[0].scenes[0];
  sc.characters = ['C01', 'C02'];
  const before = JSON.stringify(sc.flow);
  sc.flow.push({ action: '老周说：「投降吧」' });
  const r = fixProse(doc, CTX);
  eq(r.fixed.length, 0, '判不出说话人就不搬');
  ok(r.unresolved.length > 0, '如实报未修');
  ok(r.unresolved[0].includes('交回 LLM'), '未修项给出交回 LLM 的建议');
  ok(!sc.flow.some((b) => typeof b?.line === 'string' && b.line.includes('投降吧')), '没有把台词擅自拆成台词拍');
  ok(before.length > 0, '原有节拍没被动过');
}
// fix-prose：无说话动词引出的裸引号（「他双手举起「投降吧」」）按画内文字放行——
// 这是新判据的明确取舍：这种形态旧判据会报「认不出说话人」的噪声告警，
// 但修复端本就安不上音色（猜错比门红着更糟），LLM 重跑还会写成一样 → 告警永远清不掉。
{
  const doc = clone(FIXTURE);
  const sc = doc.episodes[0].scenes[0];
  sc.characters = ['C01', 'C02'];
  sc.flow.push({ action: '他双手举起「投降吧」' });
  ok(gate(doc, 'action-prose').ok, '无说话动词的裸引号不判台词');
  const r = fixProse(doc, CTX);
  eq(r.fixed.length, 0, '裸引号不搬');
  eq(r.unresolved.length, 0, '裸引号也不报未修（不再产生清不掉的告警）');
}
// fix-prose：画内文字不碰（已经合规的动作不该被改写）
{
  const doc = clone(FIXTURE);
  const sc = doc.episodes[0].scenes[0];
  sc.characters = ['C01', 'C03'];
  sc.flow.push({ action: '他在纸侧写下「主动替换」四个字' });
  const r = fixProse(doc, CTX);
  eq(r.fixed.length, 0, '画内文字不搬');
  eq(r.unresolved.length, 0, '画内文字也不算未修');
}
// fix-prose：搬完不能把别的门带崩（整场只剩台词 → has-action 变红 → 回滚）
{
  const doc = clone(FIXTURE);
  const sc = doc.episodes[0].scenes[0];
  sc.characters = ['C01', 'C03'];
  sc.flow = [{ action: '老周说「船要翻了」' }];
  const sigBefore = gateReport(doc, CTX).filter((g) => g.id !== 'action-prose').map((g) => `${g.id}:${g.ok}`).join('|');
  const r = fixProse(doc, CTX);
  eq(r.fixed.length, 0, '会打挂 has-action 的搬法不采用');
  const sigAfter = gateReport(doc, CTX).filter((g) => g.id !== 'action-prose').map((g) => `${g.id}:${g.ok}`).join('|');
  eq(sigAfter, sigBefore, 'fix-prose 不让任何非叙述体门退化');
  ok(r.unresolved.length > 0, '回滚的也要报出来');
}
// fix-prose：插在钩子拍之后的台词不能把钩子挤出 3 拍窗口（hook-open 门要拦住）
{
  const doc = clone(FIXTURE);
  const ep = doc.episodes[0];
  const sc = ep.scenes[0];
  sc.characters = ['C01', 'C03'];
  ep.hookBeat = [1, 3];
  sc.flow = [
    { action: '钩子认领拍' },
    { action: '老周说「船要翻了」同时伸手去抓舵' },
    { action: '众人僵住' },
    { action: '收尾' },
  ];
  const r = fixProse(doc, CTX);
  eq(r.fixed.length, 0, '会把钩子顶出窗口的搬法不采用');
  ok(r.unresolved.length > 0, '回滚的也要报出来');
  eq(ep.hookBeat[1], 3, 'hookBeat 没被挪动');
}
// fix-prose：钩子拍号要跟着后面插入的台词顺延（钩子仍在窗口内时照搬）
{
  const doc = clone(FIXTURE);
  const ep = doc.episodes[0];
  const sc = ep.scenes[0];
  sc.characters = ['C01', 'C03'];
  ep.hookBeat = [1, 2];
  sc.flow = [
    { action: '老周说「船要翻了」同时伸手去抓舵' },
    { action: '众人僵住' },
    { action: '收尾' },
  ];
  const r = fixProse(doc, CTX);
  eq(r.fixed.length, 1, '钩子仍在窗口内时照搬');
  eq(ep.hookBeat[1], 3, 'hookBeat 跟着顺延了一拍');
  const hbScene = ep.scenes[ep.hookBeat[0] - 1];
  ok(ep.hookBeat[1] <= hbScene.flow.length, '顺延后的 hookBeat 仍指向存在的拍');
  ok(gate(doc, 'hook-open').ok, '顺延后钩子仍在窗口内');
}
// fix-lines：超长台词按句读拆成几句（一个字不改、说话人不变）
{
  const doc = clone(FIXTURE);
  const sc = doc.episodes[0].scenes[0];
  const long = '惯用手是最难伪装的肌肉记忆。他会选在这个地方露出破绽，要么是故意让人看见，要么——';
  sc.flow = [
    { action: '众人僵住' },
    { speaker: 'C01', line: long },
  ];
  ok(!gate(doc, 'line-length', CTX).ok, '超长台词被拦');
  const r = fixLines(doc, CTX);
  eq(r.fixed.length, 1, '拆开了 1 处超长台词');
  eq(r.unresolved.length, 0, '有句读可切的不报未修');
  const lines = sc.flow.filter((b) => typeof b.line === 'string');
  eq(lines.length, 2, '拆成 2 句');
  ok(lines.every((b) => lineChars(b.line) <= 35), '拆完每句都在上限内');
  ok(lines.every((b) => b.speaker === 'C01'), '说话人没变');
  ok(lines.map((b) => b.line).join('') === long, '一个字都没改（拼接回原文）');
  ok(gate(doc, 'line-length', CTX).ok, '拆完这道门过了');
}
// fix-lines：无句读可切的（拆开就丢内容）→ 如实报未修，不擅自截断
{
  const doc = clone(FIXTURE);
  const sc = doc.episodes[0].scenes[0];
  const long = '这是一句没有任何句读可以切开的超长台词它一路念下去中间不停也不换气直到说完才结束';
  sc.flow = [
    { action: '众人僵住' },
    { speaker: 'C01', line: long },
  ];
  ok(!gate(doc, 'line-length', CTX).ok, '超长台词被拦');
  const r = fixLines(doc, CTX);
  eq(r.fixed.length, 0, '拆不动的没硬拆');
  eq(r.unresolved.length, 1, '如实报未修');
  ok(r.unresolved[0].includes('交回 LLM'), '未修项给出交回 LLM 的建议');
  const lines = sc.flow.filter((b) => typeof b.line === 'string');
  eq(lines.length, 1, '原句一字未动');
  ok(lines[0].line === long, '原句完整保留');
}
// fix-lines：拆句后段内仍有一句超长 → 整体放弃，不半拆半留
{
  const doc = clone(FIXTURE);
  const sc = doc.episodes[0].scenes[0];
  const long = '短句。' + '超'.repeat(40) + '。';
  sc.flow = [
    { action: '众人僵住' },
    { speaker: 'C01', line: long },
  ];
  const r = fixLines(doc, CTX);
  eq(r.fixed.length, 0, '有段仍超长就整体放弃');
  eq(sc.flow.filter((b) => typeof b.line === 'string').length, 1, '没有半拆半留');
}
// beats-claimed
{
  const doc = clone(FIXTURE);
  doc.episodes[0].beatsClaimed = [];
  ok(!gate(doc, 'beats-claimed', CTX).ok, '大纲爽点没认领被拦');
  ok(gate(doc, 'beats-claimed').ok, '没给大纲时本门跳过');
  ok(gate(doc, 'beats-claimed').detail.includes('跳过'), '跳过要明说，不静默');
}
// refs-characters
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].characters.push('C99');
  ok(!gate(doc, 'refs-characters', CTX).ok, '大纲里没有的角色被拦');
  ok(gate(doc, 'refs-characters').ok, '没给大纲时本门跳过');
}
// refs-scenes：场景 / 光照 / 道具三个方向都要拦
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].sceneId = 'S99';
  ok(!gate(doc, 'refs-scenes', CTX).ok, '不存在的场景被拦');
}
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].lighting = '正午烈日';
  const g = gate(doc, 'refs-scenes', CTX);
  ok(!g.ok, '没登记过的光照状态被拦');
  ok(g.detail.includes('正午烈日'), '光照违规点得出名');
}
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].props.push('P99');
  ok(!gate(doc, 'refs-scenes', CTX).ok, '不存在的道具被拦');
  ok(gate(doc, 'refs-scenes').ok, '没给美术设定时本门跳过');
}

/* ---------------- validateScript 结构检查 ---------------- */

eq(validateScript(FIXTURE, CTX).length, 0, '样例零违规');
ok(validateScript(null).length > 0, 'null 不崩');
ok(validateScript({}).some((p) => p.includes('source')), '缺 source 报出来');
ok(validateScript({ source: 'x', episodes: [] }).some((p) => p.includes('episodes')), '空 episodes 报出来');
{
  const doc = clone(FIXTURE);
  doc.episodes.push(clone(doc.episodes[0]));
  ok(validateScript(doc).some((p) => p.includes('重复')), '重复集号报出来');
}
{
  const doc = clone(FIXTURE);
  delete doc.episodes[0].targetSeconds;
  ok(validateScript(doc).some((p) => p.includes('targetSeconds')), '缺目标秒数报出来');
}
{
  const doc = clone(FIXTURE);
  delete doc.episodes[0].beatsClaimed;
  ok(validateScript(doc).some((p) => p.includes('beatsClaimed')), '缺爽点认领字段报出来');
}
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].sceneId = '船舱';
  ok(validateScript(doc).some((p) => p.includes('S01 这种格式')), 'sceneId 格式报出来');
}
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow = [];
  ok(validateScript(doc).some((p) => p.includes('节拍流为空')), '空节拍流报出来');
}
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ action: '动作', line: '台词', speaker: 'C01' });
  ok(validateScript(doc).some((p) => p.includes('二选一')), '节拍不许既是动作又是台词');
}
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ delivery: '只有语气' });
  ok(validateScript(doc).some((p) => p.includes('二选一')), '两头都不是也拦');
}
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ speaker: 'C03', line: '   ' });
  ok(validateScript(doc).some((p) => p.includes('空台词')), '空台词报出来');
}
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ line: '没有说话人。' });
  ok(validateScript(doc).some((p) => p.includes('speaker')), '台词缺说话人报出来');
}
{
  const doc = clone(FIXTURE);
  doc.episodes[0].scenes[0].flow.push({ action: '  ' });
  ok(validateScript(doc).some((p) => p.includes('空动作')), '空动作节拍报出来');
}
ok(validateScript(clone(FIXTURE)).length === 0, '不带上游校验也通过');

/* ---------------- seed ---------------- */

const seeded = seedFromOutline(OUTLINE);
eq(seeded.source, '渡口', 'seed 带书名');
eq(seeded.episodes.length, 6, 'seed 全六集');
eq(seeded.episodes[0].targetSeconds, 120, '目标秒数 = 每集分钟 × 60');
eq(seeded.episodes[0].hook, OUTLINE.episodes[0].hook, '钩子从大纲搬');
eq(seeded.episodes[0].cliff, OUTLINE.episodes[0].suspense, '悬念从大纲搬');
eq(seeded.episodes[0].beatsClaimed.join(','), '悬念钩', '第 1 集预填悬念钩');
eq(seeded.episodes[2].beatsClaimed.join(','), '身份揭破', '第 3 集预填身份揭破');
eq(seeded.episodes[1].beatsClaimed.length, 0, '没有爽点的集为空数组');
eq(seeded.episodes[0].scenes.length, 0, 'scenes 留空给模型写戏');
ok(seeded.episodes[0].seedNote.includes('S01'), 'seedNote 带候选场景');
ok(seeded.episodes[0].seedNote.includes(OUTLINE.episodes[0].synopsis.slice(0, 10)), 'seedNote 带梗概');
eq(seedFromOutline(OUTLINE, [3, 5]).episodes.map((e) => e.ep).join(','), '3,4,5', '--eps 区间过滤');
eq(seedFromOutline(OUTLINE, [2, 2]).episodes.length, 1, '单集区间');
eq(seedFromOutline({}).episodes.length, 0, '空大纲不崩');
eq(seedFromOutline({ params: {} }).episodes.length, 0, '缺分钟数用默认值不崩');

/* ---------------- slug ---------------- */

eq(slug('渡口'), '渡口', '中文原样');
eq(slug('a b/c'), 'a-b-c', '空格斜杠转短横');
eq(slug('  '), 'script', '空名兜底');

/* ---------------- render markdown ---------------- */

const md = renderMarkdown(FIXTURE, CTX);
ok(md.includes('# 渡口 · 剧本（第 1–6 集）'), 'md 标题带集数区间');
ok(md.includes('第 1 场 · 渡口栈桥（浓雾清晨）'), 'md 场头显示场景名与光照');
ok(md.includes('**老周**'), 'md 说话人显示名字不是 ID');
ok(md.includes('**画外音**'), 'md 里 VO 显示成画外音');
ok(md.includes('场次总表'), 'md 带场次总表');
ok(md.includes('台词本'), 'md 带台词本');
ok(md.includes('第 1 场第 1 拍兑现'), 'md 钩子行带认领位置');
const mdBare = renderMarkdown(FIXTURE);
ok(mdBare.includes('**C03**'), '不给上游时退回裸 ID');
ok(mdBare.includes('S02'), '场景同样退回 ID');

/* ---------------- render html ---------------- */

const html = renderHtml(FIXTURE, CTX);
ok(html.includes('<!doctype html>'), 'html 完整文档');
ok(!/src="http|href="http|@import|url\(http/.test(html), '零外部资源');
ok(html.includes('时长仪表'), '01 时长仪表');
ok(html.includes('分集剧本'), '02 分集剧本');
ok(html.includes('场次总表'), '03 场次总表');
ok(html.includes('台词本'), '04 台词本');
ok(html.includes('质量门'), '05 质量门');
ok(html.includes('✓ 质量门 13 / 13'), '页眉徽章全绿');
ok(html.includes('class="band"'), '时长条带目标区间');
ok(html.includes('导出 JSON'), '导出按钮在');
ok(html.includes('id="script-data"'), '数据内嵌');
ok(html.includes('渡口-script.json'), '导出文件名');
ok(html.includes('data-copy'), '复制按钮在');
ok(html.includes('复制全部台词'), '台词本整组复制');
ok(html.includes('@media print'), '打印样式在');
ok(html.includes('prefers-reduced-motion'), '动效可关');
ok(html.includes('class="eps"'), '分集剧本一排两集网格');
ok(html.includes('class="scenes clip"'), '场次区默认最多 300px 截断');
ok(html.includes('展开全部场次'), '每集自带展开与收起按钮');
ok(html.includes('class="casts"'), '台词本一排两个网格');
ok(html.includes('max-height:186px'), '台词列表六行高，纵向滚动');
{
  const solo = renderHtml({ source: '渡口', episodes: [clone(FIXTURE.episodes[0])] }, CTX);
  ok(solo.includes('eps solo'), '单集单列，不留空半栏');
  ok(solo.includes('剧本（第 1 集）'), '单集标题不带区间');
}
ok(html.includes('老周'), 'html 里 ID 换成名字');
ok(html.includes('晨雾'), '光照 chips 在');
ok(html.includes('第 1 场第 1 拍兑现'), '钩子行带认领徽章');
ok(html.includes('act-line hooked'), '认领的节拍在正文里高亮');
ok(!html.includes('音色提示词'), '不给 --cast 就没有音色按钮——不猜');
{
  const withCast = renderHtml(FIXTURE, { ...CTX, cast: CAST });
  ok(withCast.includes('音色提示词'), '给了 --cast 台词本带音色提示词按钮');
  // 从 cast 里取，别硬编样例内容——样例的音色提示词改过形态，
  // 写死字符串的断言会跟着挂，而且它验的本来就不是「内容长什么样」
  const anyPrompt = CAST.characters.find((c) => c?.voice?.prompt)?.voice?.prompt ?? '';
  ok(anyPrompt.length > 0, '样例 cast 里有音色提示词');
  // html 里字符是转义过的，取一段不含特殊字符的片段来比对
  const frag = anyPrompt.split(',')[0].trim();
  ok(frag.length > 5 && withCast.includes(frag), '音色提示词是 cast 的 voice.prompt 原文');
}
ok(html.includes('lang="zh"'), '默认报告 html lang 是 zh');

/* ---------------- render — 英文界面 ---------------- */

{
  const en = renderHtml(FIXTURE, { ...CTX, lang: 'en' });
  ok(en.includes('lang="en"'), 'en 报告的 html lang 属性正确');
  ok(en.includes('Export JSON'), 'en 导出按钮标签');
  ok(en.includes('Quality gates 13 / 13'), 'en 页眉徽章全绿');
  ok(en.includes('Line book'), 'en 台词本标题');
  ok(en.includes('Duration gauge'), 'en 时长仪表标题');
  ok(!en.includes('导出 JSON'), 'en 报告不含中文导出标签');
  ok(!en.includes('质量门'), 'en 报告不含中文质量门标签');
  ok(!en.includes('台词本'), 'en 报告不含中文台词本标签');
}
{
  const mdEn = renderMarkdown(FIXTURE, { ...CTX, lang: 'en' });
  ok(mdEn.includes('## Episode 1'), 'en md 分集标题是英文');
  ok(mdEn.includes('## Line book'), 'en md 台词本标题是英文');
}
{
  const doc = clone(FIXTURE);
  doc.lang = 'en';
  ok(renderMarkdown(doc, CTX).includes('## Episode 1'), 'script.json 顶层 lang 字段生效');
  ok(renderMarkdown(doc, { ...CTX, lang: 'zh' }).includes('## 第 1 集'), '--lang 优先于 JSON 的 lang 字段');
}
{
  let threw = false;
  try { renderHtml(FIXTURE, { ...CTX, lang: 'fr' }); } catch { threw = true; }
  ok(threw, '非内置语言直接抛错，不静默回退');
}

// 病灶横幅
{
  const doc = clone(FIXTURE);
  doc.episodes[1].hook = ''; // 击穿 hook-cliff 门
  const h = renderHtml(doc, CTX);
  ok(h.includes('class="galert"'), '有门未过时页顶挂病灶横幅');
  ok(h.includes('gatepill fail'), '徽章翻红');
}

// XSS：模型数据全部过 esc
{
  const doc = clone(FIXTURE);
  doc.source = '<script>alert(1)</script>';
  doc.episodes[0].scenes[0].flow.push({ speaker: 'C03', line: '<img src=x onerror=alert(1)>' });
  const h = renderHtml(doc);
  ok(!h.includes('<script>alert(1)</script>'), '标题被转义');
  ok(!h.includes('<img src=x'), '台词被转义');
  ok(h.includes('\\u003c'), '内嵌 JSON 的 < 转成 \\u003c，防 </script 截断');
}

// 质量门面板是报告的一部分：英文界面下门标签也要翻译（阈值由门自己算，原样保留）
{
  const gateEn = renderHtml(FIXTURE, { ...CTX, lang: 'en' });
  ok(gateEn.includes('Episode duration within'), 'EN 报告的质量门标签翻译且阈值原样保留');
  ok(!gateEn.includes('每集时长在目标'), 'EN 报告不再出现中文门标签');
}

/* ---------------- fix-gates：④ 时长门确定性修复端 ---------------- */
// 程序化构造：每个 action 拍 2.5s，每句台词按字数计。targetSeconds 精确控超标/欠时。
const act = (t) => ({ action: t });
const lineBeat = (speaker, t) => ({ speaker, line: t });
const mkScene = (actions, tail = 0) => ({
  sceneId: 'S01', lighting: '', characters: ['C01'], props: [],
  flow: [act('钩子具象拍'), ...actions.map((a) => act(a)), ...Array.from({ length: tail }, (_, i) => act('尾拍' + i))],
});
const mkScript = (ep) => ({
  source: '测试剧',
  episodes: [{
    ep: 1, targetSeconds: ep.target, hook: '钩子', cliff: '悬念', beatsClaimed: [], hookBeat: [1, 1],
    scenes: ep.scenes,
  }],
});

// ① 超标且有一堆冗余动作 → 删到达标，台词/钩子/目标逐字不动
{
  const redundant = ['重复的过场描写一二三', '他又站起身来四顾', '镜头扫过窗台和桌角', '无信息增量的移动', '随手合上文件夹', '再看一眼手机', '把杯子推到一边', '原地踱了两步', '抬手理了理袖口'];
  const doc = mkScript({ target: 20, scenes: [mkScene(redundant)] });
  const scriptLines = () => JSON.stringify(doc.episodes[0].scenes[0].flow.filter((b) => typeof b.line === 'string'));
  const linesBefore = scriptLines();
  const before = gateReport(doc).find((g) => g.id === 'duration').ok;
  ok(!before, '构造样例确实超标（门会拦）');
  const r = fixGates(doc);
  ok(r.removed.length > 0, '超标集删掉了冗余动作拍');
  ok(r.unresolved.length === 0, '可修样例不报未修');
  ok(gateReport(doc).find((g) => g.id === 'duration').ok, '修复后时长门通过');
  eq(scriptLines(), linesBefore, 'fix-gates 绝不碰台词（逐字不变）');
  eq(doc.episodes[0].targetSeconds, 20, 'fix-gates 不改目标秒数');
  eq(doc.episodes[0].hookBeat[1], 1, 'hookBeat 认领拍索引不变');
  const r2 = fixGates(doc);
  eq(r2.removed.length, 0, 'fix-gates 幂等——第二次无需再删');
}

// ② 欠时长 → 一律不补（确定性造动作＝注水，门自己禁止）
{
  const doc = mkScript({ target: 60, scenes: [mkScene(['只有一个动作拍'])] });
  const nBefore = doc.episodes[0].scenes[0].flow.length;
  const r = fixGates(doc);
  eq(doc.episodes[0].scenes[0].flow.length, nBefore, '欠时不自动加拍（不伪造）');
  eq(r.removed.length, 0, '欠时无删除');
}

// ③ 超标但无安全可删拍（每场只剩首/尾拍 + 钩子认领拍）→ 如实报 unresolved，不硬删
{
  // 首拍(钩子) + 认领拍(hb[1]=2) + 尾拍，全部受保护；再垫高估时只能靠这些受保护拍。
  const ep = {
    ep: 1, targetSeconds: 2, hook: '钩子', cliff: '悬念', beatsClaimed: [], hookBeat: [1, 2],
    scenes: [{ sceneId: 'S01', lighting: '', characters: ['C01'], props: [],
      flow: [act('首拍'), act('钩子认领拍'), act('尾拍')] }],
  };
  const doc = { source: '测试剧', episodes: [ep] };
  ok(!gateReport(doc).find((g) => g.id === 'duration').ok, '构造样例确实超标');
  const r = fixGates(doc);
  eq(r.removed.length, 0, '无可删候选时一拍不删（不硬删受保护拍）');
  ok(r.unresolved.length > 0, '无安全拍时如实报 unresolved');
  ok(r.unresolved[0].includes('交回 LLM'), 'unresolved 给出交回 LLM 的建议');
  eq(ep.scenes[0].flow.length, 3, '受保护拍一个不少');
}

// ④ 其它门零退化：删拍若会让 hook-open 或 has-action 变红，必须回滚
{
  // 钩子落在第 3 拍（hookBeat [1,3]），前 3 拍窗口很紧；若删了钩子前的拍会改变位置。
  // 这里让 flow 只有恰好够用的动作，任何删除要么伤 has-action、要么动钩子位 → 应保守不删。
  const ep = {
    ep: 1, targetSeconds: 5, hook: '钩子', cliff: '悬念', beatsClaimed: [], hookBeat: [1, 3],
    scenes: [{ sceneId: 'S01', lighting: '', characters: ['C01'], props: [],
      flow: [act('首拍'), act('第二拍'), act('钩子认领拍'), act('尾拍')] }],
  };
  const doc = { source: '测试剧', episodes: [ep] };
  const sigBefore = gateReport(doc).filter((g) => g.id !== 'duration').map((g) => `${g.id}:${g.ok}`).join('|');
  fixGates(doc);
  const sigAfter = gateReport(doc).filter((g) => g.id !== 'duration').map((g) => `${g.id}:${g.ok}`).join('|');
  eq(sigAfter, sigBefore, 'fix-gates 不让任何非时长门退化');
}

// ⑤ 多集独立：A 集超标删、B 集欠时不补、C 集达标不动（不跨集用 max）
{
  const doc = {
    source: '测试剧',
    episodes: [
      { ep: 1, targetSeconds: 20, hook: 'h', cliff: 'c', beatsClaimed: [], hookBeat: [1, 1], scenes: [mkScene(Array.from({ length: 8 }, (_, i) => '冗余' + i))] },
      { ep: 2, targetSeconds: 100, hook: 'h', cliff: 'c', beatsClaimed: [], hookBeat: [1, 1], scenes: [mkScene(['一个动作'])] },
      { ep: 3, targetSeconds: 15, hook: 'h', cliff: 'c', beatsClaimed: [], hookBeat: [1, 1], scenes: [mkScene(['甲', '乙', '丙', '丁', '戊'])] },
    ],
  };
  const ep3FlowN = doc.episodes[2].scenes[0].flow.length;
  const ep2FlowN = doc.episodes[1].scenes[0].flow.length;
  const r = fixGates(doc);
  ok(r.removed.every((x) => x.ep === 1), '只有超标的第 1 集被删（不跨集误伤）');
  eq(doc.episodes[1].scenes[0].flow.length, ep2FlowN, '欠时的第 2 集一拍不动');
  eq(doc.episodes[2].scenes[0].flow.length, ep3FlowN, '达标的第 3 集一拍不动');
}

console.log(`✓ ${passed} 项自测全部通过`);
