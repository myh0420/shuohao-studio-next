# 基线核对：当前项目与只读 next 的代码差异

比对时间：2026-12-27。口径：文件级 sha256 + 行级 diff，两侧都排除 `output/`、缓存、媒体与二进制。

- 项目 A（当前）：`<项目根>`
- 项目 B（只读基线）：`<本机路径>\shuohao-studio-next`，git `main` HEAD = `ea8e308`（2026-12-20 09:35「界面上可清理旧 run；修空 id 脏行误报」），工作区干净

## 一、一句话结论

**B 的活代码，A 一个都没缺。** 两边共 621 个同名文件；A 相对 B 多出 204 个代码文件（71,443 行）、148 篇文档；37 个同名文件被改写，净增 4,049 行，方向全是加功能、没有删除能力。

B 独有而 A 没有的，只有六类**非代码实体**（打包运行时、历史备份、安装包产物、git 历史、临时备份、运行日志与任务库）。

## 二、差异总表

| 口径 | 数量 |
|---|---|
| 同名文件（sha256 一致） | 621 |
| 同名但被改写 | 37（净 +4,049 行） |
| 仅 A 有 · 代码（.py/.js/.mjs/.html/.css） | 204 个 / 71,443 行 |
| 仅 A 有 · 文档 | 148 篇 / 19,153 行 |
| 仅 A 有 · 其他（证据 json/txt 等） | 625 个 |
| 仅 B 有 · 剔除打包运行时与备份后 | **28 个，全是 `.bak*` 与临时脚本** |

剔除 `webapp/electron/runtime/`、`webapp.bak-handler-split/`、`installer-output*`、任务库之后，B 侧剩下的 28 个独有文件是：`server.py.bak-*` 共 9 个、`pipeline.py.bak-*` 2 个、`static/*.bak-*` 8 个、`config.json.bak-*`、`credentials.json.bak-*` 2 个、`board.py.bak-autofix`、`pipeline_steps.py.bak-autofix`、`novel-outline.mjs.bak-autofix`、`.tmp_shape2.py`、`webapp/.verify_jobs.json`。**没有一个是活代码。**

## 三、B 独有、A 没有的六类实体

| # | 内容 | 规模 | 对 A 的实际影响 |
|---|---|---|---|
| 1 | `webapp/electron/runtime/` | 2,022 文件 / 308.9 MB | 只在**打包态**被读（内置 python/node/ffmpeg）。开发态走系统 python，不受影响；要打桌面安装包才必须补 |
| 2 | `webapp.bak-handler-split/` | 1,129 文件 / 286.9 MB | 拆 handler 之前的历史快照（含当时的 `.jobs`），纯备份 |
| 3 | `installer-output`、`installer-output-test` | 5,198 文件 / 1,513.5 MB | 历史安装包产物 |
| 4 | `.git` | 775 文件 / 29.3 MB | A 没有版本历史，靠备份 + 测试兜底（与既定约束一致） |
| 5 | 28 个 `.bak*` / 临时脚本 | — | 见上一节，无用 |
| 6 | 运行日志与快照：`.gates.jsonl`（156 KB）、`webapp_run.log`、`frames_gen.log`、`resume_monitor*.log`、`smoke_image.png`、`smoke_video.mp4` | 约 2 MB | 历史运行痕迹 |

另有一层数据差异（不算代码）：

- **任务库两套，互不相交**。A 的 `jobs.db` 有 458 条（talk 226 / reverse 100 / cut 61 / drama 35 / codev 32 / 无口径 4），带 `lane` 列；B 的 `jobs.db` 只有 66 条（done 41 / cancelled 14 / error 11，最后一条 2026-12-19 23:40），没有 `lane` 列，是老 schema。两边 id **交集为 0**，说明 A 的库是复制后重新累积的，不是 B 的延续。
- **产物目录**：A 的 `output/` 有 94,893 文件 / 13.5 GB；B 的 `output/` 有 11,722 文件 / 10.7 GB，39 个顶层 run 目录（多为 `_captest`、`_probe_final` 一类测试目录）。

