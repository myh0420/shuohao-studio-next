# 排障手册（已知坑 · 信号 → 解法）

> 与项目记忆（`.workbuddy/memory/MEMORY.md`）同源；记忆文件只留极简索引，完整版在此。
> 每条格式：**信号**（怎么认出它）→ **解法核心**（怎么修）。
> 原则：先记「怎么认出」，再记「怎么修」；具体实现查代码。

---

## 环境类

### sandbox-center 句柄泄漏
**信号**：崩溃后沙箱写文件全 `Permission denied`，新建文件几秒后又被锁；`rename` 可用，`w`/`a` 打开被拒。
**解法**：`Stop-Process -Name sandbox-center -Force`。裸机「输出目录不可写」多半是它、ACL 或磁盘满。

### 失效代理拖死全流程
**信号**：一切请求超时（曾写死 `127.0.0.1:61613` 误报「模型挂了」）。
**解法**：先查 `https_proxy` 端口在不在监听；现做法是 `https_proxy=""` + `_proxy_alive()` 探测，不通则直连。

### 8787 网关自行换模型
**信号**：响应 `model` 变成推理型 gemma，`message.content` 为空 → KeyError。
**解法**：取正文走 `_extract_llm_content()` 兜底；判断路由要看 `served_model` + `enhanced_route.reason` + 实测。

### safe-delete 守卫的 SystemExit 静默杀死线程（2026-11-17）
**信号**：任务**永远停在 running**、步骤列表为空、run.log 一行不写、**没有任何 traceback**；
`py-spy dump --pid <服务PID>` 只看得到 MainThread（job 线程与看门狗线程都没了）；
`.jobs/_<jid>.json.tmp` 残留。
**解法**：WorkBuddy 用 `PYTHONPATH=…/vendor/shim` 注入 `sitecustomize.py`，劫持
`os.unlink/os.remove/shutil.rmtree` 走 safe-delete；删除计数**按 tool call id 分桶**，
长驻服务进程继承的是启动时那个**已失效的 tool call id** → 桶计数只增不减 → 撞阈值（20）→
守卫返回非零 → `sitecustomize` 用 **`raise SystemExit(1)`** 表达「需要确认」。
**SystemExit 不是 Exception 子类** → `except Exception` 捕不到 → 线程静默死亡。
① **服务进程禁用「先删后写」**：`os.replace` 本身就原子覆盖，不需要先 `unlink`；
② 真要删文件一律走 `runlock._safe_unlink()`（OSError/SystemExit/Exception 全兜住）；
③ `_save_job` / worker / `_watchdog_loop` 三处加 `except SystemExit`——
**看门狗自己绝不能死**（它死了就没人判「线程没了」，任务永远挂 running）。
排查：`py-spy dump --pid`（`pip install py-spy -i https://pypi.tuna.tsinghua.edu.cn/simple`）
+ 查 `%TEMP%/codebuddy-safe-delete-bulk/<sha256(sessionId)>/state.json` 的分桶计数。
回归：`python tests/webapp/selftest_safe_delete_guard.py`（24 项，含 2026-12-03 补齐的
重启续跑 / 单项重出 / 视频补跑三个 worker 的 `SystemExit` 终态断言）。

**2026-12-03 续修**：旧版只给主流水线 worker 加了 `except SystemExit`，另外三条后台路径
仍会静默死：`server._restart_run()`（🔄重启续跑）、`handlers_jobs._run_regen()`（单项资产重出）、
`_spawn_video_seg_job._worker()`（➕只补缺失视频）。现统一用 `job_runtime.system_exit_message()`
生成错误文案并显式写 `error` 终态；看门狗「线程已死」分支也补上 `_cancel_job_runtime()` +
`_clear_active_procs()`（旧版只写 error，子进程和 run 锁要等 45 分钟后的卡死分支才清）。
回归：`python tests/webapp/selftest_watchdog_cleanup.py`（9 项）。

### 关桌面端窗口 → 外部 8765 服务和任务全被杀（2026-12-03）
**信号**：用 `start-webapp.bat` 独立启动的服务，打开一次桌面端（复用已有 8765）再关窗，
服务直接消失、正在跑的任务全部停在 running、产物半写。
**根因**：`webapp/electron/main.js` 在复用模式下记下外部服务 PID，`before-quit` 里连同
自己 spawn 的进程一起 `taskkill /pid <pid> /T /F` —— 外部服务不是桌面端启动的，
上面挂着的是浏览器端的任务树。
**解法**：`pidsToKill()`（独立 `webapp/electron/cleanup.cjs`，纯函数）只返回自己 spawn 的
`serverProc.pid`；复用模式的 `reusedServerPid` 只进排障日志，永不进清理清单。
回归：`node tests/webapp/selftest_electron_cleanup.mjs`（16 项）。

### 详情弹窗错误文本是 HTML 注入点（2026-12-03）
**信号**：任务失败详情里如果 stderr 含 `<img onerror=...>` 之类标签，打开详情即执行。
**根因**：`jobs.js` 错误区用 `job.errors.join('<br>')` 直插 innerHTML，而紧邻的告警区
用了 `esc()`；错误文本来自子进程 stderr，属存储型 XSS。
**解法**：统一 `job.errors.map(esc).join('<br>')`；回归在
`node tests/webapp/selftest_detail_stop.mjs` 的 `[5b]` 段。

### 自测内联拷贝 = 假的失败（2026-11-17）
**信号**：自测报「合并失败 / 行为不对」，但**手工在同一个模块里跑同样的输入却是对的**。
**解法**：自测文件里**内联了一份被测函数的拷贝**——拷贝必然漂移（这次是拷贝里还是旧的
`(sceneId, len(flow))` 去重键、生产代码早已改成含 flow 内容），于是测的是拷贝不是生产实现。
① 自测一律 `import` 生产实现，**不许拷贝**；② 在自测里加一条断言「被测函数来自生产模块」
（`fn.__module__ == 'text_utils'`）兜住这种假象；③ 怀疑「生产对、自测错」时，
先把两者跑在**同一份输入**上对比中间量。
回归：`python tests/script/selftest_rescue_broken_json.py`（27 项，直接测生产实现）。

### 坏 JSON 抢救出来的场次要按 sceneId 合并（2026-11-17）
**信号**：一集变成 **33 场**；validate 报「每场至少一个动作节拍——纯对白的场是广播剧」×N；
下游美术锚点与时长估时全乱。
**解法**：坏 JSON 里同一场常被切成好几段（`{"sceneId":"S01",…}` 重复十几次）。
① `text_utils._merge_same_scene()` 按 sceneId 合并、flow 顺次拼接、场景级字段取第一个非空值；
② 去重键**必须含 flow 内容**（`(sceneId, flow 的 JSON 序列化)`）——只看拍数会把「拍数相同、
内容不同」的两段误判成重复而丢掉；③ 合并结果应与**大纲指定的 `sceneIds`** 对得上
（实测第 5 集合并成 `S03 + S01`，与大纲 `['S03','S01']` 完全吻合）。

### `action-prose` 门：别穷举画内载体词，翻转成正向识别台词（2026-11-17 终版）
**信号**：fix-prose 报「未自动修复：…引号前找不到说话人」——但那句话其实是
**画面上写着的字**（文件名、短信、告示、便签…）或**被宣读的文书**。
**病根**：旧判据是「默认所有引号都是台词，除非命中画内载体白名单」（72 词 +
7 类引号豁免）。载体是**开放集**，每部新剧都冒新词 → 不停加词（打地鼠），
加孤立名词还会误放行真台词（「他开口：「按那个红色的按钮。」」）。
更致命的是**门用白名单、修复端用"说话动词+说话人"**，两套判据不一致 →
门红了修不了、报交回 LLM、LLM 重跑还写一样 → **告警永远清不掉**。
**根治**：翻转成正向识别——`dialogueQuoteSpans()` 只认「**说话动词 + 说话人**」
引出的引号为台词（说话动词是封闭集：说/道/问/喊/朗读…）；其余任何载体的
画内文字默认放行，**零词表**。门与修复端共用这一个判据，门红的必定能修。
朗读/宣读/背诵 + 公文体（≥10 字含「，/；」）→ 画内文字放行；口语短句照拦。
**取舍**：无说话动词的裸引号（「他双手举起「投降吧」」）现在放行——这类修复端
本就安不上音色（猜错比门红着更糟），放行不损失 TTS，反让告警能清零。
回归：`node skills/novel-script/scripts/selftest.mjs`（266 项，含 13 条真实剧
画内文字的「根治锁」，防退回加词表）。

### `has-action` 门：纯对白场要有确定性修复端（2026-11-17）
**信号**：validate 报「纯对白场是广播剧（第 N 集 Sxx）」——某场全是台词零动作拍。
**病根**：抢救器从坏 JSON 抠场次时可能抠出纯对白场；`has-action` 门只诊断、
**没有修复端**。这违反「新增/存在的门必须带确定性修复端」的原则。
**解法**：`ensure_scene_action()` 在两处调用——`_clean_episode`（生成时）+ `_fix_script_gates`（校验前兜底：中间步骤会重新制造纯对白场）。只在门会红时
（flow 非空且无任何动作拍）补一个最小动作拍：① 优先从该场台词已有的
**可视 delivery**（盯着…/微微后仰…）派生（表演提示本就是画面信息）；
② 无可视 delivery → 用本场第一个角色 + 通用画面「{角色}看着对方，继续说」兜底。
正常场一个字不动（幂等）。**坑**：可视词表不能收裸「看」——
「看不出波澜」里的「看」不是视觉动作，误收会派生假动作；只收明确搭配
（盯着/凝视/看向/目光/后仰/皱眉…）。
回归：`python tests/script/selftest_script_alerts.py` [10] 组 5 项。

---

## 代码结构类

### server.py 大类里插 0 缩进 helper 会终止类体
**信号**：改完 server.py 后**所有请求 501**（do_GET/do_POST 变成嵌套函数，编译与启动却都正常）。
**解法**：改完 `ast.parse` + 断言关键方法仍在类体内。两常量写同一行 → 后者被吞 → NameError 线程静默死；常量挪到模块顶部并 `py_compile` + grep 复核。

### SQLite 加新列的顺序
**信号**：`no such column` → `JobDB.ok=False` → **upsert 静默吞**（状态丢了但不报错）。
**解法**：`CREATE INDEX ON jobs(新列)` 必须排在 `ALTER TABLE ADD COLUMN` 之后。`delete_job()` 主键是 `id` 不是 `job_id`。

### 任务存储：SQLite 主 + JSON 镜像
**信号**：**任务数 ≠ output 文件夹数**（重跑/续跑沿用原 run 却新建记录）。
**解法**：`webapp/.jobs/jobs.db` 权威 + `<jid>.json` 镜像；`JobStore` 双写任一成功即不丢，`_load_jobs()` 对账，`ok=False` 全量从 JSON 恢复；`clear()` 只清缓存。

