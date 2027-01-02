/* lanes_11_recall_probe.js — 支路工作台第 11/12 片（P192 从 lanes.js 单 IIFE 切出）
 *
 * 职责：补词与探活：不收名单、现算、探活、体检重跑
 * 原行号：L11636-L12653（lanes.js 13803 行，切前快照在 archive/2027-01-02_p192/）
 *
 * 为什么是平铺而不是命名空间：P192 拍板「继续全局平铺，靠 <script> 顺序」。
 * 本片里的 function / const / let 都在 script 顶层，跨片共享全局词法环境；
 * 因此：
 *   1) 本片必须排在 lanes.html 里第 11 个（前一片之后、后一片之前），顺序不能换；
 *   2) 片内不要再包 IIFE —— 包了就把后面的片挡在外面了；
 *   3) 片与片之间不要出现同名顶层声明（重复 const/let 会直接 SyntaxError）。
 * 判据：scripts/check_js_parts.py 校验「拼接等价 + 无重名 + HTML 顺序一致」。
 */
'use strict';

async function loadNosplit(jid) {
  const el = $('nosplitBlockedN');
  if (!el) return;
  try {
    const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/nosplit-block`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
    });
    const j = await r.json();
    if (!r.ok || !j) return;
    const words = Array.isArray(j.words) ? j.words : [];
    if (!words.length) return;
    S.nosplit = S.nosplit || {};
    const src = (j.src && typeof j.src === 'object') ? j.src : {};
    const by = {};
    words.forEach((w) => {
      const s = String(src[w] || '');
      const k = s.indexOf('copy:') === 0 ? 'copy:' + s.slice(5) : (s || 'unknown');
      by[k] = (by[k] || 0) + 1;
    });
    const bits = Object.keys(by).map((k) => {
      const n = by[k];
      if (k === 'unknown') return `来源不明 ${n}`;
      if (k === 'hand') return `手点 ${n}`;
      if (k.indexOf('copy:') === 0) return `抄自 ${k.slice(5)} ${n}`;
      return `${k} ${n}`;
    });
    S.nosplit[jid] = { words, src, sources: Array.isArray(j.sources) ? j.sources : null };
    // P120：抄来的那批给一颗"整批撤"的按钮。抄错片时，一个个点是最没意义的工作。
    const copyKeys = Object.keys(by).filter((k) => k.indexOf('copy:') === 0);
    const undoBtns = copyKeys.map((k) => {
      const fj = k.slice(5);
      return `<button class="btn sm ghost" style="font-size:12px;padding:1px 6px;margin-left:6px"
                title="撤掉从 ${esc(fj)} 抄来的 ${by[k]} 个；手点的一个不动"
                onclick="LanesUI.undoNosplitFrom('${esc(jid)}','${esc(fj)}',this)">撤抄来的</button>`;
    }).join('');
    el.innerHTML = `· <span style="color:var(--fg3)">已不收 ${words.length} 个（${esc(bits.join(' · '))}）</span>${undoBtns}`;
    // P121：来源改成一张能多选的表。以前只有一句"手点 1 · 抄自 x 2"，
    // 想撤两批就得点两次、每次重新数剩几个；来源有词有数有时间，就该摆成表。
    renderNosplitSources(jid, j.sources, j.at_file, words.length);
  } catch (e) { /* 名单读不到就不显示来源，别把整块打成错误 */ }
}

// 来源表：一行一个来源（勾选），底下一次撤选中的。手点的那批也在表里——
// 但不默认勾上：它是最该被保护的一批（人一个一个点出来的），默认勾上等于给误触铺路。
function renderNosplitSources(jid, sources, atFile, total) {
  const box = $('nosplitSrcBox');
  if (!box) return;
  const list = Array.isArray(sources) ? sources : [];
  if (!list.length) { box.innerHTML = ''; return; }
  const kindCn = (k) => (k === 'hand' ? '手点' : (k === 'copy' ? '抄来的' : '来源不明'));
  const rows = list.map((s, k) => {
    const last = k === list.length - 1;
    const name = s.kind === 'copy' ? ('抄自 ' + (s.from_job || '?')) : kindCn(s.kind);
    const words = Array.isArray(s.words) ? s.words : [];
    return `<tr${last ? ' style="border-bottom:none"' : ''}>
      <td style="padding:3px 6px 3px 0;border-bottom:1px solid var(--line)">
        <input type="checkbox" data-nsrc="${esc(s.src)}"${s.kind === 'hand' ? '' : ' checked'}
               style="vertical-align:-2px"></td>
      <td style="padding:3px 8px 3px 0;border-bottom:1px solid var(--line)">${esc(name)}</td>
      <td style="padding:3px 8px 3px 0;border-bottom:1px solid var(--line);color:var(--accent)">${Number(s.n) || 0} 个</td>
      <td style="padding:3px 8px 3px 0;border-bottom:1px solid var(--line);color:var(--fg3)">${esc(words.join('、'))}</td>
    </tr>`; }).join('');
  box.innerHTML = `<details${list.length > 1 ? ' open' : ''} style="margin:2px 0 0 64px">
    <summary style="cursor:pointer;font-size:12px">来源表：${list.length} 个来源 · 共 ${Number(total) || 0} 个词
      <span style="color:var(--fg3)"> · 撤的时候按来源整批撤，一次可以选好几个</span></summary>
    <div style="margin-top:6px;display:flex;gap:8px;align-items:flex-start;flex-wrap:wrap">
      <table style="border-collapse:collapse;font-size:12px">
        <tr class="cb-head"><td style="padding:2px 6px 2px 0">选</td><td style="padding:2px 8px 2px 0">来源</td>
          <td style="padding:2px 8px 2px 0">词数</td><td style="padding:2px 8px 2px 0">是哪些词</td></tr>
        ${rows}
      </table>
      <div style="display:flex;flex-direction:column;gap:4px">
        <button class="btn sm ghost" type="button" onclick="LanesUI.undoNosplitSrc('${esc(jid)}', this, true)">撤选中的（先看）</button>
        <span style="font-size:12px;color:var(--fg3)">${esc(atFile ? ('这份名单最后一次写盘：' + atFile) : '这份名单没记时间（旧文件）')}</span>
        <span id="nosplitSrcMsg" style="font-size:12px;color:var(--fg3);max-width:320px"></span>
      </div>
    </div>
  </details>`;
}

// P117：补词"不收"。
// 自动补进来的词猜得对不对没人能预先保证；补错时以前只能改源码删，那就等于
// 每一片都得人守着。这里点一下就把它写进这一片的 nosplit_block.json，
// 下次渲染场景补词时跳过。**不重渲**——已经渲过的帧不会自己重画，
// 所以回话里必须写清"下次渲染生效"，否则人会以为按了没反应。
async function dropNosplit(jid, word, el) {
  const btn = el || null;
  if (btn) { btn.disabled = true; }
  try {
    const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/nosplit-block`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ word: String(word || ''), drop: true }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j || j.ok !== true) throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
    if (btn) {
      btn.disabled = true;
      btn.textContent = '✓ 已不收';
      btn.style.color = 'var(--fg3)';
      btn.style.borderStyle = 'dashed';
      btn.title = `这一片不收「${word}」：下次渲这一片时生效`;
    }
    // P118：名单改了但帧还是旧的——这时候不给一句"要不要现在补一遍"，
    // 人只会以为点了没反应（页面上看不出任何变化：帧没动、账没动）。
    // 补算是贵活，所以只给按钮，不替人自动跑。
    if (!j || j.changed !== false) {
      nosplitOfferRerender(jid, `「${word}」已不收`);
    }
  } catch (e) {
    if (btn) { btn.disabled = false; }
    const box = $('nosplitBox');
    if (box) {
      const tip = document.createElement('span');
      tip.style.color = 'var(--bad)';
      tip.textContent = ' 写不进名单：' + String((e && e.message) || e);
      box.appendChild(tip);
    }
  }
}

