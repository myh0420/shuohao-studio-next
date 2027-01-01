// tests/lanes/selftest_lanes_panel.mjs
// 支路工作台「批次面板」纯逻辑的单元测试（P9 单批 / P10 多批跟单）。
//
// 被测的是页面真正加载的那一份：webapp/static/lanes_panel.js 是 UMD，
// 浏览器挂 window.LanesPanel，node 里 module.exports。
//
//   node tests/lanes/selftest_lanes_panel.mjs
// 退出码：0 = 全通过；1 = 有失败。
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..', '..');
const require = createRequire(import.meta.url);
const LP = require(path.join(ROOT, 'webapp', 'static', 'lanes_panel.js'));

let pass = 0;
let fail = 0;
const ok = (cond, name, extra) => {
  if (cond) { pass += 1; console.log('  ok   ' + name); }
  else {
    fail += 1;
    console.log('  FAIL ' + name + (extra ? '  → ' + JSON.stringify(extra) : ''));
  }
};
const eq = (a, b, name) => ok(JSON.stringify(a) === JSON.stringify(b), name, { got: a, want: b });

const mkBatch = (lane, at, items) => LP.makeBatch({ lane, at, items });

console.log('\n[1] makeBatch / batchKey：建一批');
{
  const b = mkBatch('talk', '2026-12-21 09:00:00', [
    { id: 'aaaa1111', head: '第一篇文章的开头第一句话很长很长，长到必须截断才能塞进一行里', status: 'running' },
    { id: 'bbbb2222', head: '第二篇', status: 'queued' },
  ]);
  eq(b.lane, 'talk', '记下支路');
  eq(b.items.length, 2, '两条都进来了');
  eq(b.key, '2026-12-21 09:00:00|talk|aaaa1111', 'key ＝ 开批时间|支路|首条 id');
  eq(b.items[0].head, '第一篇文章的开头第一句话很长很长，长到必须截断才能塞进'.slice(0, 24) + '…', '稿头超长 → 截断加省略号');
  eq(b.items[1].head, '第二篇', '短稿头原样保留');

  const dropped = LP.makeBatch({ items: [{ id: 'x' }, { head: '没有 id 的' }, { id: 'y', status: 'queued' }] });
  eq(dropped.items.map(i => i.id), ['x', 'y'], '没有 id 的条目丢掉（提交就失败，跟不了状态）');
  eq(LP.makeBatch({ items: [] }), null, '空批 → null（面板不显示）');
  eq(LP.makeBatch({}), null, '什么都不给 → null');
  eq(LP.makeBatch({ items: [{ id: '  ' }] }), null, 'id 全是空白 → null');

  // 同一秒连发两批：首条 id 不同 → key 不同，不会互相覆盖
  const a1 = mkBatch('talk', '2026-12-21 09:00:00', [{ id: 'idA', status: 'queued' }]);
  const a2 = mkBatch('talk', '2026-12-21 09:00:00', [{ id: 'idB', status: 'queued' }]);
  ok(a1.key !== a2.key, '同一时间同支路的两批 key 也分得开', [a1.key, a2.key]);
}