### 多任务并发三层锁
**信号**：两个任务抢同一 run 目录。
**解法**：① `webapp/runlock.py::ExclusiveLock`（`<run>/.run.lock`，句柄级、退出自释放）+ `_run_owners`，`acquire_run`/`release_run` 必须**成对**（worker `finally` 释放），同 jid 重入、不同 jid 409；② 目录名 `run-<ts>-<jid>`；③ `webapp/.jobs/server.lock` 导入时取，第二个 server.py 退出。**新增写产出目录的后台动作必须成对 acquire/release。**

### server.py 大类外新加端点
新增端点要同时挂进 `_GET_ROUTES` / `_POST_ROUTES` / `_DELETE_ROUTES`，并确认 `_dispatch` 能匹配（regex / exact 两种形态）。

### 长任务每一步都卡住列表/详情（2026-12-03）
**信号**：任务在跑时，列表/概览/详情刷新明显卡顿，HTTP 请求排队。
**根因**：`_save_job` 几乎都在 `jobs_lock` 内调用，而整份任务 JSON 序列化 + `os.replace` 也在锁内；长任务每走一步就持全局锁做一次磁盘 I/O。
**解法**：新增 `webapp/job_mirror.py::MirrorWriter`——`_save_job` 只把快照入队（O(1)，不触盘），磁盘写由单后台线程串行做；同 jid 只留最新快照（不会倒退），`BaseException` 全兜住（含 safe-delete 的 `SystemExit`），`atexit` 收尾 flush。SQLite 仍同步写、是权威源，故不引入一致性风险。自测 `tests/webapp/selftest_job_mirror.py`（15 项）。

### SQLite 写失败用户却看不到原因（2026-12-03）
**信号**：磁盘满 / 库锁定时，界面只显示「没有任务」，无任何错误提示。
**解法**：`jobdb.py::_log_db_error(op, sql, exc)` 限流 30s 追加到 `.jobs/jobdb-error.log`；init/_exec/_query/delete_job/upsert_task 五个静默吞点都接线。原有「DB 故障降级、不向调用方抛异常」语义不变。自测 `selftest_jobdb_error_log.py`（14 项）。

### 配置保存被塞进运行期私有键 / 超大并发（2026-12-03）
**信号**：`POST /api/config` 可把 `stage_plan`、`output_dir`、超大 `llm_concurrency` 写进 config.json。
**解法**：`handlers_config.py::sanitize_config_update()` 剔除 `_` 开头键与运行期私有键（stage_plan/mode/job_id/steps…），对已知数值键钳制上下限（并发 1–32、tries 1–10、fallback 1–50…）。不做严格白名单——前端回传整份配置，新字段必须能存。自测 `selftest_config_sanitize.py`（29 项）。

### 兜底守护空转数小时（2026-12-03）
**信号**：上游持续故障时，开了兜底守护的任务反复自动重启、一直打付费网关。
**解法**：`FALLBACK_MAX_RESTARTS` 默认 100 → 5（`config.json` 仍可显式覆盖），抽 `server.py::fallback_max_restarts(cfg)` 统一解析空/0/非法值回落默认；本地 `webapp/config.json` 里的旧值 100 同步改成 5。自测 `selftest_fallback_limit.py`（12 项）。

### 别重跑 `_split_handler_mixin.py`（2026-12-03）
**信号**：有人按文件头注释「由脚本生成」去重跑 `scripts/_split_handler_mixin.py`，`handlers_jobs.py` 里生成后的修复（SystemExit 兜底、视频补跑/重出、产出目录防护）整包消失。
**根因**：那是一次性迁移脚本，AST 校验的基线是 `webapp.bak-handler-split/server.py` 旧快照（2026-11-22），不是当前代码；`main()` 会**直接覆写**两个 mixin 和 server.py。
**解法**：两个 mixin 头部已改为「生成于 2026-11-22、此后手工演进、禁止重跑」；脚本 `main()` 加令牌门槛，未设 `SHUOHAO_ALLOW_HANDLER_REGEN=1` 直接返回 2（脚本末尾 `sys.exit(main())`，退出码可被测）。要改 mixin 直接编辑源文件；server.py 新增顶层函数时同步 `from server import` 列表。自测 `selftest_safe_delete_guard.py::[5]`。

---

## 流水线与质检类

### `image.sheet` 是英文版面指令，不是路径
**信号**：质检门挂、提示词被覆盖。
**解法**：只写 `image.sheetImage`；`lighting` 是 `{state, 英文prompt}` 对象、`scale` 是中文枚举。

### 质检门只诊断修不好
**信号**：门报出来但没法自动过，用户得手动重跑。
**解法**：新增「门」必须同时给 fix-gates 修复端代码（`novel-art.mjs fix-gates` 幂等修 + `pipeline_steps._repair_art_gates()` 在出图前/对账后跑）。

### ⑦ 配方生产端四必踩
**信号**：配方字段丢失 / 镜头复用错图 / 连排判断错位 / 修复改到不该改的地方。
**解法**：白名单重建会丢字段 → 显式透传 `recipe`；`creative[i % n_cr]` 循环复用 → 按 `cuts` 截断；连排门按 **segment 内**连续同 id 判；`fix-recipes` 只碰 `cut.recipe`/`cut.frame`；**卡片正文绝不进 prompt**。索引按 `kind: recipe` 筛、无 `kind` 放行。

### ④b 九张图只落一张 = 同步超时早于网关出图（2026-11-25 起有异步兜底）
**信号**：网关侧能看到生成了一堆图，run 的 `scene-props/` 只有 S02 一张；④b 步骤 `timeout`（1350s 左右），④c 归位只有 1 张；④b(缺图) 写「无提示词条目：（无，属出图失败）」。
**根因**：网关单张 8~9 分钟，我方 `_http` 单请求 300s 先断（urllib read timeout），重试 4 次全撞同一张；④b 总预算 `max(600, N×150)` 又小于 N 张的实际耗时 → 子进程被看门狗 kill，只来得及写完当时那张。
**解法（同步优先 + 异步兜底）**：④b 现在给 `provider_gen.py` 传 `--callback-base/--callback-key/--run-id/--async-dir`；网关回 202 时抛 `AsyncSubmitted`（**不算失败、不切下一个模型**），落 `.img-async/<task_id>.json` 后继续下一张；8765 的 `POST /api/image-callback` 校验 HMAC 后原子写 `scene-props/<asset_id>.png`；`④b异步出图等待` 步骤等全部终态才放行。三处实现必须一致：`webapp/img_cb.py`（task_id/密钥/记录）、`scripts/provider_gen.py`（组包+202）、`webapp/pipeline_steps.py`（收口）。
**最容易踩的四个点**：
1. **`AsyncSubmitted` 会被 `_http` 自己的 `except Exception` 吃掉** → 被当成网络抖动重试 4 次后报「HTTP 重试耗尽」。必须在 `_http` 里 `except AsyncSubmitted: raise` 提前接管。
2. **202 回包的 `id` 不是我们的 task_id**（网关内部的 `img_xxx`）→ 用它当 task_id 回调会路由不到本 run。必须用我方 `run_id@asset_id` 覆盖。
3. **mixin 注入只复制 `_h_*`，helper 会 AttributeError** → 连接被切断（客户端只见 `RemoteDisconnected`/`Failed to fetch`）。`_inject_handler_mixins` 已从 `_h_*/_icb_*` 白名单改为**注入所有非 dunder 可调用成员**（2026-12-03 根治，见前端类「点按钮 Failed to fetch = 内部 helper 漏注入」）。helper **不能用 `@staticmethod`**（`getattr` 取出来是裸函数，挂上去 self 顶掉第一个实参）。
4. **网关没升级会 400** → 必须「摘字段同请求重试 + 本进程后续走纯同步」，否则这次改造直接把 ④b 弄挂。
**验证**：`python tests/image/selftest_img_async.py`（95 项：编解码/鉴权/幂等/1.6MB 时延/真实子进程三态/收口/真实 HTTP 往返/dest 直写/poll 兜底/⑥ direct 202+settle+收口分流）。
**关闭开关**：`SHUOHAO_IMG_ASYNC=0`（走纯同步，payload 与旧版一字不差）。

### ⑥ direct 整卡也走异步：三个只属于 direct 的坑（2026-11-25）
**信号**：`ten_view_mode=direct` 时 `ten-view.v1.png` 迟迟不出现；或出现后尺寸不是 1920×1080 被尺寸门拦；或 ⑥ 步骤明明没报错、`③十视图补跑后自检` 却报 error。
**为什么 direct 不能套用 composite 的收口**：composite 的成卡是**拼贴**出来的，晚到的格子必须重跑一次 `gen-studio` 才进拼贴；direct 是**整卡一张**，回调直接写的就是终态文件，而且 `studio_direct.py` **恒重出整卡**（没有「已有就 skip」语义）—— 重跑等于白烧 1~3 次请求，还会和回调抢写同一个 `dest`。
**三个坑**：
1. **202 后不能转下一个子模式**（图生图 202 → 再跑纯文本）。`run_direct` 必须 `except AsyncSubmitted` 提前接管，记记录 + 写 meta + 返回**退出码 3**；`character-refs.mjs` 见 3 只上报不报错、不回退 composite。
2. **换桶必须换 asset_id**（`<角色>-img2img1/2/3`）。契约规定「同 `task_id` + 参数不同 → 409」，而换桶靠的就是 prompt 前缀空白差异 —— 整轮共用一个 task_id 会让第 2、3 桶全废，1900 宽度救回机制直接失效。
3. **回调落盘后必须补后处理**：回调只写 png，同步成功路径还做了「重采样 1920×1080 / 写 `ten-view-studio.v1.png` / 写 `ten-view-direct.json` / 派生 `ten-view-face|full`」。少这一步 → 尺寸门报错、关键帧参考图回落。用 `studio_direct.py --settle`（只后处理，不生成；返回 1=回调没到、2=图不可用）。
**还有一个假告警**：退出码 3 会被 `run(strict=False)` 记成 `warn` → ⑥ 里要按 stdout 的「已提交异步生成」标记纠回 `ok`，否则补跑硬门会误报 error。

### 真机联调抓到的三个坑：记录漏写 / failover 吞 202 / 直连上游误带字段（2026-11-25）
**信号**：网关任务 `succeeded` 且回调已到，但 run 里 `frames/E##/f##.png` 没有；`.img-async/<task_id>.json` 里 `source="callback-unregistered"`、`kind`/`dest` 为空；或者⑧一步连打 4 次请求、脚本卡住 170s 才超时。