// P118：名单改动之后，"现在补算"这件事要摆在人眼前。
// 只给按钮不给自动跑：整段补算要重渲几百帧，没人按下去就不该替人花这笔时间。
function nosplitOfferRerender(jid, head) {
  const tail = $('nosplitTail');
  if (!tail) return;
  tail.innerHTML = '';
  const tip = document.createElement('span');
  tip.style.cssText = 'color:var(--warn);margin-left:8px';
  tip.textContent = `${head}，但帧还是旧的：`;
  const b = document.createElement('button');
  b.className = 'ghost nosplit-rr';
  b.type = 'button';
  b.style.cssText = 'font-size:12px;padding:1px 6px;margin-left:4px';
  b.textContent = '顺手补算整段';
  b.title = '从第 1 帧起重渲这一整段。补词会落到哪几镜看不出来，整段最稳，也比只补一镜贵';
  b.addEventListener('click', () => nosplitRerender(jid, b));
  tail.appendChild(tip);
  tail.appendChild(b);
}

// 整段补算 = POST shot:0（和每镜表上那颗按钮走同一个入口，不另开一条路）。
// 回话写在自己这一行里，不借 probeAliveAt 那一格——那格是"帧探活"的句子，
// 被补算的进度盖掉之后，人就不知道那几帧到底还能不能点开。
async function nosplitRerender(jid, btn) {
  if (!jid) return;
  if (btn) { btn.disabled = true; btn.textContent = '提交中…'; }
  try {
    const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/render`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ shot: 0 }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j || j.error) {
      throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
    }
    if (btn) {
      btn.textContent = `✓ 已提交：从第 ${j.start} 帧起在补算`;
      btn.title = '跑完会自动刷新这一屏';
    }
    watchRerender(jid, 0);
  } catch (e) {
    if (btn) { btn.disabled = false; btn.textContent = '顺手补算整段'; }
    const tail = $('nosplitTail');
    if (tail) {
      const t = document.createElement('span');
      t.style.cssText = 'color:var(--bad);margin-left:6px';
      t.textContent = ' 没起来：' + String((e && e.message) || e);
      tail.appendChild(t);
    }
  }
}

// P118：从别的片抄名单。输入框用页内的，不弹原生 prompt——
// 原生 prompt 在渲染器里会把整页卡死（这个坑 P95 就踩过一次）。
// P119：`force` 为假时先给一份预览（dry，不写盘），页面上挂一颗「确实抄」，
// 点了才带 force 再进来一次。写操作不能"点了才知道结果"。
// P120：改某一镜"念什么"。存/自动两条路分开——留空是"这一镜不念"，
// "自动"才是删掉覆盖回到自动抽句；把两者混成一个按钮，人就说不清自己要哪个。
async function saveVoiceText(jid, i, btn, restore) {
  const inp = $('vt' + i);
  const out = $('vtMsg');
  const say = (txt, color) => {
    if (!out) return;
    out.textContent = ' ' + txt;
    out.style.color = color || 'var(--fg3)';
  };
  if (!jid) { say('缺任务号', 'var(--warn)'); return; }
  const payload = restore ? { shot: i, restore: true } : { shot: i, text: (inp ? inp.value : '') };
  const b0 = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '…'; }
  try {
    const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/voice-text`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j || j.ok !== true) {
      throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
    }
    say(`镜${i + 1}：${j.note || '已存'}（这一片共 ${j.n || 0} 镜改过）`, 'var(--ok)');
    // 抬头那个「改过 N 镜」也得跟着变，否则行里写着改过、抬头还写 2 镜
    const cnt = $('vtCnt');
    if (cnt) cnt.textContent = (Number(j.n) || 0) ? ('改过 ' + (Number(j.n) || 0) + ' 镜') : '';
    // 存完立刻把那一行的三态改掉。不刷新整屏（刷新会把滚动位置、展开状态全丢掉），
    // 但状态必须变——否则"存了却还写着自动"，人会以为没生效又点一次。
    const st = $('vts' + i);
    if (st) {
      const act = j.act || (restore ? 'restore' : 'set');
      st.textContent = act === 'restore' ? '自动' : (act === 'clear' ? '不念' : '改过');
      st.style.color = act === 'set' ? 'var(--accent)' : 'var(--fg3)';
    }
  } catch (e) {
    say(String(e.message || e), 'var(--bad)');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = b0; }
  }
}

// P121：按镜看「只展开出问题的」。一镜一块的折叠解决的是"页面太长"，
// 但 20 镜的片子里，出问题的往往只有两三块，其余十几块折着也是噪音——
// 点开一块、看了、发现没问题、再点下一块，这个过程比滚屏还慢。
// 注意：这里不隐藏任何块，只改 open。隐藏的话"哪几块是好的"也一起看不到了。
function ctBlocks(btn) {
  const host = (btn && btn.closest ? btn.closest('#ctFold') : null) || document.getElementById('ctFold');
  if (!host) return [];
  return Array.prototype.slice.call(host.querySelectorAll('details[data-cti]'));
}

function ctOnlyBad(btn) {
  const blocks = ctBlocks(btn);
  if (!blocks.length) return;
  let bad = 0;
  blocks.forEach((el) => {
    const isBad = el.dataset.ctbad === '1';
    el.open = isBad;
    if (isBad) bad += 1;
  });
  const msg = document.getElementById('ctOnlyMsg');
  if (msg) {
    msg.textContent = bad
      ? `只展开 ${bad} 块出问题的（共 ${blocks.length} 块）`
      : `这 ${blocks.length} 块都没问题——没有可展开的，缺帧与跟上镜一样时会自动标出来`;
    msg.style.color = bad ? 'var(--warn)' : 'var(--fg3)';
  }
}

