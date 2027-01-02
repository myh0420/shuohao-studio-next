// jobs-params-misc.js — 制作参数与配置 / 支路提示 / 重试关键帧 / 旧 run 清理（P190 从 jobs.js 1868 行拆出，2027-01-02）
//
// 依赖：core.js 必须先加载（$ / toast / api 等工具都在那里）。
// 本文件的顶层函数保持全局，供 HTML 内联 onclick/onchange 与其他 js 调用。
// 拆分口径见 docs/大文件拆分台账.md 第十四节。
// ⚠ 禁止重跑 .tmp/p190_split.py：它读的是 archive 里的旧快照，重跑会覆盖拆分后
//    新增的业务。要改直接编辑本文件。

// 「制作参数」区块：后端 run_params 已按「产物 > run 快照 > 任务记录 > 默认值」解析好
// 真值，这里只负责陈列 + 标来源。以前直接渲染 job.config，分步任务弹出的就是
// config.json 的全局默认值（5 集 / 120 秒），跟这一次 run 实际用的 10 集 × 90 秒对不上。
const _PARAM_SRC_STYLE = {
  artifact: ['#1f6f43', 'rgba(46,160,94,.16)'],
  spec: ['#1f6f43', 'rgba(46,160,94,.16)'],
  style: ['#1f6f43', 'rgba(46,160,94,.16)'],
  outline: ['#8a6d1f', 'rgba(214,178,66,.16)'],
  run: ['#3c5a8a', 'rgba(74,144,226,.14)'],
  job: ['#3c5a8a', 'rgba(74,144,226,.14)'],
  default: ['#8a3c3c', 'rgba(214,90,90,.16)'],
  unknown: ['#777', 'rgba(150,150,150,.16)'],
};
function _paramChip(f) {
  if (!f || !f.source || f.source === 'artifact' || f.source === 'spec') return '';
  const st = _PARAM_SRC_STYLE[f.source] || _PARAM_SRC_STYLE.unknown;
  return `<span style="margin-left:6px;font-size:11px;padding:1px 6px;border-radius:999px;color:${st[0]};background:${st[1]};">${esc(f.source_label || f.source)}</span>`;
}
function jobParamsBlock(job) {
  const p = job && job.params;
  if (p && Array.isArray(p.fields) && p.fields.length) {
    const items = p.fields.map(f =>
      `<div style="padding:6px 10px;background:var(--surface2);border-radius:6px;"><span style="color:var(--text2)">${esc(f.label)}：</span><b>${esc(f.display == null ? '—' : f.display)}</b>${_paramChip(f)}</div>`
    ).join('');
    const warns = (p.warnings || []).map(w =>
      `<div style="margin-top:6px;font-size:12px;color:#a8711f;">⚠ ${esc(w)}</div>`).join('');
    return `<div style="margin-bottom:16px;">
      <div style="font-size:13px;color:var(--text2);margin-bottom:8px;">制作参数：<span style="font-size:11px;color:var(--text2)">（参数按产物实测优先，来源见标签）</span></div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;font-size:13px;">${items}</div>${warns}
    </div>`;
  }
  // 兜底：后端没给 params（旧版/解析异常）时仍按 job.config 展示，但明确标「任务记录」
  return jobConfigBlock(job && job.config) ? `<div style="margin-bottom:8px;font-size:12px;color:#a8711f;">⚠ 参数解析不可用，以下为任务创建时记录的配置（未必是本 run 实际使用的值）</div>` + jobConfigBlock(job.config) : '';
}
function jobConfigBlock(cfg) {
  if (!cfg) return '';
  const LOOK_LABELS = {
    'xianxia-cinematic': '仙侠电影感', 'realistic-studio': '写实工作室', 'anime': '动漫',
    '3d-pixar': '3D皮克斯', 'pixel-art': '像素风', 'ink3d-guofeng': '水墨3D国风',
  };
  const RES_LABELS = { '720P': '720P', '1080P': '1080P', '1K': '1K' };
  const rows = [
    ['集数', cfg.default_episodes],
    ['单集时长（秒）', cfg.default_episode_seconds != null
      ? cfg.default_episode_seconds
      : (cfg.default_duration != null ? Math.round(cfg.default_duration * 60) : null)],
    ['题材', cfg.default_genre],
    ['画风预设', LOOK_LABELS[cfg.default_look] || cfg.default_look],
    ['视频分辨率', RES_LABELS[cfg.default_resolution] || cfg.default_resolution],
    ['画幅', ({ '16:9': '16:9 横屏', '9:16': '9:16 竖屏', '1:1': '1:1 方图' })[cfg.aspect_ratio]
      || cfg.aspect_ratio],
    ['每段时长（秒）', cfg.default_duration_seconds],
    ['跳过场景/道具出图', cfg.skip_scene_props ? '是' : '否'],
    ['跳过视频生成', cfg.skip_video_generation ? '是' : '否'],
    ['跳过漂移检测', cfg.skip_drift_qc ? '是' : '否'],
    ['⑩ 首帧模式', cfg.video_first_frame === true ? '场景图' : (cfg.video_first_frame || '关')],
    ['⑨ 参考图模式', cfg.video_ref_mode === 'reference' ? '多图参考（人物+场景，直连 agnes 生效）' : (cfg.video_ref_mode || '关')],
    ['⑫ 成片音轨', ({ auto: '自动（有原声沿用模型台词）', model: '沿用分镜原声', tts: 'TTS 重配', none: '仅字幕' })[cfg.final_audio_source] || '自动'],
    ['⑩ 自动重出轮数', cfg.qc_regen_rounds ?? 1],
    ['⑩ 未通过策略', cfg.qc_fail_action === 'block' ? '阻断 ⑨/⑪' : '仅报告'],
    ['⑨ 单段视频加电影质感', cfg.video_grade ? '是' : '否'],
    ['⑪ 合集视频加电影质感', cfg.episode_grade ? '是' : '否'],
  ].filter(([, v]) => v !== undefined && v !== null && v !== '');
  if (!rows.length) return '';
  const items = rows.map(([k, v]) =>
    `<div style="padding:6px 10px;background:var(--surface2);border-radius:6px;"><span style="color:var(--text2)">${esc(k)}：</span><b>${esc(v)}</b></div>`
  ).join('');
  return `<div style="margin-bottom:16px;">
    <div style="font-size:13px;color:var(--text2);margin-bottom:8px;">制作参数：</div>
    <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;font-size:13px;">${items}</div>
  </div>`;
}
// P79：支路任务的详情说明条。主线详情是为剧情短剧写的（⑩ 进度、六步向导、分镜看板、
// 分集重出……），套在口播/拆片任务上全是空壳按钮；这一条把"为什么不一样"说清楚，
// 并给出回支路工作台的入口。
function laneDetailNoticeHtml(job) {
  const lane = (job && job.lane) || 'drama';
  const short = (typeof LANE_BADGE !== 'undefined' && LANE_BADGE[lane]) || lane;
  const full = (typeof LANE_FULL !== 'undefined' && LANE_FULL[lane]) || lane;
  return `<div style="margin-bottom:16px;padding:10px 12px;border:1px solid var(--border);border-radius:6px;background:var(--surface2);font-size:12px;line-height:1.8;">
    <b>${esc(short)}</b> · 这条任务走的是支路流水线「${esc(full)}」，不是剧情短剧主链。
    所以这里没有 ⑩ 漂移进度条、六步向导、分镜看板与合集按钮 —— 那些东西在这个目录里根本不存在，
    留着只会是一排点不动的灰按钮。重启也请在支路工作台里做：主线重启会按 ①~⑪ 重跑，
    等于把这份支路产出当成短剧重做一遍。
    <div style="margin-top:8px;"><a class="btn btn-secondary btn-sm" href="/lanes" target="_blank" rel="noopener">↗ 打开支路工作台</a></div>
  </div>`;
}

