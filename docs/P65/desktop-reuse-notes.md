# 桌面壳打不开的两层原因（排障记录）

## 现象

双击 `webapp/start-desktop.bat` 后弹两个错误框，内容分别是：

1. 「Web 服务启动失败 / 40s 内 http://127.0.0.1:8765 未就绪」；
2. 附带一行「ⓘ 已有一个 Web 服务实例在运行（.jobs/server.lock 被占用）。本进程直接退出，避免误标运行中的任务、双写 jobs.db 或抢占同一产出目录。」

同时命令行里 8799 的服务一直正常。

## 第一层：端口写死，锁却是目录级的

`webapp/electron/main.js` 原来 `const PORT = 8765;`，而桌面壳的服务探测与拉起都围绕这个数。

`webapp/server.py` 的单实例锁是 `try_singleton_lock(JOBS_DIR / "server.lock")`——**锁在 `.jobs/` 目录上，与端口无关**。一个 webapp 目录只允许一个 server 进程，取锁失败时打印那两行然后直接 `return`，进程退出。

于是：命令行用 8799 常驻 → 桌面壳仍去 8765 自己拉一个 → 新进程抢不到锁秒退 → 8765 永远不亮 → 等满 40 秒弹框。**换端口并不能解决**，因为冲突不在端口，在目录。

## 第二层：健康检查探错了端点

把端口改对之后还是失败。原因是 `checkHealth()` 探的是 `/api/jobs`，超时 1.5 秒。

实测这台机器（408 条任务）：

| 端点 | 耗时 |
|---|---|
| `/api/jobs` | 2993ms（冷启动后 4985ms） |
| `/api/lanes` | 1346ms |
| 新加的 `/api/ping` | 3.5ms |

也就是说，**服务明明活着、端口也对，健康检查仍会判成"没起来"**，然后照样去 spawn 一个抢不到锁的子进程。健康检查付了业务查询的代价，这是设计错误。

## 改了什么

| 文件 | 改动 |
|---|---|
| `webapp/electron/main.js` | `resolvePort()`：端口顺序 env `SHUOHAO_DESKTOP_PORT` → `local-config.json` 的 `port` → 8765；启动打一行「服务端口 X（来源：…）」；`checkHealth` 改探 `/api/ping`，超时 1500→3000ms；`serverProc` 在等待期内以 code 0 退出时，**立刻**弹「这个目录已有一个实例在跑」并退出，不再干等 40 秒；日志文案里的 8765 改成动态 `PORT` |
| `webapp/server.py` | 路由表加 `('exact', '/api/ping', '_h_get_ping')`，紧挨 `/api/jobs` |
| `webapp/handlers_config.py` | 新增 `_h_get_ping`：只回 `{ok: true, pid}`，不扫目录、不读 jobs.db、不序列化任务 |
| `webapp/electron/local-config.json` | 加 `"port": 8799`（本机配置，含 Python 绝对路径，换机器要改） |

## 验证

- `node --check main.js` 通过；`server.py` / `handlers_config.py` AST 解析通过。
- 冒烟：`electron . --smoke` → 日志 `[REUSE] 复用已有 8799 服务（不新建进程，退出时不清理它）`、`被复用服务 PID = 29452`、`did-finish-load http://127.0.0.1:8799/`、`SMOKE_OK`，退出码 0。
- 真实入口：按用户路径启动 `webapp/start-desktop.bat` → 台账 `[2] cwd=…\webapp\electron`、`[3] electron.exe found`（不再 npm install）、`[4] launching electron via launch-desktop.vbs`，窗口进程存活、标题「木鱼工作室 · 支路工作台」，`pageerror` 无。
- 全量回归 `--only lanes,webapp`：**104 项通过 / 0 失败 / 399.0 秒**。

## 两个附带发现

1. **桌面壳和浏览器是同一份 `.jobs`**。复用的是同一个 server 进程，所以桌面里看到的任务、台账、时长徽标和浏览器完全一致——这正好是想要的效果，也意味着**不能指望靠开多个实例来隔离**。
2. **窗口落在 `/lanes`**（支路工作台），因为前端记住了上次的页面。`BASE` 加载的是 `/`，但页面自身会跳回上次的支路；要回主站得点右上角「← 回主站」。这不是本次改动引入的，属于既有的"记住上次位置"行为。

## 教训

- 判"服务活没活"要用只读、零 IO 的探针，别拿业务接口当代价——业务接口会随数据量变慢，而健康检查的超时是固定的。
- 「已经有一个实例在跑」这类冲突，应该**立刻**报，而不是用 40 秒超时兜底。超时只能证明"没就绪"，证明不了"为什么没就绪"。
- 端口可配之前，桌面壳与命令行是互斥的；可配之后两者共存，前提是**指向已经在跑的那个进程**而不是再起一个。

---

# 追加（并入本批）：退出码才是「为什么没起来」

上面第一层修复留了个尾巴，是用户点出来的，值得单独记一段——因为它属于"修了一半反而更会误导人"的那类。

## 原来的样子

`server.py` 抢锁失败时是 `print(...)` 然后 `return`：

```python
if not init_runtime():
    print("ⓘ 已有一个 Web 服务实例在运行（.jobs/server.lock 被占用）。")
    print("  本进程直接退出，……")
    return
```