function ctExpandAll(btn, open) {
  const blocks = ctBlocks(btn);
  blocks.forEach((el) => { el.open = !!open; });
  const msg = document.getElementById('ctOnlyMsg');
  if (msg) { msg.textContent = open ? `全展开 ${blocks.length} 块` : `全折起（${blocks.length} 块）`; msg.style.color = 'var(--fg3)'; }
}

// P121：念法表跨片搬。模板只搬"这些字怎么念"，不搬音色与语速——同一系列里
// 常换音色、不换念法，两件事捆一起，换个音色就得重抄一遍念法。
// 套用做成两步（预览 → 确实套上）：整表搬家一按就冲掉整片念法，而这里没有撤销键。
function vtTplSay(txt, color) {
  const el = $('vtTplMsg');
  if (!el) return;
  el.textContent = ' ' + txt;
  el.style.color = color || 'var(--fg3)';
}

async function loadVoiceTpl(jid) {
  const sel = $('vtTplPick');
  if (!jid || !sel) return;
  try {
    const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/voice-tpl`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ list: true }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j || j.error) throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
    const items = Array.isArray(j.items) ? j.items : [];
    sel.innerHTML = '<option value="">套模板…</option>' + items.map((it) =>
      `<option value="${esc(it.id)}">${esc(it.name)}（${Number(it.n) || 0} 条`
      + `${it.off ? ` · ${Number(it.off)} 条不念` : ''}）</option>`).join('');
    if (!items.length) vtTplSay('模板库还是空的：先起个名存一个', 'var(--fg3)');
    else vtTplSay(`${items.length} 个模板可选`, 'var(--fg3)');
  } catch (e) {
    vtTplSay('读模板失败：' + String((e && e.message) || e), 'var(--bad)');
  }
}

async function saveVoiceTpl(jid, btn) {
  const inp = $('vtTplName');
  const name = String((inp && inp.value) || '').trim();
  if (!jid) { vtTplSay('缺任务号', 'var(--warn)'); return; }
  if (!name) { vtTplSay('先起个名字（这一片存的是整张表）', 'var(--warn)'); return; }
  const b0 = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '…'; }
  try {
    const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/voice-tpl`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ save: name }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j || j.error) throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
    vtTplSay(j.note || '存好了', 'var(--ok)');
    if (inp) inp.value = '';
    await loadVoiceTpl(jid);
  } catch (e) {
    vtTplSay('没存上：' + String((e && e.message) || e), 'var(--bad)');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = b0; }
  }
}

async function applyVoiceTpl(jid, btn, dry) {
  const sel = $('vtTplPick');
  const tid = sel ? String(sel.value || '') : '';
  if (!jid) { vtTplSay('缺任务号', 'var(--warn)'); return; }
  if (!tid) { vtTplSay('先在左边选一个模板', 'var(--warn)'); return; }
  const b0 = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '…'; }
  try {
    const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/voice-tpl`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ apply: tid, dry: !!dry }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j || j.error) throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
    if (dry) {
      vtTplSay(j.note || '预览', 'var(--fg3)');
      if (btn) {
        btn.disabled = false;
        btn.textContent = '确实套上';
        btn.dataset.vtSure = '1';
      }
      return;
    }
    vtTplSay(j.note || '套上了', 'var(--ok)');
    // 就地写回每一行的值和三态：整屏刷新会把展开状态和滚动位置丢掉，
    // 而人正在看的恰恰是"哪几镜被套了"。
    const texts = j.texts || {};
    Object.keys(texts).forEach((k) => {
      const i = Number(k);
      const inp = $('vt' + i);
      if (!inp) return;
      const v = String(texts[k] == null ? '' : texts[k]);
      inp.value = v;
      const st = $('vts' + i);
      if (st) {
        st.textContent = v.trim() ? '改过' : '不念';
        st.style.color = v.trim() ? 'var(--accent)' : 'var(--fg3)';
      }
    });
    const n = Object.keys(texts).length;
    const cnt = $('vtCnt');
    if (cnt) cnt.textContent = n ? ('改过 ' + n + ' 镜') : '';
  } catch (e) {
    vtTplSay('没套上：' + String((e && e.message) || e), 'var(--bad)');
  } finally {
    if (btn) {
      btn.disabled = false;
      if (!dry) { btn.textContent = b0; btn.dataset.vtSure = ''; }
    }
  }
}

// P120：撤掉"抄自某一片"的那一整批。名单是这一片"下次怎么渲"的唯一依据，
// 撤错了没有撤销键，所以先预览（撤几个、剩几个、哪几个），再点第二下才真撤。
async function undoNosplitFrom(jid, fj, btn, force) {
  const out = $('nosplitCopyTail');
  const say = (txt, color) => {
    if (!out) return;
    out.textContent = ' ' + txt;
    out.style.color = color || 'var(--fg3)';
  };
  if (btn) btn.disabled = true;
  try {
    const body = force ? { undo_from: fj } : { undo_from: fj, dry: true };
    const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/nosplit-block`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j || j.ok !== true) {
      throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
    }
    if (j.dry) {
      const pv = j.preview || {};
      if (!Number(pv.hit_n)) {
        say(`从 ${fj} 抄来的词已经都不在名单里了，不用撤`, 'var(--ok)');
        return;
      }
      if (out) {
        const hit = pv.hit || [];
        out.innerHTML = ` 从 ${esc(String(fj))} 抄来 ${Number(pv.hit_n)} 个（${esc(hit.slice(0, 6).join('、'))}${hit.length > 6 ? '…' : ''}）`
          + ` · 撤完剩 ${Number(pv.after_n)} 个`
          + `<button class="ghost" type="button" style="font-size:12px;padding:1px 6px;margin-left:6px"
               title="${esc(String(hit.join('、')))}">确实撤</button>`
          + '<span style="color:var(--fg3)">　这次没写盘</span>';
        out.style.color = 'var(--fg3)';
        const okBtn = out.querySelector('button');
        if (okBtn) okBtn.addEventListener('click', () => undoNosplitFrom(jid, fj, okBtn, true));
      }
      return;
    }
    say(j.note || `撤了 ${(j.removed || []).length} 个`, 'var(--ok)');
    // 名单变了，来源那句要跟着重读：还挂着"抄自 x 3"就是没撤干净
    loadNosplit(jid);
  } catch (e) {
    say(String(e.message || e), 'var(--bad)');
  } finally {
    if (btn) btn.disabled = false;
  }
}

