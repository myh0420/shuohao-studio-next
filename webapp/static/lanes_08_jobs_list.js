/* lanes_08_jobs_list.js — 支路工作台第 8/12 片（P192 从 lanes.js 单 IIFE 切出）
 *
 * 职责：任务列表：loadJobs、行渲染、筛选、补摘要预热
 * 原行号：L7859-L9209（lanes.js 13803 行，切前快照在 archive/2027-01-02_p192/）
 *
 * 为什么是平铺而不是命名空间：P192 拍板「继续全局平铺，靠 <script> 顺序」。
 * 本片里的 function / const / let 都在 script 顶层，跨片共享全局词法环境；
 * 因此：
 *   1) 本片必须排在 lanes.html 里第 8 个（前一片之后、后一片之前），顺序不能换；
 *   2) 片内不要再包 IIFE —— 包了就把后面的片挡在外面了；
 *   3) 片与片之间不要出现同名顶层声明（重复 const/let 会直接 SyntaxError）。
 * 判据：scripts/check_js_parts.py 校验「拼接等价 + 无重名 + HTML 顺序一致」。
 */
'use strict';

async function loadJobs(preItems, force) {
  const lane = S.lane;
  // P177：这一批要分清"谁在画第二遍"。同一个首屏被画两次，两遍的成本都要算在
  // 人身上；以前没有任何一处记录，所以只能看到"列表慢"这个结果。
  if (PROF) {
    try {
      (window.__p177L = window.__p177L || []).push({
        t: Math.round(performance.now()), pre: Array.isArray(preItems),
        lane: lane, n: (window.__p177L || []).length
      });
    } catch (e) { /* 记不上不影响画 */ }
  }
  let items = preItems;
  if (!Array.isArray(items)) {
    try {
      const d = await jget('/api/lanes/jobs?lane=' + encodeURIComponent(lane));
      // P175：首屏这套账让页面自己带着走，以后不用再开 playwright 才看得见。
      // 只在"这一屏第一次拿到真数据"时打，切支路不覆盖（要对比首屏，不要对比切支路）。
      try {
        if (!window.__p175Marked) performance.mark('lanes:data');
      } catch (e) {}
      items = d.items || [];
      // P138：服务端把四段耗时一起回来了。预热路径（preItems）没有这份读数，
      // 不清掉上一次的——"这次"那行字就还是上一次真取到数的样子。
      S.listTiming = (d && d.timing) || null;
    } catch (e) {
      if (lane !== S.lane) return;      // 已经切到别的支路，错误别糊在新页上
      $('jobList').innerHTML = `<div class="empty">读取失败：${esc(e.message)}</div>`;
      return;
    }
    // 慢响应回程：请求发出后用户又切了支路，就把这份结果丢掉。
    // 否则 A 支路的 100 行会画到 B 支路的页签下（同源问题，比视觉更严重）。
    if (lane !== S.lane) return;
    // P169：这份是真数据，存成下次的首屏快照
    saveJobsSnap(lane, items);
    S.snapAt = 0;                       // 真数据到了，"上次看到"这句就该消失
  }
  // P177：先留住上一屏——判"这一趟是不是同一批行"要用它。以前没有这一份，
  // 于是预热带数据回来时只能整屏重画。
  const prevJobs = S.jobs || [];
  S.jobs = items;
  const box = $('jobList');
  const meta = LANE_META[lane] || LANE_META.talk;
  // 近期中位耗时是排队 ETA 的唯一依据：同一支路里 pil 片（约 60s）与 html
  // 场景动画（约 230s）混着跑，均值会被长尾拽高；中位数更接近"轮到我会等多久"
  S.typSec = LB ? LB.typicalDoneSeconds(S.jobs, 10) : null;
  // 名额按 config.json 下发值；没下发时 talk/reverse 都是 2（与 webapp/config.json 默认一致）
  S.cap = Number((S.caps || {})[lane]) || ((lane === 'talk' || lane === 'reverse') ? 2 : 1);
  // P173：listTimeBar 与 weightHistBar 各要发一个 fetch（list-time / weight-hist），
  // 以前跟列表数据挤在同一帧里抢带宽与主线程。它们只是「这一屏为什么会慢」的
  // 解释性读数，不是首屏要的内容 —— 行画完再回头补这两行字。
  listTickBar();                       // P138：每次都说一句"这次多少、花在哪一段"
  warmTickBar();                       // P140：这一屏补了几条摘要、哪几条没补上
  setTimeout(function () {
    try { listTimeBar(); } catch (e) { /* 读数不在就不画 */ }
    try { weightHistBar(); } catch (e) { /* 同上 */ }
  }, 400);
  pinSoonBanner();                     // P137：钉住快到期时在列表顶上主动说一句
  // P122：搜索只筛"画出来哪些行"，不动 S.jobs —— 勾选、批量删、面板统计都还要
  // 按全量算，否则"筛出 3 条全选"会变成"这一支路只剩 3 条"。
  const q = String(S.q || '');
  const shown = filterJobs(S.jobs, q);
  const _kf = String(S.cvKindFilter || '');
  const nRun = shown.filter(j => j.status === 'running').length;
  const nQ = shown.filter(j => j.status === 'queued').length;
  $('listHint').textContent = (S.snapAt ? '（上次看到 ' + new Date(S.snapAt).toTimeString().slice(0, 5) + ' · 正在刷新…）' : '')
    + (S.jobs.length
    ? ((_kf ? ('只列' + (_kf === 'try' ? '试片' : '整片') + ' ' + shown.length
        + ' / 共 ' + S.jobs.length)
      : (q ? ('筛出 ' + shown.length + ' / 共 ' + S.jobs.length) : (S.jobs.length + ' 条')))
       + (nRun || nQ ? ` · ${nRun} 跑 / ${nQ} 排队` : '')
       + (S.typSec ? ` · 近期中位耗时 ${Math.round(S.typSec)}s` : ''))
    : '');
  try { cvKindOnlyBar(); } catch (e) { /* 提示条不在就不画 */ }
  if (!S.jobs.length) {
    box.innerHTML = '<div class="empty">' + esc(meta.empty) + '</div>';
    syncPickUI();
    return;
  }
  // 搜不到和一条都没有是两件事。以前共用一句"还没有任务"，人搜完以为记录没了。
  if (!shown.length) {
    // P149：搜框里打了像日期的词，要说明白"这里不按日期找"，并指去能按天看的那一层
    const _dh = _kf ? '' : qDateHintTxt(q);
    box.innerHTML = '<div class="empty">' + (_kf
      ? ('这一支路里没有' + (_kf === 'try' ? '试片' : '整片') + '。点上面的「看全部」回到全部。')
      : ('这一支路没有匹配「' + esc(q) + '」的任务。'
        + (_dh ? '<br>' + esc(_dh) : '换个词，或点工具条上的「清空」。'))) + '</div>';
    syncPickUI();
    return;
  }
  // 重画会丢滚动位置：翻到第 40 条点开详情回来，列表又跳回顶。这里记一下再还回去。
  const keepTop = box.scrollTop;
  try {
    if (!window.__p175Marked) {
      window.__p175Marked = 1;
      performance.mark('lanes:firstRow');
      // 一行搞定"首屏四个时刻"：html 解析到 head / 数据到手 / 第一行进 DOM。
      // 差值就是"等脚本"与"渲染"两段，谁也糊不了谁。
      performance.measure('lanes:head→data', 'lanes:html', 'lanes:data');
      performance.measure('lanes:data→firstRow', 'lanes:data', 'lanes:firstRow');
      performance.measure('lanes:head→firstRow', 'lanes:html', 'lanes:firstRow');
    }
  } catch (e) { /* 老浏览器没有 mark 就跳过，不影响渲染 */ }
  // P177：226 行模板拼成一个字符串再一次性塞进去。这里把"拼串"和"塞进去"分开打点——
  // 两件事的量级差很多，糊在一起就不知道省哪一段。
  const jobRow = (j) => {
    const bits = [];
    if (lane === 'reverse') {
      if (j.total_sec) bits.push(fmtT(j.total_sec));
      if (j.shots) bits.push(j.shots + ' 镜');
      if (j.avg_shot_sec) bits.push('均 ' + Number(j.avg_shot_sec).toFixed(2) + 's');
      if (j.silence_ratio !== null && j.silence_ratio !== undefined) bits.push('静音 ' + Math.round(j.silence_ratio * 100) + '%');
      if (j.speech_rate_cps) bits.push(Number(j.speech_rate_cps).toFixed(2) + ' 字/秒');
      if (j.talk_rate) bits.push('rate ' + j.talk_rate);
      // 排队中还没 probe，时长/镜数都没有：这里给个位次，卡片才不是一行空信息
      if (j.status === 'queued' && j.queue_pos) bits.push('队列第 ' + j.queue_pos + ' 位');
    } else if (lane === 'codev') {
      // 代码视频的行（P89）：几镜 / 多长 / 什么风格 / 渲了多少真帧。
      // 复用率是这一支路最能自查的数 —— 每镜都在动，复用率高就说明画面被冻住了。
      if (j.total_sec) bits.push(fmtT(j.total_sec));
      if (j.shots) bits.push(j.shots + ' 镜');
      if (j.style) bits.push(j.style);
      // P147：画幅已提到行首小标（arPillHtml），这串灰字里不再重复一次
      if (j.frames) bits.push((j.rendered != null ? j.rendered : '?') + '/' + j.frames + ' 真渲');
      if (j.reuse_pct) bits.push('复用 ' + Number(j.reuse_pct).toFixed(0) + '%');
      // P109：覆盖/继承搬上列表行。详情里那句"整段 465 帧里真算过 285 帧、曾被继承 180 帧"
      // 要翻到轴块才看得到；列表先给六个字，不点开也能判断"这条片子被真算过多少"。
      // P110：这一项做成可点的（`jump:` 前缀在渲染时换成链接），点了直接滚到覆盖那一屏。
      if (j.cover && Number(j.cover.span) > 0) {
        const cvR = Number(j.cover.rendered), cvS = Number(j.cover.span);
        const cvC = Number(j.cover.copied);
        const cvTxt = (cvR >= cvS ? '全覆盖 ' + cvS : '覆盖 ' + cvR + '/' + cvS)
          + (cvC ? ' · 继承 ' + cvC : '');
        bits.push('jump:' + cvTxt);
      }
      // P110：最后一趟真算是什么时候。只有累计的"算过多少"会让人以为
      // 那些帧现在还作数——四十几轮的任务里，最早那批可能早就不是这一版了。
      if (j.cover && j.cover.last_at) {
        bits.push('末次真算 ' + String(j.cover.last_at).replace('T', ' ').slice(5, 16));
      }
      // P90：配乐与接触表都是"有没有"，所以只在有值时上卡；没有就整条不出现，
      // 免得每行都挂一个"没配乐"的灰字。
      if (j.music) bits.push('♪ ' + j.music);
      // P125：音效几个、哪一套。跟「♪ 卡点」并排：一个是配乐，一个是动作音，
      // 回看时"这版是不是我试过的文字套"不该靠点进详情才知道。
      // P126：这一项做成可点的——点一下从这条片子**已落盘**的音效里切 3 秒来听。
      // 名字听着像不像样，光看"中性套 / 15 个"是判不出来的。
      if (j.sfx) bits.push('sfxtry:' + j.sfx);
      // P127：表和片各自是什么时候的。行上原来只有「末次真算」，那是帧被算过的时刻；
      // 改完表没点开始渲时它一文不变，人就看不出"我眼前这一版其实还没出片"。
      if (j.edit_at) {
        const fmtT = (s) => String(s || '').replace('T', ' ').slice(5, 16);
        bits.push('build:' + ('表 ' + fmtT(j.edit_at)
          + (j.film_at ? ' · 片 ' + fmtT(j.film_at) : ' · 还没出片')));
      }
      if (j.edit_newer) bits.push('改了没重渲');
      // P128：末次改动到底是哪一镜的哪个字段。「改了没重渲」只说了"改过"，
      // 而改的是第 2 镜还是第 7 镜，直接决定要重渲多少——这个数就在 edit_log.json 里。
      if (j.edit_last && j.edit_last.shot) {
        const _el = j.edit_last;
        const _fld = (_el.field_names || []).join('、') || '字段';
        bits.push('editlast:' + ('末次改动 第' + _el.shot + '镜 ' + _fld)
          + '\u0001' + (_el.at || ''));
      }
      if (j.contact) bits.push('接触表 ' + j.contact);
      // P133：这一版 vs 上一版的 SSIM。原来只有点进详情才看得见，而"这一镜改完
      // 要不要回退"常常是在列表上扫一眼就定的。做成可点的：点一下开详情、滚到那一行。
      // 逐镜点名只放在 title 里——行上已经挤，镜号是"要改回去时"才需要的细节。
      if (j.prev_ssim !== undefined && j.prev_ssim !== null) {
        // P133：同表重渲时逐镜都是 1.0000，那时写"掉得最多的是第 1 镜"就是假警报。
        // 整片已经是 1.0000（或者逐镜最差也 ≥0.99995）就说"实质没变"。
        const _flat = Number(j.prev_ssim) >= 0.99995
          || (j.prev_worst_ssim !== undefined && Number(j.prev_worst_ssim) >= 0.99995);
        const _ws = (!j.prev_worst) ? ''
          : (_flat ? '；逐镜都一样，这一版实质没变'
            : `；掉得最多的是第 ${j.prev_worst} 镜（${Number(j.prev_worst_ssim).toFixed(4)}）`);
        const _from = j.prev_from ? `上一次出片是任务 ${j.prev_from}` : '对的是本目录的上一版';
        bits.push('prevssim:' + `SSIM ${Number(j.prev_ssim).toFixed(4)}` + '\u0001' + (_from + _ws));
      }
      // P113：画面在不在动。这一项是"要不要点开看"的分水岭——一条条不动的片子
      // 在列表上也该是灰的，而不是等点进去才发现。没验过（老目录）就整条不出现。
      if (j.hud) {
        bits.push((j.hud_ok ? '条在动 ' : '条没在动 ') + (j.hud_note || ''));
        // P115：这次用的是哪把尺子，缩成一个圆点挂在行上（面积法实心、退回整数尺子空心）。
        // 那几个百分数可不可信，全看这一件事；但行上已经挤满，所以只留点，话放 title 里。
        if (j.hud_ruler) bits.push('ruler:' + j.hud_ruler + '\u0001' + (j.hud_ruler_note || ''));
      }
      // P113：响度。行上已有「♪ 3 卡点」，但"有没有配乐"和"响不响"是两件事：
      // −20 LUFS 的片子在列表上跟 −14 的长得一样，直到人拿手机放才发现听不见。
      if (j.loud) {
        bits.push((j.loud_ok ? '音量 ' : '音量⚠ ') + j.loud + (j.loud_note ? '（' + j.loud_note + '）' : ''));
      }
      // P91：试片行会写「试片 3.0s / 整段 25.2s」——两个数都在，才不会被当成"才 3 秒的片子"
      // P134：光有字不够。一条 1 秒探针和一条整片在列表上是同一副样子，扫一眼分不出来，
      // 于是"这条怎么才 2 MB"的疑问每次都要重新犯一遍。改成前缀 `probe:` → 渲染成
      // 带边框的小胶囊（视觉上与其它灰字分开），title 里写清"整段还没渲"与
      // "它与整片分开记账、不参与比上次提交"。
      if (j.preview_sec) {
        const _ps = Number(j.preview_sec).toFixed(1);
        const _po = j.preview_of ? Number(j.preview_of).toFixed(1) : '';
        bits.push('probe:' + '试片 ' + _ps + 's' + '\u0001'
          + ('只渲了前 ' + _ps + 's' + (_po ? '，整段 ' + _po + 's 还没渲' : '，整段还没渲')
            + '。试片与整片分开记账（成本账里是另一桶），不参与「比上次提交」'));
      }
      // P92：等在门口的任务必须能在列表上一眼认出来——否则人只会看到一条
      // 一直"运行中"的任务，然后以为它卡死了
      // P134：混音链自检没过也挂在这儿。它在详情里是一条警告，而警告是"按时间排的"、
      // 跟具体哪条片不绑定；列表上不挂，一条掉了旁白的片子跟"旁白正常、只是没字可念"
      // 的片子长得一模一样。这一格写"纯配乐"三个字就够了，原因进 title。
      // P136：两种原因分开。`mix` = 混音链自检没过（链子的事），
      // `voice` = 自检过了、旁白却没合成出来（音色/引擎的事）。
      // 前者改滤镜，后者改音色——措辞不分，人不知道该动哪一头。
      if (j.voiceless) {
        const _vk = (j.voiceless_kind === 'voice') ? 'voice' : 'mix';
        bits.push('voiceless:' + _vk + '\u0001' + j.voiceless);
      }
      // P160：成片体检。原来只在详情里，列表上一片"看着都还行"——
      // 黑帧 1.2 秒、末尾 3.6 秒没人声、有一镜只有 1.4 秒的片子，
      // 和一条干净片子长得一模一样。没过的挂红胶囊，通过的挂一句灰字：
      // 「验过」本身也是信息，否则分不清"没毛病"和"没验"。
      if (j.media_ok === true || j.media_ok === false) {
        bits.push('media:' + (j.media_ok ? '体检通过' : '体检没过')
          + '\u0001' + (j.media_prof ? ('按 ' + j.media_prof + ' 档量；') : '')
            + (j.media_note || '') + '\u0001' + (j.media_at || '')
          + '\u0001' + (j.media_hum ? ('、' + j.media_hum) : '')
          + '\u0001' + (j.media_short ? ('；' + j.media_short + ' 镜短于 '
            + Number(j.media_short_min || 0).toFixed(1) + ' 秒') : ''));
      }
      // P136：prev 里钉住的那一份还剩几天。钉住是"不许被裁掉"的保护，而保护是会过期的——
      // 快到期却只在详情里写着，等于"等片子被裁了才发现"。行上给一句话就够了。
      if (j.prev_pin_left != null && Number(j.prev_pin_left) >= 0 && j.prev_pin_until) {
        bits.push('pin:' + Number(j.prev_pin_left) + '\u0001' + j.prev_pin_until
          + '\u0001' + (j.prev_pin_expired ? '1' : ''));
      }
      if (j.gate_state === 'waiting') bits.push('⏸ 待确认');
      else if (j.gate_state === 'timeout') bits.push('门超时未确认');
      // P105：帧图探活的结果要回到列表行。详情里写着"帧图打不开"，列表行却还是
      // 一副"什么都在"的样子，就是同一件事两个说法——这条也是这一批要收掉的那类。
      if (S.frameDead[j.id] || j.frames_dead === true) {
        // P106：优先用这一趟页面上数出来的个数，其次用服务端落的账。
        const dn = Number((S.frameDeadN || {})[j.id] || j.frames_dead_n || 0);
        bits.push(dn > 0 && dn < 99 ? `${dn} 个比点帧打不开` : '帧图打不开');
      }
      if (j.status === 'queued' && j.queue_pos) bits.push('队列第 ' + j.queue_pos + ' 位');
    } else {
      if (j.total_sec) bits.push(fmtT(j.total_sec));
      if (j.sentences) bits.push(j.sentences + ' 句');
      if (j.shots) bits.push(j.shots + ' 板');
      if (j.engine) bits.push(j.engine + (j.rate ? ' ' + j.rate : ''));
      // P147：画幅已提到行首小标（arPillHtml），这里不再重复
      if (j.ok === true) bits.push('校验通过');
      if (j.ok === false) bits.push('校验有问题');
      // P73：两个上限账只在非 0 时上卡 —— 0 是常态，常态不该占位置。
      // capped = 静帧复用撞 max_copy 的次数，sec_forces = 整秒边界强制真渲次数；
      // 两者都代表"本该省下的渲染没省下"，是能自查的画面/性能信号。
      if (j.capped) bits.push(`复用撞上限 ${j.capped} 次`);
      if (j.sec_forces) bits.push(`整秒强制渲染 ${j.sec_forces} 次`);
      // P86：插画背景上台面。0 镜是常态（没配图就是纯色底），不占位置；
      // 压暗值只在这一片真的有图时才有意义，自适应开着就标个「自」。
      if (j.art_n) {
        bits.push('插画 ' + j.art_n + ' 镜'
          // P110：有上限就把上限一起写出来——"3 镜"到底是全部还是被上限压过，得看得出来。
          + (j.art_max ? '/ 上限 ' + j.art_max : '')
          // P111：想要几张、被砍掉几张。"配 6 张"到底是刚好够，还是想画 8 被压到 6，
          // 只有把 want/cut 一起写出来才分得清——这也是这一片"出了几次图"的口径。
          + (j.art_want ? '（想画 ' + j.art_want
            + (j.art_cut ? '、上限压掉 ' + j.art_cut : '') + '）' : '')
          + (j.art_scrim != null ? ' · 压暗 ' + Number(j.art_scrim).toFixed(2) : '')
          + (j.art_auto === false ? '（固定）' : ''));
      }
      // P87：降级镜。只在 >0 时出现 —— "配了图但压到最暗也读不清，退回了纯色底"
      // 是这条片子最该被看见的一件事，藏在详情里等于没说。
      if (j.art_fb > 0) bits.push(`其中 ${j.art_fb} 镜降级纯色底`);
      // P160：成片体检也上口播行（与代码视频同一套口径、同一份账）。
      if (j.media_ok === true || j.media_ok === false) {
        bits.push('media:' + (j.media_ok ? '体检通过' : '体检没过')
          + '\u0001' + (j.media_prof ? ('按 ' + j.media_prof + ' 档量；') : '')
            + (j.media_note || '') + '\u0001' + (j.media_at || '')
          + '\u0001' + (j.media_hum ? ('、' + j.media_hum) : '')
          + '\u0001' + (j.media_short ? ('；' + j.media_short + ' 镜短于 '
            + Number(j.media_short_min || 0).toFixed(1) + ' 秒') : ''));
      }
      // P88：氛围底。只在开着的时候说一句（关掉是默认以外的事，列表不必每次都念）。
      if (j.scene && j.scene.on) {
        bits.push('氛围底 ' + Number(j.scene.strength != null ? j.scene.strength : 0.6).toFixed(2));
      }
    }
    // 排队中的卡：位次 + 预计开始（talk / reverse 同一套口径）
    if (j.status === 'queued') {
      if (j.queue_pos && lane !== 'reverse') bits.push('队列第 ' + j.queue_pos + ' 位');
      const ahead = (j.queue_ahead != null && j.queue_ahead !== '')
        ? Number(j.queue_ahead)
        : Math.max(0, (Number(j.queue_pos) || 1) - 1);
      const eta = (LB && S.typSec) ? LB.estimateWaitSeconds(ahead, S.cap, S.typSec) : null;
      if (eta) bits.push('约 ' + eta + 's 后开始');
    }
    // P126：缩略图懒加载。226 条口播一次铺开就是 226 个 png 请求（每张 48KB），
    // 服务端每请求一线程、还要跟列表接口抢 GIL —— 首屏实测 2.5 秒里一多半在排队
    // 等这些帧图。loading="lazy" 把并发压到"视口里那几张"，往下滚才接着取。
    // P174：这个格子 CSS 定的是 76×43，以前拉的是原图——113 张封面合计 7.86 MB，
    // 最大一张 1.33 MB，一张图能把一整屏的带宽吃干净。这里优先走服务端的同目录缩图
    // （`<名>_t320.webp`，第一次缩完就落盘），缩图没生成就 onerror 退回原图一次，
    // 退回也失败就把格子藏掉，别留个破图标。宽高属性与 CSS 一致，省一次重排。
    const thumbSrc = j.thumb_url || j.poster_url || '';
    const thumb = thumbSrc
      ? `<img class="thumb" src="${esc(thumbSrc)}" alt="" width="76" height="43"
           loading="lazy" decoding="async" data-full="${esc(j.poster_url || '')}"
           onerror="var f=this.dataset.full;if(f&&this.src!==f){this.src=f;this.dataset.full='';}else{this.style.visibility='hidden';}">`
      : `<div class="thumb ph">${lane === 'reverse' ? '无表' : '无帧'}</div>`;
    const head = lane === 'reverse'
      // 参考片名：跑完的取 probe.json 里的 src_name；排队/在跑的还没 probe，
      // 服务端会用提交时的 reverse_src 兜一个 src_name（否则卡片是「（无参考片）」）。
      ? (j.src_name || outLabel(j.output_rel || j.output)
         || (j.status === 'queued' ? (j.queue_note || '排队等待并发名额…') : '（无参考片）'))
      // 排队中的任务还没跑到"写 input.txt"那一步，script_head 是空的：
      // 这时把排队原因当标题，卡片才不是一行"（无口播稿副本）"。
      // P122：再加一层产出目录兜底 —— 轻剪辑与代码视频本来就没有口播稿，
      // 61 条行全是同一个占位等于没有标题，搜索也就白搭。
      : (j.script_head || outLabel(j.output_rel || j.output)
         || (j.status === 'queued' ? (j.queue_note || '排队等待并发名额…') : '（无口播稿副本）'));
    // P122：勾选框最前、删除键最后。两个都 stopPropagation —— 整卡点击是打开详情。
    const picked = !!(S.pick && S.pick.has(String(j.id)));
    return `<div class="job ${j.id === S.sel ? 'sel' : ''}" data-jid="${esc(j.id)}" data-st="${esc(j.status || '')}">
      <label class="pick" title="勾上这条，可批量删"><input type="checkbox" data-pick="${esc(j.id)}"${picked ? ' checked' : ''}></label>
      ${thumb}
      <div class="body">
        <div class="l1">${statusChip(j.status)}
          <span class="id">${esc(j.id)}</span>
          <span style="color:var(--fg3);font-size:12px">${esc((j.started_at || '').replace('T', ' ').slice(0, 16))}</span>
          ${arPillHtml(j.ar)}
        </div>
        <div class="head" title="${esc(j.src || j.script_head || j.output || '')}">${esc(head)}</div>
        <div class="l2">${bits.map((b) => {
          // P110：覆盖那一项要能点。点一下直接打开详情并滚到覆盖那一屏——
          // 以前行上给了"覆盖 285/465"，人点开详情还要自己往下找那段解释。
          if (typeof b === 'string' && b.indexOf('jump:') === 0) {
            return `<a href="javascript:void(0)" class="cover-jump" data-jid="${esc(j.id)}"
              title="点开这条任务，直接跳到覆盖那一屏">${esc(b.slice(5))}</a>`;
          }
          // P126：音效那一项点了就地试听（切 3 秒，不重算）
          if (typeof b === 'string' && b.indexOf('sfxtry:') === 0) {
            return `<a href="#" class="sfx-try" data-jid="${esc(j.id)}"
              title="从这条片子已经混好的音效里切 3 秒，听一下这套套子的手感（不重算）">♪ ${esc(b.slice(8))}</a>`;
          }
          // P133：这一版 vs 上一版的画质差。点一下开详情并滚到那一行——
          // 行上给数、点开给逐镜明细，两步接上就不用再自己往下找。
          if (typeof b === 'string' && b.indexOf('prevssim:') === 0) {
            const _pv = b.slice(9).split('\u0001');
            return `<a href="javascript:void(0)" class="prev-cmp" data-jid="${esc(j.id)}"
              title="${esc(_pv[1] || '')} · 点开这一条，直接跳到并排画质那一行">⟲ ${esc(_pv[0] || '')}</a>`;
          }
          // P134：试片胶囊。看一眼就知道"这是一条探针"，不必点开详情才不会拿它当整片。
          // P135：胶囊本身可点——"这是一条试片"之后的一个问题一定是"那它整段长什么样、
          // 上一条整片是什么数"，答案在详情页。点了开详情并滚到「这条片子」那一块。
          if (typeof b === 'string' && b.indexOf('probe:') === 0) {
            const _pb = b.slice(6).split('\u0001');
            return `<a href="javascript:void(0)" class="probe-pill probe-jump"
              data-jid="${esc(j.id)}"
              title="${esc((_pb[1] || '') + '　· 点开看整段（这条试片所在的详情）')}">${esc(_pb[0] || '')}</a>`;
          }
          // P134：混音链自检没过 → 这条是纯配乐出片（没有旁白）。
          // 行上不挂的话，它跟一条"旁白正常、只是没人说话"的片子在列表上长得一样。
          // P136：编码改成 `voiceless:<kind>\u0001<原因>`，两种原因两套措辞。
          if (typeof b === 'string' && b.indexOf('voiceless:') === 0) {
            const _vb = b.slice(10).split('\u0001');
            const _kind = _vb[0] === 'voice' ? 'voice' : 'mix';
            const _why = _vb[1] || '';
            const _txt = _kind === 'voice' ? '纯配乐⚠' : '纯配乐';
            const _ti = _kind === 'voice'
              ? ('这条本该有人声，旁白没合成出来：' + _why
                + '。片子里只有配乐——先看音色/引擎，再出一遍')
              : ('混音链自检没过：' + _why
                + '。C6 在长编码前空跑了一遍滤镜图，不过就回落纯配乐——'
                + '宁可交一条只有配乐的，也不交一条"报错但看着像成品"的空音轨');
            return `<span class="voiceless-pill" title="${esc(_ti)}">${esc(_txt)}</span>`;
          }
          // P136：钉住还剩几天。≤3 天转警示色 —— 保护快过期这件事，
          // 等片子被裁掉再说就晚了。
          if (typeof b === 'string' && b.indexOf('pin:') === 0) {
            const _pb = b.slice(4).split('\u0001');
            const _d = Number(_pb[0] || 0);
            const _until = _pb[1] || '';
            const _exp = _pb[2] === '1';
            if (_exp) {
              return `<span class="voiceless-pill" title="钉住已过期：这份 prev 不再受保护，会按「最多留几份」被裁掉。要留就再点一次「钉住这版」">钉已过期</span>`;
            }
            const _soon = _d <= 3;
            return `<span${_soon ? ' class="voiceless-pill"' : ''}
              style="${_soon ? '' : 'color:var(--fg3)'}"
              title="prev 里这一份被钉到 ${esc(_until)}（还剩 ${_d} 天）。钉住的不占「最多留几份」的名额，过期后仍按上限裁">钉住${_soon ? '仅剩' : ''} ${_d} 天</span>`;
          }
          // P127：表和片的时刻。悬停解释这两个时间是怎么来的——
          // 不解释的话"表 12-27 13:41"会被当成"这条任务提交的时间"。
          if (typeof b === 'string' && b.indexOf('build:') === 0) {
            return `<span title="「表」是剪辑表 edit.json 上次被改的时刻，「片」是 final 目录里最新一条 mp4 的时刻。表比片新＝改完还没点开始渲">${esc(b.slice(6))}</span>`;
          }
          // P128：末次改动（第几镜的哪个字段 / 什么时候）。灰字、带悬停——
          // 它是"要重渲多少"的依据，不是警告，所以不用警示色；但必须能看见。
          if (typeof b === 'string' && b.indexOf('editlast:') === 0) {
            const _pp = b.slice(9).split('\u0001');
            return `<span class="edit-last" title="改动的记账在运行目录的 edit_log.json：哪一镜、哪个字段、旧值→新值、什么时候。改了第 N 镜，前 N-1 镜的帧还能复用">${esc(_pp[0] || '')}</span>`;
          }
          // P127：表比片新。用警示色，扫列表时一眼能看到哪些行"眼前这版还没出片"。
          if (b === '改了没重渲') {
            return '<span style="color:var(--bad)" title="剪辑表比成片新：这条改完还没渲，列表里看到的是上一版片子">改了没重渲</span>';
          }
          // P115：尺子微标。实心＝面积法（宽度是浮点，台阶读得出来），
          // 空心＝退回了整数尺子（只有 1/2/3 三档，判冻更保守）。
          if (typeof b === 'string' && b.indexOf('ruler:') === 0) {
            const parts = b.slice(6).split('\u0001');
            const kind = parts[0] || '';
            const sub = kind === 'span_sub';
            const why = sub
              ? '面积法：条右端的过渡像素按覆盖率折成小数，宽度是浮点，逐帧台阶读得出来'
              : ((kind === 'span_int' || kind === 'span')
                ? '退回了整数尺子：面积法在这条片子上不稳，只能用整数列宽（台阶会粗一档）'
                : '这把尺子没记下名字（' + kind + '）');
            const note = parts[1] ? '。' + parts[1] : '';
            return `<span class="ruler-dot${sub ? '' : ' hollow'}"
              title="${esc(why + note)}"></span>`;
          }
          // P160：成片体检。没过挂红胶囊，通过挂一句灰字带绿点——
          // 「验过」和「没毛病」是两件事，页面必须分得清（老目录没有这份账就不挂）。
          // 悬停里把门限文件和"重新体检"指出来：看完这句，下一步就是去复量。
          if (typeof b === 'string' && b.indexOf('media:') === 0) {
            const _mb = b.slice(6).split('\u0001');
            const _bad = (_mb[0] || '').indexOf('没过') >= 0;
            const _ti = (_mb[1] || '') + (_mb[3] || '') + (_mb[4] || '')
              + (_mb[2] ? '　· 体检于 ' + _mb[2] : '')
              + '　· 门限在 config/media_check.json；改完点详情里的「重新体检」即时复量（不重跑管线）';
            return `<a href="javascript:void(0)" class="media-pill${_bad ? ' bad' : ''}"
              data-jid="${esc(j.id)}" title="${esc(_ti)}">${esc(_mb[0] || '')}</a>`;
          }
          return '<span>' + esc(b) + '</span>';
        }).join('')}</div>
        ${warmFailLine(j)}
        ${whyLine(j)}
      </div>
      <button class="ghost job-del" type="button" data-del="${esc(j.id)}"
        title="删掉这条任务（只删任务库里的记录，盘上的产物不动）">✕</button>
    </div>`;
  };
  // P177：把这一版的"一行长什么样"留给 refreshRows——补摘要、单条再试都只换那几行。
  rowRenderer = jobRow;
  rowRendererLane = lane;
  // P177：这一屏会被画两遍——首屏一次（fetch），预热带数据回来再一次（preItems）。
  // 第二遍以前是整屏重画：刚画好的一屏连同滚动位置、勾选、正在看的那一行全部推倒重来，
  // 人会看到列表"闪一下"。同一批行（id 序列一样）就只换内容真变了的那几行。
  // force 是 refreshRows 那条"就是要重画这几行"的路，不许被这里吞掉；
  // preItems === S.jobs 是"筛选词变了，拿现成数据重画一遍"那条路（setQ / 全选），
  // 数据没变但该画的行变了——这条也不能被短路吞掉，否则筛出 10 条页面还是 226 行。
  const sameBatch = prevJobs.length > 0 && prevJobs.length === items.length
    && preItems !== S.jobs
    && prevJobs.every((j, i) => String(j.id) === String((items[i] || {}).id));
  if (PROF) {
    try {
      (window.__p177D = window.__p177D || []).push({
        t: Math.round(performance.now()), pre: Array.isArray(preItems), force: !!force,
        pn: prevJobs.length, en: items.length, same: !!sameBatch
      });
    } catch (e) { /* 记不上不影响画 */ }
  }
  if (!force && Array.isArray(preItems) && sameBatch) {
    const changed = items.filter((nj, i) => JSON.stringify(nj) !== JSON.stringify(prevJobs[i]));
    if (!changed.length) return;                    // 一模一样，一个像素都不用动
    pmark('lanes:listPatch');
    const kids = Array.prototype.slice.call(box.children).filter((el) => el && el.dataset && el.dataset.jid);
    changed.forEach(function (nj) {
      const id = String(nj.id);
      const el = kids.filter((x) => x.dataset.jid === id)[0];
      if (!el) return;
      const tmp = document.createElement('div');
      tmp.innerHTML = jobRow(nj);
      if (tmp.firstElementChild) el.replaceWith(tmp.firstElementChild);
    });
    try { renderFailGroups(); } catch (e) { /* 分组画不出来不影响列表 */ }
    try { syncPickUI(); } catch (e) { /* 同上 */ }
    return;
  }
  // P177：首屏只拼前 24 行（一屏就是六七行），余下的等这一帧画出来再接上去。
  // 追加都在末尾，前面的行不动，滚动位置就不会跳；补完再把位置还回去。
  // 实测 226 行拼串 + 一次性塞进去约 30 ms——不是大头，但它是首帧前面那一段里唯一能挪的。
  const CHUNK_FIRST = 24;
  const CHUNK_REST = 48;
  // P178：余下 202 行怎么补，两种做法差一个量级，所以给个把手。
  // "一批一等帧"（P177 的做法）补完要 169 ms，其中大半是 4 次等帧；
  // 余下 202 行本身只有二十几毫秒的活。默认改成首帧后一次补完，地址带
  // ?rest=chunk 退回旧做法，两侧同机交替才量得清这一步值多少。
  const REST_ALL = !/[?&]rest=chunk/.test(location.search);
  // 慢机保护：一次性补完在慢机上会变成一段很长的任务。头一批量到超过这个数，
  // 余下的自动退回"一批一等帧"——宁可多等几帧，也不要一次卡死半秒。
  const REST_SLOW_MS = 25;
  // 对照把手：?rows=all 退回"一次拼全"的旧做法，两侧才量得清分批省了多少。
  const NO_CHUNK = /[?&]rows=all/.test(location.search);
  const firstRows = NO_CHUNK ? shown : shown.slice(0, CHUNK_FIRST);
  const restRows = NO_CHUNK ? [] : shown.slice(CHUNK_FIRST);
  // P177：这一屏可能被画两遍（首屏一次、预热带数据再进来一次）。上一遍如果还有
  // 批次没补完，它不能往新画的那一屏里继续塞——每一遍领一个号，号变了就停手。
  const gen = (S.listGen = Number(S.listGen || 0) + 1);
  const rowsHtml = firstRows.map(jobRow).join('');
  pmark('lanes:listStr');
  box.innerHTML = rowsHtml;
  // P177：这里原来读 box.scrollHeight 求"夹紧值"。226 行刚写进 DOM，这一读就把
  // 整表的同步布局顶上来——首帧被它堵在后面。直接赋值，浏览器自己会夹到最大值。
  box.scrollTop = keepTop;
  pmark('lanes:listHtml');
  // P177：写进 DOM 之后还剩三件重活——量行高（要读 24 次布局）、给每一行挂十来个入口、
  // 画失败分组与补缺摘要。它们只决定"点得动"，不决定"这一屏长什么样"。
  // 实测首行入 DOM 到真正画出来隔 85–132 ms，其中紧跟着一段 54–59 ms 长任务，就是这段。
  // 现在先让浏览器把这一帧画出来，再把它们挂上去。
  const finishList = function () {
    roweightTick(lane);
    syncPickUI();
    bindJobsOnce(box);
    pmark('lanes:listBind');
    // P177：余下的行接上去。委托绑定挂在容器上，新加进来的行天然继承，不必再绑一遍。
    // P178：默认一次补完（余下 202 行本身约二十几毫秒），不再"一批一等帧"；
    // 慢机上头一批超过 REST_SLOW_MS 就自动退回分批，避免一次卡死。
    (function appendRest() {
      if (!restRows.length) { pmark('lanes:listDone'); return; }
      let i = 0;
      let mode = REST_ALL ? 'all' : 'chunk';
      let busy = false;
      // 补行前的位置：人要是已经滚开了，补完就不许把他拽回原处（P177 那版无条件还回去）
      const topBefore = (function () { try { return box.scrollTop; } catch (e) { return 0; } })();
      if (PROF) (window.__p178R = window.__p178R || []);
      const done = function () {
        try { box.removeEventListener('scroll', onNearEnd); } catch (e) { /* 没挂上也无妨 */ }
        pmark('lanes:listDone');
        // 行补齐了，总高才够原来的位置；这时把位置还回去，不然停在半路。
        // 但只在"位置没被人动过"的时候还。
        try {
          if (Math.abs(box.scrollTop - topBefore) <= 4) box.scrollTop = keepTop;
        } catch (e) { /* 不还也不影响看得见的部分 */ }
      };
      // P178：万一这一步被拆成了几段（慢机），人在中途滚到已经渲染出来的末尾，
      // 看见的就是"列表到底了"——其实后面还排着两百条。这时候别再等下一帧，
      // 当场把余下的补上去。只在"底下不足一屏"时触发，正常滚动不打扰。
      const onNearEnd = function () {
        if (gen !== S.listGen || i >= restRows.length) return;
        let rest = 0;
        try { rest = box.scrollHeight - box.scrollTop - box.clientHeight; } catch (e) { return; }
        if (rest > 120) return;
        step();
      };
      const step = function () {
        // P179：有人正在点开详情——先让他把那一屏拿到手，补行等他回来再继续。
        // 记下继续的入口，resume 时从这儿接着塞，不重排、不丢滚动位置。
        if (_restHold > 0) { _restWake = step; return; }
        if (busy) return;                   // 滚到底与下一帧可能一起到，只认一个
        if (gen !== S.listGen) return;      // 这一屏已经被下一遍重画了，别再往里塞
        if (i >= restRows.length) { done(); return; }
        busy = true;
        let n = 0;
        const t0 = performance.now();
        try {
          while (i < restRows.length) {
            const take = Math.min(CHUNK_REST, restRows.length - i);
            const part = restRows.slice(i, i + take).map(jobRow).join('');
            i += take;
            try { box.insertAdjacentHTML('beforeend', part); }
            catch (e) { return; }           // 插不进去就别再往下排了
            n += take;
            if (mode === 'chunk') break;    // 对照侧：一批一等帧，跟 P177 一模一样
            // P178：超预算时也不是掉头就走。这一批 48 行实测只要 3–6 ms，202 行全塞 15–19 ms；
            // 真到超预算的时候，通常已经塞得差不多了——这时候再让出一帧，等的可能是一两百
            // 毫秒（机器上有别的活时实测等过 600 ms），比一口气塞完贵得多。所以只有
            // 「超预算 且 后面还排着两批以上」才退回分批。
            if (performance.now() - t0 > REST_SLOW_MS && (restRows.length - i) > CHUNK_REST * 2) {
              mode = 'slow';
              break;
            }
          }
        } finally {
          busy = false;
        }
        if (PROF) {
          try { window.__p178R.push([mode, n, Math.round(performance.now() - t0)]); } catch (e) { /* 账记不上不影响补行 */ }
          pmark('lanes:restBatch');
        }
        if (gen !== S.listGen) return;
        if (i < restRows.length) pLater(step); else done();
      };
      box.addEventListener('scroll', onNearEnd, { passive: true });
      pLater(step);
    })();
    // 再往后一档：失败分组要重排面板，补摘要还要发请求、改若干行——都不该抢这一帧。
    pLater(function () {
      try { renderFailGroups(); } catch (e) { /* 分组画不出来不影响列表 */ }
      if (!Array.isArray(preItems)) {
        try { warmRetryBind(); } catch (e) { /* P141：失败行上的「再试一次」按钮 */ }
        try { warmScreen(lane); } catch (e) { /* 补不补得上都不该挡住列表 */ }
      }
    });
  };
  if (SYNC_PAINT) {
    finishList();
    // 对照侧也要有一个"画出来了吗"的时刻，口径与另一侧一致：同样是"下一帧之后的那个任务"。
    // 只打点，不做事——对照的目的只是让两边的 paint 可对齐。
    try {
      requestAnimationFrame(() => { setTimeout(() => pmark('lanes:listPaint'), 0); });
    } catch (e) { /* 老浏览器没有 rAF 就没有这一格 */ }
  } else afterFirstPaint(finishList);
}

