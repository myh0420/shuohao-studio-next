// jobs-log.js — 任务实时日志弹窗（自持轮询，切页不停）（P190 从 jobs.js 1868 行拆出，2027-01-02）
//
// 依赖：core.js 必须先加载（$ / toast / api 等工具都在那里）。
// 本文件的顶层函数保持全局，供 HTML 内联 onclick/onchange 与其他 js 调用。
// 拆分口径见 docs/大文件拆分台账.md 第十四节。
// ⚠ 禁止重跑 .tmp/p190_split.py：它读的是 archive 里的旧快照，重跑会覆盖拆分后
//    新增的业务。要改直接编辑本文件。

// ── 任务实时日志（弹窗 + 自持轮询）──────────────────────────────
// 日志弹窗是全局浮层，计时器必须自持、与页签/jobsTimer 解耦（切页不停）。
// 后端 /api/job/<jid>/log 按字节游标增量返回；这里只追加新片段、自动滚到底。
let _logModal = null;
let _logJid = null;
let _logTimer = null;
let _logOffset = 0;
let _logAtBottom = true;
let _logAutoScroll = true;
let _logStatus = '';
let _logMore = false;        // 上一轮是否还有未读完的日志（大文件分段）

function stopLogPolling() {
  if (_logTimer) { clearTimeout(_logTimer); _logTimer = null; }
}

// 自持单一定时器：每轮 poll 结束后按状态决定下一次间隔。
// 弹窗是本页唯一浮层，计时器不能挂在页签轮询上（切页即停的老坑）。
function scheduleLogPoll(delay) {
  stopLogPolling();
  _logTimer = setTimeout(async () => {
    // 后台标签不拉日志，但保留调度链（不重排就会永久停更）；弹窗关闭由 closeJobLog 清 timer
    if (!pollingAllowed()) { scheduleLogPoll(delay); return; }
    await pollJobLogOnce();
  }, delay);
}

function closeJobLog() {
  stopLogPolling();
  if (_logModal) { _logModal.remove(); _logModal = null; }
  _logJid = null;
  _logOffset = 0;
}

// 手动「刷新」或首次打开：重置游标、清空内容，从头拉全量
async function reloadJobLog() {
  _logOffset = 0;
  const pre = document.getElementById('jobLogBody');
  if (pre) pre.textContent = '';
  await pollJobLogOnce();
}

async function pollJobLogOnce() {
  const jid = _logJid;
  const pre = document.getElementById('jobLogBody');
  if (!jid || !pre || !document.getElementById('jobLogModal') || _logJid !== jid) return;
  try {
    const url = API + '/api/job/' + encodeURIComponent(jid) + '/log?offset=' + _logOffset;
    const res = await fetch(url);
    const d = await res.json();
    // fetch 期间弹窗被关/换了任务：丢弃这次结果，避免污染下一个弹窗
    if (d.error || !document.getElementById('jobLogModal') || _logJid !== jid) return;
    _logStatus = d.status || '';

    if (d.text) {
      pre.appendChild(document.createTextNode(d.text));
      // 单弹窗最多留 ~4000 行，防长任务日志无限膨胀吃内存
      const lines = pre.textContent.split('\n');
      if (lines.length > 4000) pre.textContent = lines.slice(-4000).join('\n');
    }
    if (typeof d.next_offset === 'number') _logOffset = d.next_offset;
    _logMore = !d.eof;   // 大日志分段：eof=false 说明后面还有

    const head = document.getElementById('jobLogHead');
    if (head) {
      const label = { running: '⟳ 运行中', done: '✓ 完成', error: '✗ 失败',
                      cancelled: '⏹ 已取消' }[d.status] || (d.status || '—');
      head.textContent = '任务 ' + jid + ' · ' + label
        + ' · ' + (d.exists ? Math.round(d.size / 1024) + ' KB' : '暂无日志');
    }
    const empty = document.getElementById('jobLogEmpty');
    if (empty) empty.style.display = (d.exists && pre.textContent) ? 'none' : '';
    const tail = document.getElementById('jobLogTail');
    if (tail) tail.style.display = d.status === 'running' ? '' : 'none';

    if (_logAtBottom || _logAutoScroll) {
      const box = document.getElementById('jobLogBox');
      if (box) box.scrollTop = box.scrollHeight;
    }
    // 下一轮：还有分段没读完→立刻续读；还在跑→1.5s；已结束读到 EOF→停表
    if (_logMore) scheduleLogPoll(80);
    else if (d.status === 'running' || !d.status) scheduleLogPoll(1500);
    else stopLogPolling();   // 保留弹窗内容供查看/复制
  } catch (_) {
    // 单次失败：任务可能仍在跑，1.5s 后重试；不留僵尸定时器
    if (document.getElementById('jobLogModal')) scheduleLogPoll(1500);
  }
}

async function showJobLog(jid) {
  closeJobDetail();
  closeJobLog();
  _logJid = jid;
  _logOffset = 0;
  _logAtBottom = true;
  _logAutoScroll = true;
  const overlay = document.createElement('div');
  overlay.id = 'jobLogModal';
  overlay.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.6);z-index:1000;display:flex;align-items:center;justify-content:center;padding:20px;';
  overlay.innerHTML = `
    <div style="background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);max-width:960px;width:100%;height:76vh;display:flex;flex-direction:column;padding:18px;position:relative;">
      <button onclick="closeJobLog()" style="position:absolute;top:10px;right:12px;background:none;border:none;color:var(--text2);font-size:20px;cursor:pointer;">✕</button>
      <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px;padding-right:28px;">
        <h3 id="jobLogHead" style="margin:0;font-size:15px;color:var(--text1);">任务 ${esc(jid)} · 连接中…</h3>
        <button class="btn btn-secondary btn-sm" onclick="reloadJobLog()">⟳ 重新加载</button>
        <label style="font-size:12px;color:var(--text2);display:flex;align-items:center;gap:4px;cursor:pointer;">
          <input type="checkbox" id="jobLogAutoScroll" checked onchange="_logAutoScroll=this.checked;if(this.checked){const b=document.getElementById('jobLogBox');if(b)b.scrollTop=b.scrollHeight;}"> 自动滚动
        </label>
      </div>
      <div id="jobLogBox" class="log" style="flex:1;overflow:auto;padding:12px;font-size:12px;line-height:1.6;" onscroll="const b=this;_logAtBottom=(b.scrollHeight-b.scrollTop-b.clientHeight)<=24;">
        <pre id="jobLogBody" style="margin:0;font:inherit;white-space:pre-wrap;word-break:break-all;"></pre>
        <div id="jobLogEmpty" style="color:var(--text2);">加载中…（任务开始执行后，步骤与子进程输出会实时出现在这里）</div>
      </div>
      <div style="margin-top:8px;font-size:11px;color:var(--text2);display:flex;justify-content:space-between;">
        <span id="jobLogTail" style="display:none;">● 每 1.5 秒自动刷新，任务结束后自动停止</span>
        <span>日志含敏感信息时已自动脱敏；完整文件在产出目录 run.log</span>
      </div>
    </div>
  `;
  document.body.appendChild(overlay);
  _logModal = overlay;
  overlay.addEventListener('click', (e) => { if (e.target === overlay) closeJobLog(); });
  // pollJobLogOnce 内部按状态自调度下一轮；这里只发第一发
  await pollJobLogOnce();
}
// 把任务里的 config 渲染成「制作参数」区块，展示新建任务页所填/所选的内容