// P121：按来源表一次撤多批。和 undoNosplitFrom 一样先看后做，但可以一次选好几批。
// 没选任何来源时什么都不做（不是"全撤"）——全撤太容易误触，要全撤就逐个勾上。
async function undoNosplitSrc(jid, btn, dry) {
  const box = $('nosplitSrcBox');
  const msg = $('nosplitSrcMsg');
  const say = (txt, color) => {
    if (!msg) return;
    msg.textContent = ' ' + txt;
    msg.style.color = color || 'var(--fg3)';
  };
  if (!jid) { say('缺任务号', 'var(--warn)'); return; }
  const picked = box
    ? Array.prototype.slice.call(box.querySelectorAll('input[data-nsrc]'))
      .filter((x) => x.checked).map((x) => x.getAttribute('data-nsrc'))
    : [];
  if (!picked.length) { say('先勾上面表里的来源（一个都没勾就什么都不做）', 'var(--warn)'); return; }
  const b0 = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '…'; }
  try {
    const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/nosplit-block`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ undo_src: picked, dry: !!dry }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j || j.ok !== true) {
      throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
    }
    if (dry) {
      const pv = j.preview || {};
      if (!Number(pv.hit_n)) {
        say(j.note || '这几批已经不在名单里了，不用撤', 'var(--ok)');
        return;
      }
      if (msg) {
        msg.innerHTML = ` 撤 ${Number(pv.hit_n)} 个（${esc((pv.hit || []).slice(0, 8).join('、'))}`
          + `${(pv.hit || []).length > 8 ? '…' : ''}） · 撤完剩 ${Number(pv.after_n)} 个`
          + `<button class="ghost" type="button" style="font-size:12px;padding:1px 6px;margin-left:6px">确实撤</button>`
          + '<span style="color:var(--fg3)">　这次没写盘</span>';
        msg.style.color = 'var(--fg3)';
        const okBtn = msg.querySelector('button');
        if (okBtn) okBtn.addEventListener('click', () => undoNosplitSrc(jid, okBtn, false));
      }
      return;
    }
    say(j.note || `撤了 ${(j.removed || []).length} 个`, 'var(--ok)');
    // 名单变了：来源表与那句"已不收 N 个"都要重读，否则表里还挂着刚撤掉的那批。
    loadNosplit(jid);
    nosplitOfferRerender(jid, '名单变了');
  } catch (e) {
    say(String(e.message || e), 'var(--bad)');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = b0; }
  }
}

async function copyNosplit(jid, btn, force) {
  const inp = $('nosplitFrom');
  const from = String((inp && inp.value) || '').trim();
  const out = $('nosplitCopyTail');
  const say = (txt, color) => {
    if (!out) return;
    out.textContent = ' ' + txt;
    out.style.color = color || 'var(--fg3)';
  };
  if (!from) { say('先填那一版的任务号', 'var(--warn)'); if (inp) inp.focus(); return; }
  const b0 = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = force ? '抄…' : '看看…'; }
  try {
    const body = force ? { from_job: from } : { from_job: from, dry: true };
    const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/nosplit-block`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j || j.ok !== true) {
      throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
    }
    if (btn) { btn.textContent = b0; btn.disabled = false; }
    if (j.dry) {
      const pv = j.preview || {};
      if (Number(pv.add_n) === 0) {
        say(`它那 ${Number(pv.other_n) || 0} 个词本片都已经不收了，不用抄`, 'var(--ok)');
        return;
      }
      // 会超 60 时先说清楚，但不在这儿拦——拦在写接口那里，那里才是唯一判据。
      if (out) {
        out.innerHTML = ` 它一共 ${Number(pv.other_n) || 0} 个 · 本片已有 ${Number(pv.have_n) || 0} 个 · `
          + `抄过来加 ${Number(pv.add_n) || 0} 个（成 ${Number(pv.after_n) || 0} 个${
            pv.over ? '，<span style="color:var(--bad)">超 60 上限，写不进去</span>' : ''}）`
          + `<button class="ghost" type="button" style="font-size:12px;padding:1px 6px;margin-left:6px"
               title="${esc(String((pv.add || []).join('、')))}">确实抄</button>`
          + '<span style="color:var(--fg3)">　这次没写盘</span>';
        out.style.color = 'var(--fg3)';
        const okBtn = out.querySelector('button');
        if (okBtn) okBtn.addEventListener('click', () => copyNosplit(jid, okBtn, true));
      }
      return;
    }
    if (!Number(j.merged)) {
      say(String(j.note || '一个不缺，没改动'), 'var(--ok)');
      return;
    }
    // 新并进来的词要当场出现在那一行里，否则人得刷新才敢相信抄成功了。
    const chips = $('nosplitChips');
    const had = new Set(Array.from(document.querySelectorAll('.nosplit-drop'))
      .map((x) => String(x.dataset.word || '')));
    if (chips) {
      (j.words || []).forEach((w) => {
        if (had.has(String(w))) return;
        const c = document.createElement('button');
        c.className = 'ghost nosplit-drop';
        c.type = 'button';
        c.dataset.word = String(w);
        c.style.cssText = 'font-size:12px;padding:1px 6px;margin:0 4px 2px 0';
        c.title = `这一片不收「${w}」这个词：下次渲这一片时生效，已经渲过的帧不会自己重画`;
        c.textContent = '✕ ' + w;
        c.addEventListener('click', () => dropNosplit(jid, w, c));
        chips.appendChild(c);
      });
    }
    const cnt = $('nosplitBlockedN');
    if (cnt) {
      // 抄完的来源就变了，一并重读一次：那句"已不收 N 个（手点 3 · 抄自 x 1）"要跟上。
      loadNosplit(jid);
    }
    say(`并进 ${Number(j.merged)} 个（它一共 ${Number(j.merged) + Number(j.skipped || 0)} 个），`
        + `本片现在 ${Number(j.n)} 个`, 'var(--ok)');
    nosplitOfferRerender(jid, '名单变了');
  } catch (e) {
    if (btn) { btn.textContent = b0; btn.disabled = false; }
    say('抄不进来：' + String((e && e.message) || e), 'var(--bad)');
  }
}