## 四、A 比 B 多出来的主干

- 新支路：`webapp/lanes/` 下 codev、talk、reverse、cut、circuit、boot、heartbeat、proposal、snapshot、recipes、media_bridge、cutlist、baselines 等；`webapp/handlers_lanes.py`（5,634 行）、`webapp/static/lanes.js`（6,093 行）、`lanes.html`、`lanes_batch.js`、`lanes_panel.js`。
- 管线脚本：`scripts/` 下 44 个新增（codev_plan / codev_render / codev_voice / codev_music / codev_contact / codev_timeline / talk_* / reverse_* / contrast / cold_cost / publish / warn_history 等）。
- 场景层：`scenes/`（core.js + 15 个 board）。
- 测试：`tests/lanes/` 下 116 个新增用例，回归 159 项。
- 文档：148 篇新文档（P89–P122 各批报告与借鉴方案）。

## 五、37 个被改写文件的性质（逐个核过）

净增行数排前几：`handlers_jobs.py` +931、`server.py` +781、`run_manifest.py` +394、`job_runtime.py` +346、`report.mjs` +344、`core.js` +209、`board_video.py` +158、`llm.py` +132、`jobs.js` +127、`provider_gen.py` +108。

对 diff 里"只在 B 里有的实义行"逐条看过，全部是同一处的改写而非能力删除，并回查了关键符号是否仍在：

| B 里的旧写法 | A 里的现状 | 核验 |
|---|---|---|
| `_delete_jobs_cascade(target_ids, clear_all=False)` | 多一个 `clear_lane` 参数 | 符号存在，5 处引用 |
| `_p15_should_retry` / `_p15_retry_once` | 仍在 `llm.py` | 6 处匹配 |
| `usage_json` 列与 upsert 语句 | 仍在 `jobdb.py` | 7 处匹配 |
| `img_profile`、`③ten-view-*` 步骤 | 仍在 `pipeline_steps.py` | 49 / 8 处匹配 |
| `APP_BUILD = '20261218-8'`、`fetch('/api/jobs?with_steps=1')` | 改为运行期读取与统一取数 | `checkAppBuild` 仍在 |
| `const PORT = 8765`（硬编码） | 改为 `SHUOHAO_DESKTOP_PORT` → local-config → 8765 三级解析 | 顺带解掉了"8799 常驻时桌面壳拉不起来"的坑 |
| 竖屏字幕 `max_chars = 10`、`MarginV 90` | 改为按画幅自适应 | `vertical` 仍在 |

`docs/` 侧 3 篇的改动全是脱敏（把带盘符与用户名的示例行删掉），不是内容丢失。

## 六、建议

1. **不要为"补 runtime"复制 300 MB**，除非真要打桌面安装包。打包脚本目前读 `resources/runtime/`，届时从 B 复制或重跑一次打包准备脚本即可。
2. **A 没有 git**。若担心改坏回不去，最低成本是在 A 里 `git init` 并首次提交现状，之后每批一个 commit——不动现有文件，也不影响运行。
3. **B 那 66 条任务与 39 个 run 目录**属于另一套历史，若里面有想留的产物，按目录复制进 A 的 `output/` 再重建索引比迁库安全；若只是测试残留，忽略即可。

## 七、怎么复跑这次核对

- 文件与行数：`.tmp\cmp_next.py`（产出 `.tmp\cmp_next.json`）、`cmp_next4.py`（逐文件增删行 + 被删实义行）、`cmp_next5.py`（体积与净增统计）。
- 任务库：只读连接两侧 `webapp/.jobs/jobs.db`，比 id 集合与 `lane` 列是否存在。
- 结论门槛：剔除运行时与备份后，"仅 B 有"若出现 `.py/.js/.mjs/.html/.css` 即视为真缺失——本次为 0。
