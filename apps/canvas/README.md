# 分镜画布（Toonflow 式无限画布）

shuohao-studio-next 的 Phase 3 产物：把 `novel-storyboard` 的分镜、`character-refs` 的 cast，
铺到一张可平移 / 缩放的无限画布上，像 Toonflow 那样拖卡片、连镜头、贴角色。
**独立于 OpenMontage**——是单独的桌面 / Web 画布新品，不是 OpenMontage 的前期编排插件。

## 架构（双形态，同一份引擎）

```
src/canvas-core.js            框架无关画布引擎（坐标变换 / 命中测试 / 图构建 / 渲染 / 交互 / 连边改序）
src/orientation-core.js       方位 / 站位纯逻辑（交互检视器与静态报告共用同一份）
src/staging-core.js           站位数据构建
src/staging-overlay.js        站位叠加层
src/sample-data.js            《尘镜归墟》演示数据（服务不可用时的回退）
src/main.js                   浏览器版接线（数据源下拉 + cast/scene 栏 + 检视器 + 工具栏 + 写回）
server.py                     只读数据服务：/api/runs + 同源静态关键帧（不碰 8765）
render-orientation-report.mjs 第⑧步静态方位报告渲染器（单文件全内联，双击即看）
index.html                    免构建浏览器入口
electrobun/                   Electrobun 桌面壳（React 19 窗口，复用同一份 canvas-core）
```

画布引擎写成**框架无关 ES 模块**：浏览器用 `main.js` 直接挂，Electrobun 用 `app/window.tsx`
（React 19）挂同一份。逻辑只有一份，桌面 / Web 完全一致。

## 跑起来

### 浏览器版（本机即可验证，无需 Bun）
```bash
cd apps/canvas
python server.py --port 8080
# 打开 http://127.0.0.1:8080/
```
页面顶部「数据源」下拉自动列出 `output/run-*` 真实 run（按修改时间倒序）。选中即加载该 run
的 `storyboard/board.json` + `characters/cast.json`，每个 segment 一个节点、按镜头顺序连边、
节点右上贴该段第一张关键帧缩略图；角色 ID（C04 等）按 cast.json 映射成名字。
左侧点角色 / 场景可聚焦，检视器可打开该段关键帧；工具栏可缩放 / 复位 / 导出导入 JSON
（localStorage **按 run 隔离**自动存，切 run 不会串位）。

直接用 `python -m http.server` 或 `file://` 打开时没有 API，会自动回退 `sample-data.js` 演示数据
（顶部数据源下拉隐藏），老用法仍可用。

### 只读 API（画布服务内，不碰 8765）
| 端点 | 返回 |
|---|---|
| `GET /api/runs` | `[{id,label,episodes,segments,frames,mtime,...}]`，按修改时间倒序 |
| `GET /api/runs/<id>` | `{runId,source,board,cast,frames:[...],hasStaging,staging}`；staging 是唯一空间真相源，缺失给 `null` 不伪造 |
| `GET /output/<run>/frames/...` | 同源关键帧静态图（缩略图优先，直接给 `<img>` 用） |
| `POST *` | 405 —— 本服务**只读**，不写回 storyboard、不改 run（写回走 8765，见下） |

服务只暴露画布目录与 `output/`，带 `../` 穿越防护；即使误操作也改不了 8765 的流水线数据。

### 方位检视器（第⑧步静态产物，双击即看）
`render-orientation-report.mjs` 由流水线第⑧步自动调用，产出
`<run>/staging/orientation-report.html`：**单文件全内联**（`orientation-core.js` + board/staging JSON），
页面内 `fetch` / `type="module"` 计数为 0，`file://` 双击即出图，**不依赖 8087 画布服务**。
缺 staging 时出简版，不报错。交互式检视器仍走画布服务，两者共用同一份 `orientation-core.js`。

### 桌面版（Electrobun，需 Bun 环境构建分发）
```bash
cd apps/canvas/electrobun
bun x electrobun dev             # 开发预览
bun x electrobun build           # 产出可分发包（Windows 用 WebView2，已确认 SwiftShader 兜底白屏）
```
> 本机（Win + Node 22.22.2、无 Bun）跑不了 Electrobun，但源码齐备；迁到有 Bun 的机器即可构建。
> WebView2 GPU sandbox 与老显卡不兼容时，按 OmniStudio 移植经验加 `--use-gl=swiftshader` 兜底。

## 自检
```bash
# 测试已集中到项目 tests/ 下，统一入口（无需进 apps/canvas）
python tests/run_all.py --only canvas       # 画布类：canvas-core 纯逻辑 + 写回链路
python tests/run_all.py -q                  # 全量回归
```

## 写回 storyboard（连边改镜头顺序）
画布服务（8080/8087）刻意只读；写回走**主链路 8765** 的 `POST /api/storyboard/save`：

1. 从任一 segment 节点**右侧橙色圆点**拖到目标节点 → 建立顺序边（如把第 3 镜拖到第 1 镜后 → `01→03→02`）。
   每个节点最多一进一出；分叉/断链时按钮禁用并提示，不写回。
2. 点顶部「写回 storyboard」→ 画布把**重排后的完整 board**（segment 的 cuts/dlg/机位等镜头内容原样保留）
   POST 到 8765。8765 校验段数/镜头 id 不变、该 run 无任务在跑，才原子写 `board.json`（`os.replace`）。
3. 写回后自动重渲染第⑧步报告（分镜 / 方位 / 汇总），并落一份
   `storyboard/writeback-impact.json` 影响清单：报告顶部常驻「写回后待处理」面板据此分两行显示
   **需重拼合集**的集号与**需重出关键帧/视频**的段号。纯换序只影响按 board 顺序拼接的合集，
   单段 mp4/png 按 segment id 命名、不受影响；镜头内容（cuts / 对白 / 机位）改了的段才需重出。
4. 点画布顶部「重拼受影响集」→ `POST /api/reconcat` 只重编码清单里需重拼的集
   （`only_eps` + `keep_other_manifest=True`，其他集清单原样保留），处理完清掉对应 action 并重渲染报告。

前置条件：8765 主链路已启动（画布本身不用为写回改动）。跨域仅限本机 `127.0.0.1`/`localhost`
与 `file://`，外站 Origin 一律拒绝。

## 接下来可接
- ~~从真实 run 灌图~~ ✅ 已完成（只读 API + 真实 board/cast/frames）
- ~~拖拽连边手动改镜头顺序，反向写回 storyboard JSON~~ ✅ 已完成（主链路 8765 写回）
- ~~写回后重拼受影响集~~ ✅ 已完成（影响清单 + 画布「重拼受影响集」按钮）
- ~~方位检视器作为第⑧步静态产物~~ ✅ 已完成（`staging/orientation-report.html`，双击即看）
- 节点双击打开该 segment 的分镜表 / 圣经卡对照
- 写回后自动触发受影响集的关键帧/视频重出（当前只重渲染报告 + 提示，重出仍走报告「重出」按钮）
- character-qc 的漂移结论在节点上挂红/黄/绿角标
- 接 usage 记账后，在检视器显示该段成本