// P177：行上原来有十来个入口，每画一次列表就 querySelectorAll 十几遍，再给 226 行各挂
// 十来个监听（几千个闭包、几万次 DOM 查询），全挤在首帧前面。改成容器上一条 click +
// 一条 change：用 closest 认目标，命中"行内控件"就先处理并收工（等价于原来那个
// stopPropagation），都没命中才轮到"整卡点击 = 打开详情"。顺带解决每重画一次就重挂一遍。
function bindJobsOnce(box) {
  if (!box || box.dataset.p177Bound) return;
  box.dataset.p177Bound = '1';
  box.addEventListener('click', onJobsClick);
  box.addEventListener('change', onJobsChange);
  // P179：划过一条就预取它的明细（180 ms 停住才算），点下去时后端多半已经缓存好。
  box.addEventListener('mouseover', onJobsOver);
}

// "开详情 → 等某一块出现 → 滚过去"。P110/P131/P133/P135/P160 五个入口只差滚到哪儿。
function jumpDetail(jid, finder) {
  if (!jid) return;
  Promise.resolve(openDetail(jid)).then(function () {
    scrollToWhenReady(finder);
  }).catch(function () { });
}

function onJobsClick(ev) {
  const t = ev.target;
  if (!t || !t.closest) return;
  // 勾选区：以前挂 stopPropagation 只为"勾一下别把详情拉出来"。这里直接收工。
  if (t.closest('.pick')) return;
  // 行首画幅小标：按这个画幅筛
  const ar = t.closest('[data-arpill]');
  if (ar) { ev.stopPropagation(); ev.preventDefault(); qArPick(ar.dataset.arpill); return; }
  // 删这一条（只删任务库记录，盘上产物不动）
  const del = t.closest('[data-del]');
  if (del) { ev.stopPropagation(); delOne(del.dataset.del, del); return; }
  // 行上小喇叭：从已混好的音效里切 3 秒听
  const sfx = t.closest('.sfx-try');
  if (sfx) { ev.stopPropagation(); ev.preventDefault(); sfxTry(sfx.dataset.jid, sfx); return; }
  // 行上「复制」原因
  const why = t.closest('.whycopy');
  if (why) { ev.stopPropagation(); copyText(why.dataset.why || '', why); return; }
  // 覆盖那一格：滚到详情里覆盖那一屏
  const cov = t.closest('.cover-jump');
  if (cov) {
    ev.stopPropagation();
    jumpDetail(cov.dataset.jid, function () {
      return document.getElementById('covBlock') || document.getElementById('axisBlock');
    });
    return;
  }
  // 上一版画质差：滚到并排画质
  const prev = t.closest('.prev-cmp');
  if (prev) { ev.stopPropagation(); jumpDetail(prev.dataset.jid, prevCmpFinder); return; }
  // 试片胶囊：滚到「这条片子」
  const probe = t.closest('.probe-jump');
  if (probe) {
    ev.stopPropagation(); ev.preventDefault();
    jumpDetail(probe.dataset.jid, function () {
      return document.getElementById('filmBlock') || document.getElementById('detailBody');
    });
    return;
  }
  // 成片体检胶囊：滚到体检那一块
  const media = t.closest('.media-pill');
  if (media) {
    ev.stopPropagation(); ev.preventDefault();
    jumpDetail(media.dataset.jid, function () {
      return document.getElementById('mediaBlock') || document.getElementById('detailBody');
    });
    return;
  }
  // 都不是控件，才轮到"整卡点击 = 打开详情"
  const row = t.closest('.job');
  if (!row) return;
  const jid = row.dataset.jid;
  if (!jid) return;
  const p = Promise.resolve(openDetail(jid));
  // P131：失败的行点开就直接滚到「问题」块——点它就是为了看为什么挂了
  if (row.dataset.st === 'error') {
    p.then(function () { scrollToWhenReady(probFinder); }).catch(function () { });
  }
}