`main()` 是 `if __name__ == '__main__': main()` 调起来的，`return` 之后解释器正常结束，**进程退出码是 0**。于是父进程只拿到一个 0——0 的意思是"它走了"，不是"它为什么走"。

`main.js` 那侧当时写的是：

```js
while (!(await checkHealth())) {
  if (!serverProc || Date.now() > deadline) { ...弹「40s 内未就绪」... }
}
```

`serverProc` 只在这个进程被 `killServer()` 清掉时才变 null，子进程自己退了它照样是个对象。所以 `!serverProc` **永远为假**——这一支是死代码，实际只能靠 `deadline` 兜底，也就是等满 40 秒。

这次把等待期内的 `exit` 事件接上了（`bootWaiting` 为真时立刻弹框），确实不再干等。但只做到这一步仍然不够：`server.py` 还是出 0，`exit` 处理器只能对所有"启动期退出"给同一个结论——**「锁被占用」**。而依赖缺失、端口被别的程序占、初始化异常同样会在启动期退出，全都会被说成"已有一个实例在跑"，把人往完全错的方向带。

## 现在

三处改动：

| 文件 | 改动 |
|---|---|
| `webapp/server.py` | 模块级 `EXIT_LOCK_HELD = 3`；抢锁失败分支改成 `sys.stdout.flush()` + `sys.exit(EXIT_LOCK_HELD)`。flush 是必须的：stdout 是管道，不是终端，缓冲没冲掉的话父进程拿到的错误框里就是空的 |
| `webapp/electron/main.js` | `const EXIT_LOCK_HELD = 3`（与 Python 端同数）；`exit` 事件按 `code === EXIT_LOCK_HELD` 分两支：3 → 「这个目录已有一个实例在跑」（补了"这条独占是目录级的、与端口无关"）；其它 → 「启动即退出（code N），不是锁被占」并列出三个查法；新增 `serverExited`，`startServer()` 每次拉起时重置 |
| `webapp/electron/main.js` | 40 秒循环的 `!serverProc` 换成 `serverExited || Date.now() > deadline`。保留 deadline：`serverExited` 只覆盖"它明确退了"，万一卡在 import 阶段既没退也没监听，仍然要有个上限 |

退出码约定就此固定下来：**0** 正常结束，**3** 锁被占用（不是故障，是目录级独占），**其它非 0** 真的启动失败。

## 实测

同一个 webapp 目录，8799 正在跑并占着 `.jobs/server.lock`：

| 场景 | 退出码 | 从 spawn 到判定 | 落到哪一支 |
|---|---|---|---|
| 旧版（`return`） | 0 | 40 000ms（等超时） | 「40s 内 8765 未就绪」——错线索 |
| 新版：锁被占 | **3** | **754ms** | LOCK_HELD →「这个目录已有一个实例在跑」 |
| 新版：真崩了（喂了个非法 `--port`） | **2** | **856ms** | STARTUP_CRASH →「启动即退出，不是锁被占」 |

两条分支都用真实进程跑过，不是照着文案推的。命令行侧直接跑第二实例也是同样的结果：`exitcode=3 elapsed=0.63s`。

真机也验证了一遍：把 `SHUOHAO_DESKTOP_PORT` 指到没人用的 8815（这样桌面壳一定会自己 spawn 一个 server），走真实的 `start-desktop.bat` 入口——**3.3 秒**后弹出「Web 服务没起来：这个目录已有一个实例在跑」，正文第一行是 `python server.py 以 code 3 退出：.jobs/server.lock 被占用。`，下面接"目录级、与端口无关"和两条办法，最后把 server 的 stdout 原样贴出来。旧版这里是 40 秒后弹一句「40s 内未就绪」。

顺带修掉一个小坑：那段文案里原本写了 `**目录级**`，而 `dialog.showErrorBox` 是原生 MessageBox，不认 Markdown，星号会原样显示成 `**目录级**`。截图一出来就看见了——这类"作者以为在写文档、其实在写字符串"的错误，只有真机截图能抓到。

## 守住它

新增 `tests/webapp/selftest_boot_exitcode.py`，**21 项**：

- 静态：两端常数都必须是 3 且相等（改一处漏一处就红）；抢锁失败分支里**不许再出现裸 `return`**（那正是退出码 0 的来源）、必须有 flush；`EXIT_LOCK_HELD` 必须是模块级常量。
- 静态：`main.js` 里必须有 `code === EXIT_LOCK_HELD` 分支、锁文案要点明"目录级 / 与端口无关"、另一支必须明说"不是锁被占"；不许再有 `!serverProc` 死条件，且 deadline 不能被删。
- 运行期：真起一个第二实例（锁空闲时测试自己先持有，已被占用时直接用现成的），要求退出码 **3**、**15 秒内**退出、原因出现在 stdout。

全量回归 `--only lanes,webapp`：**106 项通过 / 0 失败 / 339.1 秒**（P68 是 105 项）。

## 这一条的一般化

「进程以 0 退出」是最容易被当成"正常"的信号，也是最没信息量的信号。凡是**子进程的死亡本身就是一条消息**的场景（单实例锁、前置依赖探测、预检失败），退出码必须自己定义，并且父子两端认同一个数——否则父进程只能靠超时和文案去猜，而猜错比不知道更贵。