1. **⑧ 的 `gen_with_fallback` 会吞掉 `AsyncSubmitted`**。它是 `except Exception` 的 failover 链，`AsyncSubmitted` 是 Exception 子类 → 被当「这个 provider 挂了」，标 dead 后切下一个；4 个 provider 各发一次同 task 请求，网关回调 4 次，`dead` 集合还被污染（后续帧全降级）。**修法**：在 `except Exception` 前加 `except AsyncSubmitted: raise`。④b 的 `_gen_with_fallback` 本来就有这道前置，⑧ 漏了。
2. **catch 到 202 必须立刻 `_async_record_submitted(a)`**。回调端靠记录里的 `dest` 决定写哪：没记录就退化成 `scene-props/<asset_id>.png`（真机实测关键帧图落在场景目录）。⑥ `studio_tenview` 的锚图/分格、⑧ `run_one` 三处都补上；⑥ direct 早有 `_record_async`。
3. **`_ASYNC_ASSET` 不能用进程级 dict**。⑥⑧ 都用 `ThreadPoolExecutor`：A 格 `async_asset()` 后被 B 格覆盖，A 收到 202 时记录写成 B 的 dest，回调就会把 A 的图落到 B 文件上。改为 `provider_gen._ThreadLocalAsset`（dict 接口，登记→发请求→收 202→写记录全在同一 worker 线程）。
4. **直连上游绝不搭载异步字段**。原判断只有 `"/images" in url`，直连 `apihub.agnes-ai.com` / `api.openai.com` / ark 也中招：上游忽略 `task_id/sync_callback_url`、永远不会回调 → 白写 submitted、收口空等满预算。改为 `async_allowed_for_url(url)`：只认 `config/models.json` 里 media-gateway 的 api_base + 本机回环端口；failover 切到直连 provider 时自然退回纯同步。⑧ 经 provider 统一走 `_http`、⑥ composite `call_api`、⑥ direct `_post_raw`、④b `_http` 四处共用。

**验证**：`python tests/image/selftest_img_async.py`（95 项，新增 K 并发不串格、L 直连上游组包、换桶 3 桶独立 id）。真机：8798 回 202 → 1.1s 落 submitted；回调 13.7s 到达 → 记录 `source=provider_gen` + dest 正确 → 1.8MB PNG 落 `scene-props/S01.png`；⑧ 修后 7.3s 返回、**只打 1 个 provider**，回调把 1.2MB 写进 `frames/E01-03-c1.png`。关闭开关仍是 `SHUOHAO_IMG_ASYNC=0`。

### 网关把请求静默改路由 = 200 但不是你点的模型（2026-11-24）
**信号**：`outline-gen-fail-attempt*.txt` 三次**字节数完全相同**、内容停在 JSON 中间；或返回的是「小说续写」而不是大纲。调用日志里 agnes 超时 → unorouter 429 → pollinations 200。
**根因**：8797 在指定模型失败后 fallback 到别的上游，仍回 200；我方只看 HTTP 状态就信任内容。响应头 `X-Enhanced-Route-Changed: true` 是唯一线索。
**解法**：`llm.py` 的 `_warn_reroute()` 在检测到该头时打一行 `请求的 X 被网关改路由 -> Y（原因 Z）`；重试请求带 `X-EG-NoCache: 1` 绕过网关缓存（否则 3 次重试拿的是字节级相同的同一份缓存响应，看起来像「模型稳定地给错」）。**内容完整性校验不能只靠形态门**——形态门只报「缺 episodes」，看不出是截断。

### 新增「可选挂载门」默认必须关
**解法**：抽可导出纯函数，优先级 `显式 --no-X > --X/--fix > env > 默认关`；`--fix` 必须打开；生成链**显式传参**不吃 CLI 默认值。**门数断言用相对差值**，别硬编码门数。

### 多 key 池失败账本
`scripts/keypool_ledger.py`（两份 KeyPool 共用纯标准库实现）：只存 `sha256(key)[:16]`；401/403→3600s、429→retry_after/1800s、5xx 连败2→30s、网络/未知连败3→60s，成功即 pop；全池冷却兜底取最早到期、**绝不返回空串**（空 key 会让整段跳过）。
**只记直连、经网关不记**：`_http`（provider_gen.py 上游唯一出口）从 Authorization 头反推 key；免 key 网关占位 `local`/`__keyless__`/`__local_gateway__` 不带真 key → 天然不记，零调用点改动。

---

## 前端类

### 后台标签页 5~6 路轮询打后端（2026-12-03）
**信号**：浏览器切到别的标签页后，后端仍在被列表/概览/详情/日志/向导/画廊高频请求。
**解法**：`core.js::pollingAllowed()` 统一判断 `document.hidden`，六处轮询回调开头都加守卫；日志轮询在后台时**保留调度链**（`scheduleLogPoll(delay)` 重排但不 fetch），否则会永久停更。`gallery.js::_pollRegenDone` 另加 `btn.isConnected` 检查——重出按钮脱离 DOM（关弹窗/画廊重绘）即清 interval，旧版只有 1800 次（30 分钟）兜底。切回前台后下一轮自动恢复，无需手动刷新。自测 `tests/webapp/selftest_polling_guard.mjs`（23 项）。

### 详情弹窗刷新须自持定时器
**信号**：切页后弹窗停止刷新。
**解法**：弹窗是全局浮层，不能挂 `core.js::jobsTimer`（切页即停），用 `_detailTimer`（`jobs.js::start/stopDetailPolling`，2s fetch → refreshDetail）。
`checkAppBuild()` busy **绝不能含「有任务在跑 / currentJobId 残留」这类长期态**（→永久 busy，新版推不下去）。vm 测顶层 `let` 需注入 `window.__bridge`。

### 构建号两处同改
`webapp/static/core.js::APP_BUILD` 与 `webapp/static/app-build.json::build` 必须一致。只改 json → 旧页面不重载。测试**禁止硬编码构建号**（用 `__NEWER_BUILD__` 哨兵）。

### 本机 Electron
须同时 `app.setPath('sessionData')` + `--disk-cache-dir` + `--user-data-dir`（只重定向 userData 不够）；`target=_blank` 须显式开子窗口（`setWindowOpenHandler` 返回 `deny` 什么都不做，`main.js` 用 `routeWindowOpen/openAuxWindow` 修好）。

### 画廊「加载失败: Failed to fetch」= 后端 handler 漏解包 ctx（2026-11-17）
**信号**：点角色/场景/关键帧画廊，前端报 `加载失败: Failed to fetch`；`curl /api/job/<jid>/characters` 返回 `HTTP:000` / `exit 52`（连接被直接切断），而其它画廊 200。
**根因**：路由表里 `('regex', ..., '_h_get_job_characters')` 会把 `m` 经 `ctx.m` 传给 handler，但该方法漏写
`path, qs, data, body, content_type, m = ctx.path, ctx.qs, ctx.data, ctx.body, ctx.content_type, ctx.m`
就直接用 `m.group(1)` → `NameError` → handler 抛异常、连接断开 → 前端只看到 `Failed to fetch`（不是 500、不是 JSON error，**没有 traceback**）。对照 `_h_get_job_keyframes/scenes/props` 都有这行，唯独 characters 漏了。
**解法**：补上解包行。`py_compile` 抓不到这类错（变量名合法），用 `tests/webapp/selftest_gallery_handlers.py` 做 AST 静态锁（所有 `_h_get_job_*` 用 `m` 前必须绑定）；别的 handler 照抄同一行。
**生效**：后端 `.py` 改动需**重启 8765**（`webapp/start-webapp.bat`），重启不影响已完成资产。

### 点按钮（只补缺失视频）Failed to fetch = 内部 helper 漏注入 Handler（2026-12-03）
**信号**：详情弹窗点「➕ 只补缺失视频」→ `补跑失败: Failed to fetch`；`curl -X POST -d {} --noproxy '*' http://127.0.0.1:8765/api/job/<真实jid>/regen-missing-videos` 返回 `curl: (52) Empty reply from server`（HTTP 000，0.03s 断开）；但**用不存在的 jid 测同一路由会正常返回 404 JSON**（因为 handler 在 `if not job` 提前返回，没走到 helper）。
**根因**：`server.py::_inject_handler_mixins` 旧版只把 mixin 的 `_h_*`/`_icb_*`/少数特殊方法注入 `Handler`。新 handler `_h_post_regen_missing_videos` 内部调 `self._spawn_video_seg_job(...)`——这是下划线开头但**非 `_h_`/`_icb_`** 的内部 helper，不在白名单 → Handler 实例上没这方法 → `AttributeError` → `do_POST` 无兜底 → 连接被切断。**独立进程直接调 mixin 实例永远正常（方法在），只有走真实 `Handler` 分发才漏**，极难复现。
**排查序（同类 Failed to fetch 通用）**：① `curl --noproxy '*'` 确认服务在听（别用默认 curl，走系统代理会误判）；② 不存在 jid 测路由 → 正常说明路由/方法名对；③ 真实 jid 测 → Empty reply 说明 handler 执行中抛异常；④ 对照 `self.<helper>` 调用与 `_inject_handler_mixins` 注入白名单；⑤ 用 `dir(Jobs_Mixin)` 逐个核对调用点。
**解法（根治）**：注入循环改为**所有非 dunder 可调用成员全注入**（`if n.startswith('__') and n.endswith('__'): continue`），不再维护白名单；helper 依旧不能用 `@staticmethod`。另在 `_dispatch` 加 `try/except BaseException` 兜底：任何 handler 异常都写 `webapp/.jobs/_handler_error.log` 并返回 500 JSON，杜绝「连接被切断、服务端无 traceback」。
**验证**：`python tests/webapp/selftest_gallery_handlers.py`（AST 锁注入循环用 dunder 排除 + 动态核对 4 个视频方法）；`tests/video/selftest_video_regen.py` 24 项。诊断遗留的假任务镜像（`webapp/.jobs/*.json` 里 title 含「诊断/只补缺失视频（87 段）」且 status=running）必须连 JSON 带 SQLite 一起删，否则重启后被当真任务加载。
**生效**：后端 `.py` 改动需**重启 8765**；前端构建号已 bump 自动重载。

### 画廊「重出」点了没反应、网关无记录 = 前端取不到 jid（2026-11-18）
**信号**：角色画廊能打开、重出按钮也在，但点「重出」毫无反应；网关监控无调用记录，`/api/jobs` 里也没有「单项重出」job —— 说明 **POST 根本没发出**。
**根因**：`regenAsset` 原先从 `kfGallery/sceneGallery/propGallery` 的 `dataset.jid` + 全局 `currentJobId` 取任务 id，**唯独漏了 `charGallery`**；而 `currentJobId` 只在「提交新任务」时赋值，`showJobDetail` 打开旧/别的任务详情时**不更新**它。于是打开旧任务详情 → 角色画廊 → 重出时 jid 全空 → 前端 `toast` 后直接 `return`，不发请求。
**解法**：根治——`_regenButton` 渲染时把 `box.dataset.jid` 写进按钮 `data-jid`，`regenAsset` 优先读 `btn.dataset.jid`；`charGallery` 补进兜底链和 `refreshGalleries`（否则重出完成不刷新角色画廊）。**不要让重出依赖全局 currentJobId 或兄弟画廊节点**——按钮自带 jid 才是唯一可靠来源。前端改动 bump 构建号两处即重载，无需重启后端。
**自测**：`node tests/webapp/selftest_gallery_regen.mjs`（15 项，vm 实调按钮渲染 + 无 currentJobId 场景下的 POST）。