function onJobsChange(ev) {
  const t = ev.target;
  if (!t || !t.closest) return;
  const inp = t.closest('[data-pick]');
  if (!inp) return;
  const id = String(inp.dataset.pick || '');
  if (!id) return;
  if (!S.pick) S.pick = new Set();
  if (inp.checked) S.pick.add(id); else S.pick.delete(id);
  syncPickUI();
}

// P139：按屏预热。判"缺"的标准只有一条：这一行该有摘要却什么都没有。
// 不判"摘要旧不旧"——旧不旧由服务端 TTL 与签名管，页面不该猜。
let warmScreenBusy = false;
function needWarm(j, lane) {
  if (!j || !j.id) return false;
  if (j.status === 'running' || j.status === 'queued') return false;
  if (lane === 'codev') return !j.total_sec && !j.shots;
  if (lane === 'talk' || lane === 'reverse') return !j.script_head;
  return false;
}
// P140：补摘要也有"没补上"这回事。P139 只把成功的记账，失败的一条从数字里消失——
// 于是"要补 12 条、回来 3 条"看起来像是"9 条本来就不缺"。现在失败的也点名，
// 并在那一行的行上挂一句灰字：这条摘要是真的补不出来，不是还在路上。
// 注意：这个名字不能叫 warmLine —— P50 的启动预热状态条已经占了那三个字
// （同一作用域里后声明的函数会把先声明的盖掉，列表行于是每行渲染出一个 "undefined"）。
// P141：这句话原来只有"没补上"四个字，人能做的只有整支路重开一次——重开要重查
// 三四十行，只为了再试一条。现在这句话本身带一个按钮：只补这一条。
// 按钮必须 stopPropagation：行上挂着 openDetail，不拦就点开详情卡了。
let warmRetryBusy = false;
// P142：没补上要说清是哪一种。三种原因人要做的事完全不同（没有目录 / 目录不在 /
// 目录在但没摘要），只写"摘要没补上"等于让人自己去猜。原因由服务端各条带回，
// 存在 S.warmWhy 里跟着行一起画；title 再挂一遍完整两句。
function warmFailWhy(jid) {
  const m = S.warmWhy || {};
  return String(m[String(jid || '')] || '');
}
function warmFailLine(j) {
  if (!j || !j.id) return '';
  const s = S.warmFail;
  if (!s || !s.size || !s.has(String(j.id))) return '';
  const why = warmFailWhy(j.id);
  // P143：原因这句做成可点——点它打开这条任务的详情，并滚到「这条片子的问题」那一块。
  // 只写"目录里没有可读的摘要文件"还是得人自己去翻；能一路点过去，才知道缺的到底是哪一步。
  return '<div class="warmfail" title="这条任务的摘要这一屏补过一次没补出来'
    + (why ? ('：' + why) : '（试片 / 早期目录 / 正在写）')
    + '。点原因看这条任务的问题块，点「再试一次」只补这一条">摘要没补上'
    + (why
      ? '<a href="javascript:void(0)" data-warm-why="' + esc(String(j.id)) + '"'
        + ' style="color:var(--fg3);margin-left:6px;text-decoration:underline dotted">· '
        + esc(why) + '</a>'
      : '')
    + '<a href="javascript:void(0)" data-warm-retry="' + esc(String(j.id)) + '"'
    + ' style="margin-left:10px;color:var(--run)">再试一次</a></div>';
}
// 点原因：开这条任务的详情，滚到问题块；这一条没有问题块（比如任务本来就没产出目录）
// 就滚到详情卡，并说清"没有那一块"是因为什么。
// 找块复用 P131 的 probFinder（按标题认，不记 id）：支路不同，块的位置和 id 都不同。
// 详情卡顶部的一条说明：给"点进来却没停在该停的地方"一个解释。
// 不能用详情里那个 setTip——它是 renderCodevDetail 内部的局部函数，从这里调
// 只会 ReferenceError 并被 try 吞掉，页面上永远不出现（P143 第一趟就踩了）。
function warmWhySay(line) {
  const card = $('detailCard');
  if (!card) return;
  let el = document.getElementById('warmWhyNote');
  if (!el) {
    el = document.createElement('div');
    el.id = 'warmWhyNote';
    el.style.cssText = 'margin:10px 0 0;padding:8px 10px;background:var(--bg2);'
      + 'border-left:2px solid var(--warn);font-size:12px;color:var(--fg2);line-height:1.7';
    card.insertBefore(el, card.firstChild);
  }
  el.hidden = false;
  el.textContent = String(line || '');
}
function warmWhyClear() {
  const el = document.getElementById('warmWhyNote');
  if (el) { el.hidden = true; el.textContent = ''; }
}
async function warmWhyJump(jid) {
  const id = String(jid || '');
  if (!id) return;
  try { await openDetail(id); } catch (e) {
    try { jobNote('这条任务打不开详情：' + String((e && e.message) || e), 'bad'); } catch (e2) { /* 顶部条不在 */ }
    return;
  }
  const blk = (typeof probFinder === 'function') ? probFinder() : null;
  // probFinder 自己会退到第一个 qc 块（P131 的兜底）。所以"非空"不等于"真是问题块"：
  // 停在一张 🧾 卡片上却什么都不说，人会以为跳错了。
  const isProb = !!(blk && blk.querySelector
    && /问题/.test(String((blk.querySelector('.qc-h') || {}).textContent || '')));
  const tgt = blk || $('detailCard');
  if (tgt && tgt.scrollIntoView) {
    try { tgt.scrollIntoView({ block: 'center', behavior: 'smooth' }); } catch (e) { /* 老浏览器不支持 behavior */ }
  }
  if (!isProb) {
    // 顶部提示条会被下一次列表刷新清掉，所以这一句同时写到详情卡顶上（两处都写，
    // 人从列表点进来停在详情上，至少有一处还在）。
    const why = warmFailWhy(id);
    const line = '这条任务没有「这条片子的问题」那一块——' + (why
      ? why + '，所以没有片子级的问题可列，先停在这片的第一块。'
      : '摘要这一屏没补出来，片子级的问题也就无从列起，先停在这片的第一块。');
    try { jobNote(line, null); } catch (e) { /* 顶部条不在 */ }
    try { warmWhySay(line); } catch (e) { /* 详情卡没挂上 */ }
  } else {
    try { warmWhyClear(); } catch (e) { /* 没有就不清 */ }
  }
}
// 列表行是 innerHTML 一次性铺出来的，按钮委托在 #jobList 上抓——每行单独绑
// 会在 refreshRows 重画后丢掉。
// P177：这里原来把"已经绑过"记在 host.dataset.warmRetry 上，也就是宿主自己带了一个
// [data-warm-retry] 属性——而下面按同一个属性认按钮。于是**任何一次点击**，从行往上
// 找 closest 都会命中 #jobList 自己，被判成"点了再试一次"：preventDefault 吞掉默认
// 动作（勾选框从此勾不上），再拿 jid="1" 去发一条补摘要请求。
// 守卫换个名字，和它认的那个属性彻底分开。
function warmRetryBind() {
  const host = $('jobList');
  if (!host || host.dataset.warmRetryBound) return;
  host.dataset.warmRetryBound = '1';
  host.addEventListener('click', function (ev) {
    const w = ev.target && ev.target.closest ? ev.target.closest('[data-warm-why]') : null;
    if (w) {
      ev.preventDefault();
      ev.stopPropagation();
      warmWhyJump(String(w.dataset.warmWhy || ''));
      return;
    }
    const a = ev.target && ev.target.closest ? ev.target.closest('[data-warm-retry]') : null;
    if (!a) return;
    ev.preventDefault();
    ev.stopPropagation();
    warmRetryOne(String(a.dataset.warmRetry || ''));
  });
}
async function warmRetryOne(jid) {
  if (!jid || warmRetryBusy) return;
  warmRetryBusy = true;
  try {
    const d = await jpost('/api/lanes/warm-screen', { lane: S.lane, ids: [jid] });
    const warm = (d && d.warm) || {};
    const w = warm[jid];
    const got = w && Object.keys(w).length;
    if (got) {
      const job = (S.jobs || []).filter(function (j) { return String(j.id) === jid; })[0];
      if (job) { Object.keys(w).forEach(function (k) { job[k] = w[k]; }); }
      if (S.warmFail) S.warmFail.delete(jid);
      if (S.warmWhy) delete S.warmWhy[jid];
      // 就这么一条补上了，整屏的"失败几条"要跟着减，不然那条计数永远挂着
      if (S.warmScreen && Number(S.warmScreen.fail_n)) {
        S.warmScreen.n = Number(S.warmScreen.n || 0) + 1;
        S.warmScreen.fail_n = Math.max(0, Number(S.warmScreen.fail_n) - 1);
      }
    } else if (S.warmFail) {
      S.warmFail.add(jid);
      // 服务端判出来的原因照收（这一条为什么补不上），行上直接写出来
      const fr = (d && Array.isArray(d.fail)) ? d.fail : [];
      const one = fr.filter(function (x) { return String((x && x.id) || '') === jid; })[0];
      const why = String((one && one.why) || '');
      if (!S.warmWhy) S.warmWhy = {};
      if (why) S.warmWhy[jid] = why;
    }
    refreshRows([jid]);
    try { warmTickBar(); } catch (e) { /* 状态条不在就不画 */ }
    if (!got) {
      const m = $('listTick');
      const why = warmFailWhy(jid);
      if (m) m.title = '这一条还是补不上' + (why ? ('：' + why) : '：产出目录里没有可读的摘要文件')
        + '，等这一趟真写出摘要再试';
    }
  } catch (e) {
    const m = $('listTick');
    if (m) m.title = '再试一次没成：' + String((e && e.message) || e || '').slice(0, 60);
  } finally {
    warmRetryBusy = false;
  }
}
function warmTickBar() {
  const host = $('listTick');
  if (!host || !host.parentNode) return;
  let el = $('warmTick');
  if (!el) {
    el = document.createElement('div');
    el.id = 'warmTick';
    el.style.cssText = 'margin:2px 0 0;font-size:12px;color:var(--fg3)';
    // P167：这一行是"补摘要刚做了什么"的回执（补失败还要染黄），不是诊断账，
    // 所以不进浮层，固定挂在列表正上方一行；listTick 搬走后它不能再跟着 listTick 走。
    const list = $('jobList');
    if (list && list.parentNode) list.parentNode.insertBefore(el, list);
    else host.parentNode.insertBefore(el, host.nextSibling);
  }
  const w = S.warmScreen;
  if (!w || !Number(w.asked)) { el.textContent = ''; el.style.display = 'none'; return; }
  el.style.display = '';
  if (w.err) {
    el.style.color = 'var(--warn)';
    el.textContent = '补摘要没成：' + String(w.err).slice(0, 60);
    return;
  }
  const n = Number(w.n || 0);
  const f = Number(w.fail_n || 0);
  el.style.color = f ? 'var(--warn)' : 'var(--fg3)';
  el.textContent = '补摘要：成功 ' + n + ' / 失败 ' + f
    + '　· ' + (Number(w.ms || 0) < 1 ? '不到 1 毫秒' : Math.round(Number(w.ms || 0)) + ' 毫秒')
    + (f ? '；失败的那几行下面写了「摘要没补上」' : '');
  el.title = '这一屏里摘要为空的那几条插队补了一遍（最多 12 条）；只补这一屏，'
    + '不重算已经有的——重算会把每个文件都读一遍，那才是慢的来源';
}

