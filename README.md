# 木鱼工作室 · lanes（shuohao-studio-lanes）

从小说到短剧的本地一体化流水线，外加一套「一条片子一类活」的支路工作台。全程浏览器操作，产物只落本地磁盘，不依赖任何云服务。

![从小说到短剧管线图](docs/管线图_从小说到短剧.png)

---

# 前半：这是什么、怎么跑

## 两条主线

| 主线 | 入口 | 形态 |
|---|---|---|
| **老 12 步管线**：小说 → 大纲 → 角色 → 圣经卡 → 美术 → 剧本 → 站位 → 分镜 → 关键帧 → 视频 → 漂移检测 → 合集 | `/`（控制台首页） | 一条任务跑到底，也支持六步向导单步跑/回退 |
| **五条支路工作台**：口播、代码视频、拆片分析、轻剪辑、数字人 | `/lanes` | 一类活一个提交表单 + 一份任务列表 + 一页详情；支路重跑在支路里做，不串到主管线 |

## 30 秒启动

```bash
# 浏览器（推荐）
webapp\start-webapp.bat          # → http://127.0.0.1:8765

# 桌面窗口（Electron 壳；8765 已有服务时自动复用，不会重复起 python）
webapp\start-desktop.bat
```

运行环境自检（ffmpeg / Node / Pillow）：

```bash
python scripts\runtime_deps.py check
```

概览页的「🧩 运行环境」卡片是同一份数据（`GET /api/system/deps`），缺什么直接给修复提示。

## 五条支路：一条片子一类活

支路定义在 `webapp/lanes/registry.py`，中文名与顺序在 `webapp/lane_scope.py`。

| 支路 | 中文名 | 输入 → 产物 | 出片 | 状态 |
|---|---|---|---|---|
| `talk` | 图形口播 | 口播稿 → 语音轨 → 图形编排 → 图板 → 合成；`voice/ frames/ final/ boards/` | 是（**0 次 AI 视频调用**） | 开 |
| `codev` | 代码视频 | 剪辑表 → 场景 → 逐帧 → 接触表 → 配乐 → 合成；Canvas 逐帧画 + numpy 配乐 | 是（**0 次模型调用、0 份素材**） | 开 |
| `reverse` | 拆片分析 | 参考片 → 切镜 / 响度 / 语速画像 → `pace_baseline.json` | 否（只出画像，只读） | 开 |
| `cut` | 轻剪辑 | 源片 + 剪辑单 → 真切真拼 → `final/E01.mp4` + `bundle/edit.json` | 是（只写自己的 output_dir） | 开 |
| `persona` | 数字人出镜 | 口播稿 + AI 人物 + 口型同步 | 是 | **关**（2026-12-20 单句门禁未通过：嘴唇不张合、280× 实时，暂不立项） |

`drama`（剧情短剧）不走支路工作台，仍走上面那条老 12 步管线；`/api/lanes/jobs` 缺省不含它，混显要在主管线列表里看。

## 最近一年在这套界面上补的东西

按批次留证据，每一条都能在 `docs/P<序号>-*.md` 里追：

- **首屏先出画面再挂行为**（P177）：列表先画出来，补行与补摘要排到首帧之后
- **按屏预热 + 封面按需缩图**（P168 / P174）：缺摘要的屏才发请求，封面按实际显示尺寸取图
- **详情页三段账**（P179）：`detFetch / detRender / detPaint`，点开一条口播从 7.8 s（最坏）降到划过再点 23 ms
- **同一条成本不再各付一遍**（P172）：成本账按「目录 mtime + 终态时间」做签名，重复打开不算第二笔
- **失败行点开直接跳到「问题」块**（P131）：点它就是为了看为什么挂了
- **成片体检 + 六套皮肤**（P159–P162）：体检结论上列表，皮肤一份定义两页共用

## 打包成安装程序（Windows / macOS）

已提供 electron-builder 配置与一键脚本：

```bash
# Windows（开发机执行）→ installer-output/Shuhao Studio Setup 1.0.0.exe
scripts\installer\build-win.bat

# macOS（必须在 Mac 上执行）→ installer-output/Shuhao Studio.dmg
bash scripts/installer/build-mac.sh
```

