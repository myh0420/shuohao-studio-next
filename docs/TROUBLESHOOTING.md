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

### 新增「可选挂载门」默认必须关
**解法**：抽可导出纯函数，优先级 `显式 --no-X > --X/--fix > env > 默认关`；`--fix` 必须打开；生成链**显式传参**不吃 CLI 默认值。**门数断言用相对差值**，别硬编码门数。

### 多 key 池失败账本
`scripts/keypool_ledger.py`（两份 KeyPool 共用纯标准库实现）：只存 `sha256(key)[:16]`；401/403→3600s、429→retry_after/1800s、5xx 连败2→30s、网络/未知连败3→60s，成功即 pop；全池冷却兜底取最早到期、**绝不返回空串**（空 key 会让整段跳过）。
**只记直连、经网关不记**：`_http`（provider_gen.py 上游唯一出口）从 Authorization 头反推 key；免 key 网关占位 `local`/`__keyless__`/`__local_gateway__` 不带真 key → 天然不记，零调用点改动。

---

## 前端类

### 详情弹窗刷新须自持定时器
**信号**：切页后弹窗停止刷新。
**解法**：弹窗是全局浮层，不能挂 `core.js::jobsTimer`（切页即停），用 `_detailTimer`（`jobs.js::start/stopDetailPolling`，2s fetch → refreshDetail）。
`checkAppBuild()` busy **绝不能含「有任务在跑 / currentJobId 残留」这类长期态**（→永久 busy，新版推不下去）。vm 测顶层 `let` 需注入 `window.__bridge`。

### 构建号两处同改
`webapp/static/core.js::APP_BUILD` 与 `webapp/static/app-build.json::build` 必须一致。只改 json → 旧页面不重载。测试**禁止硬编码构建号**（用 `__NEWER_BUILD__` 哨兵）。

### 本机 Electron
须同时 `app.setPath('sessionData')` + `--disk-cache-dir` + `--user-data-dir`（只重定向 userData 不够）；`target=_blank` 须显式开子窗口（`setWindowOpenHandler` 返回 `deny` 什么都不做，`main.js` 用 `routeWindowOpen/openAuxWindow` 修好）。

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

---

## 环境路径类

### 「安装目录下有用户项目目录」更新警告
**信号**：WorkBuddy 升级时提示安装目录下有用户项目目录。
**解法**：**误报**。数据在 `E:\mayuh\.workbuddy`（经 junction），卸载不丢。

### 自定义模型配置
`E:\mayuh\.workbuddy\models.json`（用户级，junction 落 E 盘）：**纯数组** schema `[{id,name,vendor,apiKey,url,...}]`；写成对象 `{"models":[...]}` 会在应用重载时被重置为 `[]`（模型不出现）。项目级 `<workspace>/.workbuddy/models.json` 同格式、优先级更高。