async function warmScreen(lane) {
  if (warmScreenBusy) return;
  const lack = (S.jobs || []).filter(function (j) { return needWarm(j, lane); })
    .map(function (j) { return j.id; }).slice(0, 12);
  if (!lack.length) { S.warmScreen = { n: 0, asked: 0, ms: 0 }; return; }
  warmScreenBusy = true;
  try {
    const d = await jpost('/api/lanes/warm-screen', { lane: lane, ids: lack });
    const warm = (d && d.warm) || {};
    const failIds = (d && Array.isArray(d.fail))
      ? d.fail.map(function (x) { return String((x && x.id) || ''); }).filter(Boolean) : [];
    if (!S.warmFail) S.warmFail = new Set();
    if (!S.warmWhy) S.warmWhy = {};
    failIds.forEach(function (id) { S.warmFail.add(id); });
    // P142：失败原因逐条收进来（服务端给的 why），行上要写出来
    (Array.isArray(d && d.fail) ? d.fail : []).forEach(function (x) {
      const id = String((x && x.id) || '');
      const why = String((x && x.why) || '');
      if (id && why) S.warmWhy[id] = why;
    });
    let n = 0;
    (S.jobs || []).forEach(function (j) {
      const w = warm[j.id];
      if (!w || !Object.keys(w).length) return;
      Object.keys(w).forEach(function (k) { j[k] = w[k]; });
      n += 1;
    });
    S.warmScreen = { n: n, asked: lack.length, ms: Number((d && d.ms) || 0),
                     fail_n: failIds.length };
    // 只更新这几行：不重画整屏（重画会丢滚动位置、也会把正在看的详情拽回去）。
    // 失败的那几行也要重画一遍——它们行上要挂那句「摘要没补上」。
    if (n || failIds.length) refreshRows(Object.keys(warm).concat(failIds));
  } catch (e) {
    S.warmScreen = { n: 0, asked: lack.length, err: String((e && e.message) || e || '') };
  } finally {
    warmScreenBusy = false;
  }
}