async function showJobDetail(jid) {
  // 如果已有详情/日志弹窗，关闭它们（同一时刻只留一个浮层）
  closeJobDetail();
  if (typeof closeJobLog === 'function') closeJobLog();
  _detailJid = jid;
  try {
    const res = await fetch(API + '/api/job/' + jid);
    const job = await res.json();
    if (job.error) throw new Error(job.error);
    // P79：支路任务与剧情短剧任务走两套布局。默认（lane 为空/为 drama）完全走原来的
    // 剧情短剧版，一点不改；只有 lane 明确是别的支路时才裁掉剧情专属块。
    const jobLane = (job.lane || 'drama');
    const isLane = jobLane !== 'drama';
    // 剧情专属块 → 支路任务上整段不输出（连元素都不给，免得 refreshDetail 往上写空壳）
    const dramaOnly = (html) => (isLane ? '' : html);
    if (!isLane) {
      await resolveActiveQcProgress(job);   // 首帧就取到 ⑩ 子任务进度，打开即见进度条
      // 打开某个任务的详情 → 把表单回填成「这个任务实际用的参数」。
      // 否则用户看到的永远是 index.html 里的静态默认值（120 秒），会以为自己的 90 秒
      // 没生效；续跑时也会把被重置后的默认值当成新参数提交。
      // 传 job.params：产物实测值优先（分步任务的 job.config 可能只是全局默认值）。
      // ★ 支路任务不回填：那是"新建剧情短剧"的表单，拿口播参数去覆盖它，
      //   下一次新建短剧就带着口播的集数/画质跑，属于跨支路污染。
      syncFormFromJobCfg(job.config, job.params);
    }
    // 重启范围由 detailRestartHtml(job) 按本任务类型实时算（分步子任务只重跑点名阶段，
    // 主任务/续跑全量断点续跑），这样弹窗里停止后不必重开就能看到重启入口。

    const overlay = document.createElement('div');
    overlay.id = 'jobDetailModal';
    overlay.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.6);z-index:1000;display:flex;align-items:center;justify-content:center;padding:20px;';
    overlay.innerHTML = `
      <div style="background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);max-width:700px;width:100%;max-height:80vh;overflow-y:auto;padding:24px;position:relative;">
        <button onclick="closeJobDetail()" style="position:absolute;top:12px;right:12px;background:none;border:none;color:var(--text2);font-size:20px;cursor:pointer;">✕</button>
        <h3 style="margin:0 0 16px;font-size:16px;color:var(--text1);">任务详情 · ${job.id}${isLane ? ' <span style="font-size:12px;color:var(--text2);">（支路任务）</span>' : ''}</h3>
        ${isLane ? laneDetailNoticeHtml(job) : ''}
        <div id="detailStatusBox" style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:16px;font-size:13px;">
          <div><span style="color:var(--text2)">状态：</span>${job.status === 'done' ? '✓ 完成' : job.status === 'running' ? '⟳ 运行中' : job.status === 'cancelled' ? '⏹ 已取消' : '✗ 失败'}</div>
          <div><span style="color:var(--text2)">开始时间：</span>${job.started_at}</div>
          <div><span style="color:var(--text2)">结束时间：</span>${job.finished_at || '—'}</div>
          <div><span style="color:var(--text2)">产出目录：</span>${job.output || '—'}</div>
        </div>
        <div id="detailStopSlot">${detailStopHtml(job)}</div>
        <div id="detailQcSlot"></div>
        ${usageBlock(job)}
        ${upstreamHealthHtml(job.upstream)}
        ${dramaOnly(`<div id="detailTreeBox">${jobTreeBlock(job)}</div>`)}
        ${dramaOnly(jobParamsBlock(job))}
        ${job.errors && job.errors.length ? `<div style="margin-bottom:16px;padding:10px;background:rgba(255,118,117,.1);border-radius:6px;font-size:13px;color:var(--danger);"><b>错误（致命，任务已失败）：</b>${job.errors.map(esc).join('<br>')}</div>` : ''}
        ${dramaOnly(`<div id="detailPlanSlot">${detailPlanSlotHtml(job)}</div>`)}
        ${job.warnings && job.warnings.length ? `<div style="margin-bottom:16px;padding:10px;background:rgba(255,196,0,.1);border-radius:6px;font-size:13px;color:var(--warn,#e6a700);"><b>告警（${job.warnings.length} 条，不影响任务完成）：</b><br>${job.warnings.map(esc).join('<br>')}</div>` : ''}
        <div style="font-size:13px;color:var(--text2);margin-bottom:8px;">步骤 (<span id="detailStepsCount">${job.steps?.length || 0}</span>) · <b style="color:var(--text1);">仅本任务本次执行</b>
          <div style="font-size:11px;margin-top:2px;">重启会清空并重写这里的步骤；下方节点圆点是同一 run 目录下所有任务合并后的完成度。</div>
          ${_isStepJob(job) ? `<div style="font-size:11px;margin-top:2px;color:var(--accent2);">步进模式：这里只列本次实际走到（含）之前的阶段，后续节点等点「继续下一步」再逐条出现。</div>` : ''}
        </div>
        <div id="detailStepsBox" style="font-size:12px;line-height:1.8;" data-jid="${job.id}">${renderStepsHtml(job.steps)}</div>
        ${stageSpansHtml(job.stage_spans)}
        ${dramaOnly(`<div style="margin-top:12px;font-size:13px;">
          🛡️ 兜底守护：<b>${job.fallback_enabled ? '已开启' : '未开启'}</b>
          <button class="btn btn-secondary btn-sm" onclick="toggleFallback('${job.id}', ${job.fallback_enabled ? 'false' : 'true'})">${job.fallback_enabled ? '关闭' : '开启'}</button>
          <span style="color:var(--text2);font-size:11px;">（开启后任务失败会自动续跑）</span>
        </div>
        <div id="detailRestartSlot">${detailRestartHtml(job)}</div>
        <div id="epRegenBox" style="margin-top:16px;padding-top:16px;border-top:1px solid var(--border);"></div>
        <div style="margin-top:16px;padding-top:16px;border-top:1px solid var(--border);">
          <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px;">
            <button class="btn btn-warning btn-sm" onclick="retryFailedShots('${job.id}', this)">✂ 重试失败镜头</button>
            ${job.output ? `<button class="btn btn-secondary btn-sm" onclick="openDocEditor('${esc(job.output)}', 'outline')">📝 编辑大纲</button><button class="btn btn-secondary btn-sm" onclick="openDocEditor('${esc(job.output)}', 'script')">📝 编辑剧本</button>` : ''}
            <span id="detailStgInline" style="display:contents;">${detailStgInlineHtml(job)}</span>
            <button class="btn btn-secondary btn-sm" onclick="loadKeyframeGallery('${job.id}', this)">🖼 关键帧画廊</button>
            <button class="btn btn-secondary btn-sm" onclick="loadVideoGallery('${job.id}', this)">🎞 视频画廊</button>
            <button class="btn btn-secondary btn-sm" onclick="loadSceneGallery('${job.id}', this)">🏞 场景画廊</button>
            <button class="btn btn-secondary btn-sm" onclick="loadPropGallery('${job.id}', this)">🎬 道具画廊</button>
            <button class="btn btn-secondary btn-sm" onclick="loadCharacterGallery('${job.id}', this)">👤 角色画廊</button>
            <button class="btn btn-primary btn-sm" onclick="regenMissingVideos('${job.id}', this)">➕ 只补缺失视频</button>
            <span id="retryMsg" style="font-size:12px;color:var(--text2);"></span>
          </div>
          <div id="kfGallery" style="display:none;"></div>
          <div id="videoGallery" style="display:none;margin-top:12px;"></div>
          <div id="sceneGallery" style="display:none;margin-top:12px;"></div>
          <div id="propGallery" style="display:none;margin-top:12px;"></div>
          <div id="charGallery" style="display:none;margin-top:12px;"></div>
        </div>

        <div style="margin-top:16px;padding-top:16px;border-top:1px solid var(--border);">
          <div style="font-size:13px;color:var(--text2);margin-bottom:6px;">
            ${_isStepJob(job)
              ? '🪜 步进模式：每跑完一步停下来确认，点「继续下一步」或任意节点 ▶ 单跑；后续阶段不会预先写进步骤列表。'
              : '🧭 六步向导：点 ▶ 只运行该步，不连带后续（其余阶段在步骤列表里记为「(阶段跳过)」）。'}
            各步产物落同一 run 目录，可任意回退重跑。
          </div>
          <div style="font-size:11px;color:var(--text2);margin-bottom:10px;">
            依赖顺序：①大纲 → ②③④素材（角色→圣经卡→美术） → ⑤剧本 → ⑥⑦分镜 → ⑧⑨生成 → ⑩⑪拼接。
            后一步吃前一步的产物，前置缺失时该步会报错。● 完成 ◉ 运行中 ✕ 失败 ◐ 跳过 ○ 未跑（合并同一 run 目录下所有任务的步骤）。
          </div>
          <div id="wizBar" style="display:flex;gap:6px;flex-wrap:wrap;"></div>
          <div id="wizMsg" style="font-size:12px;color:var(--text2);margin-top:8px;"></div>
          <div id="wizProgress" style="display:none;margin-top:10px;border:1px solid var(--border);border-radius:8px;padding:10px;background:var(--surface2);">
            <div id="wizProgressHead" style="font-size:12px;"></div>
            <!-- ⑩ 漂移检测实时进度条：步进模式在向导面板里盯阶段任务时，
                 进度卡被弹窗挡住，只有这里能看到「N/总数 · 百分比 · ETA」。 -->
            <div id="wizQcSlot"></div>
            <div id="wizSteps" style="margin-top:8px;max-height:220px;overflow:auto;font-size:12px;line-height:1.7;"></div>
            <div id="wizProgressFoot"></div>
          </div>
        </div>
        <div id="detailOutLinks">${detailOutLinksHtml(job)}</div>`)}
      </div>
    `;
    document.body.appendChild(overlay);
    patchQcProgress('detailQcSlot', _qcSourceJob(job), false);   // ⑩ 进度条首帧就位（后续轮询只改文本/宽度）
    // 步骤行首屏已经在 HTML 里，直接登记状态，避免第一次轮询把整块重建一次
    _detailStepsBoxRef = document.getElementById('detailStepsBox');
    _detailStepModels = (job.steps || []).map(stepRowModel);
    if (!isLane) {
      // 首帧 HTML 已按当前 ready 渲染好，登记缓存，避免第一轮轮询把它整块重设一次
      _detailStgInlineHtml = detailStgInlineHtml(job);
      _detailOutLinksHtml = detailOutLinksHtml(job);
      _detailRestartHtml = detailRestartHtml(job);
      await loadEpRegen(job);
      renderWizard(job);
    }
    _detailStopHtml = detailStopHtml(job);
    _detailModal = overlay;
    overlay.addEventListener('click', (e) => { if (e.target === overlay) closeJobDetail(); });
    // 弹窗已就位：启动专属步骤轮询（与页签无关，概览/向导/重启后打开同样实时刷新）
    startDetailPolling();
  } catch (e) {
    toast('获取详情失败: ' + e.message, 'error');
  }
}
async function loadEpRegen(job) {
  const box = document.getElementById('epRegenBox');
  if (!box || !job || job.status === 'running' || !job.output) {
    if (box) box.innerHTML = '';
    return;
  }
  let board = null;
  try {
    const br = await fetch(API + outputHref(job.output, '/storyboard/board.json'));
    if (br.ok) board = await br.json();
  } catch (_) {}
  let eps = (board && board.episodes && board.episodes.length) ? board.episodes : [];
  const hasBoard = !!eps.length;
  if (!eps.length) {
    // 还没有 board（比如 ⑤ 失败/还没跑 ⑦）时，仍允许只重生剧本；下游按钮不出现。
    try {
      const sr = await fetch(API + outputHref(job.output, '/script/script.json'));
      if (sr.ok) {
        const script = await sr.json();
        eps = (script && script.episodes) || [];
      }
    } catch (_) {}
  }
  if (!eps.length) {
    box.innerHTML = '<div style="color:var(--text2);font-size:13px;">未提供 episode 列表（board/script 均不可读），无法显示单集按钮。</div>';
    return;
  }
  const caption = hasBoard
    ? '单集重跑（⑦重切 + ⑧关键帧 + ⑨视频 + ⑪合集，不碰其他集）：'
    : '当前还没有 board.json：只能先重生本集剧本（⑤）；完成后再按需重切。';
  box.innerHTML = '<div style="font-size:13px;color:var(--text2);margin-bottom:8px;">' + caption + '</div>'
    + (hasBoard ? '<label style="display:inline-flex;align-items:center;gap:6px;font-size:13px;color:var(--text2);margin-bottom:8px;cursor:pointer;">'
    + '<input type="checkbox" id="epRegenFromScript"> 同时重写本集剧本（⑤，只改本集；不勾=只重切）</label>' : '')
    + '<div style="display:flex;flex-wrap:wrap;gap:6px;">'
    + eps.map(e => {
        const ep = Number(e.ep);
        const videoBtn = hasBoard
          ? `<button class="btn btn-secondary btn-sm" onclick="regenEp('${outRelClean(job.output)}', ${ep}, this, '${job.id}', document.getElementById('epRegenFromScript')?.checked)" style="min-width:90px;">▶ 第${ep}集</button>`
          : '';
        return videoBtn
          + `<button class="btn btn-secondary btn-sm" onclick="regenScriptEp('${outRelClean(job.output)}', ${ep}, this, '${job.id}')" style="min-width:90px;">✍ 第${ep}集剧本</button>`;
      }).join('')
    + '</div>';
}