### 步进节点一直显示 ✗，明明已经重跑成功 = 历史失败记录污染节点汇总（2026-11-24）
**信号**：①大纲 有一次「沿用」形态不合格失败（任务记录只剩 1 步 `①大纲(沿用) fail`），之后「重跑本步」/「按新参数重生成」都成功、弹窗步骤列表全是绿勾，**顶部 12 节点里的「① 大纲」仍是红 ✕**；任务列表里那条旧记录也照样显示 `最新: ①大纲(沿用) ✗ 共 1 步`。
**根因**：节点圆点按「同一 run 目录下**所有**任务合并的步骤」汇总（向导每次单步重跑都新建一条任务记录，旧记录不删），而 `_wizStatusOf` 的判据是「任一 fail/error/timeout 即 fail」——历次执行被压平成一个集合，**没有时间先后**。于是任何一次历史失败都会把节点永久钉在 ✗ 上，后续成功无法覆盖。
**解法**：合并时给每步打 `_jid`/`_at`（来源任务 + 开始时间），`_wizStatusOf` 先按来源任务分组，**从新到旧找第一条「真跑过」的记录说了算**（`skip` 与只剩 `cancelled` 的分组不算跑过，继续往更早回看）。抽 `_fetchRunSteps()` 供 6 卡 `_wizRefreshDots` 与 12 节点 `_wizRefreshStepDots` 共用，`_wizGroupStatus` 保留原「单任务内」判定。
**别踩**：任务卡片上的「最新: … ✗」是**那条旧记录自己的**真实结果（该任务确实失败了），修节点不等于修卡片；不要把卡片也改成合并视角，否则「哪条记录失败了」就再也看不出来。
**验证**：`node --check static/wizard.js` + 用线上 `/api/jobs?with_steps=1` 数据跑一遍 `_wizStatusOf`（① 大纲 旧口径 `fail` → 新口径 `done`）；纯前端改动，bump `APP_BUILD` 与 `app-build.json` 两处即可，无需重启 8765。

### 视频「重新生成」把已出片的段全量重跑 = 用「只补缺失」按钮（2026-12-03）
**信号**：视频生成到一半点「停止本阶段」，关掉详情再打开点「重新生成」，已出片的段全部重跑一遍，白烧时间/配额。
**根因**：`generate_videos_for_board` 原先只有 `only_eps`（按集），没有「按段跳过已存在 mp4」的口径；全量入口不看 `frames/<seg>.mp4` 是否存在，manifest 里所有段照跑。
**解法**：新增「➕ 只补缺失视频」按钮 + `POST /api/job/<jid>/regen-missing-videos`；判据是纯函数 `board.plan_missing_video_segs`（mp4 不存在或 0 字节算缺失），只把缺失段传给 `generate_videos_for_board(only_segs=[...])`，已出片段一律不碰。段 id 来自 `board.list_board_seg_ids`；受影响集由 `board.seg_ids_to_eps` 提取，重拼时传 `keep_other_manifest=True` 保住其它集清单。**别把 `only_segs` 的内联判定写进 handler**——抽纯函数才有 `tests/video/selftest_video_regen.py`（24 项）可直测。
**单段重出**：`GET /api/job/<jid>/videos`（视频画廊数据源）+ `POST /api/job/<jid>/regen-video-seg {seg}`，段 id 必须在 board 内；只重出该段、不重切分镜、只重拼该集。
**画廊撑变形**：内容网格统一挂 `.rp-gallery-scroll`（`max-height:360px; overflow-y:auto`），标题行在外不滚；新增画廊务必复用这个 class，别再造无高度限制的 `grid`。
**生效**：后端 `.py` 改动需**重启 8765**；前端 bump 构建号两处（`core.js::APP_BUILD` + `app-build.json::build`）即重载。

---

## 数据与提交类

### 正则清洗误杀合法词
`sleeve/collar/knee/leg/frame` 在连字符版型 / `fills the frame` 里是衣物构件不是身体；`hair` 作发饰合法 → 用负向 lookahead。抽物件别 `s[:m.end()]` 叠 `mods`，虚词进 `_CUT_WORD` + `_DANGLING` 清尾，`_fabric_base` 别在连字符处 `re.split`。

### f-string 抽常量会把 `{{ }}` 变单花括号
抽出来的常量喂给模型就是脏 schema → 抽完检查有无 `{{ }}`。

### `.gitignore` 行尾 `#` 不是注释
`output/  #注释` 整行当模式 → 没忽略，差点泄密。**`#` 只行首算**。推送前 `git add -A -n` + 密钥扫描。

### 脱敏是提交硬门槛
提交信息 / diff / 文档 / 工作日志只写**环境变量名与占位符**，不写任何 key/token 值；网关侧凭据只写「由网关本地凭据文件兜底注入」，不写具体文件路径与本机绝对路径；引用网关日志只留 `engine=`、字节数、HTTP 状态，不贴含 key 的请求头。提交前 `git add -A -n` + 密钥扫描 + `git diff --check`，push 前再扫一次。

### 回归「是不是本轮引入的」
用 HEAD 干净快照对照：`git archive HEAD | tar -x -C <快照>` → 复制测试桩 + 真实 run 的 **json**（不复制图片）→ 同批桩各跑一遍比 rc。

### 多主题改动要 op 级切分提交
一批改动横跨 6 个主题，且 `server.py`/`pipeline.py`/`board.py`/`core.js`/`jobs.js` 内部按主题交织 → 整文件提交会混主题、无法按功能回滚。

做法：解析 `git diff -U0 HEAD` 得到 base 坐标下的变更单元（op），**第 N 组内容 = base + (组1..N 全部 op 的并集)** → 每个 commit 天然可运行，组间 diff 只呈现本组独有的 op。工具 `output/_tests/_split_commits.py` + `_commit_groups*.json`（output/ 已 gitignore，不入库）。

**op 坐标三坑**：
1. `git diff -U0` 的**纯插入** hunk（`@@ -N,0 +M,K @@`）插入点是 base 的 0-based 索引 **N**，不是 N-1（替换 hunk 才是 N-1）。算错 off-by-one，重建结果整体错位。
2. diff 正文里以 `---`/`+++` 开头的**内容行不是文件头**（只有 hunk 之前才是）→ 遇着就 break 会漏解析后半段。
3. Windows 上 subprocess 的 `text=True` 会把 `\n` 翻成 `\r\n`，污染写进 git 的内容 → 统一用二进制模式，比对前再做 CRLF 归一。
4. **未选中的替换型 op 必须保留原行**（`build_content` 里 `else: out.extend(op["old"])`）：只 `out.extend(op["new"])` 不写 else，会把未分组的替换行整行丢掉 → 部分重建丢函数声明，`node --check` 报 `Illegal return statement`。症状只在**第二组以后**的提交冒出来，全量 selftest（selected=all）却全绿——务必对每组单独跑语法校验。

**动手前先算目标树**：`git add -A && git write-tree` 得到目标树，验证「当前 HEAD → 目标树」的差异**正好等于剩余组的文件清单**，再动手重放。收尾再比一次「新 HEAD 的树 == 目标树」，确认内容零丢失。

### `git reset --soft` 会保留旧索引
切分/回退场景要用 **`git reset --mixed`**（索引拉回 base、工作区不动）。`--soft` 只动 HEAD、索引留在原处 → `git diff --name-only HEAD` 的基线错乱，重建坐标全偏。

配套教训：**子进程必须检查返回码**。`update-index` 静默失败被吞，表现为 commit 报「no changes added to commit」，很容易误判成并发冲突。给切分脚本加两道闸：`update-index` 返回码 + 提交前 `git diff --cached --stat` 必须非空。

### push 报 `CONNECT tunnel failed, response 502`
**信号**：`git push` 报 `unable to access 'https://github.com/...': CONNECT tunnel failed, response 502`；重试仍 502；`curl -x $https_proxy https://api.github.com` 却 200。

**别急着改 remote**：先分清是「代理整体不通」还是「GitHub 主站单点不可达」。用 `curl -x $https_proxy --resolve github.com:443:<边缘IP> https://github.com/` 逐个试 `140.82.112.3 / 140.82.113.3 / 20.27.17.113 / 20.200.245.245`——本次实测**全部 200**，而同一时刻 `github.com` 默认解析出的 IP 超时 → 属上游瞬时抖动/单点解析异常。

**已验证的可靠解法：让 git 绕过代理侧的 DNS 解析**（git ≥ 2.42 支持 `http.curloptResolve`，本机 2.55 可用）。它固定目标 IP 但**保留 SNI/证书校验**，不需改 hosts、不需关 TLS 校验：
```
git -c http.version=HTTP/1.1 -c "http.curloptResolve=github.com:443:140.82.112.3" push origin main
```
实测：连续 5 次裸 `git push` 全部 502，换上该参数**一次成功**（`f537d95..ada84f7  main -> main`）。多 IP 兜底写法：
```
for ip in 140.82.112.3 140.82.113.3 140.82.116.3 20.27.17.113 20.200.245.245 20.248.137.48; do
  git -c http.version=HTTP/1.1 -c "http.curloptResolve=github.com:443:$ip" push origin main && break
done
```
注意：`http.curloptResolve` 只对**本次命令**生效（`-c` 不落盘），不要写进仓库 `.git/config`——边缘 IP 会变。

**GitHub 分主机可达性不一样**（本机实测）：`api.github.com` / `codeload.github.com` / `objects.githubusercontent.com` 稳定可达；`github.com`（git 协议唯一入口）可能超时；`raw.githubusercontent.com` 快速失败。所以 `ls-remote` 失败 ≠ push 失败。

**独立核验用 API 不靠 git 协议**：从 GCM 取凭据（`git credential fill`，**token 只进 shell 变量、不落盘不回显**），调 `api.github.com/repos/<owner>/<repo>/commits/main` 比对 SHA：
```
TOK=$(printf 'protocol=https\nhost=github.com\n\n' | git credential fill | sed -n 's/^password=//p')
curl -s -x "$https_proxy" -H "Authorization: Bearer $TOK" https://api.github.com/repos/<owner>/<repo>/commits/main
```
push 成功的**权威凭据是远端 ref 更新行**（`2e4546f..f537d95  main -> main`），不是 push 后的 `ls-remote`——后者同样可能被网络抖动误伤。

**2026-11-29 更正：`curloptResolve` 不是万能解**。它只改**客户端 DNS 缓存**，改不了代理的 CONNECT 目标
（代理自己解析 github.com）。若代理侧命中坏 IP，`git -c http.curloptResolve=... push` 仍报
`CONNECT tunnel failed, 502`，或隧道建好后报 `schannel: server closed abruptly (missing close_notify)`。
Git 在本机**只编译 schannel 后端**，`http.sslBackend=openssl` 不支持，别往这边试。

