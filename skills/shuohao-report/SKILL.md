---
name: shuohao-report
version: 2.0.0
description: |
  把 shuohao-skills 五段产出（大纲 / 角色 / 美术 / 剧本 / 分镜）的报告合成一张单页 HTML：
  左侧导航切换面板，有哪几段就出哪几个面板。样式与脚本作用域隔离，图片路径自动重算。
  注意：staging（开场站位）不进合成报告，上游 2.x report 只合 5 个面板。
  触发词：合并报告、合成单页、五段总报告、merged report。
  零依赖、零 API key，用当前会话额度。
allowed-tools:
  - Read
  - Write
  - Bash
  - Glob
triggers:
  - shuohao-report
  - 合并报告
  - 合成单页
  - 五段总报告
  - merged report
metadata:
  license: Apache-2.0
  requires:
    bins:
      - node          # >= 18，只用标准库，无 npm 依赖
---

## shuohao-report

把 `novel-outline` / `novel-characters` / `novel-art` / `novel-script` / `novel-storyboard` 各自产出的 `*-report.html` 背后的 JSON 合成**一张单页报告**。它是组装器，不是独立流水线：调各 skill 的 `render --html` 拿产物再拼装，五段产出不动一行。图片路径重算时 `src` / `data-img` / `data-src` / `poster` / **`data-full`**（缩略图协议的原图位）一并重定位。

> **staging 不在此列**——上游 2.x report 只合 5 个面板（大纲/角色/美术/剧本/分镜）。staging 报告独立存在，不参与合成。

`{baseDir}` = 本文件所在目录。脚本：`{baseDir}/scripts/report.mjs`（零依赖，`node` 直接跑）。

### 用法

```bash
# 方式一：按 demo 目录约定自动发现五份 json
# （目录约定：outline/ characters/ art/ script/ storyboard/ 五个子目录各放一份 <剧名>-*.json）
node {baseDir}/scripts/report.mjs --from <demo目录> --out report.html

# 方式二：逐个指定
node {baseDir}/scripts/report.mjs \
  --outline <demo>/outline/<剧名>-outline.json \
  --cast <demo>/characters/<剧名>-cast.json \
  --art <demo>/art/<剧名>-art.json \
  --script <demo>/script/<剧名>-script.json \
  --storyboard <demo>/storyboard/<剧名>-storyboard.json \
  --out report.html
```

- **有哪几段就出哪几个面板**：只跑了角色那一段就只有一个面板，不报错
- 注意：分镜的 `storyboard/` 目录里，段文件夹（`E01-01/` 等）必须与报告 html **同级**，不能多套一层目录，否则报告里的图会静默变成「未生成」占位

### 产物

单页 `report.html`：默认一次显示一个面板（五份加起来近六十万字符），左下角「平铺全部」展开所有面板，数字键 `1`–`5` 切换面板，`#pane-script` 这样的深链可直接分享某一屏。`Cmd/Ctrl+F` 在平铺模式下全局搜索。

### 自测

```bash
node {baseDir}/scripts/report-selftest.mjs   # 92 项断言，不起浏览器
```

## 排障（WorkBuddy 沙箱环境）

- **运行后无输出、退出码 0 但不生成文件**：沙箱下 `process.argv[1]` 可能与直接运行不同，导致 `isMainModule()` 返回 false 静默跳过 main。解决：复制 report.mjs，把末尾 `if (isMainModule()) {` 改为 `if (true) {` 再运行副本。
- **副本必须放在本 skill 目录（scripts/ 同级或 skills 根下）运行**：脚本内的 `skillsDir` 由文件位置相对推导，放别处会找不到各段渲染器。
- **发现逻辑误选 seed 底稿**：各段目录里的 `script.json` / `art.json` / `storyboard.json`（seed 产物）会被误认为成稿输入，先移到 `_workdir/` 或改名。
- **合并报告里图片显示"尚未出图/未生成"**：先核对文件名是否严格符合各渲染器的图名约定——novel-art 按 `images/<slug(场景或道具中文名)>-sheet.png`（slug：中文保留、`·`/空格转 `-`），novel-storyboard 帧图按 `<段号>/f<切序>.png`（如 `E01-01/f1.png`），且均以 JSON 所在目录为 CWD 查找。手动生成图片后必须按约定重命名（勿用 S01、f1 之外的自造名），否则报告判为未出图。
