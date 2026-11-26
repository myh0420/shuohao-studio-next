// Shuohao Studio UI i18n（中文为源语言，英文为翻译目标）
// 设计：零侵入 —— 不改 index.html 里成百上千处中文调用点，而是在 DOM 层做「中→英」替换：
//   1) 精确词典 EN（中文原文 → English），覆盖导航/按钮/标签/表头/空状态/常见提示；
//   2) 动态串用前缀表 PREFIX（如「任务已提交: 」）与正则表 RX（如「3快照」「共 64 张关键帧…」）；
//   3) MutationObserver 盯住重渲染：AJAX 刷新出来的中文节点会自动补译；
//   4) 切回中文靠节点上缓存的 __i18nZh 原文回滚，不丢信息。
// 跳过：SCRIPT/STYLE/TEXTAREA/PRE/CODE（SKILL.md 编辑器、脚本预览不能被翻译）与 [data-no-i18n]。
(function () {
  'use strict';

  var EN = {
    // ── 导航 / 页面框架 ───────────────────────────────
    '🎬 短剧制作流水线': '🎬 Short-Drama Studio',
    '概览': 'Overview',
    '新建任务': 'New Job',
    '任务列表': 'Jobs',
    '配置': 'Settings',
    'Skill 编辑': 'Skills',
    '短剧制作全流程自动化': 'End-to-end automated short-drama production',
    '输入小说原文，一键生成视频': 'Paste a novel excerpt, generate video in one click',
    '查看所有运行历史': 'All production runs',
    'API Key 与项目设置': 'API keys and project settings',
    '在线编辑各技能 SKILL.md，保存自动快照': 'Edit each skill\'s SKILL.md online, auto-snapshot on save',
    '切到英文界面': 'Switch to English',
    '切回中文界面': 'Switch to Chinese',
    '短剧制作流水线': 'Short-Drama Studio',
    '到': 'to',
    '· 任务': '· Job',
    '等待步骤回传…': 'Waiting for steps…',
    '👁 打开该阶段任务': '👁 Open this run',
    '按协议族自动填默认端点与提示词模版格式；新增后到上方「模型选择」里把它设为默认，再到「API Key 管理」配置密钥。开启故障转移后，主模型超时/排队会自动切到其它已配置模型继续。': 'Endpoints and request templates are pre-filled by protocol family. After adding, set it as default under "Models" above, then configure its key under "API key management". With failover on, a timed-out/queued primary model automatically switches to another configured model.',
    '主密钥用于加密存储 API Key（SHA-256-CTR，纯标准库）。保存到 master_key.json，无需每次设环境变量。更换主密钥会导致已有密文无法解密。': 'The master key encrypts stored API keys (SHA-256-CTR, stdlib only) in master_key.json — no env var needed each time. Changing it makes existing ciphertext undecryptable.',
    '仙侠古风/都市复仇/悬疑...': 'Xianxia / urban revenge / mystery...',
    '例如 my_openai': 'e.g. my_openai',
    '例如 我的 GPT': 'e.g. My GPT',
    '如 OPENAI_API_KEY（留空则仅用凭据文件）': 'e.g. OPENAI_API_KEY (empty = credential file only)',

    // ── 概览 ─────────────────────────────────────────
    '总任务': 'Jobs',
    '已完成': 'Done',
    '运行中': 'Running',
    '失败': 'Failed',
    '📋 最近任务': '📋 Recent jobs',
    '📋 查看全部任务': '📋 All jobs',
    'ℹ️ 与任务列表一致：按「主任务 → 子任务」分组，显示最近 5 组；报告 / 合集为产出目录级共享文件。': 'ℹ️ Same layout as the Jobs page: grouped as main job → child jobs, showing the 5 most recent groups. Reports / compilations are shared per output folder.',
    '还没有任务': 'No jobs yet',
    // 主/子任务分组卡片（任务列表页与概览「最近任务」共用）
    '主任务': 'Main job',
    '分步任务': 'Stage run',
    '续跑任务': 'Restart run',
    '与主任务共用同一目录': 'Shares the output folder with its main job',
    // 详情弹窗：范围与层级说明
    '仅本任务本次执行': 'this job run only',
    '暂无分步 / 续跑子任务。': 'No stage / restart child jobs yet.',
    '重启会清空并重写这里的步骤；下方节点圆点是同一 run 目录下所有任务合并后的完成度。': 'A restart clears and rewrites these steps; the node dots below show merged progress across all jobs in the same run folder.',
    '步进模式：这里只列本次实际走到（含）之前的阶段，后续节点等点「继续下一步」再逐条出现。': 'Step mode: only stages reached in this run are listed; later nodes appear after you click "Continue to next step".',
    '任务失败/已取消，可从断点重启续跑：全流水线 ①~⑪，已完成阶段会自动跳过。': 'Failed/cancelled job: resume the full ①~⑪ pipeline from the breakpoint; finished stages are skipped.',
    '🚀 快速开始': '🚀 Quick start',
    '🚀 新建任务': '🚀 New job',
    '🧭 完整管线（11 步）': '🧭 Full pipeline (11 steps)',
    '① 大纲': '① Outline',
    '② 角色': '② Characters',
    '④ 美术': '④ Art',
    '⑤ 剧本': '⑤ Script',
    '⑥ 站位': '⑥ Blocking',
    '③ 圣经卡': '③ Bible cards',
    '⑦ 分镜': '⑦ Storyboard',
    '⑧ 报告': '⑧ Reports',
    '⑨ 视频': '⑨ Video',
    '⑩ 漂移检测': '⑩ Drift QC',
    '⑪ 合集视频': '⑪ Compilation',
    '· 解析/校验 outline.json（可上传或 AI 生成）': '· Parse/validate outline.json (upload or AI-generated)',
    '· 角色卡 + 十视图': '· Character cards + ten-view sheets',
    '· 场景/道具设定与出图': '· Scene/prop design and rendering',
    '· 按集填充对白/分镜词': '· Per-episode dialogue/shot copy',
    '· staging 走位（含自动兜底）': '· staging blocking (with auto fallback)',
    '· 世界观一致性卡': '· World-consistency cards',
    '· 切镜 board.json': '· Shot-splitting board.json',
    '· 四份报告挂图渲染': '· Four illustrated reports',
    '· 逐 segment 出视频（可叠加电影质感）': '· Per-segment video (cinematic grade optional)',
    '· VLM 一致性比对（可跳过）': '· VLM consistency check (skippable)',
    '· 每集合成一条 mp4 + 电影质感': '· One mp4 per episode + cinematic grade',

    // ── 新建任务 ─────────────────────────────────────
    '📖 小说原文': '📖 Novel text',
    '输入小说文本（可选）': 'Novel text (optional)',
    '可直接粘贴，也支持从文件上传。如需自动生成大纲，请先用 AI 生成 outline.json': 'Paste directly or upload a file. For auto outline generation, create outline.json with AI first.',
    '📂 上传小说文件': '📂 Upload novel file',
    '📋 大纲文件（推荐）': '📋 Outline file (recommended)',
    '上传 outline.json': 'Upload outline.json',
    '📂 选择 outline.json': '📂 Choose outline.json',
    '推荐方式：先用 AI 生成大纲，再上传此文件开始流水线': 'Recommended: generate the outline with AI first, then upload it to start the pipeline',
    '⚙️ 制作参数': '⚙️ Production settings',
    '集数': 'Episodes',
    '单集时长（秒）': 'Episode length (s)',
    '120 秒 = 2 分钟；大纲、剧本、分镜、视频全部按此秒数对账。上传 outline.json 时也会写回大纲。': '120 s = 2 min. Outline, script, storyboard and video all reconcile to this value in seconds; it is also written back into an uploaded outline.json.',
    '题材': 'Genre',
    '画风预设': 'Art style preset',
    '仙侠电影感': 'Xianxia cinematic',
    '写实工作室': 'Realistic studio',
    '动漫': 'Anime',
    '3D皮克斯': '3D Pixar',
    '像素风': 'Pixel art',
    '水墨3D国风': 'Ink-wash 3D',
    '视频分辨率': 'Video resolution',
    '每段时长（秒）': 'Segment length (s)',
    '🎯 输出选项': '🎯 Output options',
    '跳过场景/道具出图（只生成提示词，节省时间）': 'Skip scene/prop rendering (prompts only, saves time)',
    '跳过视频生成（默认生成视频；勾选则只生成文本/分镜链路，省时）': 'Skip video generation (text/storyboard only)',
    '跳过漂移检测': 'Skip drift QC',
    '🎞️ 电影质感（去 AI 图感）': '🎞️ Cinematic grade (de-AI look)',
    '⑨ 单段视频重编码加电影质感（eq/暗角/逐帧颗粒）': '⑨ Re-encode each segment with cinematic grade (eq/vignette/grain)',
    '开启后视频下载后会用 ffmpeg 再编码一遍叠加 _GRADE（每段约 +10~20s）': 'Re-encodes each clip through ffmpeg with _GRADE (about +10~20s per segment)',
    '⑪ 合集视频叠加电影质感（最终成片质感层）': '⑪ Grade the compilation (final master look)',
    '只影响 frames/episodes/E*.mp4，不影响单段': 'Affects only frames/episodes/E*.mp4, not single segments',
    '🚀 开始制作': '🚀 Start production',
    '📝 预览脚本': '📝 Preview command',
    '📊 运行进度': '📊 Progress',
    '📋 全部任务': '📋 All jobs',
    '全选': 'Select all',
    '🗑 删除选中': '🗑 Delete selected',
    '🧹 清空': '🧹 Clear all',
    '🔄 刷新': '🔄 Refresh',
    '粘贴小说原文在这里...（可选，也可直接上传 outline.json）': 'Paste the novel here... (optional; you can also upload outline.json)',

    // ── 配置：模型 ───────────────────────────────────
    '🤖 模型选择': '🤖 Models',
    '为对话（大纲/角色/剧本等）、图片和视频生成选择默认 API 模型，随时可切换': 'Pick default API models for chat (outline/characters/script), image and video. Switch anytime.',
    '对话模型（大纲 / 角色设定 / 剧本）': 'Chat model (outline / characters / script)',
    '-- 选择 --': '-- select --',
    '图片生成模型': 'Image model',
    '视频生成模型': 'Video model',
    '📋 模型能力一览': '📋 Model capabilities',
    '⚡ 全部探测': '⚡ Probe all',
    '各模型支持的能力与密钥状态；「探测」只测网关连通（3 秒超时、不发生成请求），★ 为当前默认。': 'Capabilities and key status per model. "Probe" only checks gateway reachability (3s timeout, no generation request). ★ = current default.',
    '➕ 新增模型（自定义协议族）': '➕ Add model (custom protocol family)',
    '协议族': 'Protocol family',
    '模型名称（唯一标识）': 'Model name (unique id)',
    '显示名': 'Display name',
    '环境变量名（可选）': 'Env var name (optional)',
    '提示词模版格式（按协议族自动提供）：': 'Request template (auto-filled by protocol family):',
    '💾 新增模型': '💾 Add model',
    '🔑 API Key 管理': '🔑 API key management',
    '请先在上方选择模型，然后在此设置 API Key': 'Select a model above, then manage its API keys here',
    '🔐 主密钥设置': '🔐 Master key',
    '💾 保存': '💾 Save',
    '🌐 代理设置': '🌐 Proxy',
    '本机本地代理地址，留空则不使用代理': 'Local proxy address; leave empty for direct connection',
    '留空 = 直连（推荐）': 'Empty = direct connection (recommended)',
    '仅当本地代理此刻确实在运行时填写，如 http://127.0.0.1:7890；留空则直连。保存后会自动探测：代理不通会自动改为直连并告警，不会卡到超时。': 'Only fill this in when the local proxy is actually running (e.g. http://127.0.0.1:7890); empty means direct connection. It is probed on save: an unreachable proxy is bypassed with a warning instead of timing out.',
    '仅当本地代理「此刻确实在运行」时填写，如 http://127.0.0.1:7890；留空则直连。保存后会自动探测：代理不通会自动改为直连并告警，不会卡到超时。': 'Only fill this in when the local proxy is actually running (e.g. http://127.0.0.1:7890); empty means direct connection. It is probed on save: an unreachable proxy is bypassed with a warning instead of timing out.',
    '💾 保存配置': '💾 Save settings',
    '📁 项目路径': '📁 Project paths',
    '项目根目录': 'Project root',
    '脚本所在目录': 'Scripts directory',
    'ℹ️ 关于': 'ℹ️ About',
    'shuohao-studio-next — AI 短剧制作流水线': 'shuohao-studio-next — AI short-drama pipeline',
    '支持：小说原文 → 大纲 → 角色 → 美术 → 剧本 → 站位 → 分镜 → 视频 → 漂移检测': 'Flow: novel → outline → characters → art → script → blocking → storyboard → video → drift QC',
    '多模型支持：Agnes AI、OpenAI、Seedance、MiniMax H3、ComfyUI 本地': 'Multi-model: Agnes AI, OpenAI, Seedance, MiniMax H3, local ComfyUI',
    '完整文档：见': 'Full docs: see',
    '模型': 'Model',
    '对话': 'Chat',
    '图片': 'Image',
    '视频': 'Video',
    '连通': 'Reach',
    '未测': 'Untested',
    '探测': 'Probe',
    '✗ 不通': '✗ Down',
    '暂无可用模型': 'No models available',
    '编辑': 'Edit',
    '测试': 'Test',
    '删除': 'Delete',
    '（暂无 Key）': '(no key)',
    '➕ 单个添加': '➕ Add one',
    '清空': 'Clear',
    '📋 批量导入': '📋 Bulk import',
    '暂无模型配置。': 'No model config yet.',
    '启用': 'Enable',

    // ── 配置：主密钥 / 代理 ───────────────────────────
    '未设置主密钥 —— 请在下方输入并保存，否则无法加密存储 API Key': 'Master key not set — enter one below and save, otherwise API keys cannot be stored encrypted',
    '输入主密钥（留空则不修改）': 'Enter master key (leave empty to keep current)',
    'http://127.0.0.1:61613（留空=直连）': 'http://127.0.0.1:61613 (empty = direct)',
    '新增 API Key（明文提交，服务端加密保存）': 'Add API key (submitted in plain text, encrypted server-side)',

    // ── Skill 编辑 ───────────────────────────────────
    '📝 SKILL.md 在线编辑': '📝 SKILL.md editor',
    '直接查看/编辑流水线各技能的 SKILL.md（提示词与流程规范的源头）。': 'View/edit each pipeline skill\'s SKILL.md — the source of prompts and process rules.',
    '每次保存前自动快照': 'Auto-snapshot before every save',
    '（保留最近 20 份），可随时回滚。编辑即影响下次运行，无需重启服务。': '(last 20 kept), roll back anytime. Changes apply to the next run, no restart needed.',
    '💾 保存（自动快照）': '💾 Save (auto-snapshot)',
    '🕘 快照列表': '🕘 Snapshots',
    '↺ 放弃修改': '↺ Discard changes',
    '加载中...': 'Loading...',
    '暂无快照': 'No snapshots',
    '点击「恢复」会把该快照内容写回 SKILL.md（当前版本也会先自动快照）：': '"Restore" writes the snapshot back to SKILL.md (current version is snapshotted first):',
    '↩ 恢复': '↩ Restore',
    '👁 查看': '👁 View',
    '👁 正在预览快照': '👁 Previewing snapshot',
    '⚠ 告警': '⚠ Warnings',

    // ── 任务详情 ─────────────────────────────────────
    '暂无步骤记录': 'No steps recorded',
    '状态：': 'Status: ',
    '开始时间：': 'Started: ',
    '结束时间：': 'Finished: ',
    '产出目录：': 'Output: ',
    '📄 报告': '📄 Report',
    '🎬 合集': '🎬 Compilation',
    '🔄 重启': '🔄 Restart',
    '⏹ 停止': '⏹ Stop',
    '👁 详情': '👁 Details',
    '制作参数：': 'Settings: ',
    '错误（致命，任务已失败）：': 'Errors (fatal, job failed):',
    '🛡️ 兜底守护：': '🛡️ Fallback guard: ',
    '（开启后任务失败会自动续跑）': '(auto-resumes the job after failure)',
    '任务失败/已取消，可从断点重启续跑（已完成阶段会自动跳过）：': 'Job failed/cancelled — resume from the breakpoint (finished stages are skipped):',
    '🔄 重启续跑': '🔄 Resume',
    '✂ 重试失败镜头': '✂ Retry failed shots',
    '🖼 关键帧画廊': '🖼 Keyframe gallery',
    '🏞 场景画廊': '🏞 Scene gallery',
    '🎬 道具画廊': '🎬 Prop gallery',
    '📄 打开报告': '📄 Open report',
    '🎬 打开合集视频': '🎬 Open compilation',
    '🎬 合集视频': '🎬 Compilation',
    '单集重跑视频（改完占位后重切 + 重出该集，不碰其他集）：': 'Re-run one episode (re-cut + regenerate it, other episodes untouched):',
    '暂无缩略图。': 'No thumbnails.',
    '↻ 生成缩略图': '↻ Generate thumbnails',
    '❌ 失败': '❌ Failed',
    '✅ 完成': '✅ Done',
    '⏹ 已取消': '⏹ Cancelled',
    '✓ 完成': '✓ Done',
    '⟳ 运行中': '⟳ Running',
    '✗ 失败': '✗ Failed',
    '已开启': 'on',
    '未开启': 'off',
    '关闭': 'off',
    '开启': 'on',
    '失败/取消后自动重启续跑（仅本任务）': 'Auto-resume after failure/cancel (this job only)',

    // ── 六步向导 / 步进模式 ───────────────────────────
    '🪜 步进模式：每跑完一步停下来确认，点「继续下一步」或任意节点 ▶ 单跑；后续阶段不会预先写进步骤列表。': '🪜 Step mode: each run stops for review — click "Continue to next step" or ▶ on any node; later stages are not pre-listed.',
    '各步产物落同一 run 目录，可任意回退重跑。': 'All steps write to the same run dir; re-run any of them freely.',
    '✅ 确认，继续下一步 ▶': '✅ Confirm, continue to next step ▶',
    '✏️ 重跑本步': '✏️ Re-run this step',
    '✏️ 重跑本步（沿用剧情）': '✏️ Re-run this step (keep plot)',
    '🔄 按新参数重生成大纲': '🔄 Regenerate outline with current params',
    '「重跑本步」沿用剧情、按当前表单参数刷新大纲口径并自动补登生成难点；「按新参数重生成大纲」会重新调用对话模型改写剧情，后续步骤需重跑。': '"Re-run this step" keeps the plot, refreshes the outline with current form values and auto-registers generation risks; "Regenerate outline with current params" calls the LLM again to rewrite the plot, so later steps must be re-run.',
    '将按当前表单的集数与单集时长重新生成大纲：会重新调用对话模型、剧情可能变化，后续步骤需要重跑。旧大纲会备份到 outline/ 目录。继续？': 'Regenerate the outline using the current episode count and episode length? This calls the LLM again, may change the plot, and requires re-running later steps. The old outline is backed up under outline/. Continue?',
    '①生成难点预警': '① Generation-risk registration',
    '美术质检报告': 'Art QC report',
    '🛠 重跑本步会先自动修补美术质检未过项并复检（禁人 / 全英文 / 尺度 / 白底），全绿后才出图；仍有未过项会阻断下游并在任务详情里列出。': '🛠 Re-running this step automatically repairs failed art QC gates (no people / English-only / scale / white background) and re-checks before any image is generated; anything still failing blocks downstream and is listed in the job details.',
    '①大纲(按新参数重生成)': '① Outline (regenerated with new params)',
    '⏩ 从此步起转全自动': '⏩ Switch to full auto from here',
    '👁 本步任务详情': '👁 Details of this step',
    '✅ 本步完成': '✅ Step done',
    '步进模式：①大纲生成中，完成后点「继续下一步」逐节点推进。': 'Step mode: generating ① outline; click "Continue to next step" to advance node by node.',
    '正在以步进模式提交（先建目录 + ①大纲）...': 'Submitting in step mode (create run dir + ① outline)...',
    '已进入步进模式：先生成①大纲，之后每步确认后继续': 'Step mode on: ① outline first, then confirm each step',
    '本步完成，确认成果后点「继续下一步」': 'Step done — review it, then click "Continue to next step"',
    '步进模式：每步跑完会停下来，确认成果后点「继续下一步」（或任意节点 ▶ 单跑）。': 'Step mode: each run stops for review; click "Continue to next step" (or ▶ on any node to run it alone).',
    '🎉 已到最后一步（⑫成片），全部完成': '🎉 Already at the last step (⑫ final cut), all done',
    '🧭 六步向导（每步独立运行，产物落同一 run 目录；依赖上一步产物，可任意回退重跑）：': '🧭 Six-step wizard (each step runs alone into the same run dir; depends on previous artifacts; re-run any step):',
    '🧭 六步向导：点 ▶ 只运行该步，不连带后续（其余阶段在步骤列表里记为「(阶段跳过)」）。 各步产物落同一 run 目录，可任意回退重跑。': '🧭 Six-step wizard: ▶ runs only that step — no cascade (other stages are logged as "(stage skipped)"). All steps write to the same run dir; re-run any of them freely.',
    '依赖顺序：①大纲 → ②③④素材（角色→圣经卡→美术） → ⑤剧本 → ⑥⑦分镜 → ⑧⑨生成 → ⑩⑪拼接。 后一步吃前一步的产物，前置缺失时该步会报错。● 完成 ◉ 运行中 ✕ 失败 ◐ 跳过 ○ 未跑（合并同一 run 目录下所有任务的步骤）。': 'Dependency order: ① Outline → ②③④ Assets (Characters→Bible cards→Art) → ⑤ Script → ⑥⑦ Storyboard → ⑧⑨ Generate → ⑩⑪ Assemble. Each step consumes the previous step\'s artifacts; missing prerequisites make it fail. ● done ◉ running ✕ failed ◐ skipped ○ not run (merged across all jobs on this run dir).',
    '① 项目': '① Project',
    '⑤ 剧本': '⑤ Script',
    '②③④ 素材': '②③④ Assets',
    '⑥⑦ 分镜': '⑥⑦ Storyboard',
    '⑧⑨ 生成': '⑧⑨ Generate',
    '⑩⑪ 拼接': '⑩⑪ Assemble',
    '只跑该阶段，不连带后续': 'Runs only this step, no cascade',
    '① 读取大纲 + 制作参数（无产物依赖）': '① Reads outline + settings (no dependency)',
    '④ 需要 ① 的 outline.json': '④ Requires outline.json from step ①',
    '②③④ 需要 ⑤ 剧本/角色产物': '②③④ Require script/character artifacts from step ⑤',
    '⑥⑦ 需要素材与场景图': '⑥⑦ Require assets and scene sheets',
    '⑧⑨ 需要 board.json 与角色圣经卡': '⑧⑨ Require board.json and character bible cards',
    '⑩⑪ 需要关键帧/视频与 manifest': '⑩⑪ Require keyframes/videos and manifest',

    // ── 状态与提示 ───────────────────────────────────
    '任务详情': 'Job details',
    '📄 查看报告': '📄 View report',
    '提交失败:': 'Submit failed: ',
    '任务已重启，正在从断点续跑...': 'Job restarted, resuming from the breakpoint...',
    '🛡️ 兜底开': '🛡️ Guard on',
    '🛡️ 兜底': '🛡️ Guard',
    '步骤': 'Steps',
    '告警': 'Warnings',
    '删除任务': 'Delete job',
    '已删除': 'Deleted',
    '配置已保存': 'Settings saved',
    '请输入 Key': 'Enter an API key',
    '没有有效 Key': 'No valid key',
    '过滤后没有有效 Key': 'No valid key after filtering',
    '请输入主密钥': 'Enter the master key',
    '主密钥至少 4 位': 'Master key must be at least 4 characters',
    '测试失败:': 'Test failed: ',
    '修改失败:': 'Update failed: ',
    '保存中...': 'Saving...',
    '⏳ 解析中...': '⏳ Parsing...',
    '⏳ 运行中...': '⏳ Running...',
    '⟳ 运行中...': '⟳ Running...',
    '✓ 已完成': '✓ Done',
    '生成中...': 'Generating...',
    '⟳ 重启中...': '⟳ Restarting...',
    '正在提交任务...': 'Submitting job...',
    '流水线启动中，等待步骤回传...': 'Pipeline starting, waiting for steps...',
    '脚本已复制到剪贴板': 'Command copied to clipboard',
    '制作完成！': 'Production finished!',
    '制作失败，请查看日志': 'Production failed — check the log',
    '暂无缩略图': 'No thumbnails',
    '确认用快照「': 'Restore snapshot "',
    '确定清空全部任务吗？': 'Clear all jobs?',
    '运行中任务将被停止，已完成/失败/已取消任务将被删除。': 'Running jobs will be stopped; finished/failed/cancelled jobs will be deleted.',
    '操作失败:': 'Operation failed: ',
    '获取详情失败:': 'Failed to load details: ',
    '阶段启动失败:': 'Failed to start step: ',
    '重试失败:': 'Retry failed: ',
    '重跑失败:': 'Re-run failed: ',
    '生成失败:': 'Generation failed: ',
    '删除失败:': 'Delete failed: ',
    '清空失败:': 'Clear failed: ',
    '停止失败:': 'Stop failed: ',
    '重启失败:': 'Restart failed: ',
    '加载配置失败:': 'Failed to load settings: ',
    '解析失败:': 'Parse failed: ',
    '上传失败:': 'Upload failed: ',
    '保存失败:': 'Save failed: ',
    '查看失败:': 'View failed: ',
    '恢复失败:': 'Restore failed: ',
    '新增失败:': 'Add failed: ',
    '切换失败:': 'Switch failed: ',
    '批量导入失败:': 'Bulk import failed: ',
    'JSON 格式错误:': 'Invalid JSON: ',
    '内容为空，拒绝保存（防止误清空）': 'Content is empty — save refused (prevents accidental wipe)',
    '已加载:': 'Loaded: ',
    '已加载大纲:': 'Outline loaded: ',
    '请先选择协议族并填写模型名称': 'Choose a protocol family and enter a model name first',
    '请粘贴要导入的 Key（每行一个）': 'Paste keys to import (one per line)',
    '检测到已有加密凭据，更换主密钥会导致旧密文无法解密。确定继续吗？': 'Encrypted credentials exist. Changing the master key makes old ciphertext undecryptable. Continue?',
    'board.json 未提供 episode 列表，无法显示本集重跑按钮。': 'board.json has no episode list — per-episode re-run is unavailable.',
    // ── 运行环境预检 ──
    '🧩 运行环境': '🧩 Runtime environment',
    '🔄 复检': '🔄 Re-check',
    '检测中…': 'Checking…',
    '加载中…': 'Loading…',
    '✓ 依赖齐全': '✓ All dependencies ready',
    '未就绪': 'not ready',
    'ffmpeg / ffprobe / Node / Pillow 等运行时依赖的解析结果。裸机与容器走同一套查找逻辑（环境变量 → 项目 vendor/ → PATH），缺项会给出修复提示。':
      'Resolved runtime dependencies (ffmpeg / ffprobe / Node / Pillow). Bare metal and containers share one lookup order (env var → project vendor/ → PATH); missing items come with fixes.',
    '容器内运行': 'in container',
    '裸机运行': 'bare metal',
    '缺依赖时去系统的「设置 → 依赖与环境」看配置项，或跑 python scripts/runtime_deps.py check 拿详细诊断。':
      'For missing items, see Settings → Dependencies & Environment, or run python scripts/runtime_deps.py check for a full diagnosis.',
    '装系统 ffmpeg、或放到 vendor/ffmpeg/、或设 FFMPEG_BIN': 'Install system ffmpeg, drop a binary into vendor/ffmpeg/, or set FFMPEG_BIN',
    '可选：探测视频时长/分辨率时用；与 ffmpeg 同目录一般自带': 'Optional: used for duration/resolution probing; usually ships beside ffmpeg',
    '未找到 node（skills 里的 *.mjs 需要 Node ≥ 18）': 'node not found (skills/*.mjs requires Node ≥ 18)',
    '十视图拼贴 / 封面排版需要（pip install Pillow）': 'Needed for ten-view collage / cover layout (pip install Pillow)',
    '输出目录可写': 'Output dir writable',
    '容器内请挂载可写卷到 /app/output；宿主目录若属 root，chown -R $USER output 或加 user: "${UID}:${GID}"':
      'In Docker mount a writable volume at /app/output; if the host dir is root-owned, chown -R $USER output or set user: "${UID}:${GID}"',
    '裸机：检查目录只读属性/ACL、磁盘剩余空间、安全软件拦截；服务进程若被沙箱限制写盘也会只报这一项失败':
      'Bare metal: check the read-only attribute/ACL, free disk space and AV blocking; a sandbox-restricted service process fails only this item'
  };

  // 动态串：前缀替换（保留后面的 id / 错误详情等）
  var PREFIX = [
    ['任务已提交: ', 'Job submitted: '],
    ['⚠ 配置已保存，但代理 ', '⚠ Settings saved, but proxy '],
    ['已启动阶段「', 'Step started: "'],
    ['阶段「', 'Step "'],
    ['上一个阶段任务 ', 'Previous step job '],
    ['失败: ', 'Failed: '],
    ['✗ 加载失败: ', '✗ Load failed: '],
    ['✗ 缺少：', '✗ Missing: '],
    ['✗ 检测失败: ', '✗ Check failed: '],
    ['✗ 检测失败：', '✗ Check failed: '],
    ['错误：', 'Errors: '],
    ['✓ 已保存，快照: ', '✓ Saved, snapshot: '],
    ['✓ 已新增模型「', '✓ Model added: "'],
    ['已切换到 ', 'Switched to '],
    ['已添加 ', 'Added '],
    ['批量导入完成：新增 ', 'Bulk import done: added '],
    ['已过滤 ', 'Filtered '],
    ['已删除 ', 'Deleted '],
    ['已修改 ', 'Updated '],
    ['✓ 已恢复自 ', '✓ Restored from '],
    ['✓ ', '✓ '],
    ['主密钥已保存（', 'Master key saved ('],
    ['已清空 ', 'Cleared '],
    ['探测中 ', 'Probing '],
    ['完成：', 'Done: '],
    ['确定要停止任务', 'Stop job '],
    ['确定要重启任务', 'Restart job '],
    ['确定删除选中的 ', 'Delete selected '],
    ['确认删除 ', 'Delete '],
    ['确认清空 ', 'Clear all keys of '],
    ['共 ', 'Total '],
    ['第', 'Ep ']
  ];

  // 动态串：正则（含数字/量词）
  var RX = [
    [/^(\d+)\s*快照$/, '$1 snapshots'],
    [/^\((\d+)\s*快照\)$/, '($1 snapshots)'],
    [/^共\s+(\d+)\s+张关键帧（缩略图，点击看原图）：$/, '$1 keyframes (thumbnails, click to enlarge):'],
    [/^告警（(\d+) 条，不影响任务完成）：$/, 'Warnings ($1, job still succeeded):'],
    [/^步骤 \((\d+)\)：$/, 'Steps ($1):'],
    [/^告警 (\d+) 条：/, 'Warnings ($1): '],
    [/^✓ (\d+) 完成 · ⊘ (\d+) 阶段跳过 · ✗ (\d+) 失败（本阶段只跑该步，其余阶段记为跳过）$/,
      '$1 done · $2 stages skipped · $3 failed (this step only; others skipped)'],
    [/^（来源：(.*)）$/, function (m) { var s = m[1] === '文件' ? 'file' : m[1] === '环境变量' ? 'env var' : m[1]; return '(source: ' + s + ')'; }],
    [/^上一个阶段任务 (.+?) 还在运行，等它结束再启动下一个$/, function (m) { return 'Previous step job ' + m[1] + ' is still running — wait for it to finish'; }],
    [/^启用(.+)$/, 'Enable $1'],
    [/^(.+?) 模型 ID$/, '$1 model ID'],
    [/^(.+?) 端点$/, '$1 endpoint'],
    [/^探测中 (\d+)\/(\d+)$/, 'Probing $1/$2'],
    [/^第(\d+)集$/, 'Ep $1'],
    [/^▶ 第(\d+)集$/, '▶ Ep $1'],
    [/^任务详情 · (.+)$/, 'Job details · $1'],
    // 步进模式：本步结束后的操作区提示（含节点标签插值）
    [/^本步「(.+?)」已完成，等待你确认。上方进度只记录本次实际跑过的步骤；网关监控里的调用到此为止是正常的，点「继续下一步」才会发起下一批调用。$/,
      function (m) { return 'Step "' + (EN[m[1]] || m[1]) + '" finished — review it above. Progress lists only what this run actually executed; no new gateway calls until you click "Continue to next step".'; }],
    [/^本步「(.+?)」(.+?)，可重跑本步或打开任务详情查看错误。$/,
      function (m) { return 'Step "' + (EN[m[1]] || m[1]) + '" ' + (m[2] === '已取消' ? 'was cancelled' : 'did not finish') + ' — re-run it or open the job details for the error.'; }],
    // 步进进度卡：表单参数变更提示（project 节点 / 其它节点两版）
    [/^⚠️ 表单参数已变（(.+?)）。点「重跑本步」会把新参数写回大纲、下游按新时长重算；要连剧情一起重做，点「按新参数重生成大纲」。$/,
      function (m) { var d = m[1].replace(/单集时长/g, 'Episode length').replace(/集数/g, 'Episode count'); return '⚠️ Form parameters changed (' + d + '). "Re-run this step" writes the new values into the outline so downstream stages recompute; use "Regenerate outline with current params" to redo the plot too.'; }],
    [/^⚠️ 表单参数已变（(.+?)）。点「重跑本步」会按新参数重跑本阶段（下游产物按新参数计算）。$/,
      function (m) { var d = m[1].replace(/单集时长/g, 'Episode length').replace(/集数/g, 'Episode count'); return '⚠️ Form parameters changed (' + d + '). "Re-run this step" reruns this stage with the new values (downstream artifacts use them).'; }],
    [/^已启动阶段「(.+?)」（按当前表单参数重生成大纲），新任务 (.+?) 运行中$/,
      function (m) { return 'Stage "' + (EN[m[1]] || m[1]) + '" started (regenerating outline with current form params), new job ' + m[2] + ' running'; }],
    [/^①大纲\(沿用·单集时长 (.+?)→(.+?)s 已同步\)$/, '① Outline (reused · episode length $1→$2s synced)'],
    // 主/子任务分组卡片（列表页 + 概览共用一套渲染）
    [/^[▾▸] (收起|展开) (\d+) 个子任务$/, function (m) { return (m[1] === '收起' ? '▾ Collapse ' : '▸ Expand ') + m[2] + ' child jobs'; }],
    [/^↳ 分步任务(?: · (.+))?$/, function (m) { return '↳ Stage run' + (m[1] ? ' · ' + m[1] : ''); }],
    [/^↳ 续跑任务(?: · (.+))?$/, function (m) { return '↳ Restart run' + (m[1] ? ' · ' + m[1] : ''); }],
    [/^含 (\d+) 个子任务$/, '$1 child jobs'],
    [/^共 (\d+) 条任务（含 (\d+) 条分步 \/ 续跑子任务）$/, 'Total $1 jobs ($2 stage/restart child jobs)'],
    [/^共 (\d+) 条任务$/, 'Total $1 jobs'],
    [/^📁 (.+?) · 与主任务共用同一目录$/, '📁 $1 · shares the main job folder'],
    [/^📁 (.+?) · 含 (\d+) 个子任务$/, '📁 $1 · $2 child jobs'],
    [/^最新: (.+)$/, 'Latest: $1'],
    // 详情弹窗：子树 / 重启范围
    [/^步骤 \((\d+)\) · $/, 'Steps ($1) · '],
    [/^子任务（(\d+) 条，共用本目录，按层级缩进）：$/, 'Child jobs ($1, same folder, indented by level):'],
    [/^本任务下挂的后续任务（(\d+) 条）：$/, 'Follow-up jobs under this one ($1):'],
    [/^同层还有 (\d+) 条子任务挂在同一父任务下，点父任务详情可看整棵子树。$/, '$1 sibling jobs under the same parent; open the parent detail to see the whole subtree.'],
    [/^这是分步子任务：重启只重跑「(.+?)」，其余阶段沿用目录已有产物。$/, 'This is a stage child job: restart only re-runs "$1"; other stages reuse existing files.'],
    // 带插值的进度/测试提示：用函数做二次翻译（标签本身也是中文）
    [/^已启动阶段「(.+?)」，新任务 (.+?) 运行中$/, function (m) { return 'Step started: "' + (EN[m[1]] || m[1]) + '", new job ' + m[2] + ' running'; }],
    [/^(.+?) Key 测试通过（HTTP (\d+)）$/, function (m) { return m[1] + ' key OK (HTTP ' + m[2] + ')'; }],
    [/^(.+?) Key 测试失败（HTTP (\d+).*$/, function (m) { return m[1] + ' key failed (HTTP ' + m[2] + ')'; }],
    [/^[✗✕] (.+?) Key 测试失败.*$/, function (m) { return '✗ ' + m[1] + ' key test failed'; }],
    [/^(\S+) 快照$/, '$1 snapshots']
  ];

  var SKIP_TAGS = { SCRIPT: 1, STYLE: 1, TEXTAREA: 1, PRE: 1, CODE: 1, NOSCRIPT: 1 };
  var ATTRS = ['placeholder', 'title', 'aria-label'];
  var lang = 'zh';
  try { lang = localStorage.getItem('uiLang') || 'zh'; } catch (e) { /* 隐私模式 */ }

  function norm(s) { return String(s).replace(/\s+/g, ' ').trim(); }

  function translateCore(core) {
    if (EN[core]) return EN[core];
    for (var i = 0; i < RX.length; i++) {
      var re = RX[i][0], rep = RX[i][1];
      if (!re.test(core)) continue;
      if (typeof rep === 'function') {
        var mm = core.match(re); // 函数式替换拿到完整匹配数组（m[1]、m[2]…）
        return rep(mm);
      }
      return core.replace(re, rep);
    }
    for (var j = 0; j < PREFIX.length; j++) {
      var p = PREFIX[j][0];
      if (p !== '✓ ' && core.indexOf(p) === 0) {
        var rest = core.slice(p.length);
        // 前缀型里若 rest 仍是中文（服务器错误原文），保留原文，只翻前缀
        return PREFIX[j][1] + rest;
      }
    }
    return null;
  }

  function toLang(zh) {
    if (lang !== 'en') return zh;
    var core = norm(zh);
    if (!core || !/[\u4e00-\u9fff]/.test(core)) return zh;
    var out = translateCore(core);
    if (!out) return zh;
    var lead = zh.match(/^\s*/)[0];
    var trail = zh.match(/\s*$/)[0];
    return lead + out + trail;
  }

  function skip(el) {
    for (var n = el; n && n.nodeType === 1; n = n.parentElement) {
      if (SKIP_TAGS[n.tagName]) return true;
      if (n.hasAttribute && n.hasAttribute('data-no-i18n')) return true;
      if (n.classList && n.classList.contains('no-i18n')) return true;
    }
    return false;
  }

  function applyTextNode(node) {
    var parent = node.parentElement;
    if (!parent || skip(parent)) return;
    if (node.__i18nZh === undefined) {
      if (!/[\u4e00-\u9fff]/.test(node.nodeValue)) return;
      node.__i18nZh = node.nodeValue;
    }
    var target = toLang(node.__i18nZh);
    if (node.nodeValue !== target) node.nodeValue = target;
  }

  function walk(root) {
    if (!root) return;
    if (root.nodeType === 3) { applyTextNode(root); return; }
    if (root.nodeType !== 1) return;
    if (skip(root)) return;
    for (var a = 0; a < ATTRS.length; a++) {
      var attr = ATTRS[a];
      if (root.hasAttribute && root.hasAttribute(attr)) {
        var key = '__i18n_' + attr;
        if (root[key] === undefined) root[key] = root.getAttribute(attr);
        var want = toLang(root[key]);
        if (root.getAttribute(attr) !== want) root.setAttribute(attr, want);
      }
    }
    var kids = root.childNodes;
    for (var i = 0; i < kids.length; i++) walk(kids[i]);
  }

  // 动态重渲染自动补译（AJAX 拉回来的列表、日志、toast 等）
  var pending = null;
  function schedule(root) {
    if (pending) return;
    pending = setTimeout(function () {
      pending = null;
      walk(root || document.body);
    }, 30);
  }

  function init() {
    walk(document.body);
    document.documentElement.lang = lang === 'en' ? 'en' : 'zh-CN';
    try { document.title = lang === 'en' ? 'Shuohao Studio' : '短剧制作流水线'; } catch (e) {}
    if (typeof MutationObserver !== 'undefined') {
      new MutationObserver(function (muts) {
        if (lang !== 'en') return; // 中文模式无需跟踪
        for (var i = 0; i < muts.length; i++) {
          var m = muts[i];
          if (m.type === 'childList') {
            for (var j = 0; j < m.addedNodes.length; j++) {
              var n = m.addedNodes[j];
              if (n.nodeType === 1 || n.nodeType === 3) schedule(n.nodeType === 1 ? n : n.parentElement);
            }
          } else if (m.type === 'characterData') {
            schedule(m.target.parentElement);
          }
        }
      }).observe(document.body, { childList: true, subtree: true, characterData: true });
    }
  }

  function setLang(next) {
    lang = next === 'en' ? 'en' : 'zh';
    try { localStorage.setItem('uiLang', lang); } catch (e) {}
    var btn = document.getElementById('langBtn');
    if (btn) btn.textContent = lang === 'en' ? '🌐 中文' : '🌐 English';
    // 先让当前页面按新语言重渲染（页面标题等是 JS 写的），再统一走一遍翻译，
    // 否则顺序反了会把刚翻译好的标题又写回中文。
    try {
      if (window.switchPage) {
        var active = document.querySelector('.nav-item.active');
        if (active && active.dataset.page) window.switchPage(active.dataset.page);
      }
    } catch (e) { /* 忽略 */ }
    walk(document.body);
    document.documentElement.lang = lang === 'en' ? 'en' : 'zh-CN';
    try { document.title = lang === 'en' ? 'Shuohao Studio' : '短剧制作流水线'; } catch (e) {}
  }

  window.toggleLang = function () { setLang(lang === 'en' ? 'zh' : 'en'); };
  window.__i18n = { setLang: setLang, t: toLang, translate: walk, current: function () { return lang; } };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
