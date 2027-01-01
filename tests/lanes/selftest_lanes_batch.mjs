// tests/lanes/selftest_lanes_batch.mjs
// 支路工作台「批量拆分 / 排队 ETA」纯函数的单元测试。
//
// 为什么能这样测：webapp/static/lanes_batch.js 是 UMD，浏览器里挂 window.LanesBatch，
// node 里 module.exports —— 这里 require 的就是页面真正在跑的那一份代码，
// 不存在"测试副本和线上实现走偏"的问题。
//
//   node tests/lanes/selftest_lanes_batch.mjs
// 退出码：0 = 全通过；1 = 有失败。
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const ROOT = path.resolve(HERE, '..', '..');
const require = createRequire(import.meta.url);
const LB = require(path.join(ROOT, 'webapp', 'static', 'lanes_batch.js'));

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

console.log('\n[1] splitScriptBatch：--- 分隔多篇口播稿');
{
  eq(LB.splitScriptBatch('第一篇文章。'), ['第一篇文章。'], '没有分隔线 → 1 篇');
  eq(LB.splitScriptBatch(''), [], '空文本 → 0 篇');
  eq(LB.splitScriptBatch('   \n  \n '), [], '只有空白 → 0 篇');
  eq(LB.splitScriptBatch('A篇。\r\n---\r\nB篇。'), ['A篇。', 'B篇。'], 'CRLF + --- 也能切');
  eq(LB.splitScriptBatch('A篇。\n---\n\nB篇。\n====\nC篇。'), ['A篇。', 'B篇。', 'C篇。'], '--- 与 ==== 都是分隔线');
  eq(LB.splitScriptBatch('A篇。\n####\nB篇。'), ['A篇。', 'B篇。'], '#### 也是分隔线');
  eq(LB.splitScriptBatch('---\nA篇。\n---'), ['A篇。'], '首尾分隔线不产生空篇');
  eq(LB.splitScriptBatch('A篇第一行\nA篇第二行'), ['A篇第一行\nA篇第二行'], '篇内换行保留（不被当分隔）');
  eq(LB.splitScriptBatch('A篇。\n--\nB篇。').length, 1, '两个横线不是分隔线');
  eq(LB.splitScriptBatch('A篇。\n- - -\nB篇。'), ['A篇。\n- - -\nB篇。'], '带空格的 - - - 不算分隔线（只认整行连续符号）');
  eq(LB.splitScriptBatch('A篇。\n---   \nB篇。'), ['A篇。', 'B篇。'], '分隔线行尾空格容忍');
}

console.log('\n[2] splitSrcBatch：一行一条（也认分号）');
{
  eq(LB.splitSrcBatch('a.mp4'), ['a.mp4'], '单条');
  eq(LB.splitSrcBatch('a.mp4\nb.mp4'), ['a.mp4', 'b.mp4'], '换行分隔');
  eq(LB.splitSrcBatch('a.mp4;b.mp4；c.mp4'), ['a.mp4', 'b.mp4', 'c.mp4'], '半角/全角分号都切');
  eq(LB.splitSrcBatch('"a.mp4"\r\n\'b.mp4\''), ['a.mp4', 'b.mp4'], '引号剥掉、CRLF 处理');
  eq(LB.splitSrcBatch('a.mp4\n\n  \na.mp4\nA.MP4'), ['a.mp4'], '去空行 + 去重（大小写不敏感）');
  eq(LB.splitSrcBatch('b.mp4\na.mp4'), ['b.mp4', 'a.mp4'], '去重后仍是原顺序（不排序）');
  eq(LB.splitSrcBatch(''), [], '空文本 → 空数组');
}

console.log('\n[2b] countSrcEntries：去重前条数（回执要说清"计划 3 条、受理 2 条"）');
{
  eq(LB.countSrcEntries('a.mp4\nb.mp4\na.mp4'), 3, '重复路径也计入计划条数');
  eq(LB.countSrcEntries('a.mp4;;b.mp4'), 2, '空段不算条数');
  eq(LB.countSrcEntries('  "a.mp4"  \n'), 1, '带引号/空白的单条');
  eq(LB.countSrcEntries(''), 0, '空文本 → 0');
  ek: {
    const text = 'a.mp4\nb.mp4\na.mp4';
    ok(LB.splitSrcBatch(text).length === 2 && LB.countSrcEntries(text) === 3,
      '同一份输入：去重后 2 条、计划 3 条（两函数口径不打架）');
  }
}