解法：临时本地 CONNECT 转发器（脚本 `output/_tests/_proxy_relay.py`，不入库）：监听本地端口，
把 `CONNECT github.com:443` 改写成可用 IP 后转给上游 `HTTPS_PROXY`，TLS/SNI 仍由 git 按 github.com 完成。
**上游端口每次会话都会变**（实测 59487 → 53615），脚本已从 `HTTPS_PROXY` 环境变量动态读取，
不要写死；若报 `Proxy CONNECT aborted` 先看转发器 stderr 里的 `ConnectionRefusedError` 是不是上游端口过期。
```
python output/_tests/_proxy_relay.py 140.82.113.3:443   # 后台起，用完停
git -c http.proxy=http://127.0.0.1:59488 push origin main
```
可用出口 IP 探测（逐个试，取返回 200 的）：
```
curl -sS -o /dev/null -w '%{http_code}' --connect-to github.com:443:<IP>:443 https://github.com
```
2026-11-29 实测 `140.82.113.3` / `.113.4` / `.114.3` / `.114.4` 返回 200；
`20.205.243.166` / `140.82.112.x` / `192.30.255.x` 不通。**不改 hosts、不写 Git config、关 TLS 校验更不行。**

---

## 站位（staging）类

### 站位报告打开是一张空表 / ⑥站位一点击就完成
**信号**：点 ⑥站位单跑，瞬间完成；`staging.json` 里 `places` 全 `null`，站位报告里没有人可拖；网关监控无调用。
**根因**：⑥站位本来就是**确定性步骤**——`novel-staging.mjs seed` 只从剧本搬骨架（哪场、谁出场），不调模型、不花额度，所以快且网关无记录。旧版 seed 只留空 `places`，没人拖放就一直是空表，只靠 `defaultBlockingFromCast()` 在分镜阶段现编一句走位词兜底，报告里没有可拖的默认位。
**修复**：seed 之后串 `autofill <staging.json> --art <art.json>`——用 art.json 的 `anchors` 当物品（readFrom=prompt）给每人排一版确定性默认站位（方位/along 拉开/站姿/朝向），**只填空位、不覆盖手动摆位**，产物过 8 道质量门。新任务自动带默认位；旧 run 点 ▶ 单跑 ⑥站位一次即可补上（`_staging_has_manual_placements` 对空骨架返回 False，会重新 seed+autofill）。`force_restage` 可强制重建。

**衍生坑：占位认图不算数 / 多场复用摆位全挂（2026-11-26）**：美术填充失败时流水线塞的 `Anchor 1/2/3` 是**占位物品**、不是真认图结果。若地点只有占位物品或压根没认图，`autofill` 会用 art 锚点重建 items（`readFrom=prompt`）并排默认位；已有真实 items 则原样保留，不误伤手工认图。同一地点被多场复用时，占位只在第一场重建，其它场次的 `places[].item` 仍指旧名 → `place-valid` 门全挂；修复端按 `sceneId` 记「旧名→新名」remap 逐场把摆位引用改过去（按 sceneId 存，不串行复用）。信号：站位门报「落在认图里没有的东西旁」一批，而图上明明有那件东西。
**生效**：skill `.mjs` 子进程现读、下次新跑生效；流水线改动 `pipeline_steps.py` 需重启 8765。自测 `node skills/novel-staging/scripts/selftest.mjs`（121 项，含 autofill 15 项）。

### 站位面板从总报告消失 / 手工重出报告漏面板（2026-12-01）
**信号**：总报告 `report.html` 里「站位」面板不见了（其它面板正常），但 `<run>/staging/staging.json`、`staging-report.html`、`orientation-report.html` 全在；报告 mtime 是手工重出的时间。
**根因**：**不是合成器 bug，也不是站位渲染失败**——是这份报告被「漏传 `--staging`」的命令重出覆盖了。`report.mjs` 在显式列 flag 的模式下**只按给出的参数出面板**：只传 `--outline/--cast/--art/--script` 就只有 4 段 + 分镜，站位不会从 `--from` 自动发现（除非给了 `--from <run目录>`）。生产链路 `board.py` 是正确的、一直传 `--staging`；坑只发生在手工重出。
**排查序**：① `PANES` 里有没有站位（有）→ ② `board.py` 有没有传 `--staging`（有）→ ③ 手动 `novel-staging.mjs render staging.json --html` 是否成功（成功）→ ④ 显式传 `--staging` 重合成面板是否回来（回来）。四步走完即可确认是重出参数问题，不要去改渲染代码。
**修复**：用**完整参数**重出报告（每个面板一段 flag），命令见 `USAGE.md` Step 8「手工重出汇总报告」。要点：
- 必备：`--outline/--cast/--art/--script/--staging/--storyboard/--qc/--warnings`，有 `frames/episodes.json` 再加 `--video`；
- 不设 `SHUOHAO_SKILLS_DIR` 会报 `MODULE_NOT_FOUND`；
- 方位入口自动探测 `staging/orientation-report.html`，无需额外参数。
**预防**：手工重出一律复制 `USAGE.md` 的完整命令改 `$RUN`，不要凭记忆拼参数；宁可多传几个 flag（缺的产物合成器会自己跳过）。

---

## 十视图 / 参考图类

### 十视图 ≠ 定妆照
关键帧默认用 `front-full` / `face-front`；`pick_char_ref` **从不读 `ten-view.v1.png`**。十视图历史上只被 ⑩ 漂移检测当比对基准。

### 拼贴大图不能整张当 IP-Adapter 参考图
会锁不住脸、还会把多格内容糊进生成结果 → 必须裁出单人图。

### 派生参考图必须按路线分流（direct 的坑）
**信号**：direct 路线（整卡一次生成）的十视图，裁出来的 `ten-view-face.v1.png` **底部带了一整条织物微距特写**——正是十视图 ZONE B 的内容。IP-Adapter 会把织物当成画面内容。
**根因**：两条路线版式来源不同。
| 路线 | 版式 | 人物区实际高度 | 固定裁切框 (0,0,480,918) |
|---|---|---|---|
| composite（代码拼贴） | PIL 精确拼接 | 严格 0~918 | ✅ 可靠 |
| direct（整卡一次生成） | **模型自己画** | 实测只占 ~40% | ❌ 必带织物微距 |

**解法**：`tenview_refs.py` 先判版式——composite 是 PIL 拼接，格间有 **1~2px 浅色硬缝**；direct 是模型画的，格线是绘画式软过渡、**没有窄缝**。量化（列均值灰阶）：x=480 处 composite 峰值比缝外基线高 ~34，direct 只高 ~0.3。
→ 判据：x=480/768/1344 三处分栏线，**≥2 处**「窄亮缝」（峰值比基线高 ≥12 灰阶）判为代码拼贴。
→ 行为：composite 用 `parts-studio/left.png`/`mid1.png` **原图**（无裁切损耗）；direct **一律不裁切**、只登记整卡，并清理早先按固定框裁出来的脏派生图。下游 `pick_char_ref` 缺失时自动回落 classic。

**自动检测人物区/微距区分界行不通**：逐行纹理度无跃升点（人物本身有纹理）；相邻行差分峰值抓到的是微距格**内部**的强对比边（y=736~917，各角色不同），不是真正的分界。

### ⑥ direct 纯文本 prompt 超 10000 字符 → HTTP 400（2026-11-17）
**信号**：步骤「⑥ten-view」的 txtonly 子模式报 `HTTP 400`，body `{"error":{"message":"prompt exceeds 10000 characters"...}}`；图生图子模式同轮可能撞 429 限流。最终回退 composite 保底，任务不算失败，但白烧 2 次尝试 + 产生告警。
**根因**：`studio_direct.py::build_prompt` 拼出的纯文本整卡 prompt 无长度护栏。实测复杂角色 10432 字符（超 Agnes `/v1/images/generations` 的 10000 硬上限）。超长主因是 **CONSISTENCY 段把脸/发/服装/配饰复述了第二遍**——这些在纯文本版已由 `<<<CHARACTER SOURCE>>>` 完整写全（该段是纯文本替代参考图的唯一描述源）。
**解法**：
- `build_prompt` 加字符预算（默认 9600，留 400 余量；`STUDIO_TENVIEW_PROMPT_BUDGET` 可覆盖）。仅 `txtonly` 超预算时把 CONSISTENCY 的 `ident`/`cloth`/`acc_suffix` 三个**动态插槽**改成「见 CHARACTER SOURCE」的引用句；骨架常量一字不动，身份/服装/配饰锚不丢（只是不再复述第二遍）。实测 10432 → 9031。
- **图生图永不压缩**：它没有 CHARACTER SOURCE，这三段是唯一描述源，压了就丢身份。
- 未超预算的两模式逐字不变（零扰动）；护栏保证压缩句反比原句长时不采用。
- 回归：`python scripts/test_prompt_budget.py`（24 项）+ `test_resolved_consistency.py`（42 项）。
**通用教训**：给引擎硬上限留余量（10000 的限压到 9600），压缩只去「重复信息」不动「唯一信息源」——先分清哪段是另一段的复述。

---

## 环境路径类

### 产出目录参数越界（2026-12-03）
**信号**：前端/任务记录里的 `output_dir` 是绝对路径时，旧代码直接 `.resolve()` 就拿来建目录写文件；相对路径口径也不统一（有的按 CWD 拼 → 多拼一层 `webapp/`）。
**解法**：统一 `server.py::resolve_output_dir(raw, must_exist=False)`：相对路径按 `PROJECT_ROOT` 拼；绝对路径也必须用路径语义 `_is_within` 落在项目内；拒绝项目根本身（任务必须落在 `output/` 之类子目录）；`must_exist=True` 时额外校验目录存在。四个入口已接线：`_handle_regen_episode`、`_h_post_regen_asset`、`_h_post_run`、`_spawn_video_seg_job`（后者返回 `(False, err, 400)`）。`_h_post_run` 的校验放在加 `-<jid>` 后缀之前，防误覆盖逻辑不变。自测 `tests/webapp/selftest_output_dir_guard.py`（23 项：纯函数 + 四入口 AST 接线 + 旧裸 resolve 口径已移除）。

### 关键帧「重出」点了任务成功但图片不换、网关监控无调用 = 网关响应缓存命中（2026-11-18）
**信号**：点关键帧「重出」，任务历史里显示 `重出关键帧 E06-03:1 status=ok`、stdout 有 `✓ ... 2s 939327 bytes`，但**网关监控无调用记录、图片像素不变**；进一步发现两个不同镜头的图 md5 完全相同（如 E06-03-c1 与 E06-07-c1 都是 `4c06dbb0...`），耗时恒 2-3 秒、字节数恒定。
**根因**：三层叠加——①上游分镜里多个镜头的 `frame/shot/camera/characters` 逐字段相同（E06 有 9 组重复 prompt），②`build_prompt` 不含镜头区分信息 → 产出一字不差的 prompt，③本地图片网关（8798 enhanced-gateway）对 openai 请求按 `sha256(model+prompt+temperature+top_p+n+size+...)` 做响应缓存（`core/cache.py::make_key`），命中即 short-circuit 直接返回旧图、不转发上游。`agnes_keyframes.py --force` 原先只跳过「本地文件已存在」检查，**没有绕开网关缓存** → 重出永远命中同一条缓存。注意这与 157 行「前端取不到 jid」是**不同的坑**：那个是 POST 根本没发，这个是 POST 发了、任务也成功了，但网关层短路。
**解法**：抓「temperature 进缓存 key、但网关组装上游 fwd 时不透传 temperature」（`image-gateway.py` fwd 只带 prompt/n/size/seed/img2img）这个差值——给重出请求加变化的 temperature 即可强制 miss，且不改 agnes 实际收到的出图语义。`agnes_keyframes.py --force` 时设环境量 `SHUOHAO_IMG_CACHE_SALT`（时间戳+uuid），`provider_gen.py::MediaGatewayImageProvider` 读它映射成 (0,1) 的 temperature 注入 payload；不设时零副作用（正常出图继续吃缓存省额度）。只改本项目两文件、子进程现读即生效，不碰网关、不重启。自测 `tests/image/selftest_keyframe_regen_cache.py`。**遗留**：正常出图撞 prompt 的 9 组镜头仍会同图（数据层问题，需重跑⑦分镜或上游去重），本次只保证「重出」可靠换图。