// P116：这一片自己的警告时间线。
// 全局那条账（P115 的脚本）回答的是"整个盘上有没有脏"；可站在这条片子面前，
// 人想知道的是"我这片干净吗、上几次脏过没有、什么时候转干净的"——那是另一句话。
// P117：加了两个东西。① 每行行尾写"和上一条比"（+2 → 0 这种），单看一个数
// 分不出"一直在 0"和"刚从 3 掉到 0"；② 每条都能点开看当次 problems/warnings
// 原文——账里本来就存着，只显示条数等于让人拿不到证据。
async function loadWarnHist(jid) {
  const box = $('codevWarnHist');
  if (!box) return;
  try {
    const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/warn-history`);
    const j = await r.json();
    if (!r.ok || !j) throw new Error(String((j && j.error) || ('HTTP ' + r.status)));
    const rows = Array.isArray(j.rows) ? j.rows : [];
    // P118：这几行到底从哪来的、全盘账有多大，先存下来——抬头要照实说。
    S.warnRows = S.warnRows || {};
    S.warnRows[jid] = rows;
    S.warnMeta = S.warnMeta || {};
    S.warnMeta[jid] = {
      from: String(j.from || 'none'), dir: String(j.dir || ''),
      ledger_n: Number(j.ledger_n || 0), dirs_n: Number(j.ledger_dirs_n || 0),
      ledger_at: String(j.ledger_at || ''),
    };
    if (!rows.length) {
      box.innerHTML = `<div class="qc-h">🕒 警告时间线</div>
        <div class="meta-row">这片还没在账上留过出片记录：第一次跑完会自动记一条，不用手动跑脚本。</div>`;
      return;
    }
    paintWarnHist(jid, false);
  } catch (e) {
    box.innerHTML = `<div class="qc-h">🕒 警告时间线</div>
      <div class="meta-row" style="color:var(--bad)">读不到：${esc(String((e && e.message) || e))}</div>`;
  }
}

// P118：时间线原来压到最近 8 条就收了，抬头只写一句"下面只列最近 8 次"——
// 更早的那些其实一直在盘上那条全局账里躺着，页面没有入口，等于看不见。
// 接口本来就一次把这一片的全部行都取回来了，所以"展开更早的 N 次"不用再请求。
// 同时照实交代来源：账里有这一片就说"从全局账里按目录切的"；账里没有就说
// "这是现读它的出片账"——不能把现读的说成账里早就有。
function paintWarnHist(jid, all) {
  const box = $('codevWarnHist');
  const rows = (S.warnRows || {})[jid] || [];
  if (!box || !rows.length) return;
  const meta = (S.warnMeta || {})[jid] || {};
  const tot = (x) => Number(x.problems_n || 0) + Number(x.warnings_n || 0);
  const dirtyN = rows.filter((x) => tot(x) > 0).length;
  // P119：只看脏的。一条跑了三十遍的片子，时间线里大多数行都是"问题 0 · 提醒 0"，
  // 想找"哪几次真出过事"得一行一行往下扫。这个开关不是过滤器做减法，
  // 而是换一本账（B）：脏行自己排队、自己比差值——跟干净行比差值没有意义。
  const onlyDirty = !!(S.warnDirty || {})[jid];
  const B = onlyDirty ? rows.filter((x) => tot(x) > 0) : rows;
  // 最后一次"从脏转干净"：找最后一条 i，i-1 脏、i 干净。找不到就是"从来没脏过"
  // 或者"现在还是脏的"——两种都说清楚，别让人自己从列表里数。
  let cleanAt = null;
  for (let i = rows.length - 1; i >= 1; i -= 1) {
    if (tot(rows[i]) === 0 && tot(rows[i - 1]) > 0) { cleanAt = rows[i].at; break; }
  }
  const tail = all ? B : B.slice(-8);
  const baseIdx = B.length - tail.length;
  const olderN = all ? 0 : baseIdx;
  if (!B.length) {
    box.innerHTML = `<div class="qc-h">🕒 警告时间线
        <span class="hint">${rows.length} 次全部干净</span></div>
      <div class="meta-row" style="color:var(--fg3)">只看脏的：一片干净的片子在这里是空的，不是没读到。</div>`;
    return;
  }
  // 单行的渲染抽成 warnRow：展开以后要在"更早的"和"最近 8 次"之间插一行分界，
  // 用 forEach + 插入比在 map 里做手脚清楚（也不容易两次渲染走岔）。
  const warnRow = (x, k) => {
    const n = tot(x);
    const idx = baseIdx + k;
    const prev = idx > 0 ? tot(B[idx - 1]) : null;
    const d = (prev == null) ? '—' : (n - prev === 0 ? '持平' : ((n - prev > 0 ? '+' : '') + (n - prev)));
    const dColor = (prev == null || n - prev === 0) ? 'var(--fg3)'
      : (n - prev > 0 ? 'var(--bad)' : 'var(--ok)');
    const c = n ? 'var(--bad)' : 'var(--ok)';
    const loud = (x.loud_lufs == null || x.loud_lufs === '') ? '—'
      : Number(x.loud_lufs).toFixed(2) + ' LUFS';
    const probs = Array.isArray(x.problems) ? x.problems : [];
    const warns = Array.isArray(x.warnings) ? x.warnings : [];
    const more = (Number(x.problems_n || 0) > probs.length || Number(x.warnings_n || 0) > warns.length)
      ? '<div style="color:var(--fg3)">（原文只留前 5 条）</div>' : '';
    const detail = (probs.length || warns.length)
      ? `<div style="padding:2px 0 4px 148px">
          ${probs.map((t) => `<div style="color:var(--bad)">✗ ${esc(String(t))}</div>`).join('')}
          ${warns.map((t) => `<div style="color:var(--warn)">△ ${esc(String(t))}</div>`).join('')}
          ${more}</div>`
      : '<div style="padding:2px 0 4px 148px;color:var(--fg3)">这一趟没留问题也没留提醒。</div>';
    // 往回翻出来的那几条压一层淡底：不然"展开后第 1 行"和"最新那行"长得一样，
    // 人会以为顺序反了。0.018 的透明度在这套深色底上等于没有（真机截图看不出），
    // 所以压到 0.045，另外在分界处插一行文字——颜色靠不住，字最靠得住。
    const oldBg = (all && k < B.length - 8) ? 'background:rgba(255,255,255,0.045);' : '';
    return `<details class="wh-row" style="border-bottom:1px dashed var(--line);${oldBg}">
      <summary style="display:flex;gap:12px;align-items:baseline;padding:4px 0;cursor:pointer">
        <span style="color:var(--fg3);min-width:136px">${esc(String(x.at || '—'))}</span>
        <span style="color:${c};min-width:104px">问题 ${Number(x.problems_n || 0)} · 提醒 ${Number(x.warnings_n || 0)}</span>
        <span style="color:${dColor};min-width:56px">${esc(String(d))}</span>
        <span style="color:var(--fg3)">画面 ${esc(String(x.hud_verdict || '—'))} · 尺子 ${esc(String(x.hud_ruler || '—'))} · 音量 ${esc(loud)}</span>
      </summary>${detail}</details>`;
  };
  // 展开以后在"更早的"和"最近 8 次"之间插一句分界：几条淡底 + 8 条正常底，
  // 单靠底纹分不清哪边是新的，一句"以上是更早的 N 次"最省事。
  const sepAt = (all && B.length > 8) ? B.length - 8 : -1;
  const parts = [];
  tail.forEach((x, k) => {
    if (k === sepAt) {
      parts.push(`<div style="color:var(--fg3);padding:4px 0 4px 4px;border-top:1px dashed var(--line);margin-top:3px">以上是更早的 ${sepAt} 次 · 以下是最近 8 次</div>`);
    }
    parts.push(warnRow(x, k));
  });
  const line = parts.join('');
  const fromTxt = meta.from === 'ledger'
    ? `这 ${rows.length} 次是从盘上那条全局账（_warn_history.json）里按这一片的目录切出来的`
    : (meta.from === 'report'
      ? '全局账里还没有这一片：这一条是现读它的出片账，跑完下一次收尾才会记进账'
      : `这一片在账里没有记录，目录是「${String(meta.dir || '—')}」`);
  const scaleTxt = meta.ledger_n
    ? ` · 全局账 ${meta.ledger_n} 条 / ${meta.dirs_n} 个目录` : '';
  const moreBtn = olderN
    ? `<button class="ghost" type="button" style="font-size:12px;padding:1px 6px;margin-left:8px"
         title="更早的那些一直在账里，展开不再请求接口"
         onclick="LanesUI.moreWarnHist('${esc(String(jid))}')">展开更早的 ${olderN} 次</button>`
    : (all && B.length > 8 ? '<span style="color:var(--fg3)"> · 已展开全部</span>' : '');
  // P119：开关本身要能看出"现在在哪一档"。只在有脏行时才给——一片从来没错过的片子，
  // 摆一个点了没反应的按钮比不摆更让人困惑。
  const dirtyBtn = dirtyN
    ? `<button class="ghost" type="button" style="font-size:12px;padding:1px 6px;margin-left:8px"
         title="${onlyDirty ? '回到全部 ' + rows.length + ' 次' : '只列留过警的 ' + dirtyN + ' 次'}"
         onclick="LanesUI.toggleWarnDirty('${esc(String(jid))}')">${
           onlyDirty ? `只看脏的 ✓（看全部 ${rows.length} 次）` : `只看脏的（${dirtyN} 次）`}</button>`
    : '';
  box.innerHTML = `<div class="qc-h">🕒 警告时间线
      <span class="hint">这片刻过 ${rows.length} 次，其中 ${dirtyN} 次留过警${
        onlyDirty ? `（只看脏的：${B.length} 条）` : ''}${
        olderN ? `（下面只列最近 ${tail.length} 次）` : ''}${
        cleanAt ? ` · 最后一次从脏转干净：${esc(String(cleanAt))}` : ''}</span>
    </div>
    <div class="meta-row" style="color:var(--fg3)">${esc(fromTxt)}${esc(scaleTxt)}${moreBtn}${dirtyBtn}</div>
    ${line}`;
}

// P119：「只看脏的」开关。切到脏账时顺手展开全部——脏行本来就不多，
// 再折叠一次等于让人多点一下才看得到自己想看的东西。
function toggleWarnDirty(jid) {
  S.warnDirty = S.warnDirty || {};
  S.warnDirty[jid] = !S.warnDirty[jid];
  paintWarnHist(jid, !!S.warnDirty[jid]);
}

function moreWarnHist(jid) {
  paintWarnHist(jid, true);
}

// P104：帧图探活；P105 改成探三帧；P106 改成探"比点清单里那几张"。
// 只探第 0 帧的毛病：第 0 帧单独丢了（改名、被清理一半），其他帧都在，
// 也照样整页退成纯文本——把能点的证据藏了。所以过半能取到就算通。
// P106：固定探首/中/末仍不贴人——页面上真正被点的是比点那几帧。
// 有比点清单就探那几个帧号（最多 4 个，多了按首/中/次末/末取），
// 没有才退回首/中/末。这样"你点得开的那几张"和"被检查过的那几张"是同一批。
// 坑（第 36 轮真机踩的）：本服务**不支持 HEAD**，返回 501，一探就"失败"，
// 于是把所有好链接都退成了纯文本。改成 GET 带 Range，只取一个字节；
// 服务不认 Range 也就是多下一帧（200 KB），比留一堆死链便宜。
// P107：探活那一行的一句话（上次探于 …）。没有做过就照实说"这一屏还没探过"，
// 不能空着——空着一句没写，人会把"没探"读成"都正常"。
function aliveAtText(jid) {
  // P108：本屏刚探过就用本屏的（最即时），否则用服务端落盘的那一份——
  // 刷新、换浏览器、重启服务之后还是同一句话，而不是"这一屏还没探过"。
  const local = (S.aliveAt || {})[jid];
  const srv = (S.aliveSrv || {})[jid] || {};
  // P109：服务端有就优先它——时刻、点数、来源出自同一份账，不会"时间取本屏、点数取旧账"。
  const t = String(srv.at || local || '');
  if (!t) return '还没探过：点「再探一次」验一下这几帧还开不开。';
  const dn = Number((S.frameDeadN || {})[jid] || 0);
  // P109：探了几点、通几点、谁探的。只写"都开得开"分不出"人手点了一遍"和"进详情就自动跑了一遍"。
  const picks = Array.isArray(srv.picks) ? srv.picks.length : 0;
  const hitsRaw = (srv.hits === null || srv.hits === undefined) ? null : Number(srv.hits);
  const byTxt = ({ ui: '人手点的「再探一次」', auto: '进详情时自动探的',
                   api: '脚本探的' })[String(srv.by || '')] || '';
  const cnt = picks
    ? `${picks} 个点里 ${(hitsRaw === null ? Math.max(0, picks - dn) : hitsRaw)} 个开得开`
    : (dn ? `${dn} 个点打不开` : '都开得开');
  // P110：逐点耗时。只写通不通，慢盘和坏链看起来一样：帧都在、每张要等 800 毫秒，
  // 页面照样写"都开得开"，可人点开一张图要转半天。这里给最慢一点与总耗时。
  let slowTxt = '';
  const msRows = Array.isArray(srv.ms) ? srv.ms.filter((m) => m && Number(m.ms) >= 0) : [];
  if (msRows.length) {
    const worst = msRows.reduce((a, b) => (Number(b.ms) > Number(a.ms) ? b : a), msRows[0]);
    const totalMs = msRows.reduce((a, b) => a + Number(b.ms || 0), 0);
    slowTxt = `，${msRows.length} 点共 ${(totalMs / 1000).toFixed(1)} 秒、最慢一点 ${Math.round(Number(worst.ms))} 毫秒（第 ${Number(worst.idx)} 帧）`;
    // P110：判"慢盘"要扣掉第一个点。第一个点要吃建连的开销（真机第一次 413 毫秒、
    // 紧接着手点同一批点只要 9 毫秒），拿它当慢盘证据就是冤枉——慢盘的特征是
    // "每个点都慢"，不是"第一个点慢"。
    const rest = msRows.slice(1);
    const restWorst = rest.length
      ? rest.reduce((a, b) => (Number(b.ms) > Number(a.ms) ? b : a), rest[0])
      : null;
    if (restWorst && Number(restWorst.ms) >= 300) slowTxt += '，帧目录可能在慢盘上';
  }
  // P111：最近几次的耗时。单看当次说不出"是不是最近才变慢"，三次摆一行就看得出来了：
  // 12 → 90 → 380 是盘在恶化，400 → 9 是首点建连。最多说最近三条，多了反而看不清。
  let histTxt = '';
  const hist = Array.isArray(srv.hist) ? srv.hist.filter((h) => h && Number(h.n)) : [];
  if (hist.length > 1) {
    const tail = hist.slice(-3).map((h) => {
      const w = h.worst_ms == null ? '—' : Math.round(Number(h.worst_ms));
      return w + ' 毫秒';
    });
    histTxt = `；最近 ${tail.length} 次最慢一点：${tail.join(' → ')}`;
    const nums = hist.slice(-3).map((h) => Number(h.worst_ms || 0));
    if (nums.length >= 3 && nums[2] >= 300 && nums[0] > 0 && nums[2] > nums[0] * 2) {
      histTxt += '（一路在变慢，值得看一眼帧目录）';
    }
  }
  return '上次探于 ' + t + '（' + (byTxt ? byTxt + '，' : '') + cnt + slowTxt + '）' + histTxt;
}

// P111：「再对一次账」。对账是生成报告那一刻算的静态结论，归档账后来补齐了它不会自己变。
// 这条只重算、不写产物：把每轮那句「对账：…」按服务端新结论就地换掉，并报一句总数。
async function recheckGaps(jid) {
  const msg = document.querySelector('.gap-recheck-msg');
  if (msg) { msg.textContent = '重算中…'; msg.style.color = 'var(--fg3)'; }
  try {
    const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/recheck`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}',
    });
    const j = await r.json();
    if (!r.ok || !j || j.ok !== true) {
      if (msg) { msg.textContent = '对账失败：' + String((j && j.error) || ('HTTP ' + r.status)); msg.style.color = 'var(--bad)'; }
      return;
    }
    let changed = 0;
    for (const one of (j.rounds || [])) {
      const el = document.querySelector('.gap-exit-check[data-gap-round="' + Number(one.round) + '"]');
      if (!el || !one.exit_check) continue;
      const next = '对账：' + String(one.exit_check);
      if (el.textContent.trim() !== next) changed += 1;
      el.textContent = next;
      el.style.color = one.exit_verdict === 'odds' ? 'var(--bad)' : 'var(--fg3)';
    }
    if (msg) {
      msg.textContent = `${j.n} 轮里 ${j.ok_n} 轮对得上` +
        (changed ? `；有 ${changed} 轮换过结论` : '；结论没变（归档账还是原样）') +
        `（重算于 ${j.at}）`;
      msg.style.color = changed ? 'var(--ok)' : 'var(--fg3)';
    }
  } catch (e) {
    if (msg) { msg.textContent = '对账失败：' + (e && e.message ? e.message : '网络错误'); msg.style.color = 'var(--bad)'; }
  }
}