// ── 重试失败的关键帧镜头 ──────────────────────────────────────
// 两个来源：① tasks 表 status='failed' 的生成失败镜头；② qc-results.json
// 里 ⑩漂移检测判 fail 的帧（图片已生成、tasks 里是 success）。后端把两套
// 清单合并去重，前端据 retried / gen_failed / qc_failed 给出可见反馈。
// 注意：CSS 只定义了 .toast.success / .toast.error，传 'ok' 是无样式的。
async function retryFailedShots(jid, btn) {
  if (btn) btn.disabled = true;
  const msg = document.getElementById('retryMsg');
  const setMsg = (text, color) => {
    if (!msg) return;
    msg.textContent = text;
    msg.style.color = color;
    msg.style.fontSize = '13px';
    msg.style.fontWeight = '600';
  };
  try {
    const res = await fetch(API + '/api/job/' + jid + '/retry-failed-shots', { method: 'POST' });
    const d = await res.json();
    if (!res.ok) throw new Error(d.error || '重试失败');
    if (!d.retried) {
      // 旧版这里只写一行 12px 灰字 + 一个无样式的 toast('ok')，
      // 用户几乎看不见 → 观感「点了没反应」。改成常驻醒目提示 + toast error。
      const why = d.hint
        ? ' — ' + d.hint
        : ' — 「生成失败」= 出图报错的镜头；「QC 未通过」= 漂移检测判 fail 的帧，两者分开记账。';
      setMsg('⚠ ' + (d.msg || '没有可重跑的镜头') + why, 'var(--warn, #e6a700)');
      toast(d.msg || '没有可重跑的镜头', 'error');
      return;
    }
    const parts = [];
    if (d.gen_failed) parts.push('生成失败 ' + d.gen_failed + ' 个');
    if (d.qc_failed) parts.push('QC 未通过 ' + d.qc_failed + ' 个');
    setMsg('▶ ' + (d.msg || ('已启动重跑 ' + d.retried + ' 个镜头'))
      + (parts.length ? ' [' + parts.join(' + ') + ']' : '')
      + '，后台重跑中，完成后可刷新画廊', 'var(--success, #3ecf8e)');
    toast(d.msg || '已启动重跑失败镜头', 'success');
  } catch (e) {
    setMsg('✕ 重试失败: ' + e.message, 'var(--danger, #ff6b6b)');
    toast('重试失败: ' + e.message, 'error');
  } finally {
    if (btn) btn.disabled = false;
  }
}


