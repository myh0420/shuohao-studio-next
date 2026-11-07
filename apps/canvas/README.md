# 分镜画布（Toonflow 式无限画布）

shuohao-studio-next 的 Phase 3 产物：把 `novel-storyboard` 的分镜、`character-refs` 的 cast，
铺到一张可平移 / 缩放的无限画布上，像 Toonflow 那样拖卡片、连镜头、贴角色。
**独立于 OpenMontage**——是单独的桌面 / Web 画布新品，不是 OpenMontage 的前期编排插件。

## 架构（双形态，同一份引擎）

```
src/canvas-core.js   框架无关画布引擎（坐标变换 / 命中测试 / 图构建 / 渲染 / 交互）
src/sample-data.js   《尘镜归墟》演示数据（cast + storyboard）
src/main.js          浏览器版接线（左侧 cast/scene 栏 + 右侧检视器 + 工具栏）
index.html          免构建浏览器入口（直接双击 / 静态服务器打开）
electrobun/         Electrobun 桌面壳（React 19 窗口，复用同一份 canvas-core）
```

画布引擎写成**框架无关 ES 模块**：浏览器用 `main.js` 直接挂，Electrobun 用 `app/window.tsx`
（React 19）挂同一份。逻辑只有一份，桌面 / Web 完全一致。

## 跑起来

### 浏览器版（本机即可验证，无需 Bun）
```bash
cd apps/canvas
python -m http.server 8080      # 或任意静态服务器
# 打开 http://localhost:8080/
```
操作：滚轮缩放（对准光标）、拖空白平移、拖卡片移动、双击加便签。
左侧点角色 / 场景可聚焦；工具栏可放大 / 缩小 / 复位 / 导出导入 JSON（localStorage 自动存）。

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
cd apps/canvas && node selftest.mjs     # 纯逻辑单测（坐标变换 / 命中 / 图构建）
```

## 接下来可接
- 从 `novel-storyboard` 真实导出的 `manifest.json` 自动灌图（现已用 sample-data 演示）
- 节点双击打开该 segment 的分镜表 / 圣经卡对照
- 拖拽连边手动改镜头顺序，反向写回 storyboard JSON
- character-qc 的漂移结论在节点上挂红/黄/绿角标