### 「安装目录下有用户项目目录」更新警告
**信号**：WorkBuddy 升级时提示安装目录下有用户项目目录。
**解法**：**误报**。数据在用户目录的 `.workbuddy`（经 junction 重定向到非系统盘），卸载不丢。

### 自定义模型配置
`~/.workbuddy/models.json`（用户级，可用 junction 重定向到数据盘）：**纯数组** schema `[{id,name,vendor,apiKey,url,...}]`；写成对象 `{"models":[...]}` 会在应用重载时被重置为 `[]`（模型不出现）。项目级 `<workspace>/.workbuddy/models.json` 同格式、优先级更高。

### ⑨ 换视频模型却没换提示词 / 首帧图片被静默吞（2026-11-25）

**信号**：把 `video_profile` 切到 `minimax_h3` 或 fal `seedance` 后，画面仍然像 Agnes 出的；日志里「首帧已用 N 段」，但成片构图完全没被关键帧锁住。

**两个独立根因**：
1. ⑨ 曾对**所有**引擎都发 `agnesPrompt`，`h3Prompt`（`<Picture k>` 对齐指令）和 `seedance.md`（`【镜头N】` 字段表）只进报告和导出包，从不下单 → 换模型不换协议，各家特有语法全废。
2. CLI 无条件对每个 provider 调 `set_ref_image()`，注释声称「不支持时自动回落」，但回落只在 `_generate_with_key` **抛异常**时触发；`minimax_h3` / fal `seedance` / `comfyui_local` 的适配器压根不读 `self.ref_image`，不报错 → 静默吞，报告还统计「首帧已用」。

**解法**：
- `VideoProvider.supports_ref_image` 能力声明 + `set_ref_image()` 对不支持的引擎**明确打 `[warn]` 并返回 False**；`board.py` 另有「⑨首帧参考图(不可用)」汇总步骤，报告顶部告警面板可见。
- `board.py::_video_prompt_kind(_video_profile_family(vid_profile))` 按 provider 族选提示词源：agnes/gateway 用 agnesPrompt（零扰动）、H3 用 h3Prompt、seedance/volc 用 seedance.md。
- H3 字段**不臆造**：各家聚合网关契约互不兼容，`minimax_h3` 默认 `supports_ref_image=false`；确认了自家端点字段后在 `config/models.json` 的 `profile.video` 写 `"ref_field": "<实际字段>"` 启用。单图首帧参考已全链路打通（`--ref-images` CLI + ⑨ 按段内 cut 顺序传关键帧）；H3 多图对齐（同段多张首帧）`provider_gen.py:1367` 注明「暂未落地」，`ref_mode: "multi"` 分支在 CLI 层尚未接通。

**验证**：`python tests/video/selftest_video_protocol_family.py`（41 项：能力声明 / 族映射 / 告警分支 / Agnes 零扰动）；既有 95 项异步自测与 4 个回归脚本全绿。

**别踩**：`VideoProvider.capability()` 必须是**实例方法**——`ref_field` 是在实例级开启原本不支持的引擎，写成 `@classmethod` 时读不到覆盖，自测里专门锁了这一条。

### ⑨ 503 队列满被误判为首帧不支持 / 题材出成古装（2026-11-29）

**信号**：日志出现「首帧模式失败，回落文生视频：上游视频队列已满 503」，成片构图完全没被关键帧锁住；
另一路是都市现实题材的片子里冒出古装仙侠台词/画风。

**两个独立根因**：
1. 首帧回落判据太宽：`QuotaExhausted` / HTTP 503 / 限流 / 超时都被当成「上游不支持首帧入参」，
   于是丢掉首帧改文生视频。实际上只有**明确拒绝首帧入参**才该回落。
2. `convert-to-agnes.py` 的视频风格前缀写死「古装仙侠」，与 `default_genre` 无关。

**解法**：
- `provider_gen.py::is_ref_unsupported_error(e)`：只对明确的入参拒绝返回 True；503/429/超时原样抛出，
  不丢首帧。日志别只写「异步兜底已启用」——那是腾讯网关行为，不是本机 8799 的真实故障。
- `video_style_prefix(genre, look)` + `to_agnes_prompt(..., style=...)` 全链路传风格；
  CLI `--genre/--look`，流水线 `board.py::_enrich_agnes_prompts` 按本任务题材自动传。
- 验证：`python tests/video/selftest_video_theme_and_ref_fallback.py`。

### ⑨ 视频只吃文字、人物/场景参考图没进视频（2026-12-16）

**信号**：`frames/<段>/agnes-prompt.json` 的 `refs` 恒为 `{}`；成片里人物长相、服装、场景陈设与定妆图/场景图对不上，同一角色跨镜头换脸。⑧ 关键帧的 `manifest.json` 里明明写着 `refs: ["../../cast/陆沉/default/face-front.v1.png"]`。

**三个叠加根因**：
1. 那次 run 的视频 profile 是 `media-gateway-video`（本机 8799），网关不转发 `images` 数组，reference 模式在网关族下默认关闭。
2. `video_ref_mode` 为空 → 多图参考分支整段不执行，只剩单图首帧分支可能命中。
3. 参考图回填前 `refs` 被写死 `{}`（旧版），文件看不出实际挂了哪张图；实测 `run-1795759960` 的 13 段全为空。

**解法**：
- reference 模式改成「关键帧 → 人物定妆 → 场景」三段式组图（`board_video._assemble_ref_list`）：关键帧排第一锁本镜构图，定妆图锁长相/服装，场景图锁陈设。单段上限 `video_ref_max`（默认 6）：超限先砍人物图尾部，关键帧与场景图始终保留。
- 首位真是关键帧时，prompt 首行加图序说明（`_REF_IMAGE_HINT`）并写回 `agnes-prompt.json`，保证「文件=实发」；`video_ref_hint=0` 可关。
- 开关：`webapp/config.json` 设 `video_ref_mode=reference`。视频 profile 可用直连 `agnes-reference`，也可继续用 8799 `media-gateway-video`（网关已转发 `images`，见下条 2026-12-16 补充）。
- `video_ref_keyframe=0` 退回「只传人物+场景」；`video_first_frame`/`video_tail_frame` 在 reference 模式生效时不再参与（互斥）。

**验证**：`python tests/video/selftest_video_prompt_refs.py`（55 项，覆盖组图顺序/上限/去重/图序说明回写/结构锁）。

**补充（2026-12-16 20:02 起）**：`E:\mayuh\AI\EnhancedGatewaysPlus\video\video-gateway.py` 的 `normalize_video_params` 已把请求体 `images` 一并压缩、收集并据此推断 `mode=reference`；`keyframe`/`text` 分支仍显式剔除 `images`（`_mode=text` 一定不会偷偷带图）。本项目 `media-gateway-video` 配 `ref_images_field: images` 即可走网关出多图参考视频。网关多图路径此前会「warn 后静默出纯文生视频」，已改为直接抛错，避免成片换脸却看不出原因。

**别踩**：⑦ 的 `agnesPrompt` 是生成时固化的。旧 run 里仍是旧版「古装仙侠」前缀，拿旧 board 重跑 ⑨ 会把古装风格再带回来——必须先重跑 ⑦，或用 `convert-to-agnes.py --genre 都市现实悬疑 --look realistic-cinematic` 重转提示词。

**优先级反转（2026-12-17 用户拍板）**：上面第 476 行的「关键帧必保、砍人物」是旧策略，已废弃。agnes 的 `/v1/videos` 只收 **5 张**（图片是 6 张，两套预算），而「关键帧 + 人物 + 场景」很容易凑到 6 张。现规则：
- **人物定妆 + 场景先占预算**（身份/陈设一致性的唯一来源），关键帧只在 `cap - len(人物+场景) >= 1` 时插到最前；
- 人物+场景自身超限时保场景、砍靠后人物；**任何情况下都不为保关键帧去砍人物**；
- 兜底 `provider_gen._cap_video_refs` 超限时丢队首（关键帧让位），与组图策略一致；
- 提示词按实际组图选版本：`_REF_IMAGE_HINT`（关键帧第一）/`_REF_IMAGE_HINT_NO_KF`（只有人物+场景）/`_REF_IMAGE_HINT_SCENE`（只有场景），避免把人物图说成首帧；
- 汇总步骤会写「N 段因人物+场景达上限未加关键帧」，报告里可见。

**验证**：`python tests/video/selftest_video_ref_limit.py`（33 项：上限、裁剪方向、组图优先级、边界、异步 400 误判回归）。

**协议硬约束（2026-12-17 实测探针）**：agnes 同一请求里**不允许** `mode=reference` 的 `images` 与 `mode=keyframe` 的 `first_frame`/`last_frame` 混用，回 `keyframe media and reference media cannot be combined (param: mode)`。所以「多图只放人物+场景、关键帧走首帧」只能二选一，不能同请求叠加。

### ⑨ 参考图「CLI 能出、流水线报 'int' object is not iterable」（2026-12-16）

**信号**：手工 CLI 传三张图能正常出片，但走 `generate_videos_for_board` 时步骤表只有一行 `⑨视频生成 error 'int' object is not iterable`，没有行号、看不出位置。

**两个根因**：
1. 参考图分支里的 `seg` 是 ⑨ export 出来的 `seedance-manifest.json` 条目，其中 `cuts` 是**镜头数（int）**；角色与场景索引在 board 的段对象上。直接 `for _cut in (seg.get("cuts") or [])` 必炸，异常又被宽 `except` 压成一行字符串，栈全丢。
2. 场景映射只读 `episodes[].scenes`，而现行 board 没有这个数组（`sceneIndex` 在段上、`sceneId` 藏在 `cuts[].sceneId`）→ 映射恒空，场景图永远进不了 `refs`。第 1 条修好后 `refs` 仍只有「关键帧 + 人物」两张，很容易误判成「场景图本来就该省」。