// P177：以前这里整屏重画来实现"刷新这几行"——一屏 226 行，为了一两条摘要就把整表
// 重拼重排，人正在看的位置、勾选、刚画出来的那一帧全被推倒（实测第二遍发生在首屏
// 画好 200 ms 后，页面上能看见列表"闪一下"）。现在只换点名的这几行。
// 行渲染器由 loadJobs 每次画完留下来——它闭包着当时的支路与那一批状态。
let rowRenderer = null;
let rowRendererLane = '';
function refreshRows(ids) {
  if (!ids || !ids.length) return;
  const box = $('jobList');
  if (!box) return;
  // 画的是别的支路（切了页签）：这份行属于旧屏，退回整屏重画，别把两路的行混一屏。
  if (typeof rowRenderer !== 'function' || rowRendererLane !== S.lane) {
    loadJobs(S.jobs, true);
    return;
  }
  const want = new Set(ids.map((x) => String(x)));
  const kids = Array.prototype.slice.call(box.children)
    .filter((el) => el && el.dataset && el.dataset.jid);
  let touched = 0;
  (S.jobs || []).forEach(function (j) {
    if (!j || !want.has(String(j.id))) return;
    const el = kids.filter((x) => x.dataset.jid === String(j.id))[0];
    if (!el) return;
    const tmp = document.createElement('div');
    tmp.innerHTML = rowRenderer(j);
    if (tmp.firstElementChild) { el.replaceWith(tmp.firstElementChild); touched += 1; }
  });
  if (!touched) return;
  pmark('lanes:listPatch');
  try { renderFailGroups(); } catch (e) { /* 分组画不出来不影响列表 */ }
  try { syncPickUI(); } catch (e) { /* 同上 */ }
}

