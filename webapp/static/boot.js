// 由 index.html 拆出：初始化（必须最后加载）
// 顶层函数保持全局，供 HTML 内联 onclick/onchange 调用

// ── 初始化 ─────────────────────────────────────────
loadDashboard();
(function () {
  // 版本静默同步后回到原来的页签，避免被弹回概览打断查看进度
  const p = sessionStorage.getItem('appResumePage');
  if (p) { sessionStorage.removeItem('appResumePage'); if (p !== 'dashboard') switchPage(p); }
})();