console.log('\n[2] counts / lineOf / progressPct / toneOf / chipOf');
{
  const c = LP.counts([
    { status: 'done' }, { status: 'done' },
    { status: 'running' }, { status: 'queued' },
    { status: 'error' }, { status: 'cancelled' },
  ]);
  eq([c.total, c.done, c.running, c.queued, c.failed, c.cancelled], [6, 2, 1, 1, 1, 1], '六种状态各就各位');
  eq(LP.activeCount(c), 2, '还能停的（排队+运行）= 2');
  eq(LP.lineOf(c), '6 条 · 完成 2 / 运行中 1 / 排队 1 / 失败 1 / 已取消 1', '概况行只列非零项');
  eq(LP.progressPct(c), 67, '完成度：落定 4/6 → 67%');
  eq(LP.toneOf(c), 'bad', '有失败 → bad 色');
  eq(LP.statusOf({ status: 'failed' }), 'error', 'failed 与 error 同义，统一成 error');
  eq(LP.counts(undefined).total, 0, '传 undefined 不炸');
  eq(LP.lineOf(LP.counts([])), '本批 0 条', '空批文案');
  eq(LP.toneOf({ total: 0 }), '', '空批不染色');

  const allDone = LP.counts([{ status: 'done' }, { status: 'done' }]);
  eq(LP.lineOf(allDone), '2 条 · 全部完成', '全完成单独一句，不堆「完成 2」');
  eq(LP.toneOf(allDone), 'ok', '全完成 → ok 色');
  eq(LP.progressPct(allDone), 100, '全完成 100%');

  const half = LP.counts([{ status: 'running' }, { status: 'queued' }]);
  eq(half.failed, 0, '在跑排队不算失败');
  eq(LP.progressPct(half), 0, '一条都没落定 → 0%');
  eq(LP.toneOf(half), '', '在跑 → 不染色');

  // 全部停掉时进度条是满的（都已落定），但那不是成功：得给一档 warn，
  // 否则满格青色会被读成"这批都跑好了"（2026-12-21 实测截图暴露）。
  const allStop = LP.counts([{ status: 'cancelled' }, { status: 'cancelled' }]);
  eq(LP.toneOf(allStop), 'warn', '全停 → warn 色');
  eq(LP.progressPct(allStop), 100, '全停 → 进度条满格（都已落定）');
  eq(LP.toneOf(LP.counts([{ status: 'done' }, { status: 'cancelled' }])), 'warn', '一完成一取消 → 仍 warn');
  eq(LP.toneOf(LP.counts([{ status: 'done' }, { status: 'error' }])), 'bad', '有失败 → bad 压过 warn');
  eq(LP.toneOf(LP.counts([{ status: 'cancelled' }, { status: 'running' }])), '', '还有在跑的 → 不染 warn');

  // 选择器小标签（P10）
  const ch = LP.chipOf(mkBatch('reverse', '2026-12-21 09:34:12', [
    { id: 'r1', status: 'running' }, { id: 'r2', status: 'queued' },
  ]));
  eq(ch.at, '09:34', '时间取到分钟');
  eq(ch.active, 2, '在跑的条数');
  ok(ch.text.startsWith('拆片 2 条 · 09:34 · 2 进行中'), '标签文案：支路/条数/时间/状态（排队也算进行中）', ch.text);
  const chDone = LP.chipOf(mkBatch('talk', '2026-12-21 09:33:00', [{ id: 'd1', status: 'done' }]));
  ok(chDone.text.endsWith('全完成'), '全完成的标签写「全完成」', chDone.text);
  const chStop = LP.chipOf(mkBatch('talk', '2026-12-21 09:35:00', [{ id: 's1', status: 'cancelled' }, { id: 's2', status: 'cancelled' }]));
  ok(chStop.text.endsWith('全停'), '全停的标签写「全停」（不是含糊的"已落定"）', chStop.text);
  eq(chStop.tone, 'warn', '全停的标签带 warn 色');
  const chBad = LP.chipOf(mkBatch('talk', '2026-12-21 09:36:00', [{ id: 'f1', status: 'error' }, { id: 'f2', status: 'done' }]));
  ok(chBad.text.endsWith('有失败'), '有失败的标签写「有失败」', chBad.text);
  eq(chBad.tone, 'bad', '有失败的标签带 bad 色');
}

