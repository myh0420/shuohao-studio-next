/* 支路工作台的「批量提交」与「排队等待估算」纯函数集合。
 *
 * 为什么单独一个文件：这些是页面里最容易算错的逻辑（分隔符、去重、位次→等待秒数），
 * 放在 lanes.js 里就只能靠肉眼点页面验收。这里做成 UMD 形态，浏览器里挂到
 * window.LanesBatch，node 里可以 require —— tests/lanes/selftest_lanes_batch.mjs
 * 直接跑同一份代码，改坏了会被测试抓到。
 *
 * 约定：所有函数不读 DOM、不发请求、不看全局状态，输入输出都是普通值。
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.LanesBatch = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  // 批量口播稿的分段线：单独一行的 --- / === / ####（3 个起，容忍前后空格）
  const SCRIPT_SEP = /^(?:-{3,}|={3,}|#{4,})$/;

  function _norm(text) {
    return String(text == null ? '' : text).replace(/\r\n?/g, '\n');
  }

  /** 把一整段粘贴文本按分隔线切成多篇口播稿。
   *  没有分隔线时返回 [整段]（空文本返回 []），调用方不需要为单篇写另一条路径。 */
  function splitScriptBatch(text) {
    const lines = _norm(text).split('\n');
    const out = [];
    let buf = [];
    const flush = () => {
      const s = buf.join('\n').trim();
      if (s) out.push(s);
      buf = [];
    };
    for (const line of lines) {
      if (SCRIPT_SEP.test(line.trim())) flush();
      else buf.push(line);
    }
    flush();
    return out;
  }

  /** 把多行/分号分隔的参考片路径拆开，去空、去重（保序）。
   *  只做切分与清洗，**不**判断后缀——校验留给提交前的既有规则，报错文案才统一。 */
  function splitSrcBatch(text) {
    const raw = _norm(text)
      .split(/[\n;；]+/)
      .map((s) => s.trim().replace(/^["']|["']$/g, '').trim())
      .filter(Boolean);
    const seen = new Set();
    const out = [];
    for (const s of raw) {
      const k = s.toLowerCase();
      if (seen.has(k)) continue;
      seen.add(k);
      out.push(s);
    }
    return out;
  }

  /** 参考片输入的"去重前条数"：批量回执要能说清"计划 3 条、受理 1 条（2 条重复）"。
   *  和 splitSrcBatch 用同一套切分规则，避免两处口径漂移。 */
  function countSrcEntries(text) {
    return _norm(text)
      .split(/[\n;；]+/)
      .map((s) => s.trim().replace(/^["']|["']$/g, '').trim())
      .filter(Boolean).length;
  }

  /** 本支路近期已完任务的"典型耗时"（秒）——取中位数，不取均值。
   *  为什么不用均值：同一支路里 pil 片（约 60s）和 html 场景动画（约 230s）混在一起，
   *  均值会被最慢那几条拽高，写出来的等待时间比真实更离谱；中位数对长尾稳健。
   *  算不出来返回 null，页面就不显示估算。
   *  时间戳是后端写的本地时间 "YYYY-MM-DD HH:MM:SS"，这里统一按本地时间解析。 */
  function typicalDoneSeconds(items, limit) {
    const n = Math.max(1, Number(limit) || 10);
    const secs = [];
    for (const it of items || []) {
      if (!it || it.status !== 'done') continue;
      const s = Date.parse(String(it.started_at || '').replace(' ', 'T'));
      const f = Date.parse(String(it.finished_at || '').replace(' ', 'T'));
      if (!isFinite(s) || !isFinite(f)) continue;
      const d = (f - s) / 1000;
      // 0 秒和超过 1 小时的都是脏数据（改系统时间、任务卡死），不参与统计
      if (!(d > 0) || d > 3600) continue;
      secs.push(d);
      if (secs.length >= n) break;
    }
    if (!secs.length) return null;
    const sorted = secs.slice().sort((a, b) => a - b);
    const mid = Math.floor(sorted.length / 2);
    return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2;
  }

  /** 排队任务预计还要等多久才开始跑（秒）；给不出可信值时返回 null。
   *
   *  模型：名额 cap 个同时跑，每条占槽 avgSec，于是"每 avgSec/cap 秒腾出一个名额"。
   *  前面还有 ahead 条，就要等 ahead 条各占一次名额：wait ≈ ahead / cap × avgSec。
   *  这是个粗估（镜数/光效不同耗时会差很多），所以页面上只写"约 Ns"并注明依据。 */
  function estimateWaitSeconds(ahead, cap, avgSec) {
    const a = Number(ahead);
    const c = Number(cap);
    const m = Number(avgSec);
    if (!isFinite(a) || a < 0) return null;
    if (!isFinite(c) || c <= 0) return null;
    if (!isFinite(m) || m <= 0) return null;
    if (a === 0) return 0;
    return Math.round((a / c) * m);
  }

  /** 批量提交的回执文案：哪几条在跑、哪几条排在第几位、几条失败。
   *  results 里每项形如 {id, status, queue_pos} 或 {error}。 */
  function summarizeBatch(results, opts) {
    const o = opts || {};
    const rows = results || [];
    const ok = rows.filter((r) => r && r.id);
    const bad = rows.filter((r) => r && r.error);
    const parts = ok.map((r) => {
      if (r.status === 'queued') {
        return r.queue_pos ? (r.id + ' 队列第 ' + r.queue_pos + ' 位') : (r.id + ' 排队中');
      }
      if (r.status === 'running' || !r.status) return r.id + ' 运行中';
      return r.id + ' ' + r.status;
    });
    let head = '已受理 ' + ok.length + ' 条';
    if (o.total != null && o.total !== ok.length + bad.length) head += '（计划 ' + o.total + ' 条）';
    const msg = parts.length ? head + '：' + parts.join(' · ') : head;
    if (!bad.length) return msg;
    const why = bad.slice(0, 2).map((r) => r.error).join('；');
    return msg + '；失败 ' + bad.length + ' 条（' + why + '）';
  }

  return {
    SCRIPT_SEP,
    splitScriptBatch,
    splitSrcBatch,
    countSrcEntries,
    typicalDoneSeconds,
    estimateWaitSeconds,
    summarizeBatch,
  };
});
