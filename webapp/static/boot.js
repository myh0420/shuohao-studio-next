// 由 index.html 拆出：初始化（必须最后加载）
// 顶层函数保持全局，供 HTML 内联 onclick/onchange 调用

// ── 初始化 ─────────────────────────────────────────
loadDashboard();
(function () {
  // 版本静默同步后回到原来的页签，避免被弹回概览打断查看进度
  const p = sessionStorage.getItem('appResumePage');
  if (p) { sessionStorage.removeItem('appResumePage'); if (p !== 'dashboard') switchPage(p); }
})();

// 新建表单的默认值以服务端 /api/config 为准。
// index.html 里写死的 value="5"/value="120" 只是兜底常量：用户在配置页改过
// 「默认集数 / 默认单集时长」后，表单必须跟着变，否则一刷新就退回 5 集 120 秒，
// 与配置中心显示的值不一致，也容易被当成任务参数被改。
(async function initFormDefaults() {
  try {
    const r = await fetch(API + '/api/config');
    const cfg = await r.json();
    if (!cfg || cfg.error) return;
    const pair = [
      ['episodeSeconds', cfg.default_episode_seconds, () => _epSecTouched],
      ['episodes', cfg.default_episodes, () => _epsTouched],
      ['genre', cfg.default_genre, null],
      ['look', cfg.default_look, null],
      ['resolution', cfg.default_resolution, null],
      ['aspectRatio', cfg.aspect_ratio, null],
    ];
    for (const [id, val, touchedFn] of pair) {
      if (val === undefined || val === null || val === '') continue;
      if (touchedFn && touchedFn()) continue;          // 用户已经动过 → 不覆盖
      if (_touched && _touched.has(id)) continue;
      const el = document.getElementById(id);
      if (!el || el.value === String(val)) continue;
      // select 先确认存在该 option，避免把 select 置空
      if (el.tagName === 'SELECT' && !Array.from(el.options).some(o => o.value === String(val))) continue;
      el.value = val;
    }
    // 配置里的默认画幅可能被配置页改成 9:16，提示文案要跟着走
    if (typeof syncAspectHint === 'function') syncAspectHint();
  } catch (e) { /* 配置读取失败不阻塞新建流程，保持 HTML 里的兜底值 */ }
})();