console.log('\n[3] mergeRows：服务端状态并回批次');
{
  const batch = mkBatch('talk', '2026-12-21 09:00:00', [
    { id: 'a1', head: '第一篇', status: 'running' },
    { id: 'b2', head: '第二篇', status: 'queued' },
    { id: 'c3', head: '第三篇', status: 'queued' },
  ]);
  // 列表顺序是 started_at 倒序，跟批次顺序无关：合并必须按 id 对齐，不能按位置
  const rows = [
    { id: 'c3', status: 'done', started_at: '2026-12-21 09:03:00', finished_at: '2026-12-21 09:03:40' },
    // errors 按发生顺序排：第一条是根因，第二条是它的连带（真实跑出来的形态）
    { id: 'b2', status: 'error', errors: ['R1 抽样分析: 参考片不存在：E:\\x\\E99.mp4', 'R2 节奏画像: 缺 probe.json'] },
    { id: 'a1', status: 'running' },
  ];
  const m = LP.mergeRows(batch, rows);
  eq(m.items.map(i => i.id), ['a1', 'b2', 'c3'], '顺序按本地批次（不按服务端列表倒序）');
  eq(m.items.map(i => i.status), ['running', 'error', 'done'], '状态按服务端');
  ok(String(m.items[1].error).includes('参考片不存在'), '失败原因取第一条（根因）', m.items[1].error);
  ok(!String(m.items[1].error).includes('缺 probe.json'), '不拿连带失败当原因', m.items[1].error);
  eq(batch.items[0].status, 'running', '原批次对象没被就地改（纯函数）');

  // 被删掉 / 超出列表窗口的条目：不能永远当成在跑
  const gone = LP.mergeRows(m, [{ id: 'a1', status: 'done' }]);
  eq(gone.items.map(i => i.status), ['done', 'missing', 'missing'], '列表里没有的 → missing（不然进度条永远差一格）');
  eq(LP.counts(gone.items).missing, 2, 'missing 单独计数');
  eq(LP.activeIds(gone), [], 'missing 不算"还能停"');
  eq(LP.progressPct(LP.counts(gone.items)), 100, '全落定 → 100%（含 missing）');

  // 首次渲染：还没查过服务端（rows 传 undefined），别把刚提交的任务误判 missing
  const fresh = LP.makeBatch({ items: [{ id: 'z9', head: '刚提交', status: 'queued' }] });
  const same = LP.mergeRows(fresh, undefined);
  eq(same.items[0].status, 'queued', '没查过（rows 不是数组）→ 保留原状态');
  const after = LP.mergeRows(same, []);
  eq(after.items[0].status, 'missing', '查过一次（哪怕空列表）再查不到 → missing');

  eq(LP.mergeRows(null, rows), null, 'null 批次 → null');
  eq(LP.mergeRows(batch, undefined).items.length, 3, 'rows 传 undefined 不炸');
}

console.log('\n[4] activeIds / retryIds：批量停止与重提的对象');
{
  const batch = mkBatch('talk', '2026-12-21 09:00:00', [
    { id: 'run1', status: 'running' },
    { id: 'que1', status: 'queued' },
    { id: 'bad1', status: 'error' },
    { id: 'can1', status: 'cancelled' },
    { id: 'ok1', status: 'done' },
  ]);
  eq(LP.activeIds(batch), ['run1', 'que1'], '停止对象：在跑 + 排队，按批次顺序');
  eq(LP.retryIds(batch, { run1: 1, bad1: 1, can1: 1 }), ['bad1', 'can1'], '重提对象：失败 + 取消，且有 payload');
  eq(LP.retryIds(batch, id => id === 'can1'), ['can1'], 'havePayload 也可以是函数');
  eq(LP.retryIds(batch, {}), [], '刷新过页面（没有 payload）→ 一个都不给重提');
  eq(LP.retryIds(null, {}), [], 'null 批次 → 空');
  eq(LP.activeIds(null), [], 'null 批次 → 空（定时器据此停表）');
}

console.log('\n[5] elapsedSec：行内耗时');
{
  eq(LP.elapsedSec('2026-12-21 09:00:00', '2026-12-21 09:00:59'), 59, '跑完的：起止差 59s');
  eq(LP.elapsedSec('2026-12-21 09:00:00', '', Date.parse('2026-12-21T09:00:12')), 12, '在跑的：算到当下');
  eq(LP.elapsedSec('', ''), null, '没有开始时间 → null（不显示，不编 0s）');
  eq(LP.elapsedSec('2026-12-21 09:00:09', '2026-12-21 09:00:00'), null, '结束早于开始（脏数据）→ null');
  eq(LP.elapsedSec('坏时间', '2026-12-21 09:00:00'), null, '时间戳解析不了 → null');
}