// ── P131：失败原因聚类 ─────────────────────────────
// 一屏 18 条失败里同一句原因出现十几次是常态——那是同一次上游故障的连带
// （C1 没跑成 → 后面每一步都缺账）。一条条读等于把同一句话读十几遍，
// 也看不出"这次到底挂了 13 条还是 4 条"。按原因归并，点一类就把这一类全部勾上。
function failWhyOf(j) {
  const es = (j && Array.isArray(j.errors)) ? j.errors : [];
  return String((j && (j.error || es[es.length - 1])) || '').trim();
}

function renderFailGroups() {
  const bar = $('failGroupBar');
  if (!bar) return;
  const rows = (S.jobs || []).filter((j) => j && j.status === 'error');
  if (!rows.length) { bar.hidden = true; bar.innerHTML = ''; bar._groups = []; return; }
  const map = new Map();
  rows.forEach((j) => {
    // 归并键取前 64 字：原因尾部常带"（xxx 没跑成）"这类括注，整句相等就归一类，
    // 不看尾部也能归——真不同的话前 64 字早就分开了。
    const why = failWhyOf(j) || '原因未回传';
    const key = why.slice(0, 64);
    const it = map.get(key) || { why: key, n: 0, ids: [] };
    it.n += 1;
    it.ids.push(String(j.id));
    map.set(key, it);
  });
  const groups = Array.from(map.values()).sort((a, b) => b.n - a.n || 0);
  const top = groups.slice(0, 5);
  const restN = groups.slice(5).reduce((s, g) => s + g.n, 0);
  bar.innerHTML = '<span class="fg-lead">这一屏 ' + rows.length + ' 条失败，'
    + '按原因分 ' + groups.length + ' 类（点原因就勾上这一类）：</span>'
    + top.map((g, i) => '<span class="fgwrap">'
      + '<button type="button" class="fgchip" data-fg="' + i + '"'
      + ' title="' + esc(g.ids.join(' / ')) + '">' + esc(g.why) + ' ×' + g.n + '</button>'
      // P132：勾上之后还要人再跑一趟批次面板——这一格把最后一步也接上。
      + '<button type="button" class="fgrun" data-fgr="' + i + '"'
      + ' title="对这一类 ' + g.n + ' 条逐条续跑（复用原产出目录，已完成的不重跑）">↻ 续跑</button>'
      + '</span>').join('')
    + (restN ? '<span class="fg-lead">另外 ' + restN + ' 条零散原因</span>' : '');
  bar._groups = top;
  bar.hidden = false;
  bar.querySelectorAll('.fgchip').forEach((el) => {
    el.addEventListener('click', () => {
      const g = (bar._groups || [])[Number(el.dataset.fg) || 0];
      if (!g) return;
      const set = pickSet();
      g.ids.forEach((id) => set.add(id));
      // 勾上要能在行上看见：直接翻 checkbox，不重画列表（重画会丢滚动位置）。
      const box = $('jobList');
      if (box) {
        g.ids.forEach((id) => {
          const cb = box.querySelector('input[data-pick="' + id + '"]');
          if (cb) cb.checked = true;
        });
      }
      syncPickUI();
      jobNote('已勾上这一类的 ' + g.n + ' 条（要直接跑，点旁边的「↻ 续跑」）', 'ok');
    });
  });
  // P132：这一类直接续跑。逐个 POST /api/job/<id>/restart——服务端按 job.config
  // 复用原产出目录、已完成的步骤跳过，跟批次面板那颗「续跑」同一条路；
  // 入口从"这一批"换成"这一类"，因为同类失败常常分散在好几批里。
  bar.querySelectorAll('.fgrun').forEach((el) => {
    el.addEventListener('click', (ev) => {
      ev.stopPropagation();
      const g = (bar._groups || [])[Number(el.dataset.fgr) || 0];
      if (!g) return;
      resumeFew(g.ids, g.why, el);
    });
  });
}
// P132：「续跑这一类」。逐条 POST 续跑——服务端按 job.config 复用原产出目录、
// 已完成的不重跑（与批次面板的 retryBatch 同一条服务端道路）。
//
// P133 按支路分流：restart 只放主线任务，支路一律被 lane_scope 挡下，于是给
// codev 开了 `/codev/rerun`。P134 把那条口子铺到了全部支路，前端从此只有两条路：
// 主线（drama/未知）走 `/restart`，支路（codev/talk/reverse/cut）走 `/rerun`。
// 支路那条口子自己会判材料（剪辑表 / 口播稿 / 参考片 / 源片+剪辑单），
// 缺了回一句说得清的话，所以点之前不再需要猜"这条路通不通"。
async function resumeFew(ids, why, btn) {
  if (!ids || !ids.length) return;
  const old = btn ? btn.textContent : '';
  if (btn) { btn.disabled = true; btn.textContent = '续跑中…'; }
  const laneOf = new Map();
  (S.jobs || []).forEach((j) => { if (j && j.id) laneOf.set(String(j.id), String(j.lane || '')); });
  let okN = 0, badN = 0, laneN = 0, lastWhy = '';
  for (let i = 0; i < ids.length; i++) {
    jobNote('续跑这一类：' + (i + 1) + '/' + ids.length + '…', null);
    const _lane = laneOf.get(String(ids[i])) || '';
    const _branch = !!_lane && _lane !== 'drama';
    const _tail = _branch ? '/rerun' : '/restart';
    let done = false;
    for (let k = 0; k < 15 && !done; k++) {
      let msg = '';
      try {
        const r = await fetch(API + '/api/job/' + encodeURIComponent(ids[i]) + _tail,
          _branch ? { method: 'POST', headers: { 'Content-Type': 'application/json' },
                      body: JSON.stringify({ by: 'fail-group' }) }
                  : { method: 'POST' });
        const d = await r.json().catch(() => null);
        if (r.ok) { done = true; okN += 1; break; }
        msg = (d && d.error) || ('HTTP ' + r.status);
      } catch (e) { msg = e.message || '网络错误'; }
      // 支路任务：这条路本来就不通，别退避、别重试，直接记一笔。
      if (/支路任务/.test(msg)) { laneN += 1; lastWhy = msg; done = true; break; }
      // 刚停完就点续跑：服务端会回「旧工作线程仍在运行」，那是守卫生效，等 1s 再点。
      if (/旧工作线程|占用|还在跑/.test(msg) && k < 14) { await sleep(1000); continue; }
      lastWhy = msg;
      break;
    }
    // 支路任务那条已经在上面记进 laneN 并 done=true，不会落到这里
    if (!done) badN += 1;
  }
  if (btn) { btn.disabled = false; btn.textContent = old; }
  const head = String(why || '').slice(0, 24);
  const parts = ['这一类「' + head + '…」'];
  if (okN) parts.push('续跑 ' + okN + ' 条');
  if (laneN) parts.push(laneN + ' 条是别的支路任务（列表里续不了，回它自己的表单重跑）');
  if (badN) parts.push(badN + ' 条没起来' + (lastWhy ? '（' + String(lastWhy).slice(0, 60) + '）' : ''));
  jobNote(parts.join(' · '), !badN && !laneN);
  setTimeout(() => { loadJobs(); refreshBatches(); }, 900);
}