**原理**：安装包内自带 Python 3.13（含 Pillow / edge-tts / python-docx）、Node、ffmpeg。首次启动时 Electron 把只读的 `resources/project/` 同步到用户数据目录（Win `%APPDATA%/shuohao-studio-desktop/project`，mac `~/Library/Application Support/shuohao-studio-desktop/project`），之后产物、任务库、配置与在线编辑的 SKILL.md 都写在这份可写副本里，所以装到只读目录也能跑。升级只覆盖非保护文件。

**注意**（数字为 2026-12-14 实测，后续未复核）：

- 体积：解包约 600 MB，安装包约 160 MB（主要是 ffmpeg 与 Python）。
- 未做代码签名：Windows 首次运行会触发 SmartScreen，点「更多信息 → 仍要运行」；macOS 需右键 → 打开，或 `xattr -d com.apple.quarantine`。
- 构建中间产物 `webapp/electron/runtime/` 与 `installer-output/` 已进 `.gitignore`。

---

# 后半：这是怎么维护的

## 仓库与分支

- 远端：`ssh://git@ssh.github.com:443/myh0420/shuohao-studio-next.git`
- **`main` = 只读基线**（`ea8e308`），一行都不许改；它对应「P154 之前」那个版本，留作对照。
- **`lanes` = 迭代线**，P155 之后的全部改动都在这里；日常 commit / push 走这条。
- 首次入库（`d60c7c0`）做了两件事：补 `.gitignore`（`.deps/`、`logs/`、`cache/`、`.cache/`、`webapp/electron/build/`、`docs/**/*.mp4|mov`），以及全仓脱敏（见下）。

## 目录地图

```
webapp/              服务端与前端
  server.py          路由总表（exact / prefix 两套），/lanes 在 3039 行注册
  handlers_*.py      按域拆的 handler；handlers_lanes.py 是支路那一大块
  lanes/             支路内核：registry（支路规格）、talk、codev、reverse、cut、persona
  static/            lanes.html / lanes.js（支路工作台）、jobs.js（主管线列表）、…
  electron/          桌面壳
scripts/             各阶段脚本（media 原语层、渲染、安装包）
skills/              技能包（fork 自 shuohao-skills，见「许可」）
tests/              全部项目测试，python tests/run_all.py 一键跑
canvas/              无限画布（apps/canvas 的服务端侧）
baselines/           演算基线（pace_baseline 等）
docs/                批次报告与证据；索引见 docs/README.md
output/              产物，全部忽略入库
webapp/.jobs/        jobs.db（SQLite，任务状态唯一数据源）+ 历史 json 镜像
```

## 端口与入口

- **启动脚本用 8765**（`webapp/start-webapp.bat:13`）；README 里所有「打开页面」都指 8765。
- 验收/并跑时常用 **8799**（`python webapp/server.py --port 8799`），目的是不和日常在跑的 8765 抢端口。看到 docs 里写 8799，说的是这个验收实例，不是另一个版本。
- 老项目 8765 那套有独立历史，**只读，不要改**。

## 跑测试

```bash
python tests\run_all.py                 # 全跑
python tests\run_all.py --only lanes,webapp   # 只跑两类
python tests\run_all.py --list          # 只看清单
python tests\run_all.py -q              # 只打失败明细 + 汇总
```

- 规模：**287 项（2027-01-01 计），约 30 分钟**。分类：pipeline / script / stage / image / video / finalize / model / webapp / canvas / lanes / skills。
- **真机项必须先设 `NODE_PATH`**，否则 `require('playwright')` 失败，测试会 `rc=1` 且断言全成 `None`（看起来像代码坏了，其实是环境）：

```powershell
$env:NODE_PATH = '<playwright 所在的 node_modules 目录>'
```

