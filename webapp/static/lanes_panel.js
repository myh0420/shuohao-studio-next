/* lanes_panel.js — 批次面板的纯逻辑（P9 单批 / P10 多批跟单）
 *
 * 面板要回答四个问题：
 *   1) 这一批 N 条里，完成几条、在跑几条、还排队几条、挂了几条
 *   2) 哪些还能停（queued / running），哪些能重提（error / cancelled 且本地还留着参数）
 *   3) 同时开过的几批，各自到哪一步了（P10：store 里最多留 5 批）
 *   4) 服务端列表刷新回来以后，把状态并回各批（不能因为某条被删了就把整批弄丢）
 *
 * 这里不碰 DOM、不发请求：页面侧 lanes.js 只负责画和发，node 自测 require 同一份实现。
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.LanesPanel = factory();
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const V = 2;                                  // 存储结构版本号：v1 是单批，读到就迁成 store
  const MAX_BATCHES = 5;                        // 面板里最多留 5 批（再老的从面板掉出去，任务本身还在）
  const ACTIVE = ['queued', 'running'];
  const RETRYABLE = ['error', 'failed', 'cancelled'];
  const MAX_ITEMS = 200;                        // 一批最多记 200 条，防脏 localStorage 把页面拖死
  const STORE_KEY = 'lanes.batch';

  const WORD = {
    done: '完成', running: '运行中', queued: '排队',
    error: '失败', failed: '失败', cancelled: '已取消', missing: '已不在列表',
  };

  /** 稿头 / 片名：压成一行、截断（批次行只有一格放标题） */
  function headOf(text, n) {
    const s = String(text == null ? '' : text).replace(/\s+/g, ' ').trim();
    n = n || 18;
    if (!s) return '';
    return s.length > n ? s.slice(0, n) + '…' : s;
  }

  function statusOf(it) {
    const st = String((it && it.status) || '');
    if (st === 'failed') return 'error';        // 服务端两种写法都见过，统一口径
    if (st === 'queued' || st === 'running' || st === 'done' || st === 'error'
        || st === 'cancelled' || st === 'missing') return st;
    return 'missing';
  }

  /** 批次指纹：开批时间 + 支路 + 首条 id。同一秒连发两批也能分开（首条 id 不同） */
  function batchKey(lane, at, firstId) {
    return [String(at || ''), String(lane || 'talk'), String(firstId || '')].join('|');
  }

  /** 建一批：items 是 [{id, head, status}]，没有 id 的条目（提交就失败了）本来就没法跟，直接丢掉 */
  function makeBatch(opts) {
    opts = opts || {};
    const src = Array.isArray(opts.items) ? opts.items : [];
    const items = [];
    for (let i = 0; i < src.length && items.length < MAX_ITEMS; i++) {
      const it = src[i] || {};
      const id = String(it.id || '').trim();
      if (!id) continue;
      items.push({
        id,
        head: headOf(it.head, 24),
        status: String(it.status || 'queued'),
        error: headOf(it.error, 60),
      });
    }
    if (!items.length) return null;
    const lane = String(opts.lane || 'talk');
    const at = String(opts.at || '');
    return { lane, at, key: batchKey(lane, at, items[0].id), items };
  }

  // ── 批次的账 ─────────────────────────────────────────
  /** failed 只数一次（error / failed 同义）；missing 单独一档 */
  function counts(items) {
    const c = { total: 0, done: 0, running: 0, queued: 0, failed: 0, cancelled: 0, missing: 0 };
    (Array.isArray(items) ? items : []).forEach(it => {
      c.total += 1;
      const st = statusOf(it);
      if (st === 'done') c.done += 1;
      else if (st === 'running') c.running += 1;
      else if (st === 'queued') c.queued += 1;
      else if (st === 'error') c.failed += 1;
      else if (st === 'cancelled') c.cancelled += 1;
      else c.missing += 1;
    });
    return c;
  }

  function activeCount(c) {
    return (c.queued || 0) + (c.running || 0);
  }

  /** 概况行：`6 条 · 完成 3 / 运行中 1 / 排队 2`（只列非零项，别把一行塞满） */
  function lineOf(c) {
    c = c || {};
    const total = Number(c.total) || 0;
    if (!total) return '本批 0 条';
    if ((c.done || 0) === total) return total + ' 条 · 全部完成';
    const bits = [];
    if (c.done) bits.push('完成 ' + c.done);
    if (c.running) bits.push('运行中 ' + c.running);
    if (c.queued) bits.push('排队 ' + c.queued);
    if (c.failed) bits.push('失败 ' + c.failed);
    if (c.cancelled) bits.push('已取消 ' + c.cancelled);
    if (c.missing) bits.push('未知 ' + c.missing);
    return total + ' 条 · ' + bits.join(' / ');
  }

  /** 完成度：已落定（完成 / 失败 / 取消 / 不在列表）算走完，在跑排队都算没走完 */
  function progressPct(c) {
    c = c || {};
    const total = Number(c.total) || 0;
    if (!total) return 0;
    const settled = (c.done || 0) + (c.failed || 0) + (c.cancelled || 0) + (c.missing || 0);
    return Math.max(0, Math.min(100, Math.round(settled / total * 100)));
  }

  function toneOf(c) {
    c = c || {};
    if (c.failed) return 'bad';
    if (!activeCount(c) && (c.done || 0) === (c.total || 0) && c.total) return 'ok';
    // 全停了但一条没出片：进度条按"都已落定"是满的，但那不是成功
    // —— 给一档 warn 色，别让满格青读成"这批都跑好了"。
    if (!activeCount(c) && (c.cancelled || 0) > 0) return 'warn';
    return '';
  }

  /** 选择器上的小标签：一眼看出这批是口播还是拆片、几条、什么状态 */
  function chipOf(batch) {
    const c = counts(batch && batch.items);
    const hm = String((batch && batch.at) || '').slice(11, 16);
    const live = activeCount(c);
    let state;
    if (live) state = live + ' 进行中';            // 「进行中」＝排队 + 在跑：排队那条也还在等
    else if (c.done === c.total) state = '全完成';
    else if (c.failed) state = '有失败';
    else if (c.cancelled) state = '全停';
    else state = '已落定';
    return {
      key: String((batch && batch.key) || ''),
      lane: String((batch && batch.lane) || 'talk'),
      at: hm,
      total: c.total,
      active: live,
      done: c.done,
      failed: c.failed,
      tone: toneOf(c),
      text: (batch && batch.lane === 'reverse' ? '拆片' : '口播') + ' ' + c.total + ' 条'
        + (hm ? ' · ' + hm : '') + ' · ' + state,
    };
  }

  function activeIds(batch) {
    return ((batch && batch.items) || []).filter(it => ACTIVE.indexOf(statusOf(it)) >= 0).map(it => it.id);
  }

  /** 可重提：失败/取消，且本地还留着这份 payload（刷新过页面就没 payload 了） */
  function retryIds(batch, havePayload) {
    const has = typeof havePayload === 'function'
      ? havePayload
      : (id => !!(havePayload && havePayload[id]));
    return ((batch && batch.items) || [])
      .filter(it => RETRYABLE.indexOf(statusOf(it)) >= 0 && has(it.id))
      .map(it => it.id);
  }

  // ── 状态合并 ─────────────────────────────────────────
  /** 服务端列表 → map，方便按 id 并状态 */
  function indexRows(rows) {
    const m = {};
    (Array.isArray(rows) ? rows : []).forEach(r => {
      if (r && r.id) m[String(r.id)] = r;
    });
    return m;
  }

  function errorOf(row) {
    if (!row) return '';
    if (row.error) return headOf(row.error, 60);
    const list = row.errors;
    if (Array.isArray(list) && list.length) {
      // 取第一条：errors 是按发生顺序排的，第一条是根因，后面多是它的连带
      // （实测「参考片不存在」→「R2 节奏画像: 缺 probe.json」，取最后一条会报成症状）
      for (let i = 0; i < list.length; i++) {
        const s = headOf(list[i], 60);
        if (s) return s;
      }
    }
    return '';
  }

  /**
   * 把服务端列表并回一批：状态以服务端为准，标题/顺序以本地为准。
   *
   * rows 必须是数组才算"查过了"（空数组也意味着查过但一条没拿到）；传 undefined
   * 表示这一支路这轮没查（比如面板里只有拆片批、只查了 reverse），此时不动状态。
   * 查过之后还找不到的条目（被删、或超出列表窗口）标 missing：不能静默当成还在跑，
   * 否则面板会永远显示"运行中 1"、进度条永远差一格。
   */
  function mergeRows(batch, rows) {
    if (!batch || !Array.isArray(batch.items)) return batch;
    if (!Array.isArray(rows)) return batch;
    const map = indexRows(rows);
    const items = batch.items.map(it => {
      const row = map[it.id];
      if (!row) return Object.assign({}, it, { status: 'missing', checked: true });
      return Object.assign({}, it, {
        status: String(row.status || it.status || ''),
        error: errorOf(row) || it.error || '',
        checked: true,
        // P161：体检账的三格也要并回来。原来面板只认 status / error，于是同一批里
        // 「出片了但全片没声」的那条和干净的那条在面板上长得一模一样——
        // 面板本来就该回答"这一批成了吗"，"成了但有毛病"是第三个答案。
        media_ok: (row.media_ok === true || row.media_ok === false) ? row.media_ok : it.media_ok,
        media_bad: row.media_bad || it.media_bad || '',
        media_note: row.media_note || it.media_note || '',
        media_at: row.media_at || it.media_at || '',
      });
    });
    return Object.assign({}, batch, { items });
  }

  /** 行内时长：跑完报总耗时，在跑报已跑多久；时间戳坏了返回 null（页面就不显示） */
  function elapsedSec(started, finished, nowMs) {
    const a = Date.parse(String(started || '').replace(' ', 'T'));
    if (!isFinite(a)) return null;
    const b = finished ? Date.parse(String(finished || '').replace(' ', 'T')) : (nowMs || Date.now());
    if (!isFinite(b) || b < a) return null;
    return Math.round((b - a) / 1000);
  }

  // ── 多批 store（P10）────────────────────────────────
  function emptyStore() {
    return { v: V, active: '', list: [] };
  }

  /** 加一批：同 key 视为同一批（重复登记不叠加），新的在前，最多留 MAX_BATCHES 批 */
  function addBatch(store, batch) {
    const st = normalizeStore(store);
    if (!batch || !batch.key || !Array.isArray(batch.items) || !batch.items.length) return st;
    const list = [batch].concat(st.list.filter(b => b.key !== batch.key)).slice(0, MAX_BATCHES);
    return { v: V, active: batch.key, list };
  }

  function dropBatch(store, key) {
    const st = normalizeStore(store);
    const k = String(key || st.active || '');
    const list = st.list.filter(b => b.key !== k);
    const active = st.active === k ? ((list[0] || {}).key || '') : st.active;
    return { v: V, active: active, list };
  }

  function selectBatch(store, key) {
    const st = normalizeStore(store);
    const k = String(key || '');
    if (!st.list.some(b => b.key === k)) return st;
    return { v: V, active: k, list: st.list };
  }

  /** 当前选中批：active 失效（比如那批被删了）时退回最新一批 */
  function currentBatch(store) {
    const st = normalizeStore(store);
    if (!st.list.length) return null;
    return st.list.filter(b => b.key === st.active)[0] || st.list[0];
  }

  /** 各批按自己的支路并状态。rowsByLane 里没有的支路这轮不查（不误判 missing） */
  function mergeStore(store, rowsByLane) {
    const st = normalizeStore(store);
    const map = rowsByLane || {};
    const list = st.list.map(b => mergeRows(b, map[b.lane]));
    return { v: V, active: st.active, list };
  }

  /** store 里所有还在跑的条数（页面据此决定要不要继续轮询） */
  function storeActiveCount(store) {
    return normalizeStore(store).list.reduce((n, b) => n + activeCount(counts(b.items)), 0);
  }

  /** store 里出现过的支路（去重、保序）：轮询只查这几条支路 */
  function lanesOf(store) {
    const out = [];
    normalizeStore(store).list.forEach(b => { if (out.indexOf(b.lane) < 0) out.push(b.lane); });
    return out;
  }

  function normalizeStore(store) {
    if (!store || typeof store !== 'object' || !Array.isArray(store.list)) return emptyStore();
    return { v: V, active: String(store.active || ''), list: store.list.filter(b => b && b.key && Array.isArray(b.items)) };
  }

  // ── 持久化 ───────────────────────────────────────────
  /** 只存 id / 标题 / 状态 / 时间，不存 payload（一篇稿子几 KB，一批下来会把 5MB 配额吃光） */
  function serializeStore(store) {
    const st = normalizeStore(store);
    if (!st.list.length) return null;
    return {
      v: V,
      active: st.active,
      list: st.list.slice(0, MAX_BATCHES).map(b => ({
        lane: b.lane,
        at: b.at,
        key: b.key,
        items: b.items.slice(0, MAX_ITEMS).map(it => ({
          id: it.id,
          head: headOf(it.head, 24),
          status: statusOf(it),
        })),
      })),
    };
  }

  /** 读回来：v1（单批）自动迁成 store；结构不对 → null（宁可不显示面板，也不要半截数据） */
  function parseStore(raw) {
    if (!raw) return null;
    let o = raw;
    if (typeof raw === 'string') {
      try { o = JSON.parse(raw); } catch (e) { return null; }
    }
    if (!o || typeof o !== 'object') return null;
    const ver = Number(o.v);
    if (ver !== V && ver !== 1) return null;
    const srcList = ver === 1 ? [o] : (Array.isArray(o.list) ? o.list : []);
    const list = [];
    for (let i = 0; i < srcList.length && list.length < MAX_BATCHES; i++) {
      const b = srcList[i] || {};
      if (!Array.isArray(b.items) || !b.items.length) continue;
      const items = [];
      for (let k = 0; k < b.items.length && items.length < MAX_ITEMS; k++) {
        const it = b.items[k] || {};
        const id = String(it.id || '').trim();
        if (!id) continue;
        items.push({ id, head: headOf(it.head, 24), status: statusOf(it), error: '', checked: true });
      }
      if (!items.length) continue;
      const lane = String(b.lane || 'talk');
      list.push({
        lane,
        at: String(b.at || ''),
        key: String(b.key || batchKey(lane, b.at, items[0].id)),
        items,
      });
    }
    if (!list.length) return null;
    const active = String(o.active || '');
    return { v: V, active: list.some(b => b.key === active) ? active : list[0].key, list };
  }

  return {
    V, MAX_BATCHES, ACTIVE, RETRYABLE, MAX_ITEMS, STORE_KEY, WORD,
    headOf, statusOf, batchKey, makeBatch,
    counts, activeCount, lineOf, progressPct, toneOf, chipOf,
    activeIds, retryIds, indexRows, errorOf, mergeRows, elapsedSec,
    emptyStore, addBatch, dropBatch, selectBatch, currentBatch, mergeStore,
    storeActiveCount, lanesOf,
    serializeStore, parseStore,
  };
});