// 委托一次就够：详情是整块重渲的，绑在元素上会随重渲一起丢。
document.addEventListener('click', (ev) => {
  const t = ev.target;
  if (!t || !t.classList || !t.classList.contains('gap-recheck')) return;
  ev.preventDefault();
  recheckGaps(t.getAttribute('data-jid') || (S.sel || ''));
});

// P160：「重新体检」。同上，委托一次就够（详情整块重渲，绑元素会丢）。
// 为什么要这颗按钮：体检结论是跟着"出片那一趟"算的，门限改了、或者片子被人动过，
// 想知道"现在还行不行"，原来只能整条重跑——为了量一次重烧一条片，代价太大了。
// 这颗按钮只读成片、只写 final_checks.json，不重渲、不改报告。
document.addEventListener('click', async (ev) => {
  const t = ev.target;
  const b = t && t.closest ? t.closest('#mediaAgain') : null;
  if (!b) return;
  ev.preventDefault();
  ev.stopPropagation();
  const block = document.getElementById('mediaBlock');
  const jid = (block && block.dataset.jid) || S.sel || '';
  if (!jid) return;
  const rec = document.getElementById('mediaRec');
  const old = b.textContent;
  b.disabled = true;
  b.textContent = '量着…';
  if (rec) rec.textContent = '正在按现在的门限复量（只读成片，不重渲）…';
  try {
    const r = await fetch('/api/job/' + encodeURIComponent(jid) + '/media-check',
      { method: 'POST' });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || ('HTTP ' + r.status));
    const jd = d.judge || {};
    const bad = jd.problems || [], warn = jd.warnings || [];
    if (rec) {
      rec.innerHTML = (jd.ok ? '<span class="ok">通过</span>' : '<span class="bad">没过</span>')
        + (d.at ? ' · ' + esc(String(d.at).slice(11)) : '')
        // P161：量完写一句「按哪一档」。同一部片换档重检结论会变，
        // 不写档名，两屏结论摆在一起就成了自相矛盾。
        + (d.profile ? ' · 按 ' + esc(String(d.profile)) + ' 档量' : '')
        + (bad.length ? ' · <span class="bad">' + esc(bad.slice(0, 2).join('；')) + '</span>' : '')
        + (warn.length ? ' · ' + esc(warn.slice(0, 2).join('；')) : '')
        + (d.cfg_bad && d.cfg_bad.length
          ? ' · <span class="bad">配置里有坏键（按默认值量了）：' + esc(d.cfg_bad.join('、')) + '</span>'
          : '');
    }
    // 结论同时写回列表那一条：不然详情说"刚刚量过"、行上还挂着上一次的时间和原因，
    // 同一件事两个说法——这正是这批要收掉的那类毛病。
    const jj = (S.jobs || []).filter(function (x) {
      return String((x && x.id) || '') === String(jid);
    })[0];
    if (jj) {
      jj.media_ok = !!jd.ok;
      jj.media_bad = (jd.problems || []).slice(0, 2).join('；');
      jj.media_note = jj.media_bad
        || (jd.warnings || []).slice(0, 2).join('；')
        || '黑帧、静音、音画差、单镜长度都在门限里';
      jj.media_at = String(d.at || '');
      if (d.profile) jj.media_prof = String(d.profile);
      try { renderLanes(); } catch (e) { /* 列表没挂上也不挡这一步 */ }
    }
    b.textContent = '再量一次';
  } catch (e) {
    if (rec) rec.innerHTML = '<span class="bad">复量失败：' + esc(String((e && e.message) || e)) + '</span>';
    b.textContent = old;
  } finally {
    b.disabled = false;
  }
});