console.log('\n[6] 多批 store：加批 / 选批 / 删批 / 轮询范围');
{
  let st = LP.emptyStore();
  eq([st.v, st.active, st.list.length], [2, '', 0], '空 store：v2 / 无选中 / 无批次');

  const b1 = mkBatch('talk', '2026-12-21 09:00:00', [{ id: 'a1', status: 'running' }, { id: 'a2', status: 'queued' }]);
  const b2 = mkBatch('reverse', '2026-12-21 09:10:00', [{ id: 'r1', status: 'done' }]);
  const b3 = mkBatch('talk', '2026-12-21 09:20:00', [{ id: 'c1', status: 'queued' }]);

  st = LP.addBatch(st, b1);
  eq(st.list.length, 1, '加第一批');
  eq(st.active, b1.key, '新加的批自动成为当前批');
  st = LP.addBatch(st, b2);
  st = LP.addBatch(st, b3);
  eq(st.list.map(b => b.key), [b3.key, b2.key, b1.key], '新的在前（面板按开批时间倒序）');
  eq(LP.currentBatch(st).key, b3.key, '当前批＝ active');

  st = LP.addBatch(st, b3);
  eq(st.list.length, 3, '同一批重复登记不叠加（按 key 去重）');

  st = LP.selectBatch(st, b1.key);
  eq(st.active, b1.key, '切到第一批');
  eq(LP.selectBatch(st, 'no-such-key').active, b1.key, '切到不存在的批 → 不动');
  eq(LP.currentBatch(st).key, b1.key, 'currentBatch 跟着 active 走');

  eq(LP.lanesOf(st), ['talk', 'reverse'], '轮询范围：出现过的支路去重保序');
  eq(LP.storeActiveCount(st), 3, '所有批里还在跑的条数（a1/a2/c1）');

  // 状态按"各批自己的支路"并回去：只查了 talk，reverse 那批不能被判 missing
  const merged = LP.mergeStore(st, { talk: [{ id: 'a1', status: 'done' }, { id: 'a2', status: 'done' }, { id: 'c1', status: 'error', errors: ['磁盘满'] }] });
  const byKey = {};
  merged.list.forEach(b => { byKey[b.key] = b; });
  eq(byKey[b1.key].items.map(i => i.status), ['done', 'done'], 'talk 批：按 talk 列表并状态');
  eq(byKey[b2.key].items.map(i => i.status), ['done'], 'reverse 批没查 → 保留原状态（不误判 missing）');
  eq(byKey[b3.key].items[0].error, '磁盘满', '失败原因并进来');
  eq(LP.storeActiveCount(merged), 0, '并完以后没有在跑的 → 页面停表');
  eq(merged.active, st.active, 'mergeStore 不动选中项');

  // 删批
  const dropped = LP.dropBatch(st, b1.key);
  eq(dropped.list.length, 2, '删掉一批');
  ok(!dropped.list.some(b => b.key === b1.key), '删的就是那批', dropped.list.map(b => b.key));
  eq(dropped.active, b3.key, '删掉的正好是当前批 → 选中退回最新一批');
  const droppedOther = LP.dropBatch(LP.selectBatch(st, b3.key), b1.key);
  eq(droppedOther.active, b3.key, '删的不是当前批 → 选中不变');

  // 只留最近 5 批
  let many = LP.emptyStore();
  for (let i = 0; i < 7; i++) many = LP.addBatch(many, mkBatch('talk', '2026-12-21 09:0' + i + ':00', [{ id: 'id' + i, status: 'queued' }]));
  eq(many.list.length, LP.MAX_BATCHES, '最多留 5 批');
  eq(many.list[0].items[0].id, 'id6', '留下的是最近的');
  eq(LP.addBatch(st, null), st, '加 null 批 → 原样返回');
  eq(LP.currentBatch(LP.emptyStore()), null, '空 store 的当前批 → null');
}

