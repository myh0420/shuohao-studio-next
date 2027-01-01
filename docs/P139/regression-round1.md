# P139 全量回归：两轮对照

第一轮的日志被第二轮的 `regression.log` 覆盖了，这份补记第一轮的事实与修法（数字取自当时的终端输出，失败项是 `✗` 行原文）。

## 第一轮：176 项，174 通过，2 失败（共 3 条断言）

| 测试 | 失败项 | 原因 |
|---|---|---|
| selftest_p80_batch | 前端每个 /api/jobs 调用都带口径 | 新接口挂在 `/api/lanes/jobs/warm-screen`，前端请求行不含口径字面量 |
| selftest_p81_batch | 没有归不了类的 jobs 路由 | 同一路径：`jobs` 前缀的路由都要在分类表里写清支路口径 |
| selftest_p81_batch | 换支路先清空旧列表 | 改成骨架时把「先清空 listHint」并进了写新文案，那一步在源码里看不见了 |

## 修法（全部改代码，没有改断言）

1. 接口改名：`/api/lanes/jobs/warm-screen` → `/api/lanes/warm-screen`。它补的是摘要字段，不是列表口径的一部分，挂在 `jobs` 前缀下本来就不对。
2. 同上，一处改动解两条。
3. `switchLane` 里把清空写回来：先 `$('listHint').textContent = ''`，再写「正在切到「X」…」。两件事分开，保留 P81 立的规矩。

## 复跑

- `selftest_p139_batch`：107 过 / 0 挂
- `selftest_p80_batch`：88 过 / 0 挂
- `selftest_p81_batch`：35 过 / 0 挂
- 全量（第二轮）：**176 项通过，0 失败，1111.4 秒**