// P107：「再探一次」。按上一趟同一批点重跑——换一批点验出"都通"是骗自己。
// 结论照旧落盘、照旧回写列表行，和进详情时自动探的那一趟是同一条路。
async function probeNow(jid) {
  const p = (S.lastProbe || {})[jid];
  if (!p) {
    const el = $('probeAliveAt');
    if (el) el.textContent = '这一屏还没有可复探的记录：重新打开一次详情会自动探一遍。';
    return;
  }
  try {
    await probeFrameAlive(p.base, p.ext, p.total, jid, p.checked, 'ui');
  } catch (e) {
    try { console.warn('再探一次失败', e); } catch (_) { }
  }
}

// P113：只验一个点。用的是同一条探活路（Range GET + 落盘 + 回写列表行），
// 区别只在 picks 里只有这一帧。
async function probeOne(jid, idx) {
  const p = (S.lastProbe || {})[jid];
  if (!p) {
    const el = $('probeAliveAt');
    if (el) el.textContent = '这一屏还没有帧目录信息：重新打开一次详情会自动探一遍。';
    return;
  }
  try {
    await probeFrameAlive(p.base, p.ext, p.total, jid, p.checked, 'ui', [Number(idx)]);
  } catch (e) {
    try { console.warn('单点探活失败', e); } catch (_) { }
  }
}