// ── 旧 run 清理（output/run-*）──────────────────────────────────────────
// output 已经 10 GB 出头、32 个 run 目录，scripts/runs_gc.py 只能在终端敲，多数时候
// 没人愿意为清磁盘再开一个窗口。这里先 dry_run 预览、再两步确认；后端还会跳过正在
// 跑的任务目录，并对每个目录过 is_safe_run_dir。
let _runsGcState = { keep: 5, days: 30, incl: false, items: [], total: 0 };

function closeRunsGc() {
  const m = document.getElementById('runsGcModal');
  if (m) m.remove();
}

async function openRunsGc() {
  closeRunsGc();
  const ov = document.createElement('div');
  ov.id = 'runsGcModal';
  ov.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.6);z-index:1000;display:flex;align-items:center;justify-content:center;padding:20px;';
  ov.innerHTML = `
    <div style="background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);max-width:620px;width:100%;max-height:80vh;overflow-y:auto;padding:22px;">
      <h3 style="margin:0 0 10px;font-size:16px;color:var(--text1);">🧹 清理旧 run</h3>
      <p style="font-size:12px;color:var(--text2);line-height:1.7;margin:0 0 14px;">
        只删 <code style="font-size:11px;">output/run-*</code> 这一层。<b>有任务正在跑的目录一律跳过</b>；
        被任务引用的目录默认不删（删了任务详情里的产物链接会失效）。
      </p>
      <div style="display:flex;gap:12px;align-items:center;font-size:13px;flex-wrap:wrap;margin-bottom:12px;color:var(--text1);">
        <label>保留最新 <input id="gcKeep" type="number" min="0" value="${_runsGcState.keep}" style="width:60px;padding:2px 6px;background:var(--bg);border:1px solid var(--border);border-radius:4px;color:var(--text1);"> 个</label>
        <label>只删超过 <input id="gcDays" type="number" min="0" value="${_runsGcState.days}" style="width:60px;padding:2px 6px;background:var(--bg);border:1px solid var(--border);border-radius:4px;color:var(--text1);"> 天</label>
        <label><input id="gcIncl" type="checkbox" ${_runsGcState.incl ? 'checked' : ''}> 连被引用的也删</label>
        <button class="btn btn-secondary btn-sm" onclick="runsGcPreview()">重新预览</button>
      </div>
      <div id="runsGcBody" style="font-size:12px;color:var(--text2);">扫描中…</div>
      <div style="margin-top:16px;display:flex;gap:10px;justify-content:flex-end;">
        <button class="btn btn-secondary btn-sm" onclick="closeRunsGc()">取消</button>
        <button class="btn btn-danger btn-sm" id="runsGcGo" disabled onclick="runsGcRun(this)">删除</button>
      </div>
    </div>`;
  document.body.appendChild(ov);
  await runsGcPreview();
}