**解法**：
- 角色/场景信息一律从 `_board_segs[seg_id]` 取，`cuts` 不是 list 时按空处理；
- 场景映射抽成 `scene_map_from_board(board, art)`，同时认旧结构 `episodes[].scenes` 与现行 `segments[].sceneIndex + cuts[].sceneId`；
- `⑨视频生成` 的 `except` 追加 traceback 到 stderr（步骤里仍只留一行摘要），再遇内部异常可直接定位。

**验证**：`python tests/video/selftest_scene_map_from_board.py`（17 项：两代 board 结构、未知场景不编造、`cuts` 为数字不抛异常、组图顺序/上限/去重、结构锁）。真实流水线实测 `refs.images` = 关键帧 + 定妆 + 场景 三张，成片首帧与 ⑧ 关键帧同房间、同陈设、同服装。

### agnes 直连报 10060 超时 / 403（2026-12-16）

**信号**：`provider_gen.py` 报 `[WinError 10060] 由于连接方在一段时间后没有正确答复…`，或 `HTTP Error 403: Forbidden`。走 8799 网关同一批 key 却正常。

**根因**：
1. `config/models.json` 里 `agnes` / `agnes-reference` 的 `api_base` 是国际站 `https://apihub.agnes-ai.com`，本机到该域名 TCP 443 直接被墙（`Test-NetConnection` 超时）。国内站 `apihub.agnes-ai.cn`、`api.agnes-ai.cn` 均可达。
2. 换到 `.cn` 后暴露第二个坑：key 池 3 把里 1 把在 `.cn` 上回 403，而旧版 `generate()` 只 `pool.pick()` 一次、一把 key 打到底 → 每段约 1/3 概率整段失败，日志只有一句 403，看着像上游抽风。

**解法**：
- `config/models.json` 的 `agnes`、`agnes-reference` 两处 `api_base` 统一为 `https://apihub.agnes-ai.cn`（`.cn` 的 key 池与国际站不通用，403 的那把属于另一池）。
- `provider_gen.py` 新增 `is_auth_error()` + `KeyPool.pick_excluding()` + `with_key_rotation()`：遇到 401/403 自动换池内下一把 key 重试，最多 3 把且不重复；500/503/限流/超时/入参被拒仍原样抛出，不做无意义换 key。接入点：`ImageProvider.generate`、`AgnesImageProvider/OpenAIImageProvider/ArkImageProvider.generate_with_refs`、`VideoProvider.generate`。
- 验证：`python tests/video/selftest_key_rotation.py`（17 项）。

**别踩**：换 `api_base` 后原来的 `.com` key 不一定在 `.cn` 有效，403 的 key 需要到配置页替换；不要靠多跑几次碰运气。

### 直连 agnes 视频一直 `503 video_queue_full`（2026-12-16）

**信号**：`限流 503，15s/30s/45s/60s 后重试` 四轮后 `重试耗尽` → `⑨` 整段没有 mp4。

**根因**：agnes 直连视频是免费队列，高峰期队列长期占满；旧逻辑把它当普通限流，`_http` 内部只退避 4 次（约 150s）就放弃，而实际等 3~8 分钟就会腾出位置。8799 网关同样打这条队列，只是网关侧有 queue 重提，所以「走网关能出、直连出不来」。

**解法**：
- `AgnesVideoProvider._submit_video`：提交阶段独立预算，默认 1200s，可用 `SHUOHAO_VIDEO_QUEUE_WAIT` 调整；按 15s→90s 递增重提，日志逐轮可见；超出预算才失败。提交用 `queue_fail_fast=True` 让 `_http` 遇队列满立刻返回，不再内部空等 150s。
- `MediaGatewayVideoProvider`：多图参考但 profile 没配 `ref_images_field` 时改为**抛错**（原文是打一句 warn 然后出纯文生视频）。宁可整段失败，也不静默降级成人物全换脸的视频。
- 验证：`python tests/video/selftest_key_rotation.py`（含队列重提用例）、`python tests/video/selftest_agnes_reference_mode.py`。

**取舍**：队列长期满时，reference 模式（直连）会比首帧模式（走网关）慢很多。要快就 `video_ref_mode=off` 走网关首帧；要人物/场景一致就接受等待。

### 多图参考的三条通道怎么选（2026-12-16）

| 通道 | profile | 参考图能力 | 队列 | 说明 |
|---|---|---|---|---|
| 本机网关 | `media-gateway-video`（8799，已配 `ref_images_field: images`） | `mode=reference` + `images` 数组（网关 2026-12-16 起支持透传） | 网关内部 240s 排队重提，再按候选顺序换组 | 推荐：key 只在网关侧维护，⑨ 不用碰密钥 |
| 国内站直连 | `agnes-cn-reference`（api.agnes-ai.cn） | 同上 | 免费队列，实测成功率明显高于 apihub（历史 ~28~31%） | key 复用 `agnes-cn`（从网关 agnes-cn-video 组复制，两把均实测可用） |
| 代理站直连 | `agnes-reference`（apihub.agnes-ai.cn） | 同上 | 免费队列，历史成功率 ~2% | 只当最后兜底 |

网关侧的透传规则（`normalize_video_params`）：只有 `mode=reference` 保留 `images`；`keyframe` 和 `text` 都会把 `images` 剥掉，显式 `mode=text` 也一样——避免图片误入文本队列被上游 400。改完必须重启 8799（`video-gateway.py`，watcher 会自动拉起），单元校验见 `%TEMP%\gw_norm_probe.py` 的五个用例。

**现状提醒**：2026-12-16 20:00 前后 apihub 与 api.agnes-ai.cn 两条免费视频队列同时满载（分别 20 分钟 16 轮、30 分钟 22 轮全 503），此时任何 reference 直连都出不了片，属上游容量问题，与本项目无关。

### ⑤摆的站位与⑧关键帧点名对不上 / H3 多图对齐相邻帧换位置（2026-11-25）

**信号**：`staging.json` / `board.json` 的 `segment.blocking` 写「甲西侧、面朝东，乙东侧」，但 `cut.rollCall` 写「甲（左，正面）、乙（中，正面）」，两套位置互不相干；H3 用同段多张关键帧做首帧对齐时，同一个人在相邻帧位置跳变。

**根因**：两条独立历史链——`blocking` 由⑤走位产出，只进 agnesPrompt / seedance.md；`cut.rollCall` 由 `roll-call.mjs::positionsFor()` 按 `POS_CYCLE` 逐镜轮换，只读 `cut.frame` 方位词，**完全不读 blocking**；而 `_build_h3_zh` 连 blocking 都不消费，H3 只有切点秒数、没有任何站位文字约束。

**修法**：
- `blockingLayout()` 从走位句解析「角色 → [画面位置, 朝向]」，优先级 `blocking` > `frame` 首人 > `POS_CYCLE`；只认屏幕相对词（居左 / 正面 / 相向…），世界方位不臆造换算。合格人工点名仍保留。
- agnes / seedance / h3 三套视频 prompt 与⑧关键帧提示词，从第 2 镜起统一追加【镜头连续性】：只约束人物**彼此的相对站位/朝向**不变，画面左右/前后/正侧随新机位重排。四处文案由 `tests/video/selftest_video_staging_continuity.py` 锁定逐字一致。

**别踩**：不要把连贯约束塞进 `cut.rollCall`——点名段有门禁（`rollCallValid`）且契约是「换机位只改这一段」；追加文字会破坏幂等修复端。关键帧侧必须写在点名段之外的独立行。另：`blocking` 是段级、只描述**开场**站位，多 cut 段不要把它当成每一镜的绝对画面位置。

### ⑦分镜整步失败：`NameError: name 'xxx' is not defined`（2026-11-25）

**信号**：⑦分镜 步骤报 `NameError: name 'output_path' is not defined`，其余质量门大多通过；compile / import / 语法检查全都不报错。

**根因**：`board.py::_validate_board()` 里写了一句 `_sf = output_path / "staging" / "staging.json"`，但该函数签名是 `(board_file, script_file, outline_file, cast_file, recipe_cards_dir=None, cfg=None)` —— **根本没有 output_path 参数**，是从调用方代码复制粘贴过来忘了改。它藏在 `if _roll_call_assign_enabled(cfg):` 分支里，`_validate_board` 自身也不做测试覆盖，于是 `python -m py_compile` 通过、`import` 通过，一直到真跑 ⑦ 才炸。

**解法**：位置从 `board_file` 反推 —— board 恒为 `<run>/storyboard/board.json`，所以 `Path(board_file).resolve().parent.parent` 就是 run 根目录：
```python
_sf = Path(board_file).resolve().parent.parent / "staging" / "staging.json"
```

**为什么这类错误值得单独记**：它完全绕过了常规自检（语法/导入/单测覆盖不到的懒分支），且 `NameError` 不是 `Exception` 的特殊子类、会被 pipeline 的 `except Exception` 收成 warn，看起来像「步骤失败」而不是「代码有 bug」。**通用兜底：`python -m pyflakes webapp/*.py | grep 'undefined name'`** —— pyflakes 能做作用域分析，这类错误它一定报。已加入 `output/_tests/_undefined_name_guard_test.py`（11 项：全模块 pyflakes 扫描 + `_validate_board` AST 名字引用检查 + monkeypatch 真实调用验证 `--staging` 透传路径）。

### ⑧关键帧群戏镜头全灭：`too many input images: 8 provided, at most 6 allowed`（2026-11-25）

**信号**：⑧关键帧某些集（E05 审判殿全景）整批失败，日志里 `refs=8`／`refs=7`，每个帧都要
`MediaGateway → Agnes → OpenAI → Ark` 四跳全 400，白等 2-3 分钟；同集其他 `refs≤6` 的镜头正常。

**根因**：agnes-image-2.5-flash 的 `/v1/images/generations` **单次最多 6 张输入图**，超了整请求
400，拿不到任何降级图。⑧ 的参考图 = `1 张场景图 + cut.characters 里每个角色的定妆图`，
分镜在群戏镜头里会声明 7 个角色（`平安,如意,玄衡叟,执法长老,高阶修士甲,弟子乙,弟子丙`），
加场景图就是 8 张 → 整帧必失败。以前没暴露是因为单集角色少，人数一多就撞墙。

**解法（三层，同一条判据）**：
1. `agnes_keyframes.py::_select_ref_chars(chars, has_scene)` —— 出图前按预算选图：
   场景图恒占 1 张，角色按 **分镜声明顺序**（主角通常排第一）取前 N 个，超出的角色
   **只写进提示词**（`build_prompt` 仍按全量 chars 描述，画面照样画出来），不再塞参考图。
   默认 6，可用 `SHUOHAO_KEYFRAME_MAX_REFS` 放开（换 gpt-image 16 张上游时）。
2. `provider_gen.py::_cap_refs_for_model()` —— agnes 直连与 media-gateway 两个
   `generate_with_refs` 都过这道兜底，只对 model 名含 `agnes` 的生效（gpt-image 不被误截）。
3. `studio_tenview.py::call_api` / `agnes_charrefs_adapter.py` 的视图链同样截尾兜底。