// P131：把「等目标出现再滚过去、滚完闪一下」提出来。
// 原来这段逻辑只给"覆盖"那一项用，批次面板的失败行也想跳同一个地方；
// 复制一遍等于两份"等 8 秒 / 滚到 -80 / 闪 1.4 秒"要各自维护。
function scrollToWhenReady(finder, ms) {
  const started = Date.now();
  const step = () => {
    let el = null;
    try { el = finder(); } catch (e) { el = null; }
    if (el) {
      const top = el.getBoundingClientRect().top + window.scrollY - 80;
      window.scrollTo({ top: Math.max(0, top) });
      el.style.transition = 'box-shadow .35s';
      el.style.boxShadow = '0 0 0 2px var(--warn)';
      setTimeout(() => { el.style.boxShadow = ''; }, 1400);
      return;
    }
    if (Date.now() - started < (ms || 8000)) setTimeout(step, 200);
  };
  step();
}

// P133：列表行那颗「⟲ SSIM」点开之后要落到哪儿——并排画质那一行。
// 找法跟 probFinder 同一套：支路不同、块的位置也不同，认文本比记 id 稳。
function prevCmpFinder() {
  const rows = Array.prototype.slice.call(document.querySelectorAll('.meta-row'));
  const hit = rows.filter((el) => /并排画质/.test(el.textContent || ''))[0];
  return hit ? (hit.parentElement || hit) : null;
}

// 详情页里"这条片子的问题"那一块。取第一个标题含"问题"的 qc 块——
// 支路不同，这块的位置和 id 都不同，用标题找比记 id 稳。
function probFinder() {
  const hs = Array.prototype.slice.call(document.querySelectorAll('.qc-h'));
  const hit = hs.filter((el) => /问题/.test(el.textContent || ''))[0];
  // P131 兜底：「这条片子的问题」这块要片子落了报告、报告里有 problems 才画。
  // error 的任务常常连报告都没写，于是点开一个失败行、页面上根本没有那个块——
  // 原来就一帧不滚，人站在列表上等，以为点了没反应。退到详情第一块（🧾 这条片子），
  // 至少把人送到该看的地方。
  const h = hit || hs[0];
  if (!h) return null;
  return h.closest ? (h.closest('.qc') || h) : h;
}