async function runsGcPreview() {
  const keep = Math.max(0, parseInt(document.getElementById('gcKeep')?.value || '5', 10) || 0);
  const days = Math.max(0, parseFloat(document.getElementById('gcDays')?.value || '30') || 0);
  const incl = !!document.getElementById('gcIncl')?.checked;
  _runsGcState = { keep, days, incl, items: [], total: 0 };
  const body = document.getElementById('runsGcBody');
  if (body) body.textContent = '扫描中…';
  try {
    const res = await fetch(API + '/api/runs/gc', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dry_run: true, keep, older_than_days: days, include_referenced: incl }),
    });
    const d = await res.json();
    if (!res.ok || d.error) throw new Error(d.error || ('HTTP ' + res.status));
    _runsGcState.items = d.items || [];
    _runsGcState.total = d.total || 0;
    const go = document.getElementById('runsGcGo');
    if (go) {
      go.disabled = _runsGcState.items.length === 0;
      go.textContent = _runsGcState.items.length ? `删除 ${_runsGcState.items.length} 个（${d.total_h}）` : '删除';
      go.dataset.armed = '0';
    }
    if (!body) return;
    const blk = (d.blocked || []).length
      ? `<div style="margin-top:8px;color:var(--warn,#e6a700);">跳过 ${d.blocked.length} 个正在跑的任务目录：${d.blocked.map(esc).join('、')}</div>` : '';
    if (!_runsGcState.items.length) {
      body.innerHTML = `<div style="padding:10px 0;">没有符合条件（保留最新 ${keep} 个、超过 ${days} 天）的目录可删。${blk}</div>`;
      return;
    }
    // P79：清盘是全局动作（磁盘只有一块，不分支路），但每条目录属于哪个支路要能看见，
    // 不然容易在清理口播旧 run 时顺手把剧情短剧的最新产出删掉。
    const laneLabel = (v) => (v && typeof LANE_BADGE !== 'undefined' && LANE_BADGE[v]) || (v || '—');
    body.innerHTML = `
      <table style="width:100%;border-collapse:collapse;color:var(--text1);">
        <thead><tr style="color:var(--text2);font-size:11px;">
          <th style="text-align:left;padding:4px 8px;">目录</th>
          <th style="text-align:left;padding:4px 8px;">支路</th>
          <th style="text-align:right;padding:4px 8px;">大小</th>
          <th style="text-align:right;padding:4px 8px;">年龄</th>
          <th style="text-align:right;padding:4px 8px;">引用任务</th></tr></thead>
        <tbody>${_runsGcState.items.map((it) => `<tr style="border-top:1px solid var(--border);">
          <td style="padding:5px 8px;">${esc(it.name)}</td>
          <td style="padding:5px 8px;color:var(--text2);">${esc(laneLabel(it.lane))}</td>
          <td style="padding:5px 8px;text-align:right;">${it.size_h}</td>
          <td style="padding:5px 8px;text-align:right;">${it.age_days} 天</td>
          <td style="padding:5px 8px;text-align:right;${it.refs ? 'color:var(--warn,#e6a700);' : ''}">${it.refs || '—'}</td>
        </tr>`).join('')}</tbody>
      </table>
      <div style="margin-top:10px;font-size:12px;color:var(--text2);">合计释放 <b style="color:var(--text1);">${d.total_h}</b> / ${_runsGcState.items.length} 个目录</div>
      ${blk}`;
  } catch (e) {
    if (body) body.innerHTML = `<span style="color:var(--danger);">预览失败：${esc(e.message)}</span>`;
  }
}