// P113：「补算这一镜」。从这一镜起始帧续渲到片尾——和 C4 同一条渲染路，
// 省帧规则、前缀帧校验都还是那一套。后台跑，所以这里只等"受理"的回话。
// P114：回话不再挂到「上次探于」那一块和整页末尾（两处都不在"补算"这张表旁边，
// 点完得滚回上面看一句话），改成写进这一行自己的格子；并且受理后自己盯到跑完。
function _rrSlot(jid, shot) {
  try {
    return document.querySelector(
      '[data-rr-msg="' + String(jid) + '-' + String(Number(shot) || 0) + '"]');
  } catch (_) { return null; }
}
function _rrSay(jid, shot, txt, color) {
  const slot = _rrSlot(jid, shot);
  if (slot) {
    slot.textContent = txt;
    if (color) slot.style.color = color;
    return true;
  }
  // 表已经重绘掉（或者这一镜本来就没有补算按钮）：退回详情顶上那一行，
  // 至少让"请求发出去没有"这句话落在页面上，而不是静默。
  const el = $('probeAliveAt');
  if (el) { el.textContent = txt; if (color) el.style.color = color; }
  return false;
}

async function rerenderShot(jid, shot) {
  if (!jid) return;
  const sn = Number(shot) || 0;
  _rrSay(jid, sn, '请求补算…', 'var(--fg3)');
  try {
    const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/render`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ shot: sn }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) {
      _rrSay(jid, sn, '没起来：' + ((j && j.error) || ('HTTP ' + r.status)), 'var(--bad)');
      return;
    }
    _rrSay(jid, sn, `⏳ 从第 ${j.start} 帧起在补算（后台跑，跑完这里自己会变）`,
            'var(--warn)');
    watchRerender(jid, sn);
  } catch (e) {
    _rrSay(jid, sn, '请求失败：' + (e && e.message ? e.message : e), 'var(--bad)');
  }
}

// P114：补算跑完自动刷。以前受理完就撒手，人得自己盯着「最后一次真算」那一列——
// 四十秒的活儿要盯四十秒，五分钟的活儿就只能反复点「↻ 刷新」。
// 这里每 3 秒读一次窄口子（只有几百字节），done/failed 就停；done 之后重开详情，
// 因为这一屏的"改过没重算""最后一次真算"是渲染时算死的，不重开就还是旧结论。
// P115：探的节奏改成分段退避。原来是 40 次 × 3 秒的硬上限，两分钟一到就写
// 「探了两分钟还没跑完」——可它其实还在跑，那句"结论"是替人下的，容易让人白等。
// 现在：前 6 次每 3 秒、接着每 5 秒、每 10 秒、每 20 秒（合计约 3.8 分钟），
// 到顶之后不在文字里下结论，而是给一个「继续探」的按钮，由人决定要不要接着等。
const RR_GAPS = [3, 5, 10, 20];
const RR_PER = 6;                     // 每一档探几次

function _rrMore(jid, shot, waited, round) {
  const txt = `⏳ 第 ${round} 轮已等 ${waited} 秒还没跑完，它仍在后台跑：`;
  const slot = _rrSlot(jid, shot);
  if (slot) {
    slot.textContent = txt;
    slot.style.color = 'var(--warn)';
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'ghost rr-more';
    b.setAttribute('data-rr-more', '1');
    b.style.cssText = 'font-size:12px;padding:1px 6px;margin-left:4px';
    b.textContent = '继续探';
    b.addEventListener('click', () => {
      b.disabled = true;
      b.textContent = '再探…';
      watchRerender(jid, shot, round + 1);
    });
    slot.appendChild(b);
    return true;
  }
  const el = $('probeAliveAt');
  if (el) {
    el.textContent = txt + '回头点「↻ 刷新」看结果。';
    el.style.color = 'var(--warn)';
  }
  return false;
}

async function watchRerender(jid, shot, round) {
  const sn = Number(shot) || 0;
  const rd = Math.max(1, Number(round) || 1);
  let waited = 0;
  for (let i = 0; i < RR_GAPS.length * RR_PER; i++) {
    const gap = RR_GAPS[Math.min(RR_GAPS.length - 1, Math.floor(i / RR_PER))];
    await new Promise((res) => setTimeout(res, gap * 1000));
    waited += gap;
    let doc = null;
    try {
      const r = await fetch(`/api/job/${encodeURIComponent(jid)}/codev/rerender`,
                            { headers: { 'Accept': 'application/json' } });
      doc = await r.json().catch(() => null);
    } catch (_) {
      continue;                       // 网络抖一下不算失败，下一轮接着探
    }
    if (!doc || !doc.status) continue;
    if (doc.status === 'running') {
      _rrSay(jid, sn, `⏳ 补算中…已等 ${waited} 秒（${doc.at || ''}）`, 'var(--warn)');
      continue;
    }
    if (doc.status === 'done') {
      _rrSay(jid, sn, `✓ 跑完了：${doc.msg || '已重算'} · 正在刷新详情`, 'var(--ok)');
      try { await openDetail(jid); } catch (_) { }
      return;
    }
    if (doc.status === 'none') {
      _rrSay(jid, sn, '这条任务盘上没有补算记录（可能被清过）。点「↻ 刷新」看帧账。',
              'var(--warn)');
      return;
    }
    _rrSay(jid, sn, `✗ 补算失败：${doc.msg || '（没留原因）'}`, 'var(--bad)');
    return;
  }
  _rrMore(jid, sn, waited, rd);
}