console.log('\n[3] typicalDoneSeconds：近期典型耗时（中位数，排队 ETA 的依据）');
{
  const mk = (st, s, f, extra) => Object.assign({ status: st, started_at: s, finished_at: f }, extra || {});
  const items = [
    mk('done', '2026-12-21 07:00:00', '2026-12-21 07:01:00'),   // 60s
    mk('done', '2026-12-21 07:02:00', '2026-12-21 07:03:20'),   // 80s
    mk('running', '2026-12-21 07:04:00', ''),                    // 不算
    mk('queued', '', ''),                                        // 不算
    mk('done', '2026-12-21 07:05:00', '2026-12-21 07:05:00'),   // 0s 脏数据，跳过
    mk('done', '2026-12-21 07:06:00', '2026-12-21 09:06:00'),   // 7200s 脏数据，跳过
  ];
  eq(LB.typicalDoneSeconds(items, 10), 70, '两条 → 中位数 70（只算 done，跳脏数据）');
  eq(LB.typicalDoneSeconds([items[0]], 10), 60, '单条也能算');
  eq(LB.typicalDoneSeconds(items, 1), 60, 'limit 生效：只看最近 1 条');
  eq(LB.typicalDoneSeconds([], 10), null, '没有 done → null（页面就不显示估算）');
  eq(LB.typicalDoneSeconds([mk('done', '', '')], 10), null, '时间戳坏了 → null');
  // 关键回归：短稿 + 长片混在一起时，中位数不被长尾拽走（均值会算成 98s）
  const mixed = [
    mk('done', '2026-12-21 07:00:00', '2026-12-21 07:00:05'),   // 5s
    mk('done', '2026-12-21 07:01:00', '2026-12-21 07:01:06'),   // 6s
    mk('done', '2026-12-21 07:02:00', '2026-12-21 07:02:59'),   // 59s
    mk('done', '2026-12-21 07:03:00', '2026-12-21 07:06:54'),   // 234s
  ];
  eq(LB.typicalDoneSeconds(mixed, 10), 32.5, '短稿+长片混合 → 中位数 32.5（均值会是 76）');
  eq(LB.typicalDoneSeconds([mixed[0], mixed[1], mixed[2]], 10), 6, '奇数个报中间那个');
}

console.log('\n[4] estimateWaitSeconds：位次 → 预计等待秒数');
{
  eq(LB.estimateWaitSeconds(0, 2, 30), 0, '前面没人 → 0s');
  eq(LB.estimateWaitSeconds(2, 2, 30), 30, '前面 2 条、2 个名额 → 1 波');
  eq(LB.estimateWaitSeconds(1, 2, 30), 15, '前面 1 条、2 个名额 → 半波');
  eq(LB.estimateWaitSeconds(4, 2, 30), 60, '前面 4 条、2 个名额 → 2 波');
  eq(LB.estimateWaitSeconds(3, 1, 20), 60, '单名额串行：前面 3 条 → 3×20');
  eq(LB.estimateWaitSeconds(1, 2, 0), null, '没有均耗 → null（不编数字）');
  eq(LB.estimateWaitSeconds(1, 0, 30), null, '上限 0 → null');
  eq(LB.estimateWaitSeconds(-1, 2, 30), null, '负数位次 → null');
  eq(LB.estimateWaitSeconds(1, 2, 'x'), null, '均耗不是数字 → null');
}

console.log('\n[5] summarizeBatch：批量回执文案');
{
  const s1 = LB.summarizeBatch([
    { id: 'aaaa', status: 'running' },
    { id: 'bbbb', status: 'queued' },
    { id: 'cccc', status: 'queued', queue_pos: 2 },
  ], { total: 3 });
  ok(s1.startsWith('已受理 3 条：'), '开头报受理条数', s1);
  ok(s1.includes('aaaa 运行中'), '在跑的标"运行中"', s1);
  ok(s1.includes('bbbb 排队中'), '位次没回来时退成"排队中"', s1);
  ok(s1.includes('cccc 队列第 2 位'), '有位次就报位次', s1);

  const s2 = LB.summarizeBatch([
    { id: 'aaaa', status: 'running' },
    { error: '参考片不存在' },
    { error: '参考片不存在' },
  ], { total: 3 });
  ok(s2.includes('已受理 1 条'), '失败不计入受理数', s2);
  ok(s2.includes('失败 2 条'), '失败条数单列', s2);
  ok(s2.includes('参考片不存在'), '带上失败原因', s2);

  const s3 = LB.summarizeBatch([], { total: 2 });
  eq(s3, '已受理 0 条（计划 2 条）', '全失败时文案仍说得清计划几条');
  const s4 = LB.summarizeBatch([{ id: 'x', status: 'running' }], { total: 5 });
  ok(s4.includes('计划 5 条'), '实际提交数与计划不符时提示计划条数', s4);
}

console.log('\n' + (fail ? `BATCH UNIT: ${fail} 项失败 / ${pass + fail} 项` : `BATCH UNIT: ALL PASS（${pass} 项通过，0 项失败）`));
process.exit(fail ? 1 : 0);