console.log('\n[7] serializeStore / parseStore：刷新后多批还在');
{
  let st = LP.emptyStore();
  st = LP.addBatch(st, mkBatch('talk', '2026-12-21 09:00:00', [{ id: 'a1', head: '第一篇', status: 'done' }]));
  st = LP.addBatch(st, mkBatch('reverse', '2026-12-21 09:10:00', [{ id: 'r1', head: 'E01.mp4', status: 'queued' }, { id: 'r2', head: 'E02.mp4', status: 'error' }]));
  const raw = JSON.stringify(LP.serializeStore(st));
  ok(!raw.includes('novel_text') && !raw.includes('payload'), '存储里不带 payload（一篇稿子几 KB，会吃光配额）', raw.slice(0, 80));
  const back = LP.parseStore(raw);
  eq(back.list.length, 2, '两批都回来了');
  eq(back.active, st.active, '当前批回来了');
  eq(back.list[0].items.map(i => i.id), ['r1', 'r2'], 'id 读回来');
  eq(back.list[0].items[1].status, 'error', '状态读回来');
  eq(back.list[0].items[0].checked, true, '从存储回来的可以直接判 missing');
  eq(back.list[0].key, st.list[0].key, 'key 原样保留（否则选中项会丢）');

  // v1 单批数据（P9 存的）自动迁成 store
  const v1 = JSON.stringify({ v: 1, lane: 'talk', at: '2026-12-21 08:00:00', items: [{ id: 'old1', head: '旧批', status: 'done' }] });
  const mig = LP.parseStore(v1);
  eq(mig.list.length, 1, 'v1 → 迁成 1 批');
  eq(mig.list[0].items[0].id, 'old1', '老数据不丢');
  eq(mig.active, mig.list[0].key, '迁移后默认选中这一批');

  eq(LP.parseStore(''), null, '空串 → null');
  eq(LP.parseStore('{坏的 JSON'), null, 'JSON 坏了 → null（不炸 init）');
  eq(LP.parseStore(JSON.stringify({ v: 99, list: [] })), null, '版本不认识 → null');
  eq(LP.parseStore(JSON.stringify({ v: 2, list: [] })), null, '空 list → null');
  eq(LP.parseStore(JSON.stringify({ v: 2, list: [{ items: [{ head: '没 id' }] }] })), null, '全没 id → null');
  eq(LP.parseStore(null), null, 'null → null');
  eq(LP.serializeStore(LP.emptyStore()), null, '空 store 不写存储 → null');
  const partial = LP.parseStore(JSON.stringify({ v: 2, list: [{ lane: 'talk', at: '2026-12-21 09:00:00', items: [{ id: 'a' }, { id: 'b', status: 'weird' }] }] }));
  eq(partial.list[0].items[1].status, 'missing', '不认识的状态 → missing（不当作在跑）');
  eq(partial.list[0].key, '2026-12-21 09:00:00|talk|a', '没存 key 的老结构按规则补出来');
}

console.log('\n[8] MAX_ITEMS：脏存储不会把页面拖死');
{
  const many = [];
  for (let i = 0; i < 260; i++) many.push({ id: 'id' + i, head: 'h' + i, status: 'queued' });
  const b = LP.makeBatch({ items: many });
  eq(b.items.length, 200, '建批时就砍到 200 条');
  const st = LP.addBatch(LP.emptyStore(), b);
  eq(LP.serializeStore(st).list[0].items.length, 200, '存储也砍到 200 条');
}

console.log('\n' + (fail ? `PANEL UNIT: ${fail} 项失败 / ${pass + fail} 项` : `PANEL UNIT: ALL PASS（${pass} 项通过，0 项失败）`));
process.exit(fail ? 1 : 0);