**为什么必须在调用方先选、不能只靠 provider 兜底**：provider 只能截尾，但提示词里的
「图1 = 场景、图2 = 人物平安…图8 = 弟子丙」编号是按 `ref_notes` 写的；若在 provider 侧
静默截掉后 3 张，提示词仍宣称有 8 张图 → 图文编号错位，模型会把「图6」当别人。
所以 `agnes_keyframes` 必须先选图、再按选中的清单生成 notes，provider 只做最后一道防漏。

**验证**：`tests/image/selftest_ref_budget.py`（21 项：预算默认/环境变量/截尾保序/不超不改/
gpt-image 不误伤/三处兜底结构锁）；真实跑 E05-01-c1（7 角色+场景图）→ `refs=6`、55~74s
出图成功，stderr 明确报「弟子乙、弟子丙 参考图未注入」。

### 视频「网关已经出好了，这边超时断开传不过来」（2026-11-26 起有异步兜底）

**信号**：⑨ 视频段全部或大部 `warn`/`timeout`，`frames/` 里没有 mp4（或只有一个）；但
8799 的 `/activity` 或网关任务列表里能看到对应任务 `succeeded`、文件已在网关磁盘上；
报错通常是 `HTTP 重试耗尽: timed out`，单段耗时 4 分钟以上。

**根因**：视频比图片更慢（720P/10s 常 5~15 分钟），同步 HTTP 连接撑不住这么久 ——
网关把视频做完时我方 `urllib` 早读超时断开了，**连接断了成品就没通道回来**。
旧实现里「断开 = 失败」，所以网关侧成功、run 侧全灭。

**解法（对齐网关 P11，`EnhancedGatewaysPlus/docs/P11-VIDEO-SYNC-ASYNC.md`）**：⑨ 给
`provider_gen.py video` 传 `--callback-base/--callback-key/--run-id/--async-dir --async-mode async`；
请求体带 `task_id`/`sync_callback_url`/`sync_callback_token`/**`delivery:"async"`**
（**刻意不发 `mode`**，理由见下）+ `wait=1`（只作老网关兼容）。
网关回 202 时抛 `AsyncSubmitted` → 打印 `⏳ 视频已提交异步生成` 并 **`exit(3)`**，board 记
`queued`、不跑质感、继续提交下一段；全部提交完后 `board._settle_video_async()` 调
`img_cb.wait_pending(run_dir, video_async_budget=1800, kinds=("视频",))` 统一收口，
回调按记录里的 `dest` 直写 `frames/<seg>.mp4`，逐段落盘后补做质感评分。

**必须知道的七件事**：
1. **退出码 3 = 已提交，不是失败**。`board._step()` 把 `(0, 3)` 都算 ok 并打 `queued`；
   任何把 3 当失败的调用方都会误杀已提交的段。反之，退 3 的段还没有文件，不能跑质感、不能进合集。
2. **投递走 `delivery`，不是 `mode`**（P11 §3.1/§3.2）。`delivery=async` → 立即 202、从不等待；
   `sync` + 预算 → 等不到才 202。我们只在 video 上发 `delivery`，图片仍发 `mode`
   （图片没有自己的生成模式，P10 里 `mode` 就是投递模式）。
3. **视频绝不能发 `mode`**。网关 `normalize_video_params()` 里 `mode` 是上游视频模式
   （`text`/`keyframe`/`reference`），且**只要显式给了 `mode`，该函数就只设 mode、不搬运
   `image`**。误传 `mode:"async"`：老网关归一成 `text` → **首帧被丢、图生视频静默退化成
   文生视频**（⑨ 用 QC 通过帧当首帧等于白做）。回归锁死：单测断言 `for_video=True` 无 `mode`，
   e2e 用真实 CLI 子进程断言 stub 收到的 body 里没有 `mode`。
4. **POST 超时必须 ≥300s**（P11 §2.4/§7）。`delivery=async` 只是不等出片，**提交阶段**仍要等
   上游接单：队满时 `queue_full_retry` 3×30s、单次 `submit_timeout_sec=240s`。客户端提前断开
   **不会**取消网关侧提交，但我们拿不到 `id`、连异步记录都写不出来，只能空等回调。
   `SHUOHAO_VIDEO_POST_TIMEOUT` 可调（默认 300），实际值被 `--max-wait` 夹住。
   *实测（2026-11-26 队满）：网关提交阶段自己耗 **214s** 才返回 `upstream congested
   (budget exhausted)`，全程无 202 —— 旧 `timeout=60` 必然先断、连失败原因都看不到；
   ⑨ 每段 240s 预算刚好够拿到这次失败。队列空闲时提交是几百毫秒。*
5. **`task_id` 是 24h 幂等键**（P11 §3.1/§4.3）：同 id + 同参数重提只返回既有任务，
   **所以提交失败可以安全重试**（我们 `tries=2`，改造前「重试造僵尸任务」的问题已消失）。
   但**同 id + 改过的参数**会 409 `task_id_conflict` —— 典型场景是「改完分镜在同一个 run 里
   重跑 ⑨」。`_http` 会自动加 `~rNNNNN` 后缀重提并**按新 id 重签 token**（否则回调 401）。
6. **回调/兜底的落点要认全**（P11 §5.1/§6）：回调体是 `video.local_path`（优先）/
   `video.local_url`（同机不同盘）/ `video.file` / `video.url`（上游临时地址，会过期）；
   默认不内嵌 base64（`inline_video=false`，视频十几 MB）。回调丢了先 `GET /v1/videos/<id>`，
   **404 再退 `GET /v1/tasks/<我方 task_id>`**（带 `push.state`，终态包在 `result` 里，24h 有效）。
   解码只有一份：`img_cb._decode_cb_image()`，handler 直接委托，别各写一遍。
7. **`SHUOHAO_IMG_ASYNC=0`** 一键回退纯同步（图片+视频同时关），排障同步路径用。
8. **连败 5 段不再熔断跳过**（2026-11-26 按用户要求改）：失败段重新入队，冷却 **20 分钟**
   再来一轮，**直到所有段完成**。中途成功即清零连败计数；`exit 3`（已提交异步）也算上游恢复。
   `cfg.video_fail_cooldown_sec` 可改间隔（默认 1200s，非法/≤0 回落默认）。
   **冷却期必须刷心跳**：看门狗 45 分钟无进度会杀任务；分片 sleep 让「停止」几秒内生效。
   **软上限**：`cfg.video_fail_max_rounds` 默认 12 轮（≈4 小时）；到点写 `⑨视频·重试上限`
   告警后停止重排失败段，但**未尝试过的段仍各跑一次**，收尾写 `⑨视频·未完成段`。
   `0` = 无限重试（上游真挂了就一直 `running`，需手动停）。上限告警只写一次。

**网关侧前提**：`video/video-config.json` 的 `async_callback.enabled` 必须 `true`（当前已开）。
这个开关**不必重启网关** —— `_async_video_hook()` 每次终态都 `AP.load_cfg(CFG)` 现读，
不是启动快照（启动时只缓存 store/pusher，且没改过推送参数就无影响）。

**验证**：`tests/video/selftest_video_async.py`（46 项：含 `delivery` 字段、POST 超时 300s、
409 换 id + token 重签、`result` 嵌套、`video.local_url` 下载、`task_url` 兜底）+
`tests/video/selftest_video_async_e2e.py`（18 项：stub 按 P11 202 形状回显 `task_id`/`task_url` +
主动回调 + 真实 CLI 子进程，断言退出码 3 / <20s 返回 / body 带 `delivery=async` 且无 `mode` /
回调落盘 / 记录翻 done）+ `tests/video/selftest_video_retry.py`（54 项：调度纯函数、多轮队列模拟、
失败段不丢、心跳/分片 sleep/取消响应、软上限与「到点停但不丢未试段」、AST 结构锁）。
活服务真实回调已验证：200 + `frames/*.mp4` 落盘。

### server.py 暂不拆分（2026-12-03）

任务存储/看门狗/重启等功能（`_save_job` / `_watchdog_loop` / `_do_restart` 等 ~20 个函数）
与 `Handler` 类共享 `jobs_lock` / `JobStore` 两个全局变量。拆到独立模块需要把全局锁
也外移，跨模块全局状态比单文件大更难排查。**决定：保留现状，等 Handler 类重构时一并处理。**

creative.py 已拆为 `creative_flow.py`（14 函数，541行）+ `creative_cast.py`（18 函数，1180行）
+ `creative_art.py`（6 函数，336行）+ `creative.py`（25 函数，2315行）。
board.py 已拆为 `board_video.py`（14 函数，992行）+ `board.py`（35 函数，1483行）。
外部 `from creative import X` / `from board import X` 全部保持兼容（转发层自动导出）。

### 步骤长时间停在「运行中」/ 干脆没有这一步（④b 场景道具、⑧ 关键帧）（2026-12-17）

**信号**：步骤表停在上一行不动，或整段没有 ⑧ 关键帧的记录，但 `scene-props/`、`frames/E01/`
里 PNG 一张张在长，`run.log` 里「→ 场景 S02 …」「✓ E01-03-c2 56s」在滚。

**两层根因**：
1. **进度没上报**：④b / ⑧ 都是一个子进程里循环出图，逐张日志只进 `run.log`。父进程的
   `run_checked` 只认 stdout 的 `[done/total]` 行 —— 子进程不打印，`job["progress"]` 就为空，
   前端既没有进度条也没有 `· 3/11 (27%)` 的尾注。
2. **⑧ 连步骤行都没有**：`board._generate_keyframes` 旧版把 `⑧关键帧-E01` 这一行放在
   `run_checked` **返回之后**才 append。一集 16 张、并发 4，十几分钟里步骤表里没有任何该步骤，
   界面上就是「⑦之后什么都没有」，看起来像卡死。

**解法**：
- `provider_gen.gen_images_from_art` 逐张打 `[done/total] 场景 S01 完成`（成功/失败/异步提交都推进一格）；
- `agnes_keyframes.finish_one` 同样打 `[done/total] <帧> 完成`，本集开始先打 `[0/N]`；
- ④b 步骤传 `progress_label="④b场景道具"`，⑧ 传 `progress_label="⑧关键帧-E01"`，复用 ⑩ 那条
  `job["progress"]` 通道 → 步骤行出现 `· 3/11 (27%) · 约 4 分`，任务卡出现进度条；
- ④b / ⑧ 都加 `progress_idle_timeout`（⑧ 为 900s）：单张慢到几分钟也不被固定总预算误杀；
- ⑧ 改成**先 append running 步骤行再启动子进程**，结束后就地翻 `status`，不产生重复行。

**验证**：`python tests/image/selftest_image_progress_lines.py`（11 项）、
`python tests/image/selftest_keyframe_progress_steps.py`（15 项：步骤行顺序、只有一次 append、
progress_label 接线、脚本进度行、失败也推进）。

**注意**：这两处改动里 `board.py`/`pipeline_steps.py` 在 webapp 进程内 → **必须重启 webapp** 才生效；
`provider_gen.py`/`agnes_keyframes.py` 是子进程脚本，下一次步骤调用即生效。