// P145：点了「点这里重对一次」之后，页面只换了那几个数字——不凑近看根本不知道
// 到底有没有生效，还以为是没点着。这里给一句会自己走开的回话：说清"重对了、
// 这一档扫了多少目录、多少毫秒"，三秒后收起，不占着那一行。
let jobNoteAutoT = null;
// P149：钉住只有一档不够。钉住管的是"这次别走"，而人真正想留的常常是"这一屏我先去别处
// 看看，回来还要它在"。所以补第二档：留到这屏（切支路才清）。存在这个变量里。
let noteKeep = null;
// P150：第三档——留到"我不要"为止。前两档都活在这一次进页面里，刷新就没了；
// 而有些话是"这个我这两天一直在盯"，刷新一次就得重新走一遍太蠢。这一档写进本地存储，
// 回来还在，尾巴写明"刷新回来也还在"，同样带一颗「不用留了」。
let noteKeepHard = null;
const NOTE_KEEP_KEY = 'lanes.notekeep';
// P151：留屏那句话得说清"什么时候留的"。只写"刷新回来也还在"，第二天打开时
// 人根本判断不出这是刚才留的还是三天前留的，看着就是一句不知来处的旧话。
const ltPad2 = function (n) { return ('0' + Number(n)).slice(-2); };
function ltNowStr() {
  const d = new Date();
  return d.getFullYear() + '-' + ltPad2(d.getMonth() + 1) + '-' + ltPad2(d.getDate())
    + ' ' + ltPad2(d.getHours()) + ':' + ltPad2(d.getMinutes()) + ':' + ltPad2(d.getSeconds());
}
function ltKeepWhen(iso) {
  const t = String(iso || '').replace(' ', 'T');
  if (!t) return '';
  const d = new Date(t);
  if (isNaN(d.getTime())) return '';
  const hm = ltPad2(d.getHours()) + ':' + ltPad2(d.getMinutes());
  const now = new Date();
  if (d.toDateString() === now.toDateString()) return '今天 ' + hm;
  const y = new Date(now.getTime() - 86400000);
  if (d.toDateString() === y.toDateString()) return '昨天 ' + hm;
  // P152：再细一档。「12-28 09:05」跨月之后看着像去年，而三天以内的人其实想问的是
  // 「两天前还是三天前」。所以三天内说成「N 天前 HH:MM」，再久才退回日期。
  const day0 = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const dd0 = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const days = Math.round((day0.getTime() - dd0.getTime()) / 86400000);
  if (days > 0 && days <= 3) return days + ' 天前 ' + hm;
  // P153：四到七天说成「上周三 / 本周三」。这个区间的人脑子里存的是"上周三那次"
  // 而不是"12-24"，而月日在跨月时最容易和别的日期看串。
  // P154：再往上一档到两周。8 到 14 天退回「12-18」同样不好认，而"上上周五"是人
  // 真会这么说的说法；周差按自然周算（本周/上周/上上周），超过两周才退回月日。
  if (days > 3 && days <= 14) {
    const w = ['周日', '周一', '周二', '周三', '周四', '周五', '周六'][d.getDay()];
    const thisMon = new Date(day0.getFullYear(), day0.getMonth(),
      day0.getDate() - ((day0.getDay() + 6) % 7));
    const thatMon = new Date(dd0.getFullYear(), dd0.getMonth(),
      dd0.getDate() - ((dd0.getDay() + 6) % 7));
    const weeks = Math.round((thisMon.getTime() - thatMon.getTime()) / (7 * 86400000));
    const pre = weeks <= 0 ? '本' : (weeks === 1 ? '上' : '上上');
    return pre + w + ' ' + hm;
  }
  return ltPad2(d.getMonth() + 1) + '-' + ltPad2(d.getDate()) + ' ' + hm;
}
// 切支路回话里"刚才在 codev"补一个钟点：连切两三次的时候，光有支路名对不上是哪一次。
function ltClockTxt() {
  const d = new Date();
  return ltPad2(d.getHours()) + ':' + ltPad2(d.getMinutes());
}
// P152：光有钟点还是看不出"隔了多久"——「07:10 切的」和「两小时前切的」是两回事，
// 尤其人在几支护路之间来回绕的时候，时间感最先丢。所以再补一句在上一屏待了多久。
// P153：这里原先是 0，于是"进页面后第一次切支路"算的是 now 减 1970 年，
// 实读会说出「在那儿待了 20817 天 2 小时」。初值改成进页面的时刻。
let ltLaneSinceMs = Date.now();
function ltDwellTxt(ms) {
  const n = Number(ms);
  if (!(n > 0)) return '';
  // P154：一天以上不再说「N 天 M 小时」。那种时长几乎都不是"在这一屏待了一整夜"，
  // 而是页面开着人走开了——说成"待了 1 天 2 小时"像是量错了。改由 ltDwellStaleTxt
  // 说明"这屏从什么时候开到现在"，时长不参与。
  if (n >= 86400000) return '';
  const min = Math.floor(n / 60000);
  if (min < 1) return '不到 1 分钟';
  if (min < 60) return min + ' 分钟';
  const h = Math.floor(min / 60), m = min % 60;
  return h + ' 小时' + (m ? ' ' + m + ' 分' : '');
}
// P154：页面开了一夜（跨天）之后切支路，"待了多久"这个词本身就不成立。
// 这时把那句话换成一句说明：这屏是几点开的，时长不算数——比给一个假时长诚实。
function ltDwellStaleTxt(ms) {
  const n = Number(ms);
  if (!(n >= 86400000)) return '';
  const since = ltLaneSinceMs;
  if (!(since > 0)) return '';
  const d = new Date(since);
  const at = ltPad2(d.getMonth() + 1) + '-' + ltPad2(d.getDate())
    + ' ' + ltPad2(d.getHours()) + ':' + ltPad2(d.getMinutes());
  const day = Math.floor(n / 86400000);
  return '这屏是 ' + at + ' 开的（' + day + ' 天前），时长不算数';
}
// P153：一天里在同一批支路上来回切，人很快就不记得"这是第几趟了"——
// 第 2 趟和第 9 趟对同一条账的注意力是不一样的。所以按日历日计数，切一次加一。
const LANE_TRIPS_KEY = 'lanes.lanetrips';
// P155：计数与措辞分开。ltTripTxt 仍按老样子给一句「今天头一趟 / 第 N 趟」，
// ltTodayTxt 则把趟数与「今天累计待了多久」合成一句（两者本来就在说同一天）。
function ltTripCount(lane) {
  const k = String(lane || '');
  if (!k) return 0;
  const day = ltNowStr().slice(0, 10);
  let o = null;
  try { o = JSON.parse(localStorage.getItem(LANE_TRIPS_KEY) || 'null'); } catch (e) { o = null; }
  if (!o || typeof o !== 'object' || String(o.d || '') !== day) o = { d: day, c: {} };
  if (!o.c || typeof o.c !== 'object') o.c = {};
  const n = (Number(o.c[k]) || 0) + 1;
  o.c[k] = n;
  try { localStorage.setItem(LANE_TRIPS_KEY, JSON.stringify(o)); } catch (e) { /* 存不了就只报这一趟 */ }
  return n;
}
function ltTripTxt(lane) {
  const n = ltTripCount(lane);
  if (!n) return '';
  return (n === 1) ? '今天头一趟来这一路' : ('今天第 ' + n + ' 趟来这一路');
}
// P154：趟数只说"来回了几趟"，说不出"在这一路上花了多少时间"。
// 一天里在图形口播上泡了两个钟头、在代码视频上只待了五分钟，这两件事对人的判断不同，
// 所以按日历日 + 支路累计停留时长：切走时把这一段加进去，切来时把累计读出来说一句。
const LANE_TOTAL_KEY = 'lanes.lanetotal';
function ltLaneTotalRead(lane) {
  const k = String(lane || '');
  if (!k) return 0;
  const day = ltNowStr().slice(0, 10);
  let o = null;
  try { o = JSON.parse(localStorage.getItem(LANE_TOTAL_KEY) || 'null'); } catch (e) { o = null; }
  if (!o || typeof o !== 'object' || String(o.d || '') !== day) return 0;
  return Number((o.c || {})[k]) || 0;
}
function ltLaneTotalAdd(lane, ms) {
  const k = String(lane || '');
  const n = Number(ms);
  if (!k || !(n > 0)) return 0;
  const day = ltNowStr().slice(0, 10);
  let o = null;
  try { o = JSON.parse(localStorage.getItem(LANE_TOTAL_KEY) || 'null'); } catch (e) { o = null; }
  if (!o || typeof o !== 'object' || String(o.d || '') !== day) o = { d: day, c: {} };
  if (!o.c || typeof o.c !== 'object') o.c = {};
  // 一段里最长只记 12 小时：页面开着人走开的那一夜不该算进"今天在这一路花了多久"。
  const add = Math.min(n, 12 * 3600000);
  o.c[k] = (Number(o.c[k]) || 0) + add;
  try { localStorage.setItem(LANE_TOTAL_KEY, JSON.stringify(o)); } catch (e) { /* 存不了就只报这一段 */ }
  return o.c[k];
}
function ltLaneTotalTxt(lane) {
  const ms = ltLaneTotalRead(lane);
  if (!(ms >= 60000)) return '';
  const min = Math.round(ms / 60000);
  if (min < 60) return '今天在这一路累计待了 ' + min + ' 分钟';
  const h = Math.floor(min / 60), m = min % 60;
  return '今天在这一路累计待了 ' + h + ' 小时' + (m ? ' ' + m + ' 分' : '');
}
// P155：把「今天第几趟」与「今天累计待了多久」合成一句。
// 原先两句分开挂：「今天第 3 趟来这一路　·　今天在这一路累计待了 2 分钟」——
// 同一件事说了两遍"今天"。合成后是「今天来这一路第 3 趟，累计 2 分钟」，
// 头一趟说「今天来这一路头一趟，累计 2 分钟」。累计不到一分钟时只报趟数。
// P156：趟数与总时长都说不出"最长的那一趟有多长"。在口播上泡三趟各 20 分钟，
// 和泡一趟 55 分钟，总时长差不多，可人要判断"这一路哪段最耗神"看的正是最长那一趟。
// 按日历日 + 支路记最大值；超过 12 小时的那一段不记（页面开着人走开，不是"待了一趟"）。
const LANE_LONG_KEY = 'lanes.lanelong';
// P157：按支路记"上一次进这一路是什么时候"。"第 3 趟"配合"上一次是 19:12"才看得出节奏。
const LANE_LAST_KEY = 'lanes.lanelast';
function ltLaneLastRead(lane) {
  const k = String(lane || '');
  if (!k) return 0;
  let o = null;
  try { o = JSON.parse(localStorage.getItem(LANE_LAST_KEY) || 'null'); } catch (e) { o = null; }
  if (!o || typeof o !== 'object') return 0;
  return Number((o.c || {})[k]) || 0;
}
function ltLaneLastWrite(lane) {
  const k = String(lane || '');
  if (!k) return 0;
  const now = Date.now();
  let o = null;
  try { o = JSON.parse(localStorage.getItem(LANE_LAST_KEY) || 'null'); } catch (e) { o = null; }
  if (!o || typeof o !== 'object') o = { c: {} };
  if (!o.c || typeof o.c !== 'object') o.c = {};
  o.c[k] = now;
  try { localStorage.setItem(LANE_LAST_KEY, JSON.stringify(o)); } catch (e) { /* 存不了就只少这一句 */ }
  return now;
}
// 说成人话：今天 19:12 / 昨天 19:12 / 12-28 19:12；一分钟以内的不说（那是同一趟里点了一下）。
function ltLastTxt(ms) {
  const n = Number(ms);
  if (!(n > 0)) return '';
  const now = Date.now();
  if (now - n < 60000) return '';
  const d = new Date(n);
  const day = d.getFullYear() + '-' + ltPad2(d.getMonth() + 1) + '-' + ltPad2(d.getDate());
  const hm = ltPad2(d.getHours()) + ':' + ltPad2(d.getMinutes());
  const today = ltNowStr().slice(0, 10);
  if (day === today) return hm;
  const diff = Math.round((new Date(today + 'T00:00:00').getTime()
    - new Date(day + 'T00:00:00').getTime()) / 86400000);
  if (diff === 1) return '昨天 ' + hm;
  return ltPad2(d.getMonth() + 1) + '-' + ltPad2(d.getDate()) + ' ' + hm;
}
function ltLaneLongRead(lane) {
  const k = String(lane || '');
  if (!k) return 0;
  const day = ltNowStr().slice(0, 10);
  let o = null;
  try { o = JSON.parse(localStorage.getItem(LANE_LONG_KEY) || 'null'); } catch (e) { o = null; }
  if (!o || typeof o !== 'object' || String(o.d || '') !== day) return 0;
  return Number((o.c || {})[k]) || 0;
}
function ltLaneLongAdd(lane, ms) {
  const k = String(lane || '');
  const n = Number(ms);
  if (!k || !(n > 0)) return 0;
  if (n > 12 * 3600000) return ltLaneLongRead(k);
  const day = ltNowStr().slice(0, 10);
  let o = null;
  try { o = JSON.parse(localStorage.getItem(LANE_LONG_KEY) || 'null'); } catch (e) { o = null; }
  if (!o || typeof o !== 'object' || String(o.d || '') !== day) o = { d: day, c: {} };
  if (!o.c || typeof o.c !== 'object') o.c = {};
  const old = Number(o.c[k]) || 0;
  if (n > old) {
    o.c[k] = n;
    try { localStorage.setItem(LANE_LONG_KEY, JSON.stringify(o)); } catch (e) { /* 存不了就只报这一段 */ }
    return n;
  }
  return old;
}
