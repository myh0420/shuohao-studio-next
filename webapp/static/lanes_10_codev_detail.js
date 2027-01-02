/* lanes_10_codev_detail.js — 支路工作台第 10/12 片（P192 从 lanes.js 单 IIFE 切出）
 *
 * 职责：codev 详情：renderCodevDetail（单函数 1234 行，函数级待拆）
 * 原行号：L10402-L11635（lanes.js 13803 行，切前快照在 archive/2027-01-02_p192/）
 *
 * 为什么是平铺而不是命名空间：P192 拍板「继续全局平铺，靠 <script> 顺序」。
 * 本片里的 function / const / let 都在 script 顶层，跨片共享全局词法环境；
 * 因此：
 *   1) 本片必须排在 lanes.html 里第 10 个（前一片之后、后一片之前），顺序不能换；
 *   2) 片内不要再包 IIFE —— 包了就把后面的片挡在外面了；
 *   3) 片与片之间不要出现同名顶层声明（重复 const/let 会直接 SyntaxError）。
 * 判据：scripts/check_js_parts.py 校验「拼接等价 + 无重名 + HTML 顺序一致」。
 */
'use strict';

function renderCodevDetail(d) {
  const job = d.job || {}, ed = d.edit || {}, fm = d.frames || {}, rp = d.report || {}, fin = d.final || {};
  const ct = d.contact || null, au = d.audio || null;
  // P119：旁白（C7）。后端把 audio/voice.json 摘要放在 d.voice，一并兜底读 report.info.voice，
  // 两处都有时以后者为准（报告是"这一次合成"的结论，voice.json 可能是上一轮的）。
  const vo = ((rp.info && rp.info.voice) || d.voice || null);
  // P120：念法（每镜念什么）。三态表由后端按镜表逐镜算，被清成"不念"的镜也在里面——
  // 只显示 voice.json 的 lines 的话，那一镜就彻底从页面上消失了，人再也改不回来。
  const vtRows = Array.isArray(d.voice_text_rows) ? d.voice_text_rows : [];
  const vtN = vtRows.filter((r) => r.state !== 'auto').length;
  const vtState = { auto: ['自动', 'var(--fg3)'], set: ['改过', 'var(--accent)'],
    off: ['不念', 'var(--fg3)'] };
  const vtextBlock = vtRows.length ? `<details style="margin-top:10px"${vtN ? ' open' : ''}>
    <summary style="cursor:pointer;font-size:12.5px">念法：每镜念什么
      <span style="color:var(--fg3)"> · ${vtRows.length} 镜有字 · <span id="vtCnt" style="color:var(--accent)">${vtN ? `改过 ${vtN} 镜` : ''}</span>
      · 自动抽句只做机械拼接，缩写、数字、编号会念得别扭；在这儿改完存下，下次渲这一片就照这个念</span></summary>
    <div style="margin-top:8px">${vtRows.map((r) => {
      const st = vtState[r.state] || vtState.auto;
      return `<div style="display:flex;gap:6px;align-items:center;margin:5px 0">
        <span style="flex:none;width:56px;color:var(--fg3);font-size:12px">镜${r.i + 1}</span>
        <input id="vt${r.i}" value="${esc(r.text)}" maxlength="80" placeholder="留空 = 这一镜不念"
          style="flex:1;min-width:120px;background:var(--bg2);border:1px solid var(--line);color:var(--fg);border-radius:6px;padding:4px 7px;font-size:12.5px">
        <span id="vts${r.i}" style="flex:none;width:34px;font-size:12px;color:${st[1]}">${st[0]}</span>
        <button class="btn sm" onclick="LanesUI.saveVoiceText('${esc(job.id || '')}',${r.i},this)">存</button>
        <button class="btn sm ghost" onclick="LanesUI.saveVoiceText('${esc(job.id || '')}',${r.i},this,true)">自动</button>
      </div>`; }).join('')}
      <div id="vtMsg" style="margin-top:4px;font-size:12px;color:var(--fg3)"></div>
      <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-top:8px;
                  padding-top:8px;border-top:1px dashed var(--line)">
        <span style="color:var(--fg3);font-size:12px">跨片搬：</span>
        <input id="vtTplName" class="tpl-name" placeholder="起个名存成模板（如：木鱼第一季念法）"
               style="width:220px" title="把这一片这一整张念法表存进模板库，下一片能直接套">
        <button class="btn sm" onclick="LanesUI.saveVoiceTpl('${esc(job.id || '')}',this)">存成模板</button>
        <select id="vtTplPick" title="模板库：只搬「这些字怎么念」，不搬音色与语速"
                style="max-width:260px;background:var(--bg2);border:1px solid var(--line);
                       color:var(--fg);border-radius:6px;padding:3px 6px;font-size:12px">
          <option value="">套模板…</option>
        </select>
        <button class="btn sm ghost" onclick="LanesUI.applyVoiceTpl('${esc(job.id || '')}',this,true)">套上</button>
        <span id="vtTplMsg" style="font-size:12px;color:var(--fg3)"></span>
      </div>
    </div>
  </details>` : '';
  // 念法块的模板下拉要在块渲染进 DOM 之后才能填（现在还在拼字符串）。
  // 用 setTimeout 0 而不是渲染尾部统一挂钩子：这一块的模板是可选能力，
  // 它读失败不该拖累整屏渲染。
  if (vtRows.length && job.id) setTimeout(() => { try { loadVoiceTpl(job.id); } catch (e) {} }, 0);
  // P129：这几轮到底改了哪儿。P128 只在列表行挂"末次改动"，详情页还是只有
  // "改过没有"（末次改动那一条）。改表改到第五轮时，人真正的问题是
  // "我都在哪些镜上动过什么"——所以给最近 20 条，一行一条：时刻 / 镜 / 字段旧→新。
  // 三态要说清楚：没有账文件（P128 前建的 run）/ 有账但空 / 有记录。
  const elogBlock = (() => {
    if (d.edit_log_has === false) {
      return `<div style="margin-top:10px;font-size:12px;color:var(--fg3)">
        改动日志：这一片建于改动记账之前，没有账文件——不是改了没记，是当时没记。</div>`;
    }
    const rows = Array.isArray(d.edit_log) ? d.edit_log : [];
    if (!rows.length) {
      return `<div style="margin-top:10px;font-size:12px;color:var(--fg3)">
        改动日志：还没有改过任何镜头（账在 run 目录的 edit_log.json）。</div>`;
    }
    const cut = function (s) {
      s = String(s == null ? '' : s);
      return s.length > 26 ? s.slice(0, 26) + '…' : s;
    };
    const one = function (e) {
      const at = String(e.at || '').replace(/^\d{4}-/, '');   // 年份省掉，一屏更窄
      const shot = Number(e.shot);
      const fs = (e.fields && typeof e.fields === 'object') ? e.fields : {};
      const kv = Object.keys(fs).map(function (k) {
        const f = fs[k] || {};
        return `<span style="color:var(--fg3)">${esc(k)}</span> `
          + `<span style="color:var(--bad)">${esc(cut(f.old))}</span> → `
          + `<span style="color:var(--okc)">${esc(cut(f.new))}</span>`;
      }).join('；') || `<span style="color:var(--fg3)">${esc(e.patch || '改表')}</span>`;
      return `<div style="display:flex;gap:8px;margin:3px 0;font-size:12px;line-height:1.5">
        <span style="flex:none;width:88px;color:var(--fg3)">${esc(at)}</span>
        <span style="flex:none;width:46px;color:var(--accent)">${Number.isFinite(shot) && shot > 0 ? ('镜' + shot) : '整片'}</span>
        <span style="flex:1;min-width:0">${kv}</span>
      </div>`;
    };
    return `<details style="margin-top:10px">
      <summary style="cursor:pointer;font-size:12.5px">改动日志：最近 ${rows.length} 条
        <span style="color:var(--fg3)"> · 一行一条（时刻 / 镜 / 字段 旧→新），点开看这几轮都动过哪儿</span></summary>
      <div style="margin-top:6px;max-height:260px;overflow:auto">${rows.map(one).join('')}</div>
    </details>`;
  })();
  // P93：采样表（每镜 1 帧）。门停在它上面，所以等门时页面上必须有这张图——
  // 只给整段接触表，等门的人看到的是"没拼（C3 没跑到）"，等于看不见东西就被要求点头。
  const cs = d.contact_sample || null;
  const csReady = !!(cs && cs.jpg_url);
  // P120：接触表按镜折。整张图仍然保留（门要的是"整段一眼"），但找某一镜不再靠滚：
  // 按 contact.json 的 cols/tile/label_h 把每格裁出来，一镜一块，点镜号展开那一块。
  // 为什么用 CSS 裁，不按镜重出一张张图：整图已经在盘上、也已经过门，重出等于再造一份
  // 会和整图对不上的证据；裁只是"看同一张图的另一处"，不可能对不上。
  const ctCells = (ct && Array.isArray(ct.cells)) ? ct.cells : [];
  const ctTile = (ct && Array.isArray(ct.tile) && ct.tile.length === 2) ? ct.tile : null;
  const ctFold = (ct && ct.jpg_url && ctTile && ctCells.length) ? (() => {
    const tw = Number(ctTile[0]) || 0, th = Number(ctTile[1]) || 0;
    const lh = (ct.label_h != null ? Number(ct.label_h) : 46) || 0;
    const cols = Number(ct.cols) || 1;
    const sheetW = tw * cols;
    const bad = new Set((ct.missing || []).map((x) => Number(x && x.i)));
    const dup = new Set((ct.dupes || []).map((x) => Number(x && x.i)));
    return `<details id="ctFold" style="margin-top:10px">
      <summary style="cursor:pointer;font-size:12.5px">按镜看：${ctCells.length} 块 · 点镜号展开那一块（默认只展开第一块）
        <span style="color:var(--fg3)"> · 一格一镜，图就是上面那张整图裁下来的，不是另出的</span></summary>
      <div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin:8px 0 2px">
        <button class="btn sm ghost" type="button" onclick="LanesUI.ctOnlyBad(this)"
                title="缺帧 / 跟上镜几乎一样的那几块展开，其余折起">只展开出问题的</button>
        <button class="btn sm ghost" type="button" onclick="LanesUI.ctExpandAll(this,false)">全折起</button>
        <span id="ctOnlyMsg" style="font-size:12px;color:var(--fg3)"></span>
      </div>
      <div style="margin-top:8px">${ctCells.map((c, k) => {
        const col = k % cols, row = Math.floor(k / cols);
        const x = col * tw, y = row * (th + lh);
        const bits = [];
        if (c.idx != null) bits.push('帧 ' + c.idx);
        if (c.dur != null) bits.push(Number(c.dur).toFixed(2) + 's');
        if (c.dist_prev != null) bits.push('与上镜差 ' + c.dist_prev);
        const missI = bad.has(Number(c.i));
        const dupI = dup.has(Number(c.i));
        const flag = missI ? '<span class="bad">缺帧</span>'
          : (dupI ? '<span class="warn">跟上镜几乎一样</span>' : '');
        const cbad = (missI || dupI) ? '1' : '0';
        return `<details${k === 0 ? ' open' : ''} data-cti="${esc(c.i)}" data-ctbad="${cbad}" style="margin:4px 0">
          <summary style="cursor:pointer;font-size:12.5px">镜${c.i || (k + 1)}
            <span style="color:var(--fg3)"> · ${esc(c.type || '—')}${bits.length ? ' · ' + bits.join(' · ') : ''}</span>
            ${flag}</summary>
          <div style="position:relative;width:${tw}px;max-width:100%;height:${th}px;overflow:hidden;
                      border:1px solid var(--line);border-radius:6px;margin-top:6px">
            <img src="${esc(ct.jpg_url)}" alt="镜${c.i || (k + 1)}"
                 style="position:absolute;left:${-x}px;top:${-y}px;width:${sheetW}px;max-width:none">
          </div>
        </details>`; }).join('')}
        <div style="margin-top:4px;font-size:12px;color:var(--fg3)">整张还在上面那个框里，要给整段一眼时看那张。</div>
      </div>
    </details>`; })() : '';
  const nf = (v) => (v === null || v === undefined || v === '' ? '—' : Number(v).toFixed(2));
  const shots = ed.shots || [];
  // P126：「改这镜」要知道"在改哪一版"——把这一屏的表挂住，行上的铅笔才有对象。
  codevOneDoc = { jid: String(job.id || ''), doc: ed };
  const okRep = rp.ok === true;
  const problems = (rp.problems || []).filter(Boolean);
  const warns = (rp.warnings || []).filter(Boolean);
  const jobErrs = (job.errors || []).filter(Boolean);
  const dur = (rp.metrics || {}).mp4_sec || fin.dur || fin.sec || null;
  // P91：试片。两个数都写：这条多长、整段本来多长——只写前者等于把"被截过"这件事藏了
  const pv = Number(ed.preview_sec || job.preview_sec || 0) || 0;
  const pvOf = Number(ed.preview_of || job.preview_of || 0) || 0;
  const finName = fin.name || job.final_name || (pv ? 'preview.mp4' : 'E01.mp4');

  const probBlock = (problems.length || warns.length || jobErrs.length) ? `
    <div class="qc ${(problems.length || jobErrs.length) ? 'bad' : 'warn'}" style="margin-top:12px">
      <div class="qc-h">🚨 这条片子的问题 <span class="grow"></span>
        <span>${(problems.length || jobErrs.length)
          ? (problems.length + jobErrs.length) + ' 项不合格' : warns.length + ' 项提醒'}</span></div>
      <ul class="qc-list ${(problems.length || jobErrs.length) ? 'bad' : ''}">
        ${jobErrs.map(x => '<li>' + esc(x) + '</li>').join('')}
        ${problems.map(x => '<li>' + esc(x) + '</li>').join('')}
        ${warns.map(x => '<li>△ ' + esc(x) + '</li>').join('')}
      </ul>
    </div>` : '';

  // P113：画面到底在不在动。以前 C6 只验"时长对不对"，一条从头到尾不动的片子
  // 也能算合格；现在 C6 出片后沿成片逐帧量进度条，结论落进 report.metrics.hud。
  // 条的位置要写出来——代码生成支路的条离底五十多像素、从第 92 列起，
  // 不标位置的话，看到"条全长 896px"会以为条该有 1080 宽。
  const hud = (rp.metrics || {}).hud || null;
  const hd = (v, d) => (v === null || v === undefined ? '—' : (d === undefined ? v : Number(v).toFixed(d)));
  const hudBlock = hud ? `
    <div class="qc ${hud.verdict === 'ok' ? '' : 'bad'}" style="margin-top:12px">
      <div class="qc-h">🎞 画面在动吗 <span class="grow"></span>
        <span>${hud.verdict === 'ok' ? '<span class="ok">在动</span>'
          : '<span class="bad">' + esc(hud.verdict || '判不了') + '</span>'}
          · 沿成片逐帧量了 ${hd(hud.samples)} 个点</span></div>
      <div class="meta-row" style="margin-top:4px">
        <span class="k">量条用的带子</span><span>离底 ${hd(hud.bar_off)}px · 高 ${hd(hud.bar_h)}px
          · 从第 ${hd(hud.bar_left)} 列起 · 全长 ${hd(hud.bar_full_px)}px
          ${String(hud.probe_widths || '').indexOf('span') === 0
            ? '<span style="color:var(--fg3)">（按左边距量跨度；不是「条顶离底多少」，条顶看下一行版面里的 y）'
              + (hud.probe_widths === 'span_sub' ? ' · 面积法：条右端的过渡像素按覆盖率折成小数，宽度是浮点，逐帧台阶读得出来' : '')
              + '</span>'
            : '<span style="color:var(--fg3)">（从第 0 列量）</span>'}</span>
      </div>
      <div class="meta-row">
        <span class="k">走没走</span><span>首帧 ${hd(hud.width_first)}px → 末帧 ${hd(hud.width_last)}px
          · 填 ${hd(hud.fill_pct, 1)}%（要 ≥97）· 推进 ${hd(hud.rate_ratio === null || hud.rate_ratio === undefined ? null : hud.rate_ratio * 100, 1)}%（要 ≥90）</span>
      </div>
      <div class="meta-row">
        <span class="k">卡不卡</span><span>最大跳变 ${hd(hud.max_jump_px)}px = ${hd(hud.max_jump_steps, 2)} 帧步长（要 ≤3）
          · 冻住 ${hd(hud.frozen)}/${hd(hud.frozen_cmp)} 个逐帧比对（${hd(hud.frozen_pct, 1)}%，上限 ${hd(hud.frozen_max_pct, 0)}%）
          ${hud.back_steps ? ' · <span class="bad">往回倒了 ' + hud.back_steps + ' 次</span>' : ''}</span>
      </div>
      <div class="meta-row">
        <span class="k">尺子</span><span>${esc(hud.params_line || '')}
          · 量化 ${hd(hud.quant_px, 1)}px
          · 底色 ${hd(hud.bg, 0)} vs 条 ${hd(hud.hi, 0)}（对比 ${hd(hud.contrast, 0)}，阈值 ${hd(hud.thr, 0)}）</span>
      </div>
      ${(() => {
        // P113：响度。和画面一样，这一趟 C6 才第一次量——以前只有口播支路量。
        // 区间内写「区间内」，区间外写「偏轻/偏响」并给一句人话；静音占位时整行不出现。
        const ld = (rp.metrics || {}).loud;
        if (!ld || ld.lufs === null || ld.lufs === undefined) return '';
        const v = ld.verdict === 'ok' ? '<span class="ok">区间内</span>'
          : (ld.verdict === 'quiet' ? '<span class="warn">偏轻</span>'
            : (ld.verdict === 'loud' ? '<span class="warn">偏响</span>' : '—'));
        const rg = Array.isArray(ld.range) ? `（目标 ${ld.target}，区间 ${ld.range[0]}…${ld.range[1]}）` : '';
        return `<div class="meta-row">
          <span class="k">响度</span><span>${hd(ld.lufs, 2)} LUFS ${v}${rg}
            · 真峰 ${hd(ld.tp, 2)} dBTP${(typeof ld.tp === 'number' && ld.tp > -1.0)
              ? ' <span class="bad">（超过 −1.0，平台二次压缩会削波）</span>' : ''}
            · 动态范围 ${hd(ld.lra, 1)}
            ${ld.hint ? '<span style="color:var(--warn)"> · ' + esc(ld.hint) + '</span>' : ''}</span>
        </div>`;
      })()}
      ${(() => {
        // P159 成片体检：黑帧 / 静音段 / 音画时长差 / 低频长音。
        // 与口播共用 lanes/mediacheck.py 的同一套阈值，两条支路的结论才能横着比。
        const md = (rp.metrics || {}).media;
        if (!md || !md.exists) return '';
        const bk = md.black || {}, si = md.silence || {}, hm = md.hum || {};
        const fmt = (xs) => (xs || []).slice(0, 3)
          .map((s) => `第 ${Number(s.start).toFixed(1)}s 起 ${s.dur === null || s.dur === undefined ? '到片尾' : Number(s.dur).toFixed(1) + 's'}`)
          .join('、');
        const badBlack = Number(bk.longest) >= 0.8;
        const badSil = Number(si.longest) >= 3;
        return `<div class="meta-row">
          <span class="k">成片体检</span><span>
            黑帧 ${hd(bk.total, 1)}s（最长 ${hd(bk.longest, 1)}s${bk.n ? '：' + esc(fmt(bk.spans)) : ''}）${badBlack ? ' <span class="bad">判缺陷</span>' : ''}
            · 静音 ${hd(si.total, 1)}s（最长 ${hd(si.longest, 1)}s${si.n ? '：' + esc(fmt(si.spans)) : ''}）${badSil ? ' <span class="bad">判缺陷</span>' : ''}
            · 音画差 ${hd(md.av_diff, 2)}s
            · 过零率 ${hd(hm.zcr, 3)}${hm.hum ? ' <span class="bad">（像一直嗡：配乐盖过了旁白）</span>' : ''}
          </span></div>`;
      })()}
      ${(() => {
        // P160：这一版用哪套主题。配色从 P84 起就在（三套），但页面上从没写过——
        // "这条看着跟上次不一样"到底是换了主题还是改了表，原来得去翻报告才知道。
        const st = (rp.info || {}).style;
        if (!st) return '';
        const cn = { dark: '深色', light: '浅色', warm: '暖色', cool: '冷色', mono: '单色', night: '夜色' };
        return `<div class="meta-row"><span class="k">主题</span><span style="margin-left:6px"><b>${esc(String(st))}</b>${
          cn[st] ? ' · ' + cn[st] : ''}<span style="color:var(--fg3)">（换主题在剪辑表上方那个下拉里，换完要重新渲一遍才生效）</span></span></div>`;
      })()}
      <div class="meta-row" id="mediaBlock" style="margin-top:4px" data-jid="${esc(job.id || '')}">
        <span class="k">体检账</span><span id="mediaRec" style="margin-left:6px">结论已落 final_checks.json；门限在 config/media_check.json，改完点右边按新门限量一遍（不重渲、不改报告）</span>
        <button class="ghost" type="button" id="mediaAgain"
          title="按现在门限重新量这条成片：只读成片、只写 final_checks.json，不重渲、不改报告">重新体检</button>
      </div>
      ${(fm.geom) ? `<div class="meta-row">
        <span class="k">版面</span><span>条顶 y=${hd(fm.geom.hud_y)} · 内容可用底边 y=${hd(fm.geom.content_bottom)}
          · 底部安全区 ${hd(fm.geom.safe_bottom)}px（${fm.geom.kind === 'portrait' ? '竖屏 短边20%' : '横屏 短边8.5%'}）
          ${Number(fm.geom.overlap_n) > 0
            ? ' · <span class="bad">有内容压到条上 ' + fm.geom.overlap_n + ' 次（最多越过 ' + hd(fm.geom.overlap_worst) + 'px）</span>'
            : ' · <span class="ok">没有内容压条</span>'}
          ${fm.geom.hud_h ? ` · 条高 ${hd(fm.geom.hud_h)}px（${fm.geom.hud_h_mode === 'side' ? '按短边' : '按画面高'}）` : ''}</span>
      </div>` : ''}
      ${(fm.geom) ? `<div class="meta-row" id="nosplitBox">
        <span class="k">补词</span><span>自动补了 ${Number(fm.geom.nosplit_n) || 0} 个
          <span id="nosplitBlockedN">${Number(fm.geom.nosplit_blocked_n)
            ? `· <span style="color:var(--fg3)">已不收 ${Number(fm.geom.nosplit_blocked_n)} 个</span>` : ''}</span>
          <span id="nosplitChips">${(fm.geom.nosplit_added || []).map((w) => `<button class="ghost nosplit-drop" type="button"
             style="font-size:12px;padding:1px 6px;margin:0 4px 2px 0"
             data-word="${esc(w)}"
             title="这一片不收「${esc(w)}」这个词：下次渲这一片时生效，已经渲过的帧不会自己重画"
             onclick="LanesUI.dropNosplit('${esc(job.id)}', this.dataset.word, this)">✕ ${esc(w)}</button>`).join('')}</span>
          <span style="color:var(--fg3)">点词上的 ✕ 就不收它（下次渲染生效）</span>
          <span id="nosplitTail"></span></span>
      </div>
      <div class="meta-row" id="nosplitFromRow">
        <span class="k">抄名单</span><span>从另一片抄：<input id="nosplitFrom" type="text"
           placeholder="那一版的任务号" spellcheck="false" autocomplete="off"
           style="width:140px;font-size:12px;padding:1px 6px;background:var(--bg2);color:var(--fg);border:1px solid var(--line);border-radius:4px"
           onkeydown="if(event.key==='Enter'){LanesUI.copyNosplit('${esc(job.id)}', null)}"
           ><button class="ghost" type="button"
           style="font-size:12px;padding:1px 6px;margin-left:4px"
           onclick="LanesUI.copyNosplit('${esc(job.id)}', this)">抄过来</button>
          <span style="color:var(--fg3)"> 一套素材连着切好几片时，第一片点掉的那几个词不用第二片再点一遍（只并、不覆盖）</span></span>
        <span id="nosplitCopyTail"></span>
      </div>
      <div id="nosplitSrcBox" style="margin:6px 0 0"></div>` : ''}
      ${(hud.warnings || []).map(x => '<div class="meta-row" style="color:var(--warn)">△ ' + esc(x) + '</div>').join('')}
      ${hud.error ? '<div class="meta-row" style="color:var(--bad)">✗ ' + esc(hud.error) + '</div>' : ''}
    </div>` : '';

  // 逐镜表：镜头类型 + 起止 + 这一镜"里面写了什么"的一句话摘要。
  // 摘要不是给人读细节的，是让人一眼看出"表里第 3 镜是不是我以为的那个第 3 镜"。
  // P126：摘要函数提到模块级（cvBrief）——「改这镜」的回话也要用同一份口径。
  const brief = cvBrief;
  // P126：「改这镜」。铅笔在每一行——点它只填一个字段，镜号清单（touched）由页面给，
  // 不靠模型自己说"我改了哪几镜"。这样"只改第 3 镜"从"大概率"变成"一定"：
  // 模型就算顺手重写了别处，也会被后端按清单整镜还原。
  const shotRows = shots.map((s, i) => `<tr>
      <td style="width:40px;color:var(--fg3)">${i + 1}</td>
      <td style="width:74px">${esc(s.type || '')}</td>
      <td style="width:132px;color:var(--fg3)">${nf(s.t0)}–${nf(s.t1)}s</td>
      <td style="width:64px">${nf(s.dur)}s</td>
      <td style="font-size:12px">${esc(brief(s))}</td>
      <td style="width:66px"><button class="ghost" type="button"
          style="font-size:12px;padding:1px 6px"
          onclick="LanesUI.tweakOne('${esc(job.id || '')}', ${i + 1})"
          title="只改这一镜：填一个字段，镜号清单由页面给，别的镜一律按上一版还原">改这镜</button></td>
    </tr>`).join('');

  const v = fin.mp4_url
    ? `<video id="codevPlayer" controls preload="metadata" src="${esc(fin.mp4_url)}"
           style="width:100%;max-height:58vh;background:#000;border-radius:8px"></video>`
    : `<div class="report ${job.status === 'failed' ? 'bad' : ''}">
         ${job.status === 'running' ? '还在渲，成片要等 C6 合成完才出现。' : '还没有 final/' + esc(finName) + '。'}
       </div>`;

  // P123：导分轨。导的不是剪映工程——是三条轨 + 一张按秒对齐的清单 + 一段怎么摆的说明。
  // 剪映的工程格式没有公开规范，凭记忆拼出来的工程在剪映里多半打不开，
  // 而"看起来导出成功、剪映里是空的"比"根本没这个按钮"更坏。
  const expBlock = fin.mp4_url ? `
    <div style="margin-top:10px;display:flex;gap:10px;align-items:center;flex-wrap:wrap">
      <button class="btn" type="button" onclick="LanesUI.exportTracks('${esc(job.id || '')}',this)"
              title="把配乐 / 音效 / 旁白三条轨 + 按秒对齐的清单导到产出目录的 export/，在剪映里照着摆就能用">⬇ 导分轨（给剪映）</button>
      <button class="btn" type="button" onclick="LanesUI.zoomShot('${esc(job.id || '')}',this)"
              title="从成片里抽一帧、裁一块原像素给你看：4K 与 1080 的差别一眼就能判，不做插值放大">🔍 裁一块看清晰度</button>
      <span class="meta-row" id="expMsg"></span>
    </div>
    <div id="zoomBox" style="margin-top:8px" hidden></div>` : '';

  // P92：确认门的页面。三件事必须能看出来：门开没开、现在是不是在等、点了没有。
  // 「在等」时按钮是唯一出路——没有按钮的门，就是把任务锁在屋里。
  const g = d.gate || {};
  const gWait = Number(g.wait_sec || 0) || 0;
  // P93：门看的是哪张表，页面上要说清。"采样表"= 每镜 1 帧，整段一帧都没渲；
  // "整段表"= 旧的退路（渲完了才停）。这两个的分量差 90 秒和 756 帧，不能含糊。
  const gSheet = g.sheet === 'sample' ? '采样表（每镜 1 帧，整段还没渲）'
    : (g.sheet === 'full' ? '整段接触表（渲染已完成）' : '还没有表');
  const gFrames = Number(g.rendered_frames || 0) || 0;
  // P95：门因改表续期过几次。这句话要说在"最多等多少秒"旁边——
  // 不说的话，改了三次的人会以为那个 600 秒还从开门算起。
  const gRenew = Number(g.renewals || 0) || 0;
  // 这句话单拎出来算，塞进模板里写三元嵌套太容易把括号写歪（本批就写歪过一次）。
  const gSentence = g.waiting
    ? ('门停在' + gSheet + '上，没合成、没配音；整段已经渲了 ' + gFrames
       + ' 帧。看完表点左边按钮；不点就按"不烧"结束'
       + (gWait ? ('（这一轮最多等 ' + gWait + ' 秒'
                   + (gRenew ? '，已续期 ' + gRenew + ' 次' : '') + '）') : '') + '。')
    : (g.confirmed ? '这条门已经点过头了，接着往下跑了。'
      : (g.state === 'timeout'
        ? ('等超时了：没点确认 → 整段一帧没烧（盘上 ' + gFrames + ' 帧）。重提一次、这次早点看表。')
        : ('这道门开着，等它渲到' + gSheet + '就会停下来。')));
  const gExitTxt = { confirm: '确认放行', timeout: '等超时', cancel: '取消' };
  const gRev = Number(g.rev || 0) || 0;
  const gLed = g.ledger || null;
  // P94：改一镜的入口。哪一镜的"关键文字"是哪一项，由镜头类型决定——
  // 给 quote 递一个 title 输入框，人改完不会生效（那一镜根本不画 title）。
  const KEY_FIELD = { title: 'title', kpi: 'cap', bars: 'title', line: 'title',
    steps: 'title', quote: 'text' };
  const patchRows = (g.can_patch ? shots : []).map((s, i) => {
    const k = KEY_FIELD[s.type] || 'title';
    const val = s[k] === null || s[k] === undefined ? '' : String(s[k]);
    // P96：按钮旁边写"改这镜会重采几镜"。越靠前的镜越贵（后面的全都要跟着重采），
    // 这个数不写出来，人只能靠猜，而猜错的代价是几十秒。
    const im = (g.patch_impact || [])[i] || null;
    const imTxt = (im && im.total)
      ? `动 ${im.resampled}/${im.total} 镜`
      : '';
    return `<tr>
      <td style="color:var(--fg3)">${i + 1}</td>
      <td>${esc(s.type || '')}</td>
      <td><input id="pv-${i}" value="${esc(val)}" style="width:100%"></td>
      <td><input id="pd-${i}" value="${Number(s.dur || 0).toFixed(1)}" style="width:100%"></td>
      <td style="white-space:nowrap">
        ${imTxt ? `<span class="meta-row" title="改这一镜要重采 ${im.resampled} 镜（第 ${i + 1} 镜到第 ${im.total} 镜），前面 ${i} 镜复用" style="margin-right:6px">${imTxt}</span>` : ''}
        <button class="btn" type="button" onclick="LanesUI.patchShot('${esc(job.id)}',${i + 1},'${k}')">改这一镜</button></td>
    </tr>`;
  }).join('');
  // 上一次改的结果要跨过"重画详情"活下来：openDetail 会把整块 DOM 换掉，
  // 只写在某个 div 里的话，人刷新完就看不到自己刚才改成了什么。
  const pn = S.patchNote && S.patchNote.id === job.id ? S.patchNote : null;
  const pnote = !pn ? '' : (pn.err
    ? `<div class="report bad" style="margin-top:8px">${esc(pn.err)}</div>`
    // P97：那句"门还在等确认"是当时的现场；人点了确认、片也出来了，它还挂在那儿就成了反话。
    : `<div class="report" style="margin-top:8px;color:var(--accent)">${esc(
        g.confirmed ? pn.text.replace('门还在等确认', '已确认，接着往下跑了')
                    : pn.text)}</div>`);
  // P95：最近一次改表的"改之前 / 改之后"。放在提示语下面——先读那句话，
  // 再看图；图是给"这一改到底变没变好"用的，不是给人一个个去找那一格的。
  const gCmp = g.compare_url || (pn && pn.cmp) || '';
  // P96：三格图不能还叫"改之前 / 改之后"——标题跟图里几格对上，人才不会数错版本。
  const cmpTitle = (Number(g.compare_panels || 0) >= 3)
    ? '这一镜第 1 版 / 上一版 / 现在（最近一次）'
    : '这一镜改之前 / 改之后（最近一次）';
  const cmpBlock = !gCmp ? '' : `<div style="margin-top:8px">
      <div class="meta-row" style="margin-bottom:4px">${cmpTitle}</div>
      <img src="${esc(gCmp)}" alt="改之前与改之后并排"
           style="width:100%;max-width:820px;border:1px solid var(--line);border-radius:8px">
    </div>`;
  // P131：并排画质（SSIM）挂在这儿。原话是「改完表就能立刻知道画质掉没掉」，
  // 但一条 run 目录里只留最后一次成片（final/E01.mp4），没有「上一版 mp4」可拿来
  // 跟新片比——所以不在详情页现算，改读长片基线那趟真并排留下来的账
  // （tests/lanes/long_baseline.py --compare 跑完会写 logs/long-baseline.json）。
  // 没有账就照实说没跑过，不拿"编码前后"那种假对比来充数。
  // 服务端把这份摘要挂在门块里（`gate.baseline`）——这一行本来就长在门块下面，
  // 放同一层少一层"字段在哪"的猜。两处都认，免得以后挪位置又断一次。
  const blSrc = d.baseline || g.baseline || null;
  const bl = (blSrc && blSrc.rows && blSrc.rows.length) ? blSrc : null;
  const blRows = bl ? bl.rows.filter((r) => r && r.ssim !== null
    && r.ssim !== undefined && Number(r.ssim) > 0) : [];
  const blBest = blRows.length
    ? blRows.slice().sort((a, b) => Number(b.ssim) - Number(a.ssim))[0] : null;
  // P132：先看"这条片子自己的上一版"。出片时会把上一版挪进 final/prev/（只留一小时），
  // 出片后当场算 SSIM 写进 codev_report.json 的 metrics.prev——
  // 这才是"这一改到底掉没掉画质"的直接答案；全局基线只是没跑并排时的兜底。
  // P132 补：codev 详情接口把 metrics 挂在 d.report.metrics 下（不是 d.metrics），
  // 原来那行读的是 d.metrics —— 真机上永远是 undefined，这一行一直退到全局基线。
  // 单测只验了"模板里有这句话"，验不出字段名对不对，这次是真机点开才发现的。
  const cmRec = (d.report && d.report.metrics) || d.codev_metrics
    || d.metrics || (g.metrics) || null;
  const prevRec = (cmRec && cmRec.prev) || null;
  let pvBlock = '';
  if (prevRec && prevRec.ssim !== null && prevRec.ssim !== undefined && Number(prevRec.ssim) > 0) {
    // P132 补：prev 可能是从同一个输出目录下**别的任务**复制来的（每次提交都新建
    // 任务目录，本目录第二次出片的情况很少），所以"上一版"这三个字不能一律套用。
    const pvFrom = prevRec.from_job
      ? `上一次出片（任务 ${esc(prevRec.from_job)}${prevRec.from_at ? ' · ' + esc(prevRec.from_at) : ''}）`
      : '上一版';
    // P133：留档口径照实说。以前这里硬写"prev 只留一小时"，但这一版可能填的是
    // off（出片即删）或 manual（30 天）——同一句话套在三种口径上就是三句假话。
    const _keep = String(prevRec.keep_mode || '');
    const pvKeep = _keep === 'off'
      ? '口径是出片即删，所以这一版的对照片没留下'
      : (_keep === 'manual'
        ? '口径是留 30 天，过几天回来还能翻到对照片'
        : 'prev 只留一小时，所以别指望明天还能翻到对比图');
    // P133：整片那个数只说"掉了没有"，这里跟上"掉在哪一镜"。
    // 但同表重渲（比如"这条挂了照原样再来一次"）逐镜都是 1.0000，那时点"第 1 镜"
    // 是假警报——所以先看是不是每一镜都一样，一样就说"实质没变"。
    const _worst = prevRec.worst || null;
    const _bsPre = (Array.isArray(prevRec.by_shot) ? prevRec.by_shot : [])
      .filter((r) => r && r.ssim !== null && r.ssim !== undefined);
    const _bsFlat = _bsPre.length > 0
      && _bsPre.every((r) => Number(r.ssim) >= 0.99995);
    const pvWorst = !(_worst && _worst.i) ? '' : (_bsFlat
      ? `<span style="color:var(--ok)"> · 逐镜都一样（${_bsPre.length} 镜），这一版实质没变</span>`
      : `<span style="color:var(--bad)"> · 掉得最多的是第 ${Number(_worst.i)} 镜（${Number(_worst.ssim).toFixed(4)}）</span>`);
    // P134：口径说的是"留多久"，但没人知道它占多少盘。一份 4K 整片 6 MB 级，
    // 实测 prev 里最多两份（试片 + 整片，同名字是覆盖写），所以这里报真数：
    // 「现占 X MB · N 份 / 上限 3 份」，超上限时被裁掉的名字也照实说。
    const _pdir = prevRec.dir || null;
    const _pMB = (Number((_pdir || {}).bytes || 0) / 1048576).toFixed(1);
    const _pN = Number((_pdir || {}).n || 0);
    const _pCap = Number((_pdir || {}).cap || 0);
    const _pTrim = (Array.isArray(prevRec.trimmed) ? prevRec.trimmed : []);
    // 「没记」不许说成「没有」：这条片是 P134 之前出的，账里根本没有 dir 这一格，
    // 那时 prev 里明明躺着对照片。写成"目录是空的"就是拿没算冒充没有——P132 那一课。
    const pvSize = !_pdir
      ? '；这条是早一版出的片，账里没记 prev 体积（重出一遍才有这个数）'
      : (_pN > 0
        ? `；prev 现占 ${_pMB} MB（${_pN} 份${_pCap ? ' / 最多留 ' + _pCap + ' 份' : ''}）`
          + (_pTrim.length ? `，这次裁掉了 ${esc(_pTrim.join('、'))}` : '')
        : '；prev 目录眼下是空的（对照片已被清掉或本来就取不到）');
    // 逐镜明细折叠着放：三镜片一眼能扫完，八镜片就会把这一行撑成一张表。
    // P134：每一镜做成可点——点了把成片播放器跳到这一镜起点（复用 P126-3 那个
    // `seekCodev`）。逐镜表原来只报"第 5 镜 0.9931"，人还得自己拖进度条去找第 5 镜；
    // 现在一眼能看出哪镜掉了，点一下就在耳朵边上。
    const _bs = Array.isArray(prevRec.by_shot) ? prevRec.by_shot : [];
    // P135：逐镜这一段花了多久、有没有因超预算停手。P134 放开到全镜以后，
    // 页面上只说"逐镜 8 镜全比"，没人知道这 8 镜值不值——真数在这儿：
    // 3 镜 1.2 秒，每镜约 0.4 秒，12 镜也就 5 秒级。有数才敢说"值得"。
    const _bsMs = Number(prevRec.by_shot_ms || 0);
    const _bsAll = Number(prevRec.by_shot_all || 0);
    const _bsDeg = !!prevRec.by_shot_degraded;
    const pvBsNote = _bsMs > 0
      ? `<span style="color:var(--fg3)"> · 逐镜这一段用掉 ${(_bsMs / 1000).toFixed(1)} 秒`
        + `（${_bs.length}${_bsAll && _bsAll !== _bs.length ? '/' + _bsAll : ''} 镜）</span>`
        + (_bsDeg
          ? `<span style="color:var(--warn)"> · 超预算提前停手：${esc(prevRec.by_shot_why || '')}</span>`
          : '')
      : '';
    const pvShotBlock = _bs.length ? `<details style="margin-top:4px">
        <summary style="cursor:pointer;color:var(--accent)">逐镜看（${_bs.length} 镜）${pvBsNote}</summary>
        <div class="meta-row" style="margin-top:4px">${_bs.map((r) => {
          const _t0 = Number(r.t0 || 0);
          const _txt = `第 ${Number(r.i)} 镜 ${_t0.toFixed(1)}s 起 ${Number(r.dur || 0).toFixed(1)}s · `
            + (r.ssim === null || r.ssim === undefined
              ? '<span style="color:var(--fg3)">比不了</span>'
              : `SSIM ${Number(r.ssim).toFixed(4)}`);
          return `<a href="javascript:void(0)" class="pv-seek"
            onclick="LanesUI.seekCodev(${_t0})"
            title="把成片跳到这一镜的起点（${_t0.toFixed(1)}s）听一下">${_txt}</a>`;
        }).join('<br>')}</div>
      </details>` : '';
    // P135：钉住这版 / 解钉。放在 prev 那句话尾巴上——人看着"1 份 / 最多留 3 份"
    // 决定"这一份要不要留着"的那一刻，按钮就在旁边。
    // 钉的状态要读**现读**的那三格（prev_pin_until / prev_pin_left / prev_pin_expired），
    // 不能只读 prevRec.pin：那是出片那一刻写进 codev_report.json 的快照，
    // 出片时还没钉，点完钉再开详情依旧写着"钉住这版 30 天"（真机踩过）。
    const _pinLive = (cmRec && cmRec.prev_pin_until)
      ? { until: String(cmRec.prev_pin_until || ''),
          days_left: Number(cmRec.prev_pin_left || 0),
          expired: !!cmRec.prev_pin_expired }
      : null;
    const _pin = _pinLive || prevRec.pin || null;
    const _pinnedNow = !!(_pin && !_pin.expired);
    const pvPin = _pN > 0
      ? ` · <a href="javascript:void(0)" class="pv-seek"
           onclick="LanesUI.pinPrev('${esc(job.id || '')}', ${_pinnedNow ? '0' : '30'})"
           title="${_pinnedNow
             ? '解钉：这一份不再受保护，下次清理时可以按上限裁掉'
             : '钉住：把 prev 里现存的成片保护 30 天，过期后仍按上限裁'}">${_pinnedNow
               ? '解钉（已钉到 ' + esc(_pin.until || '') + '）'
               : '钉住这版 30 天'}</a>`
      : '';
    pvBlock = `<div class="meta-row" style="margin-top:6px">
      并排画质：SSIM ${Number(prevRec.ssim).toFixed(4)}（这一版 vs ${pvFrom}）${pvWorst}
      <span style="color:var(--fg3)">· 出片时把对照片放到 final/prev/ 后当场算的，${pvKeep}${pvSize}${pvPin}</span>
    </div>${pvShotBlock}`;
  } else if (prevRec && prevRec.stashed === false) {
    pvBlock = `<div class="meta-row" style="margin-top:6px">
      并排画质：这一版没有上一版可比
      <span style="color:var(--fg3)">· ${esc(prevRec.why || '出片时 prev 目录里没有更早的成片（这是第一次出片，或上一版已过期清掉）')}</span>
    </div>`;
  } else if (prevRec && prevRec.ssim_why) {
    pvBlock = `<div class="meta-row" style="margin-top:6px">
      并排画质：这一版和上一版比不了
      <span style="color:var(--fg3)">· ${esc(prevRec.ssim_why)}</span>
    </div>`;
  }
  const blineBlock = pvBlock || `<div class="meta-row" style="margin-top:6px">
      并排画质：${blBest
        ? ('SSIM ' + Number(blBest.ssim).toFixed(4)
           + '（' + (Number(blBest.scale || 1) * 2) + 'K'
           + (blBest.hi ? ' 按镜 4K' : ' 整片') + '）')
        : '还没跑过两版并排，所以没有数'}
      <span style="color:var(--fg3)">· ${blBest
        ? (esc(bl.when || '') + ' 那趟并排留下的 · 同一张表、两个参数，比的是画质掉没掉')
        : '想有这一行：跑一次 tests/lanes/long_baseline.py --compare'}</span>
    </div>`;
  // P97：并排只给三格，改到第四版中间那两版就看不见了。这一块把这一镜留过的
  // 每一版都摆出来（折叠着，不占地方），要给"是不是改回去过"一个可查的答案。
  const gVers = Array.isArray(g.versions) ? g.versions : [];
  const verBlock = gVers.length > 1 ? `<details style="margin-top:8px">
      <summary style="cursor:pointer;color:var(--accent)">看全部 ${gVers.length} 版（第 ${g.versions_shot} 镜，从第一次改到现在）</summary>
      <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:6px">
        ${gVers.map((v) => `<img src="${esc(v.url)}" alt="第 ${v.ver} 版"
            title="第 ${v.ver} 版" style="width:150px;border:1px solid var(--line);border-radius:6px">`).join('')}
      </div></details>` : '';
  // P98：这一轮和上一轮的采样表并排——节奏变了没有，两张表一放就知道。
  const sampBlock = (g.sample_prev_url ? `<details style="margin-top:8px">
      <summary style="cursor:pointer;color:var(--accent)">和上一轮的采样表比一比（这一轮第 ${Number(g.sample_round || 1)} 轮 / 上一轮 ${Math.max(1, Number(g.sample_round || 1) - 1)}）</summary>
      <div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:6px">
        <figure style="margin:0"><img src="${esc(g.sample_prev_url)}" alt="上一轮采样表"
          style="width:340px;border:1px solid var(--line);border-radius:6px">
          <figcaption class="meta-row">上一轮</figcaption></figure>
        <figure style="margin:0"><img src="${esc(g.sample_url || '')}" alt="这一轮采样表"
          style="width:340px;border:1px solid var(--line);border-radius:6px">
          <figcaption class="meta-row">这一轮</figcaption></figure>
      </div></details>` : '');
  // P98：门的总览——每一轮开门/改哪几镜/出口，一张图看完整条任务。
  const tlBlock = (g.timeline_url ? `<details style="margin-top:8px">
      <summary style="cursor:pointer;color:var(--accent)">门的总览（每一轮）</summary>
      <img src="${esc(g.timeline_url)}" alt="门的每一轮总览"
        style="width:100%;max-width:820px;margin-top:6px;border:1px solid var(--line);border-radius:8px">
    </details>` : '');
  // P99/P100/P101：续渲那句话按"为什么"分开说。嵌套三元写到五层就开始漏括号，
  // 索性先算好字符串再塞进模板——这一处已经写歪过一次。
  const gTotal = Number((g.frames || {}).frames || 0);
  const gPrevStart = Number(g.render_prev_start || 0);
  let whyBlock = '';
  if (g.render_why === 'none') {
    const whyNote = g.render_note || (Number(g.patches || 0) > 0
      ? '这一轮改完的内容和上一趟一模一样（柱子的值是占比，改到 0–1 以外不会生效）'
      : '每一镜都和上一趟一样，帧也齐');
    whyBlock = `<div class="meta-row" style="margin-top:6px;color:var(--ok)">这一趟<b>一帧没渲</b>：${esc(whyNote)}。</div>`;
  } else if (g.render_why === 'prefix') {
    whyBlock = `<div class="meta-row" style="margin-top:6px;color:var(--warn)">本来能续渲，被<b>前缀点数</b>打回整段：${esc(g.render_note || '起点之前的帧缺了')}。</div>`;
  } else if (g.render_why === 'stale') {
    whyBlock = `<div class="meta-row" style="margin-top:6px;color:var(--warn)">本来能续渲，被<b>前缀像素</b>打回整段：${esc(g.render_note || '前面那些帧的内容不是这一版画出来的')}。</div>`;
  } else if (g.render_why === 'scene') {
    const extra = (gPrevStart > 0 && gTotal > 0)
      ? `（这一趟得造 ${gTotal} 帧，上一趟只造了 ${gTotal - gPrevStart} 帧）` : '';
    whyBlock = `<div class="meta-row" style="margin-top:6px;color:var(--warn)">画帧的代码改过了，<b>整段重造</b>：${esc(g.render_note || '表没变，但画法变了')}${extra}。</div>`;
  } else if (g.render_why === 'full') {
    // P102：整段重造也可能是"起点算出来就是第 0 帧"（改了第 1 镜 / 盘上帧不齐）。
    // 只写"整段重造"等于没说，得把账里的那句原因一起摆出来。
    whyBlock = `<div class="meta-row" style="margin-top:6px">这一趟<b>整段 ${gTotal || ''} 帧全造</b>${g.render_note ? `：${esc(g.render_note)}` : '（没有可复用的前缀）'}。</div>`;
  } else if (Number(g.render_start || 0) > 0) {
    // P102：续渲前比过几个点、其中几个判不了，也要说出来——"查过了"和"查不了"不一样。
    const probeTxt = g.render_note
      ? ` <span style="color:${/判不了/.test(g.render_note) ? 'var(--warn)' : 'var(--fg3)'}">· ${esc(g.render_note)}</span>`
      : '';
    whyBlock = `<div class="meta-row" style="margin-top:6px">这次是从第 <b>${g.render_start}</b> 帧续渲的（改的是第 ${g.render_from_shot} 镜），前面那 ${g.render_start} 帧没重渲${g.render_saved_pct != null ? `，省 ${g.render_saved_pct}%` : ''}。${probeTxt}</div>`;
  }
  // P101：内核指纹常态化。不是只在"变了"的时候才说——平时就该能一眼看到现在跑的是哪一版画法。
  if (g.scene_sig) {
    const nowTxt = g.scene_sig_same
      ? '<span style="color:var(--ok)">· 与当前代码一致</span>'
      : (g.scene_sig_now
        ? `<span style="color:var(--warn)">· 当前代码是 <code>${esc(String(g.scene_sig_now).slice(0, 6))}</code>，下一趟会整段重造</span>`
        : '');
    whyBlock += `<div class="meta-row" style="margin-top:6px">画帧内核 <code>${esc(String(g.scene_sig).slice(0, 6))}</code> ${nowTxt}</div>`;
  }
  // P101：源表被迁移过（越界柱值写回 0–1）不能只留在 C1 那一步的说明里——跑完就查不到了。
  if ((g.migrations || []).length) {
    const mList = g.migrations.slice(-3).map(m =>
      `第 ${m.round} 轮：${(m.notes || []).join('、')}`).join('；');
    whyBlock += `<div class="meta-row" style="margin-top:6px;color:var(--warn)">源表迁移过 ${g.migrations.length >= 3 ? '至少 3' : g.migrations.length} 次（越界柱值写回 0–1）：${esc(mList)}</div>`;
  }
  // P103：帧号可点。账上写"第 120 帧对不上"，人只能信；能点开看那一帧，
  // 才叫"核过"。帧图目录由后端给（frames_url），前端只负责拼五位帧号。
  const frBase = String(g.frames_url || '');
  const frExt = String(g.frame_ext || 'jpg');
  const frameHref = (idx) => (frBase && idx !== null && idx !== undefined && idx !== '')
    ? `${frBase}${String(idx).padStart(5, '0')}.${frExt}` : '';
  const frameLink = (idx, label) => {
    const u = frameHref(idx);
    const t = label || ('第 ' + idx + ' 帧');
    // P104：带 data-frame，好让探活失败时把这一批链接统一退成纯文本。
    return u ? `<a href="${esc(u)}" target="_blank" rel="noopener" data-frame="1"
      style="color:var(--accent);text-decoration:underline">${esc(t)}</a>` : esc(t);
  };
  // P103：这一趟前缀比过哪几个点——一条条摆出来，不塞进一句话里。
  // "判不了"的点也摆，格式与"对"的点一样，只是标记不同；藏起来就等于假装查过。
  let probeBlock = '';
  const pChecked = Array.isArray(g.render_checked) ? g.render_checked : [];
  const pUnclear = Array.isArray(g.render_unclear) ? g.render_unclear : [];
  if (pChecked.length) {
    const cell = (c) => {
      const ok = c.ok;
      const mark = ok === true
        ? '<span style="color:var(--ok)">对上了</span>'
        : (ok === null || ok === undefined
          ? '<span style="color:var(--warn)">判不了</span>'
          : '<span style="color:var(--bad)">不一样</span>');
      // P113：比点可反查——帧号旁边写清"第几镜、第几秒"，再给一颗
      // 「只比这一点」的按钮：整批重比 22 个点要几十秒，只关心这一帧时不该被绑着等。
      const where = (c.shot != null)
        ? `第 ${c.shot} 镜 · ${Number(c.t).toFixed(2)}s` : '—';
      const one = (c.idx !== null && c.idx !== undefined)
        ? `<button class="ghost" type="button" style="font-size:12px;padding:1px 6px"
             onclick="LanesUI.probeOne('${esc(job.id)}',${Number(c.idx)})"
             title="只探这一帧（其余不动），结论照样落盘">只比这点</button>` : '';
      return `<tr><td>${frameLink(c.idx)}</td>
        <td style="color:var(--fg3);width:150px">${esc(where)}</td>
        <td style="width:86px">${mark}</td>
        <td style="width:70px;color:var(--fg3)">${c.grad != null ? esc(String(c.grad)) : '—'}</td>
        <td style="width:92px">${one}</td></tr>`;
    };
    probeBlock = `<details style="margin-top:8px" open>
      <summary style="cursor:pointer;color:var(--accent)">这一趟比过 ${Number(g.render_checked_n || pChecked.length)} 个点${pUnclear.length ? `，其中 ${pUnclear.length} 个判不了` : ''}</summary>
      ${/* P107：探活从"进详情自动跑一次"变成"随时能再跑一次"。
            帧目录被清理、任务被挪走以后，页面不会自己再验；给个按钮 + 上次探的时间，
            人才知道"现在这句'打不开'是几分钟前的，还是这一屏的空话"。 */''}
      <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:6px">
        <button class="btn" type="button" onclick="LanesUI.probeNow('${esc(job.id)}')"
          title="重新取一遍这几帧的图，验证链接还开得开；结论会落盘，列表行说同一句话">🔍 再探一次</button>
        <span class="meta-row" id="probeAliveAt">${aliveAtText(job.id)}</span>
      </div>
      ${/* P112：这一趟比的到底是哪几帧。门里人盯着看的那一帧就在这份清单里——
            看过的和查过的是同一批，才敢说"我查过你看到的那一帧"。
            清单（出片后逐点比对用）和上面这一屏探活抽的点不是一回事：探活只摸几帧看
            链接开不开得开，清单是 22 点的全集。两句必须分开说，否则"比过 4 个点"和
            "按清单比 22 个点"摆在一起像自相矛盾。 */''}
      ${(() => {
        const pk = (g && typeof g.probe_picks === 'object') ? g.probe_picks : null;
        if (!pk || !Number(pk.n)) return '';
        const head = Array.isArray(pk.first) && pk.first.length
          ? `（头几个：第 ${pk.first.map((x) => Number(x)).join('、')} 帧）` : '';
        return `<div class="meta-row" style="margin-top:6px">出片后逐点比对的清单一共 ${Number(pk.n)} 个点${head}${
          pk.at ? `，落在 ${esc(String(pk.at))}` : ''}。上面这一屏探活只是从里面摸了几帧看链接通不通。
          清单里含每镜门里那一帧——看过的和查过的是同一批。</div>`;
      })()}
      <table class="cues" style="margin-top:6px">
        <thead><tr><th style="width:120px">帧（可点开看）</th><th style="width:150px">哪一镜 / 第几秒</th>
          <th style="width:86px">结果</th><th style="width:70px">结构度</th><th style="width:92px">单独验</th></tr></thead>
        <tbody>${pChecked.map(cell).join('')}</tbody>
      </table>
      ${pUnclear.length ? `<div class="meta-row" style="margin-top:6px;color:var(--warn)">判不了 = 那几帧基本同色，指纹算两次都可能不同。不按"对"算，也不按"错"算——这一镜中间到底换没换，得靠人眼。</div>` : ''}
    </details>`;
  }
  // P103：每镜抽了几个点。抽点按镜长自适应以后，"这镜抽 3 个、那镜抽 8 个"是正常的，
  // 不写出来会被当成漏抽。
  const pPlan = Array.isArray(g.probe_plan) ? g.probe_plan : [];
  const pCap = (g.probe_cap && typeof g.probe_cap === 'object') ? g.probe_cap : {};
  if (pPlan.length) {
    const rows = pPlan.map(r => `<tr>
      <td style="width:40px;color:var(--fg3)">${r.shot}</td>
      <td style="width:74px">${esc(r.type || '')}</td>
      <td>第 ${r.f0}–${Math.max(r.f0, (r.f1 || 1) - 1)} 帧</td>
      <td style="width:90px">${r.count} 个</td>
      <td style="width:90px;color:var(--fg3)">步长 ${r.step}</td></tr>`).join('');
    probeBlock += `<details style="margin-top:8px">
      <summary style="cursor:pointer;color:var(--accent)">每镜抽几个点（按镜长自适应，2–8 个）
        ${pCap.max ? `· 整段 ${pCap.total} 点 / 上限 ${pCap.max}${pCap.floor ? `（镜头太多，已压到每镜 ${pCap.floor_to || 2} 点下限，仍超）` : (pCap.capped ? `（按上限压过${Number(pCap.floor_to) === 1 ? '，已降到每镜 1 点' : ''}）` : '')}` : ''}</summary>
      ${/* P106：每镜 1 点这一档的代价必须写在开关旁边，不能只在文档里说。
            只写"已降到每镜 1 点"听起来像省了，实际是"这一镜中间换没换看不出来"。 */''}
      ${Number(pCap.floor_to) === 1 ? `<div class="meta-row" style="margin-top:6px;color:var(--warn)">
        ⚠ 已开到每镜 1 点：每镜只留一个参考帧，<b>这一镜中间换没换看不出来</b>。
        只有在镜头太多、上限守不住时才该这样，出片前请自己过一眼时间线。</div>` : ''}
      <table class="cues" style="margin-top:6px">
        <thead><tr><th>镜</th><th>类型</th><th>帧区间</th><th>抽点</th><th>步长</th></tr></thead>
        <tbody>${rows}</tbody>
      </table></details>`;
  }
  // P103：CODEV.md 的卡片——第一屏就摆，不再让人去各处拼"这片子几秒几镜"。
  const mdCard = Array.isArray(g.md_card) ? g.md_card.filter(Boolean) : [];
  const mdBlock = mdCard.length ? `<div class="qc" id="filmBlock" style="margin-top:12px">
      <div class="qc-h">🧾 这条片子
        <span class="grow"></span>
        ${g.md_url ? `<a href="${esc(g.md_url)}" target="_blank" rel="noopener" style="color:var(--accent)">CODEV.md</a>` : ''}</div>
      <ul class="qc-list">${mdCard.map(x => '<li>' + esc(String(x)) + '</li>').join('')}</ul>
    </div>` : '';
  // P104：把"判不了"落到轴上。清单回答"哪几帧判不了"，轴回答"这几帧在片子的哪儿"——
  // 第 90 帧听起来无所谓，画在 6 秒处才知道那正是第二镜开头。
  // 轴上只画这一趟真比过的点：没比过的也点上，就成了"每帧都查过"的假证据。
  let axisBlock = '';
  // P108：门阶段也要有轴。原来这里要求 `pChecked.length`，可"这一趟比过哪些点"是出片
  // 之后才有的账——门停着的时候 24 镜任务一镜只抽 1 点（带底纹那种），页面上根本看不到，
  // P107 只好发示意图。改成：有比点就画比点，没有就按抽点计划画块。
  if (pPlan.length) {
  const hasChecked = pChecked.length > 0;
  // P109：门前把"这一趟会花多少"写出来。只报"计划 24 个点"，人不知道离上限还有多远，
  // 改到第几遍才会撞上限只能自己猜。这里直接给剩余额度，压到下限还超也照实说。
  const pCap = (g.probe_cap && typeof g.probe_cap === 'object') ? g.probe_cap : null;
  const pPlanSum = pPlan.reduce((a, r) => a + (Number(r.count) || 0), 0);
  let capTxt = '';
  if (pCap && Number(pCap.max) > 0) {
    const capMax = Number(pCap.max);
    const capFloor = Number(pCap.floor_to || 0);
    if (pCap.floor || pPlanSum > capMax) {
      capTxt = `，已经压到每镜 ${capFloor || 1} 点还超上限 ${capMax} 点（再多也不压了，再压就等于不查中间帧）`;
    } else if (pPlanSum >= capMax) {
      capTxt = `，已经贴到上限 ${capMax} 点`;
    } else {
      capTxt = `，上限 ${capMax} 点、还能再放 ${capMax - pPlanSum} 点`;
    }
  }
  // P105：总帧数在 payload 顶层的 frames 段（d.frames），**不在** gate 段。
  // 之前这里读 g.frames 一直是 undefined，靠抽点计划的末帧兜底才没露馅；
  // 现在探活要按真实帧数取首/中/末三点，写错就变成"只探第 0 帧"。
  const axTotal = Math.max(1, Number((d.frames || {}).frames || 0)
    || Number((pPlan[pPlan.length - 1] || {}).f1 || 0));
  const segs = pPlan.map((r) => {
      const f0 = Number(r.f0 || 0), f1 = Number(r.f1 || 0);
      const w = Math.max(0.6, (f1 - f0) / axTotal * 100);
      const dots = pChecked.filter((c) => Number(c.idx) >= f0 && Number(c.idx) < f1).map((c) => {
        const left = ((Number(c.idx) - f0) / Math.max(1, f1 - f0)) * 100;
        const col = c.ok === true ? 'var(--ok)'
          : ((c.ok === null || c.ok === undefined) ? 'var(--warn)' : 'var(--bad)');
        const st = c.ok === true ? '对上了'
          : ((c.ok === null || c.ok === undefined)
            ? ('判不了（结构度 ' + (c.grad != null ? c.grad : '?') + '）')
            : '和上一趟不一样');
        return `<i data-frame-dot="1" title="第 ${esc(String(c.idx))} 帧 · ${esc(st)}"
          style="position:absolute;left:${left.toFixed(2)}%;top:50%;width:7px;height:7px;margin:-3.5px 0 0 -3.5px;border-radius:50%;background:${col}"></i>`;
      }).join('');
      // P107：每镜只有 1 个点的镜加浅色底纹。这种镜只能证明"这一镜有画"，
      // 证明不了"中间没换过"——底纹是提醒，别把 1 点当查过了。
      const onePt = Number(r.count) === 1;
      return `<div style="position:relative;flex:0 0 ${w.toFixed(2)}%;border-right:1px solid var(--line)${onePt ? ';background:#1b2b3d' : ''}"
        ${onePt ? 'title="这一镜只抽了 1 个点：中间换没换看不出来"' : ''}>
        ${dots}
        <span style="position:absolute;left:4px;bottom:0;font-size:10px;color:var(--fg3)">${esc(String(r.shot))}${onePt ? ' · 1 点' : ''}</span></div>`;
    }).join('');
    // P105：轴下面再压一条底色带，回答"这一轮到底在哪儿动了手"。
    // 只画比点的话，人会以为整段都重渲过；只写一句"续渲自第 180 帧"，人又得自己算位置。
    const rStart = Math.max(0, Number(g.render_start || 0));
    const rWhy = String(g.render_why || '');
    let axBand = '';
    if (!hasChecked && !rWhy) {
      // 门前：这一轮还没渲过整段，别照着"整段都重渲了（绿）"去画——那是假的。
      axBand = `<div class="meta-row" style="margin-top:6px">这一轮还没出片：上面这块是按<b>抽点计划</b>画的，
        带底纹的镜只抽 1 个点（中间换没换看不出来）；真比过的点等出片后再画上来。</div>`;
    } else if (rWhy === 'none') {
      axBand = `<div style="height:8px;border-radius:4px;margin-top:6px;background:#39414d"
        title="这一轮一帧没渲（内容没变）"></div>
        <div class="meta-row" style="margin-top:4px">这一轮一帧没渲：整段都是上一版留下的帧（灰）。</div>`;
    } else if (rStart > 0 && rStart < axTotal) {
      const cw = Math.max(0, Math.min(100, rStart / axTotal * 100));
      axBand = `<div style="display:flex;height:8px;border-radius:4px;overflow:hidden;margin-top:6px;background:#0b0f14">
          <i style="flex:0 0 ${cw.toFixed(2)}%;background:#39414d"></i>
          <i style="flex:1 1 auto;background:var(--ok);opacity:.55"></i></div>
        <div class="meta-row" style="margin-top:4px">这一轮：前 ${rStart} 帧是上一版留下的（灰），
          从第 ${rStart} 帧往后 ${Math.max(0, axTotal - rStart)} 帧重渲（绿）。</div>`;
    } else {
      axBand = `<div style="height:8px;border-radius:4px;margin-top:6px;background:var(--ok);opacity:.55"
        title="这一轮整段都重渲了"></div>
        <div class="meta-row" style="margin-top:4px">这一轮整段都重渲了（绿）。</div>`;
    }
    // P106：轴下面再压一条累计带——回答"这条片子一共烧了多少"。
    // 上面那条只算这一轮：改到四十多轮的任务，每一轮单看都便宜，加起来才是代价。
    const cum = (g.render_cum && typeof g.render_cum === 'object') ? g.render_cum : null;
    let cumBand = '';
    if (cum && Number(cum.rounds) > 0 && Number(cum.frames) > 0) {
      const cp = Math.max(0, Math.min(100, Number(cum.rendered) / Number(cum.frames) * 100));
      // P107：三段拆开。只摆"真渲 / 复用"两段，人会以为复用都是省下来的，
      // 其实还有整轮没进渲染的（改完表直接放行）。缺账轮也要能点名，不能只报个数。
      const noR = Array.isArray(cum.no_render) ? cum.no_render : [];
      cumBand = `<div style="display:flex;height:5px;border-radius:3px;overflow:hidden;margin-top:4px;background:#0b0f14"
          title="累计：${Number(cum.rounds)} 轮里真渲 ${Number(cum.rendered)} 帧、续渲继承 ${Number(cum.copied)} 帧">
          <i style="flex:0 0 ${cp.toFixed(2)}%;background:var(--ok);opacity:.42"></i>
          <i style="flex:1 1 auto;background:#39414d"></i></div>
        <div class="meta-row" style="margin-top:4px">累计三段：真渲 <b>${Number(cum.rendered)}</b> 帧 ·
          续渲继承 <b>${Number(cum.copied)}</b> 帧 ·
          ${noR.length ? `<b>${noR.length}</b> 轮一帧没渲` : '没有一帧没渲的轮'}
          ${cum.pct != null ? `（真渲占 ${cum.pct}%）` : ''}。
          <span style="color:var(--fg3)">上面那条只算这一轮，这条算所有轮次加起来。</span></div>
        ${noR.length ? `<details style="margin-top:4px">
          <summary style="cursor:pointer;color:var(--accent)">哪 ${noR.length} 轮没有渲染账（点开看是哪几轮）</summary>
          <div class="meta-row" style="margin-top:4px">第 ${noR.join('、')} 轮。
            这几轮门开过、也记了改表，但没有留下渲染事件——要么改完表没往下走，
            要么那一轮是在旧服务里做的、账没落盘。累计的 ${Number(cum.rounds)} 轮只算有渲染账的那些。
            ${/* P111：对账是生成报告那一刻算的。归档账后来补齐了，这结论不会自己变——
                  所以给一个就地重算的入口，不用重启服务、也不用关掉详情再开一次。 */''}
            <span class="gap-recheck" data-jid="${esc(job.id)}" role="button"
              style="color:var(--accent);cursor:pointer;text-decoration:underline">再对一次账</span>
            <span class="gap-recheck-msg" style="color:var(--fg3)"></span></div>
          ${Array.isArray(cum.gap_detail) && cum.gap_detail.length ? `<ul class="qc-list" style="margin-top:6px">${
            cum.gap_detail.map((g) => `<li>第 ${Number(g.round)} 轮：${esc(String(g.text || '—'))}${
              g.last ? `<span style="color:var(--fg3)">（最近一条 ${esc(String(g.last))}）</span>` : ''}${
              g.guess ? `<div style="color:var(--warn,#e0a63a);margin-top:2px">推断：${esc(String(g.guess))}</div>` : ''}${
              /* P110：推断是猜的，出口是账上写的。两句并排，猜歪的当场能看出来。
                 `odds` 用红色——那是"推断和事实对不上"，不是"多一条说明"。
                 P111：这一行带轮号，供「再对一次账」就地替换。 */
              g.exit_check ? `<div class="gap-exit-check" data-gap-round="${Number(g.round)}"
                style="color:${g.exit_verdict === 'odds' ? 'var(--bad)' : 'var(--fg3)'};margin-top:2px">对账：${esc(String(g.exit_check))}</div>` : ''}</li>`).join('')
          }</ul>` : ''}
        </details>` : ''}
        ${Number(cum.span) ? `<div class="meta-row" style="margin-top:4px">按帧号去重：整段
          ${Number(cum.span)} 帧里，真算过 <b>${Number(cum.rendered_span)}</b> 帧、
          曾被续渲继承 <b>${Number(cum.copied_span)}</b> 帧
          <span style="color:var(--fg3)">（上面那两个数是各轮相加的工作量，不是覆盖——三轮各 465 帧相加是 1395，可整段只有 465 帧）</span>。</div>` : ''}
        ${(() => {
          /* P110：覆盖到什么时候。"算过"是累计的：四十几轮的任务里，
             有些帧可能只在第一轮算过，之后再没被真算过——它当然还在"算过"里，
             但早就不作数了。这里按帧报"最后一次真算是什么时候"。 */
          const cw = (cum && typeof cum.cover_when === 'object') ? cum.cover_when : null;
          if (!cw || !Number(cw.frames) || !cw.newest) return '';
          const bits = [];
          bits.push(`${Number(cw.frames)} 帧里 ${Number(cw.done)} 帧被真算过`);
          if (Number(cw.never)) bits.push(`${Number(cw.never)} 帧只在继承来的前缀里出现过`);
          if (cw.oldest) bits.push(`最久没被重算的是 <b>${Number(cw.oldest_n)}</b> 帧，最后一次真算在 ${esc(String(cw.oldest))}`);
          bits.push(`最后一趟真算覆盖 <b>${Number(cw.newest_n)}</b> 帧（${esc(String(cw.newest))}）`);
          return `<div class="meta-row" style="margin-top:4px">覆盖到什么时候：${bits.join('；')}。</div>`;
        })()}
        ${(() => {
          /* P111：每镜最后一算。整段那句"最后一趟 285 帧"看不出是哪几镜被重算——
             改表往往只动一镜，人真正想知道的是"我改过的那一镜重算了没有"。
             最旧的那一镜标出来，它就是"改完表之后可能还对不上"的那一镜。 */
          const cb = (g && typeof g.cover_by_shot === 'object') ? g.cover_by_shot : null;
          if (!cb || !Array.isArray(cb.rows) || !cb.rows.length) return '';
          const worst = cb.worst && cb.worst.shot ? Number(cb.worst.shot) : 0;
          return `<details style="margin-top:4px">
            <summary style="cursor:pointer;color:var(--accent)">每镜最后一次真算是什么时候（点开看 ${cb.rows.length} 镜）</summary>
            ${cb.text ? `<div class="meta-row" style="margin-top:4px">${esc(String(cb.text))}</div>` : ''}
            <table class="cues" style="margin-top:4px">
              <thead><tr><th style="width:60px">镜</th><th style="width:88px">帧数</th>
                <th style="width:110px">真算过的帧</th><th style="width:170px">最后一次改表</th>
                <th>最后一次真算</th><th style="width:160px">补算</th></tr></thead>
              <tbody>${cb.rows.map((r) => `<tr${
                r.stale ? ' style="color:var(--bad)"'
                        : (Number(r.shot) === worst ? ' style="color:var(--warn,#e0a63a)"' : '')}>
                <td>${Number(r.shot)}${Number(r.shot) === worst ? ' · 最旧' : ''}</td>
                <td>${Number(r.frames)}</td>
                <td>${Number(r.covered)}${Number(r.never) ? ` <span style="color:var(--fg3)">（${Number(r.never)} 帧没算过）</span>` : ''}</td>
                ${/* P112：改过几次、最后一次改在什么时候，跟「最后一次真算」并排看——
                      两个时刻谁在后，一眼就能判这镜的画面还作不作数。没有改表就写「没改过」，
                      而不是留空让人分不清"没改"和"这版没记"。 */''}
                <td>${r.patched_at
                    ? `${esc(String(r.patched_at))}<div style="color:var(--fg3)">改 ${Number(r.patched_n || 0)} 次</div>`
                    : '<span style="color:var(--fg3)">没改过</span>'}</td>
                <td>${r.last_at ? esc(String(r.last_at)) : '<span style="color:var(--fg3)">一次没真算过</span>'}${
                  r.stale ? `<div style="margin-top:2px">改过表但没重算${r.patched_at ? `（改于 ${esc(String(r.patched_at).slice(5, 16))}）` : ''}</div>` : ''}</td>
                ${/* P113：stale 那一行就地补算——从这一镜的起始帧续渲到片尾，
                      不用回门里重开一趟。按钮只在 stale 行出现：没改过的镜点了也是白烧。
                      后台跑，页面点完立刻回话，跑完刷新可见。
                      P116：回话不再塞在「补算」这一格里。那格只有 140px，一句
                      "第 1 轮已等 200 秒还没跑完…"要折成三行，读着像报错。改成
                      在该行下面单独挂一整行（colspan 6），一句话一行铺开。 */''}
                <td>${r.stale
                    ? `<button class="ghost" type="button" style="font-size:12px;padding:1px 6px"
                         onclick="LanesUI.rerenderShot('${esc(job.id)}',${Number(r.shot)})"
                         title="从这一镜开头续渲到片尾，只重造这一镜及之后的帧">补算这一镜</button>`
                    : '<span style="color:var(--fg3)">—</span>'}</td>
              </tr>${r.stale
                ? `<tr class="rr-line"><td colspan="6" data-rr-msg="${esc(job.id)}-${Number(r.shot)}"
                     style="padding:2px 0 6px 0;font-size:12px;line-height:1.5;color:var(--warn);white-space:normal"></td></tr>`
                : ''}`).join('')}</tbody>
            </table>
          </details>`;
        })()}`;
    }
    axisBlock = `<div class="qc" id="axisBlock" style="margin-top:12px">
      <div class="qc-h">${hasChecked ? '📏 比过的点落在片子的哪儿' : '📏 这一趟打算在片子的哪儿抽点'}
        <span class="grow"></span>
        ${hasChecked ? `<span class="meta-row"><span style="color:var(--ok)">●</span> 对上了 ·
          <span style="color:var(--warn)">●</span> 判不了 ·
          <span style="color:var(--bad)">●</span> 不一样</span>` : `<span class="meta-row">按计划抽点（还没出片）</span>`}</div>
      <div style="display:flex;height:26px;border:1px solid var(--line);border-radius:6px;margin-top:8px;background:#0b0f14">
        ${segs}
      </div>
      ${axBand}
      ${cumBand}
      <div class="meta-row" style="margin-top:6px">整段 ${axTotal} 帧，横条按帧数分镜；${hasChecked
        ? `只画这一趟真比过的 ${pChecked.length} 个点，没比过的地方不画（画满就成了"每帧都查过"的假证据）。`
        : `门前还没有比过的点，这里只画计划：共 ${pPlan.length} 镜、计划 ${pPlan.reduce((a, r) => a + (Number(r.count) || 0), 0)} 个点${capTxt}。`}</div>
    </div>`;
  }
  // P107：历史判不了的点，「当时 vs 现在」并排贴出来。
  // 只有改表重采过、留下旧快照的帧才有左图；没有的那几帧不在这里出现，
  // 也不拿现在的图冒充当时——索引里写的是"当时的图没留档"。
  let covBlock = '';
  const pCmp = Array.isArray(g.cover_compare) ? g.cover_compare : [];
  // P110：留档审计。以前只有"有旧图的那几帧"并排贴出来，没旧图的干脆不出现——
  // 于是"看不见"被读成"没问题"。现在把"哪几帧有档、哪几帧只有结构度"一次数清。
  const pAud = (g.archive_audit && Number(g.archive_audit.total) > 0) ? g.archive_audit : null;
  // P111：留档一览——把每个判不了的点摆成一张附表（左旧右新）。
  // 以前只有"有旧图的那几帧"各贴一张大图，五个点就要滚五屏；一张附表一眼能扫完。
  const pSheet = (g.archive_sheet && g.archive_sheet.url) ? g.archive_sheet : null;
  if (pCmp.length || pAud || pSheet) {
    const audRows = (pAud && Array.isArray(pAud.rows)) ? pAud.rows : [];
    const noOld = audRows.filter((r) => !r.has_old);
    covBlock = `<div class="qc" id="covBlock" style="margin-top:12px">
      <div class="qc-h">🖼 历史判不了的点：当时 vs 现在
        <span class="grow"></span>
        <span class="meta-row">左＝旧快照 · 右＝盘上现在这一帧</span></div>
      ${pAud && pAud.text ? `<div class="meta-row" style="margin-top:6px">留档审计：${esc(String(pAud.text))}</div>` : ''}
      ${noOld.length ? `<div class="meta-row" style="margin-top:4px">没有旧档的那几帧：
        ${noOld.map((r) => `第 ${Number(r.idx)} 帧`).join('、')}
        <span style="color:var(--fg3)">（改表重采只给被重采的那一帧留图，这几帧只能看结构度）</span></div>` : ''}
      ${(pAud && audRows.length) ? `<details style="margin-top:4px">
        <summary style="cursor:pointer;color:var(--accent)">逐帧看留了几份旧图</summary>
        <table class="cues" style="margin-top:4px">
          <thead><tr><th style="width:88px">帧号</th><th style="width:70px">旧图份数</th><th>都是哪几版</th></tr></thead>
          <tbody>${audRows.map((r) => `<tr>
            <td>${Number(r.idx)}</td>
            <td>${Number(r.n) || 0}</td>
            <td>${(r.vers && r.vers.length) ? r.vers.map((v) => 'v' + String(v).padStart(2, '0')).join('、') : '<span style="color:var(--fg3)">没有旧档</span>'}</td>
          </tr>`).join('')}</tbody>
        </table>
      </details>` : ''}
      ${pSheet ? `<div style="margin-top:8px">
        <div class="meta-row">留档一览：一帧一格，左旧右新
          · 留档 ${Number(pSheet.total)} 帧${pSheet.cap ? ` / 上限 ${Number(pSheet.cap)} 行` : ''}
          ${pSheet.truncated
            ? ` · <span style="color:var(--warn)">这张只画了前 ${Number(pSheet.drawn)} 行</span>`
            : ` · 全部画下（${Number(pSheet.drawn)} 行）`}
          <span style="color:var(--fg3)">· 灰格＝当时没留图</span></div>
        <a href="${esc(pSheet.url)}" target="_blank" rel="noopener"><img src="${esc(pSheet.url)}"
          style="max-width:100%;margin-top:4px;border:1px solid var(--line);border-radius:6px"
          alt="历史判不了的点一览"></a></div>` : ''}
      ${pCmp.map((c) => `<div style="margin-top:8px">
        <div class="meta-row">第 ${esc(String(c.idx))} 帧 · 当时结构度
          <b>${c.old == null ? '—' : esc(String(c.old))}</b> → 现在
          <b style="color:var(--ok)">${c.now == null ? '—' : esc(String(c.now))}</b></div>
        ${c.src ? `<div class="meta-row" style="color:var(--fg3)">左图这一份是：${esc(String(c.src))}</div>` : ''}
        <a href="${esc(c.url)}" target="_blank" rel="noopener"><img src="${esc(c.url)}"
          style="max-width:100%;margin-top:4px;border:1px solid var(--line);border-radius:6px"
          alt="第 ${esc(String(c.idx))} 帧 当时 vs 现在"></a></div>`).join('')}
    </div>`;
  }
  const gateBlock = (g.required || g.waiting || g.stale || g.can_reopen) ? `
    <div class="qc ${g.waiting ? 'warn' : (g.stale ? 'bad' : '')}" style="margin-top:12px">
      <div class="qc-h">⏸ ${g.stale ? '门断了' : '接触表当门'}
        <span class="grow"></span>
        <span>${g.stale ? '门已失效' : (g.confirmed ? '已确认' : (g.waiting ? '正在等确认' : (g.state === 'timeout' ? '等超时' : '未确认')))}</span></div>
      <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap">
        ${g.waiting && !g.confirmed ? `<button class="btn-primary" type="button"
            onclick="LanesUI.confirmGate('${esc(job.id)}')"
            title="给这条任务点头：确认接触表没问题，继续烧整段">✅ 继续烧整段</button>` : ''}
        ${g.can_reopen ? `<button class="btn" type="button"
            onclick="LanesUI.reopenGate('${esc(job.id)}')"
            title="出片后还能改：收走旧门票，重新采样、重新等一次门，再渲整段">🔁 重开门</button>` : ''}
        <span class="meta-row">${gSentence}</span>
      </div>
      ${g.stale ? `<div class="report bad" style="margin-top:8px">${esc(g.stale_note || '门是半路断的，点确认也不会继续。')}</div>` : ''}
      ${Number(g.reopen_count || 0) > 0 ? `<div class="meta-row" style="margin-top:6px">这条任务已经重开过 ${g.reopen_count} 次门（每次都重新采样、重新等确认）。现在是第 ${Number(g.round || 1)} 轮，上一轮的账收在 <code>${esc(g.prev_gate || '—')}</code>，导出时只看这一轮。</div>` : ''}
      ${pnote}
      ${cmpBlock}
      ${blineBlock}
      ${sampBlock}
      ${/* P99：续渲那句话按"为什么"分几种说法：一帧没渲 / 前缀缺帧 / 前缀末帧对不上 / 内核变了 / 从第 N 帧续渲。
            只说"从第 0 帧续渲"等于什么都没说，人还以为省了。字符串在上面的 whyBlock 里算好。 */''}
      ${whyBlock}
      ${probeBlock}
      ${tlBlock}
      ${(g.can_patch && patchRows) ? `<div style="margin-top:10px">
        <div class="meta-row" style="margin-bottom:6px">看出哪一镜不对就改：改完只重采<b>这一镜及之后</b>的镜，前面的复用，不用重提整张表。
          ${gRev ? '<span style="color:var(--accent)">· 已改 ' + gRev + ' 处</span>' : ''}
          ${g.rev_note ? '· 最近一次：' + esc(g.rev_note) : ''}</div>
        <table class="cues">
          <thead><tr><th style="width:34px">#</th><th style="width:62px">类型</th>
            <th>这一镜的关键文字</th><th style="width:78px">时长 s</th><th style="width:88px"></th></tr></thead>
          <tbody>${patchRows}</tbody>
        </table>
        <div id="patchMsg" class="meta-row" style="margin-top:6px"></div>
      </div>` : ''}
      ${gLed ? `<div class="meta-row" style="margin-top:8px">门的账：开 ${esc(gLed.opened_at || '—')}
        ${gLed.patches ? ' · 改 ' + gLed.patches + ' 处（第 ' + (gLed.patch_shots || []).join('、') + ' 镜）' : ''}
        ${gLed.renewals ? ' · 续期 ' + gLed.renewals + ' 次' : ''}
        ${gLed.exit ? ' · ' + (gExitTxt[gLed.exit] || gLed.exit) + '（这一轮等 '
            + Number(gLed.waited || 0).toFixed(1) + ' 秒'
            + (gLed.waited_total != null ? '，一共 ' + Number(gLed.waited_total).toFixed(1) + ' 秒' : '')
            + '）'
          : ' · 还在等'}
        ${gLed.one_line ? `<button class="btn" type="button" style="margin-left:8px"
            onclick="LanesUI.copyLedger('${esc(job.id)}')"
            title="把这一行抄成文字：贴进报告、贴进聊天都行">复制这一行</button>` : ''}
        ${gLed.one_line ? `<a class="btn" style="margin-left:6px"
            href="/api/job/${encodeURIComponent(job.id)}/codev/ledger.txt" download
            title="把整份账导成纯文本：一行摘要 + 逐条事件，适合存档">导出门的账</a>` : ''}
        </div>` : ''}
      ${/* P107：改表改的到底是什么值。只记"第 2 镜 items"的话，事后没人能读出一根柱试过什么；
            账上带 from→to，一条时间线就能看出"这根柱一路 0.42 → 0.44 → 0.51"。 */''}
      ${(gLed && Array.isArray(gLed.events) && gLed.events.some((e) => e && e.ev === 'patch')) ? `<details style="margin-top:2px">
        <summary style="cursor:pointer;color:var(--accent)">改表改的是什么值（最近几条）</summary>
        ${(g.item_tracks && Object.keys(g.item_tracks).length) ? `<div class="meta-row" style="margin-top:4px;color:var(--accent)">
          一根柱改过几次，连起来是这样：${Object.keys(g.item_tracks).sort((a, b) => Number(a) - Number(b)).map((sk) =>
            `镜 ${esc(sk)} · ` + g.item_tracks[sk].map((r) => `第 ${Number(r.i)} 根柱 <b>${esc(String(r.text || ''))}</b>`
              + (r.span ? ` <span style="color:var(--fg3)">（跨 ${esc(String(r.span))}）</span>` : '')).join('、')).join('；')}
          <span style="color:var(--fg3)">（下面是逐次记录，上面是同一根柱接起来的样子）</span></div>` : ''}
        <div class="meta-row" style="margin-top:4px">${gLed.events.filter((e) => e && e.ev === 'patch').map((e) => {
          const ds = Array.isArray(e.item_delta) ? e.item_delta : [];
          const dt = ds.map((x) => `第 ${x.i} 根柱 ${x.from == null ? '—' : x.from}→${x.to == null ? '—' : x.to}`).join('、');
          const fld = Array.isArray(e.fields) ? e.fields.join('/') : String(e.fields || '');
          return `<div>镜 ${esc(String(e.shot || ''))} · ${esc(fld || '—')}${dt ? ' · ' + esc(dt) : ''}${e.at ? ' · ' + esc(String(e.at).slice(5, 16)) : ''}</div>`;
        }).join('')}
        ${gLed.events.filter((e) => e && e.ev === 'patch' && !Array.isArray(e.item_delta)).length ? '<div style="color:var(--fg3)">（更早那几条账里只记了字段、没记值——那时候还没开始记改前改后，不补编）</div>' : ''}</div>
      </details>` : ''}
      ${/* P102：等待拆三段。只报"一共 258 秒"看不出是机器慢还是我慢：
            等采样 / 等我改 / 等确认三段一摆，时间去哪了就明摆着。 */''}
      ${(gLed && gLed.wait_split) ? `<div class="meta-row" style="margin-top:4px">
        三段：等采样 <b>${Number(gLed.wait_split.sample || 0).toFixed(1)}</b> 秒 ·
        等我改 <b>${Number(gLed.wait_split.edit || 0).toFixed(1)}</b> 秒 ·
        等确认 <b>${Number(gLed.wait_split.confirm || 0).toFixed(1)}</b> 秒
        ${(gLed.wait_split.other != null && Number(gLed.wait_split.other) > 0.5)
          ? ` · 其余 <b>${Number(gLed.wait_split.other).toFixed(1)}</b> 秒（这一轮里没在改表也没在等确认）` : ''}
        ${gLed.round_wall ? `<span style="color:var(--fg3)">（这一轮开门到关账 ${Number(gLed.round_wall).toFixed(1)} 秒）</span>` : ''}
      </div>` : ''}
    </div>` : '';

  // P135：续跑试过的每一次。P133 起只有"起跑成功"那次会落盘，被 400/409
  // 挡回去的尝试一个字都不留——人记得点过三次、页面只说材料不足、翻目录什么都没有。
  // 现在每次尝试都有一条，这里摊开最近 5 条（一共几条写在标题上）。
  const rtry = Array.isArray(d.rerun_try) ? d.rerun_try : [];
  const rtryN = Number(d.rerun_try_n || rtry.length);
  // P136：先给结论，再给逐条。真机上同一条被点过 6 次，摊开来是 5 行几乎一样的
  // 「已起跑（第 n 次）」——六行里只有两条信息，其余是同一句话复述。折成
  // 「起跑 5 次（最近 16:23 · 第 5 次）· 挡下 1 次：还在跑 1」这样的句子，
  // 逐条塞进折叠里，要查具体时刻再展开。
  const rsum = (d.rerun_try_sum && typeof d.rerun_try_sum === 'object') ? d.rerun_try_sum : null;
  let rsumLine = '';
  if (rsum && Number(rsum.n)) {
      const parts = [];
      if (Number(rsum.ok_n)) {
          const o = rsum.ok_last || {};
          // P137：「放过几次」与「这次为什么能过」是两件事。原来括号里塞着「第 5 次」——
          // 那是回执文件里的序号（同一句话写了几遍），不是尝试次数；混进结论句里，
          // 人会以为续跑被限了次数。现在只给跨度（第一次几点 → 最近几点），
          // 放行的理由另起一段。
          const _f = String(rsum.ok_first_at || '').slice(11, 16);
          const _l = String(o.at || '').slice(11, 16);
          parts.push('放行 ' + Number(rsum.ok_n) + ' 次'
              + ((_f || _l) ? '（' + (_f ? _f + ' 起 · ' : '') + '最近 ' + (_l || '—') + '）' : ''));
          const _w = String(rsum.ok_why || '');
          if (_w) parts.push('这次能起是因为：' + esc(_w));
      }
      if (Number(rsum.bad_n)) {
          const bs = (rsum.bad || []).map((c) => esc(String(c.why || '')) + ' ' + Number(c.n)).join('、');
          parts.push('挡下 ' + Number(rsum.bad_n) + ' 次：' + bs);
      }
      rsumLine = parts.join(' · ');
  }
  const rtryBlock = rtry.length ? `<div class="meta-row" style="margin-top:6px">
      续跑试过 ${rtryN} 次${rsumLine ? '：<b>' + rsumLine + '</b>' : '，最近这几条：'}
      <details style="margin-top:4px"><summary style="cursor:pointer;color:var(--fg3)">展开逐条（最近 ${rtry.length} 条）</summary>
      ${rtry.slice().reverse().map((r) => `<div style="margin-top:2px">
        ${esc(String(r.at || '').slice(5, 16) || '—')} ·
        ${r.ok ? '<span style="color:var(--ok)">放行</span>' : '<span style="color:var(--err)">挡下</span>'}
        ${r.http ? ' · HTTP ' + Number(r.http) : ''}
        ${r.why ? ' · ' + esc(String(r.why)) : ''}
        ${r.by ? ' <span style="color:var(--fg3)">（' + esc(String(r.by)) + '）</span>' : ''}
      </div>`).join('')}
      </details>
      <span style="color:var(--fg3)">· 这份账在产出目录的 rerun_try.json 里，环着留 20 条</span>
    </div>` : '';

  $('detailHead').innerHTML = `<span class="t">🎞 ${esc(ed.title || job.title || job.id)}</span>
    <span class="hint">${esc(job.id)} · ${esc(job.status || '')}</span>
    <button class="close" onclick="LanesUI.close()">关闭</button>`;
  $('detailBody').innerHTML = `
    ${mdBlock}
    ${v}
    ${expBlock}
    ${gateBlock}
    ${rtryBlock}
    ${axisBlock}
    ${covBlock}
    <div class="kv" style="margin-top:12px">
      <span class="k">表</span><span>${shots.length} 镜 · ${nf(ed.total_sec)}s · ${esc(ed.ar || job.ar || '—')} · ${esc(ed.style || job.style || '—')} · ${ed.fps || job.fps || '—'} fps
        ${pv ? `<span class="warn"> · 试片 ${pv.toFixed(2)}s（整段 ${pvOf ? pvOf.toFixed(2) : '?'}s，还没渲）</span>` : ''}</span>
      <span class="k">帧</span><span>${fm.frames != null ? fm.frames
        : ((gFrames || g.sheet === 'sample')
          ? `<span style="color:var(--accent)">还没有（盘上 ${gFrames} 帧）</span>` : '—')} 帧 / 真渲 ${fm.rendered != null ? fm.rendered : '—'} · 复用 ${fm.copied != null ? fm.copied : '—'}
        ${fm.reuse_pct != null ? `（${Number(fm.reuse_pct).toFixed(0)}%）` : ''}
        ${fm.sec_forces ? ` · 整秒强制 ${fm.sec_forces} 次` : ''}
        ${/* P99：两个数并排说清。"盘上 450 帧"是结果，"这一趟造 300 帧"是代价，
              混在一起看会以为"这一轮几乎没省"。 */''}
        ${(fm.frames != null && fm.rendered != null && fm.rendered < fm.frames)
          ? `<span style="color:var(--ok)"> · 这一趟造 ${fm.rendered} 帧，省 ${fm.frames - fm.rendered} 帧（续渲）</span>` : ''}</span>
      <span class="k">成片</span><span>${fin.mp4_bytes ? (Number(fin.mp4_bytes) / 1048576).toFixed(2) + ' MB' : '—'}
        ${dur != null ? ' · ffprobe ' + Number(dur).toFixed(2) + 's' : ''}
        <span style="color:var(--fg3)" title="同一画面重编一次字节也会差几 KB（配乐封装），所以字节数不能当“内容变没变”的判据"> · ${esc(finName)}（字节只做参考）</span></span>
      <span class="k">进度条</span><span>${fm.hud_bar ? '画在画面里（hud_bar=true，T5 不再补）' : '没有'}</span>
      <span class="k">接触表</span><span>${ct
        ? `${ct.shots || 0} 镜拼成 ${ct.cols || '?'}×${ct.rows || '?'} 格 · 相邻镜最小差 ${ct.min_dist != null ? ct.min_dist : '—'}`
          + ((ct.dupes || []).length ? ` · <span class="warn">${ct.dupes.length} 对相邻镜几乎一样</span>` : '')
          + ((ct.missing || []).length ? ` · <span class="bad">${ct.missing.length} 格缺帧</span>` : '')
          // P95：整段渲完之后这一行原本只剩"多少格"，"采样花了整段的百分之几"
          // 就再也看不到了——而那正是判断"下次要不要少改两次"的唯一依据。
          + ((csReady && cs.cost && cs.cost.est_full_sec)
            ? ` · 整段 ${cs.cost.est_full_sec}s，采样占 ${cs.cost.pct != null ? cs.cost.pct : '?'}%`
              + (cs.cost.warn ? ' <span class="warn">（过 40% 了）</span>' : '')
              + ((cs.patches || []).length ? ` · 改过 ${cs.patches.length} 处` : '')
            : '')
        : (csReady
          ? `<span style="color:var(--accent)">采样表 ${cs.shots || 0} 镜（每镜 1 帧，整段还没渲）</span>`
            + (cs.sample_ms != null ? ` · 采样 ${(Number(cs.sample_ms) / 1000).toFixed(1)}s` : '')
            // P94：采样值不值得，把"采样多久 / 整段预计多久"并排给出来，
            // 而不是加一个会在某些表上悄悄把门拆掉的"自动跳过"开关。
            + (cs.cost && cs.cost.est_full_sec
              ? ` · 整段预计 ${cs.cost.est_full_sec}s（采样占 ${cs.cost.pct != null ? cs.cost.pct : '?'}%`
                + (cs.cost.warn ? '，<span class="warn">已过 40%，别再改了</span>' : '') + '）'
              : '')
            + ((cs.patches || []).length
              ? ` · <span class="warn">改过 ${cs.patches.length} 处</span>` : '')
            + ((cs.missing || []).length ? ` · <span class="bad">${cs.missing.length} 格没取到</span>` : '')
          : '<span style="color:var(--fg3)">没拼（C3s 和 C3 都没跑到）</span>')}</span>
      <span class="k">配乐</span><span>${au
        ? `${au.hits || 0} 次卡点 · ${nf(au.sec)}s · RMS ${au.rms_db != null ? au.rms_db : '—'} dBFS · 峰值 ${au.peak_db != null ? au.peak_db : '—'}`
          + (au.intensity != null ? ` · 强度 ${Number(au.intensity).toFixed(2)}（卡点 ×${au.hit_gain != null ? au.hit_gain : '—'}、侧链 ${au.duck_db != null ? au.duck_db : '—'} dB）` : '')
          + ` · 根音 ${au.root_hz || '—'}Hz · 种子 ${au.seed != null ? au.seed : '—'}`
          + `<span style="color:var(--fg3)"> · ${esc(au.meter || 'rms')}</span>`
          // P126：卡点秒数直接摆出来，点一下播放器就跳到那儿。
          // 以前这一行只写"8 次卡点"——想知道第 5 个点落在哪，只能拖进度条猜。
          + ((au.hit_at || []).length
            ? `<div style="margin-top:3px;color:var(--fg3)">卡点在 `
              + (au.hit_at || []).slice(0, 8).map(function (t) {
                const s = Number(t);
                return '<a href="#" onclick="LanesUI.seekCodev(' + s + ');return false"'
                  + ' style="color:var(--accent);text-decoration:none;margin-right:2px">第 '
                  + (s < 10 ? s.toFixed(1) : Math.round(s)) + ' 秒</a>';
              }).join('<span style="color:var(--fg3)">、</span>')
              + ((au.hit_at || []).length > 8 ? `…（共 ${(au.hit_at || []).length} 处）` : '')
              + '（点一下跳过去听）</div>'
            : '')
        : '<span style="color:var(--fg3)">静音占位（codev_music=0 或 C5 没跑到）</span>'}</span>
      <span class="k">旁白</span><span>${vo
        ? `${vo.n || 0} 句 · 人声 ${nf(vo.speech_sec)}s / 整条 ${nf(vo.sec)}s`
          + (vo.over_n ? ` · <span class="warn">超长截断 ${vo.over_n} 处</span>` : ' · 没截断')
          + ` · ${esc(vo.engine || '—')} / ${esc(vo.name || '—')}`
          + (vo.gen_ms ? `<span style="color:var(--fg3)"> · ${vo.gen_ms}ms</span>` : '')
        : (rp.info && rp.info.voice_why
          ? `<span style="color:var(--fg3)">没有（${esc(rp.info.voice_why)}）</span>`
          : '<span style="color:var(--fg3)">还没合成</span>')}${vo ? '' : cvVoiceFixBtn(d)}</span>
      ${cvVoiceFailRow(d)}
      <span class="k">C6 报告</span><span>${rp.at ? esc(rp.at) : '—'} · ${okRep ? '<span class="ok">合格</span>'
        : (rp.ok === false ? '<span class="bad">不合格</span>' : '<span style="color:var(--fg3)">还没写</span>')}</span>
    </div>
    ${vtextBlock}
    ${elogBlock}
    ${probBlock}
    ${hudBlock}
    ${(ct && ct.jpg_url) ? `<div style="margin-top:12px">
      <div class="meta-row" style="margin-bottom:6px">接触表：每镜收尾前 2 帧 · 一格一镜 · 20 秒看完 ${ct.shots || 0} 镜
        <a href="${esc(ct.jpg_url)}" target="_blank" style="color:var(--accent)">原图</a>
        <span style="color:var(--fg3)"> · ${SHEET_TIP}</span></div>
      <div style="${SHEET_BOX}">
        <img src="${esc(ct.jpg_url)}" style="width:100%;display:block" alt="接触表">
      </div>
      ${ctFold}
    </div>` : (csReady ? `<div style="margin-top:12px">
      <div class="meta-row" style="margin-bottom:6px">采样表：每镜一帧 · 一格一镜 · 整段还没渲，看完再决定烧不烧
        <a href="${esc(cs.jpg_url)}" target="_blank" style="color:var(--accent)">原图</a>
        <span style="color:var(--fg3)"> · ${SHEET_TIP}</span></div>
      <div style="${SHEET_BOX}">
        <img src="${esc(cs.jpg_url)}" style="width:100%;display:block" alt="采样表">
      </div>
    </div>` : '')}
    <div style="max-height:38vh;overflow:auto;border:1px solid var(--line);border-radius:8px;margin-top:12px">
      <table class="cues">
        <thead><tr><th>#</th><th>类型</th><th>起止</th><th>时长</th><th>这一镜写了什么</th><th>改</th></tr></thead>
        <tbody>${shotRows || '<tr><td colspan="6" style="color:var(--fg3)">剪辑表还没落盘（C1 没跑到，或被整表拒收）</td></tr>'}</tbody>
      </table>
    </div>
    <div id="tweakOneBox" hidden></div>
    <div class="meta-row" style="margin-top:8px">
      表：edit.json ｜ 帧账：frames/frames.json ｜ 成片：final/${esc(finName)}。三本账任何一本对不上，都不算出片。
      ${pv ? '<br>这是试片：只渲了前 ' + pv.toFixed(2) + 's（整段 ' + (pvOf ? pvOf.toFixed(2) : '?') + 's）。改完表再点「开始渲」出整段，两者不会互相覆盖。' : ''}
    </div>
    <div class="qc" id="codevWarnHist" style="margin-top:12px">
      <div class="qc-h">🕒 警告时间线</div>
      <div class="meta-row">读取中…</div>
    </div>`;
  // P104：帧号有了链接，还要保证点得开。旧 run 被清理、任务被挪走时，
  // 帧目录还在盘上但不在服务范围里，点开就是 404——先探几帧，过半不通就退成纯文本。
  // P105：顺手把结果记到 S.frameDead，列表行也要跟着说同一句话。
  // P106：探哪几帧改成"人要看的那几张"（比点清单里的真实帧号），并把结论落盘。
  // P106：门停着的时候整段帧还没渲（帧账是 null），这时去探只会探出"打不开"，
  // 给一条还没出片的任务挂上"帧图打不开"是冤枉。没有帧数就不探、并清掉旧标记。
  const nFr = Number((d.frames || {}).frames || 0);
  // P108：先把服务端落过的探活账接过来。「上次探于」如果只记本屏内存，
  // 刷新一次就变回「这一屏还没探过」，重启再开就像从来没验过。
  const srvAlive = ((d.gate || {}).frames_alive) || null;
  if (srvAlive && srvAlive.at) {
    S.aliveSrv[job.id] = srvAlive;
    S.frameDeadN[job.id] = (srvAlive.dead || []).length;
    S.frameDead[job.id] = !srvAlive.ok;
  }
  if (nFr > 0) {
    // 探活自己出错也不能静默——静默就是"看着都在"。
    probeFrameAlive(frBase, frExt, nFr, job.id, pChecked)
      .catch((e) => { try { console.warn('帧图探活失败', e); } catch (_) { } });
  } else if (S.frameDead[job.id]) {
    S.frameDead[job.id] = false;
    S.frameDeadN[job.id] = 0;
    loadJobs();
  }
  // P116：警告时间线。异步填、失败只在自己那块里说实话，不影响整屏。
  loadWarnHist(job.id);
  // P119：名单来源。页面上"已不收几个"只是个数，抄过来以后谁也说不清哪几个是别人的。
  loadNosplit(job.id);
}

// P119：读一次这一片的"不收名单"，把每个词的来源写成一句话：
// 手点掉的几个 / 从哪一片抄来的几个 / 来源不明（旧文件没记来源）。
// 只在"已不收 N 个"那句后面追加，不重画整块——上面那颗颗 ✕ 是当前渲染的结果，
// 名单是下次渲染才生效的东西，两者不是同一份数据，混在一起会互相打脸。