async function runsGcRun(btn) {
  // 两步确认：第一次只把按钮改成「再点一次」，3 秒内没再点就复位。
  if (!_runsGcState.items.length) return;
  if (btn && btn.dataset.armed !== '1') {
    btn.dataset.armed = '1';
    const old = btn.textContent;
    btn.textContent = `⚠ 再点一次，删除 ${_runsGcState.items.length} 个目录`;
    setTimeout(() => {
      if (btn && btn.dataset.armed === '1') { btn.dataset.armed = '0'; btn.textContent = old; }
    }, 3000);
    return;
  }
  if (btn) { btn.disabled = true; btn.textContent = '删除中…'; }
  try {
    const res = await fetch(API + '/api/runs/gc', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dry_run: false, keep: _runsGcState.keep,
                             older_than_days: _runsGcState.days,
                             include_referenced: _runsGcState.incl }),
    });
    const d = await res.json();
    if (!res.ok || d.error) throw new Error(d.error || ('HTTP ' + res.status));
    const fail = (d.failed || []).length
      ? `；${d.failed.length} 个失败：${d.failed.map((f) => f.name).slice(0, 3).join('、')}` : '';
    toast(`已删除 ${d.count} 个目录，释放 ${d.freed_h}${fail}`, (d.failed || []).length ? 'error' : 'success');
    closeRunsGc();
    if (typeof loadDashboard === 'function') loadDashboard(false);
  } catch (e) {
    if (btn) { btn.disabled = false; btn.dataset.armed = '0'; btn.textContent = '重试删除'; }
    toast('删除失败：' + e.message, 'error');
  }
}
