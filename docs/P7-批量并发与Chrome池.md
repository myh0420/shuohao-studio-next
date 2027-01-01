# P7：批量并发与 Chrome 实例池

> 目标：把「一条一条跑」改成「收得下、跑得动、排队不乱」。所有数字都在本机实测
> （i7-8750H / 6 核 12 线程 / Windows 11 / 图板 1080×1920 / 45.0s 成片）。
>
> **续篇**：`P7.1-排队FIFO与T2并发.md` —— 排队改成按提交顺序（FIFO）、T2 语音合成四路并发
> （36.1s → 16.6s）、中间片段编码降档；单条 pil 片从 102s 收到 59–61s（片段并发编码）。

## 1. 结论

| 场景 | 单条 | 两条并行 | 两条串行（推算） | 吞吐提升 |
|---|---|---|---|---|
| `talk` + `pil`（静帧 + 每镜推拉） | 102s | 148s / 129s | 204s | **1.35×** |
| `talk` + `html`（Chrome 逐帧） | 234s | 225s / 204s | 468s | **2.08×** |

- **html 通道并行是白赚的**：一条 Chrome 渲染基本吃满一个线程族但吃不掉整机，
  两条几乎线性。
- **pil 通道并行只有 1.35×**：T5 的 x264 编码本来就是多线程，两条一起跑
  互相压核，单条时长被拉长约 45%。要更高吞吐得降 `crf`/缩分辨率，不是加并发。
- 所以默认策略：**按支路给上限，满了排队**（不是 429 打回），Chrome 单开一池。

## 2. 配置

`webapp/config.json`：

```json
"max_concurrent_jobs": 1,
"max_concurrent_lanes": {"drama": 1, "talk": 2, "reverse": 2, "persona": 1},
"chrome_pool": 2
```

| 键 | 语义 |
|---|---|
| `max_concurrent_jobs` | 全局上限，`drama` 仍在用：满了直接 429（一条剧集就吃满网关/CPU，排队没意义） |
| `max_concurrent_lanes` | 按支路的上限；键缺省时回落到全局值，`0` = 不限 |
| `chrome_pool` | 同时允许多少个 headless Chrome 在渲 html 通道；`0` = 不限 |

两个键都进了 `server._PIPELINE_CFG_KEYS` 白名单——不进就会被 `_sanitize_cfg`
丢掉，表现为「配置页改了没用」。

## 3. 排队语义（支路）

1. 提交时按「**同支路在跑**」计数（不是全机计数）：drama 占着 1 条不会挡住 talk 的第 2 条。
2. 名额满 **不再 429**，而是收下任务：`status=queued`，返回
   `{"id": ..., "status": "queued", "queue_note": "talk 已有 2 个任务在跑（上限 2），本任务排队等待"}`。
3. worker 线程每秒探一次名额；排队期间：
   - **状态保持 `queued`**，看门狗只巡检 `running`，不会把「排队中」误判成卡死；
   - 每轮刷 `last_update` + 写 `queue_pos`，前端能显示「排队中」；
   - 用户点停止即时生效（`_cancel` → 直接收尾成 `cancelled`，并释放目录占用）。
4. 拿到名额才把状态翻成 `running`，并清掉 `queue_note`/`queue_pos`。

前端 `lanes.js`：「镜头动效」旁边不新增控件；进度区新增 `排队中` 文案 +
排在第一行显示 `queue_note`，`停止` 按钮在 `queued` 时也可点。

## 4. Chrome 实例池

`webapp/lanes/talk.py::_chrome_sem()`：进程内 `threading.Semaphore`
（任务都跑在同一个 webapp 进程的线程里），池大小取 `chrome_pool`；
池大小变了就重建信号量（不同容量的信号量不能混用）。T4 的 html 分支：

```
等待 Chrome 名额（池上限 2） → acquire → ctx.run(node scene_render_pw.js …) → finally release
```

- 渲染失败/超时也会 `release`（`finally`），不会把名额漏掉；
- 池满时任务停在 T4 门口排队（日志里能看到「拿到 Chrome 名额，排队 Ns」），
  而不是同时轰 4 个 Chrome 互相拖慢；
- 每个 Chrome 由 playwright 自带临时 profile 启动，互不共享 `user-data-dir`。

## 5. 实测记录

三个 `pil` 任务同时提交（时间线，单位秒）：

```
  0s  3854:running  08d4:running  d26f:queued
140s  3854:running  08d4:done     d26f:running     ← 名额一空，排队的自动起来
155s  3854:done    08d4:done     d26f:running
278s  3854:done    08d4:done     d26f:done
```

两条 `html` 任务同时提交：`0e5d56f9` 215s、`7449ab8d` 234s，两者 T4 同时在渲，
T5/T6 各自收尾，T6 全绿（字幕 100%、偏差 0.0s、−14.5 LUFS）；单条基线 `93308d63`
234s。成片：`run-1797783931-0e5d56f9`、`run-1797783932-7449ab8d`、
`run-1797784203-93308d63`（各 2.02MB / 45.0s / mode=html）。

## 6. 回归

`tests/test_lane_concurrency.py` **16 项**：
池大小=名额数（第 3 个拿不到）、换池重建、`0`/脏值→不限、
配置事实（talk≥2、drama=1、chrome_pool≥1）、两个键在白名单里、
提交处按支路取上限且满额走排队。

## 7. 待办
- [ ] 排队**没有优先级**：现在按「谁先醒谁先拿名额」，等久了可能出现后提交的先跑
      （概率低，但真批量时想要 FIFO）。要做就落 `queue_seq` 并按序号取名额。
- [ ] `pil` 并行只有 1.35×：想真正上量得给 T5 编码降档（`crf 20` + `preset faster`）
      或让 T5 只编一遍（把推拉挪进最终一遍 filter graph），后者能省掉一次整片重编码。
- [ ] `reverse` 支路的上限 2 还没实测（单条探针很快，没做对照）。
- [ ] 多机分发（Electron 端本地跑 + 云主机跑）不在本轮范围。
