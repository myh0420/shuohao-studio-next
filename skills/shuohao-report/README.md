[![中文](https://img.shields.io/badge/%E4%B8%AD%E6%96%87-8b1a1a?style=for-the-badge)](README.md)
[![English](https://img.shields.io/badge/English-f2e3e3?style=for-the-badge&labelColor=f2e3e3&color=b07070)](README.en.md)
[![关注作者 X](https://img.shields.io/badge/%E5%85%B3%E6%B3%A8%E4%BD%9C%E8%80%85-%40eternityspring-b07070?style=for-the-badge&labelColor=8b1a1a&logo=x&logoColor=f2e3e3)](https://x.com/eternityspring)

# shuohao-report

把五段产出（大纲 / 角色 / 美术 / 剧本 / 分镜）各自的 `*-report.html` 背后的 JSON，**合成一张单页报告**：
左侧导航切换面板，有哪几段就出哪几个面板。样式与脚本作用域隔离，图片路径自动重算
（`src` / `data-img` / `data-src` / `poster` / **`data-full`** / **`href`** 全部跟着重定位——`data-full` 是缩略图协议里
原图的存放位，丢了它灯箱就只能看缩略图；`href` 是 QC 缩略图点开看原图的入口）。

它是**组装器，不是独立流水线**——调各 skill 的 `render --html` 拿产物再拼装，五段产出不动一行。
**零依赖、零 API key**，用的是当前会话额度。

> **staging（开场站位）不在此列**——上游 2.x report 只合 5 个面板（大纲 / 角色 / 美术 / 剧本 / 分镜）。
> staging 报告独立存在，不参与合成。

## 用法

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

**可选挂载**：`--qc <qc-results.json>` 挂漂移面板（每条带待检帧 vs 基准卡缩略图）；
`--impact <writeback-impact.json>` 挂「写回后待处理」面板（需重拼的集 / 需重出的段）；
`--warnings <run-warnings.json>` 挂执行告警；`--roll-call` / `--no-roll-call` 显式指定分镜点名制三门开关
（优先级 cfg > env > 默认开，不传会用 CLI 默认值导致已检三门误显示「未检」）。

- **有哪几段就出哪几个面板**：只跑了角色那一段就只有一个面板，不报错。
- 分镜的 `storyboard/` 目录里，段文件夹（`E01-01/` 等）必须与报告 html **同级**，不能多套一层目录，
  否则报告里的图会静默变成「未生成」占位。

## 产物

单页 `report.html`：默认一次显示一个面板（五份加起来近六十万字符），左下角「平铺全部」展开所有面板，
数字键 `1`–`5` 切换面板，`#pane-script` 这样的深链可直接分享某一屏。`Cmd/Ctrl+F` 在平铺模式下全局搜索。
顶部三块常驻面板（不随分栏切换消失）：执行告警、写回后待处理、QC 摘要。QC 面板图片相对 run 根解析；
⑩ 在 ⑧ 之后跑，流水线会在 QC 收尾后补渲染一次总报告把 QC 面板带上。
左下角「平铺全部」下方自动挂 **🗺 方位检视器** 入口：检测到 `staging/orientation-report.html` 就出相对链接，
第⑧步先产方位报告后产总报告，所以正常跑完的报告都有；file:// 双击可用、不依赖 8765。

## 与出图引擎的关系

本 skill **只做组装，不出图、不调模型**。报告里显示的图片是否「已生成」完全取决于磁盘上有没有符合图名
约定的文件，与出图用的是哪家引擎无关（`config/models.json` 的 `image_profile` / `video_profile`
只影响谁去生成这些图，不影响本 skill 如何找它们）。

## 自测

```bash
node {baseDir}/scripts/report-selftest.mjs   # 166 项断言，不起浏览器
```

## 排障（WorkBuddy 沙箱环境）

| 问题 | 原因 | 解决 |
| --- | --- | --- |
| 运行后无输出、退出码 0 但不生成文件 | 沙箱下 `process.argv[1]` 与直接运行不同，`isMainModule()` 返回 false 静默跳过 main | 复制 report.mjs，把末尾 `if (isMainModule()) {` 改为 `if (true) {` 再运行副本 |
| 副本放别处跑不起来 | 脚本内的 `skillsDir` 由文件位置相对推导 | 副本必须放在本 skill 目录（`scripts/` 同级或 skills 根下）运行 |
| 发现逻辑误选 seed 底稿 | 各段目录里的 `script.json` / `art.json` / `storyboard.json`（seed 产物）会被误认为成稿输入 | 先移到 `_workdir/` 或改名 |
| 合并报告里图片显示「尚未出图 / 未生成」 | 文件名不符合各渲染器的图名约定 | novel-art 按 `images/<slug(场景或道具中文名)>-sheet.png`（slug：中文保留、`·`/空格转 `-`），novel-storyboard 帧图按 `<段号>/f<切序>.png`（如 `E01-01/f1.png`），且均以 JSON 所在目录为 CWD 查找。手动生成图片后必须按约定重命名（勿用 S01、f1 之外的自造名） |

## 文件结构

```
shuohao-report/
  SKILL.md                        技能定义与触发词
  README.md / README.en.md        本文档（中 / 英）
  scripts/report.mjs              主脚本（零依赖，node >= 18）
  scripts/report-selftest.mjs     166 项断言自测
```