- 常年红（与本机环境相关，不是回归）：`selftest_qc_timeout_resume`、`selftest_outline_token_budget`、`selftest_grade_concat`、`selftest_video_p1`、`selftest_video_theme_and_ref_fallback`、`selftest_model_manifest`、`selftest_p15_fallback`、`canvas/selftest_api`、`selftest_canvas_writeback`、`selftest_writeback_impact`。另有间歇项 `selftest_video_async_e2e`（挂在「回调接收端回 2xx」）与 `selftest_p165_batch` 的分段账时序项。

## 环境变量（默认路径不写死本机）

| 变量 | 作用 | 不设时 |
|---|---|---|
| `SHUOHAO_AI_ROOT` | 本机 AI 资产根（MuseTalk、lipsync-env、ffmpeg 便携版等） | 按脚本位置上溯推导 |
| `SHUOHAO_SKILLS_DIR` | 技能目录 | `<项目根>/skills` |
| `LANES_ROOT` | 项目根（测试用） | 按测试文件位置上溯 |
| `FFMPEG_BIN` | ffmpeg 可执行文件 | `vendor/ffmpeg/` → `ffmpeg-static` → 系统 PATH |
| `ELECTRON_USERDATA` | 桌面壳数据目录（缓存清理脚本用） | 系统默认用户数据目录 |

## 脱敏与公开准备

这个仓库将来可能给别人看，所以有两道硬闸：

1. **代码里不许固化作者本机路径**：默认目录一律「环境变量优先 + 相对项目根推导」（`scripts/finalize.py`、`scripts/scene_render_pw.js`、`webapp/lanes/persona_lib.py` 都已按这个改）。
2. **报告过脱敏闸门才算完成**：正文 ≥1000 汉字；六类敏感串（作者用户名、Windows 用户目录、项目根旁的 AI 资产根、工作盘、本地回环地址、Electron 的 AppData 路径）命中数必须为 **0**。具体词表以项目内检查脚本为准（`tests/lanes/` 与 `tests/webapp/` 里各有一份，改词表要几处一起改，别只改一处）。代码里本地服务绑定回环地址属正常工程写法，在报告口径里要单独说明。

## 硬性约定

- 产物只写项目内 `output/`；密钥走环境变量或 `webapp/credentials.json`（加密），**不进镜像不进 git**。
- 任务状态只写 `webapp/.jobs/jobs.db`（SQLite 唯一数据源）；`.jobs/*.json` 是双保险镜像，不再当权威。
- 测试统一放 `tests/<分类>/`，技能包自带自测由同一入口调用。
- 依赖解析可移植：`FFMPEG_BIN` → `vendor/ffmpeg/` → `ffmpeg-static` → 系统 PATH。

## 文档

| 文档 | 内容 | 最后更新 |
|---|---|---|
| **[docs/README.md](docs/README.md)** | 190+ 篇批次报告的分类索引（按「我要查什么」找，不按编号找） | 2027-01-01 |
| [USAGE.md](USAGE.md) | 老 12 步管线的完整使用说明、多模型配置中心、故障排查（**尚未覆盖 /lanes 支路**） | 2026-12-17 |
| [tests/README.md](tests/README.md) | 测试分类与写法约定（**项数与耗时已过期，以本 README 的 287 项/30 分钟为准**） | 2026-12-21 |
| [INTEGRATION.md](INTEGRATION.md) | Phase 1–6 历史设计决策（截至 2026-11-26，此后改动见 `docs/P*.md`） | 2026-11-26 |
| [docker/README.md](docker/README.md) | Docker 部署定义（本机未装 Docker，纯定义文件） | — |
| [skills/\*/SKILL.md](skills/) | 各技能内部文档 | — |

## 许可与署名

内置的 `skills/` fork 自开源项目 [shuohao-skills](https://github.com/eternityspring/shuohao-skills)，感谢原作者。本仓库代码与技能改动均按 **Apache License 2.0** 分发：许可全文见 [LICENSE](LICENSE)，原作者署名与改动声明见 [NOTICE](NOTICE)。

fork 之后新增了 character-qc / character-refs / novel-staging / shot-recipes，并改动了质量门、修复端与报告面板，这些改动同样适用 Apache 2.0。
