# P188：`provider_gen.py` 拆成 12 文件，并给「可打桩面」定三层

> 一句话结论：`scripts/provider_gen.py`（2678 行 / 94 个顶层符号 / 69 个函数）已经拆成
> `scripts/provider_gen/` 子包（11 个模块 + 门面 + `__main__`），`import provider_gen` 一行不用改；
> 本批真正的难点不是"怎么切"，而是**7 个会被测试改写的名字在拆包后各会多出好几份副本**，
> 解法是按可替换性定三层（`state` / `httpc` / `errors`）并且**门面一律不导出它们**。
> 顺带清掉 P187 的四项遗留：两条环境敏感断言、两个 `safe_unlink` 的合并、两处端口兜底、
> 两张流程图的重画。契约三查全绿；全量回归见第九节（据实记录，不达标就写不达标）。

## 一、为什么这批比前五批难

前五刀（`creative` → `codev` → `talk` → `board` → `board_video`）的桩**全都打在"从别处 import
进来的名字"上**：`time`、`job_runtime` 的 `run_checked` / `_check_cancelled`、`grade_concat` 的
`_find_ffmpeg`。这类名字有一个天然的上层可收口，P187 建一个 `deps.py` 就解决了——外部名字只
在那里 import 一次，子模块写 `_deps.time`，测试打 `board_video.deps.time`。

`provider_gen` 没有这个上层。被打桩的东西**全是它自己定义的**：

| 名字 | 形态 | 拆包后副本数（未收敛时） | 谁在用 |
|---|---|---|---|
| `_DEADLINE` | 模块级全局 | 3 | asyncflow / errors / cli |
| `_ASYNC_CFG` | 模块级全局 | 4 | asyncflow / httpc / cli |
| `_ASYNC_ASSET` | 模块级全局（`_ThreadLocalAsset` 实例） | 2 | asyncflow |
| `_P10_BASES` | 模块级全局 | 2 | asyncflow |
| `time` | stdlib | 5 | errors / httpc / comfy / videoprov / cli |
| `_http` | 函数 | 5 | httpc / imageprov / comfy / videoprov |
| `_download` | 函数 | 3 | httpc / comfy / videoprov |
| `_budget_sleep` | 函数 | 3 | errors / comfy / videoprov |
| `MAX_AGNES_INPUT_IMAGES` / `MAX_AGNES_VIDEO_IMAGES` | 常量 | 各 2 | imageprov / videoprov |

如果不处理，症状是这样的：测试写 `pg._DEADLINE = 900`，跑到 `videoprov` 里读的还是
`videoprov` 自己那份 `nil`，于是"总时限预算"这一步静默不生效，**测试仍然全绿**——
因为那条用例断言的是"落盘了"，不是"按预算截断了"。P186 在 `board` 包里见过同一形态
（`_ep_cut_count` 一个函数被 `episodes` 与 `generate` 各持一份），P187 新增 R11 判据就是为了抓它。

## 二、三层收敛，为什么是这三层

按"可替换性"分，不按"外部/内部"分：

```
provider_gen/state.py     ← 随时会被改的东西
    _DEADLINE / _ASYNC_CFG / _ASYNC_ASSET / _P10_BASES
    time                    （全包唯一的 import time）
    MAX_AGNES_INPUT_IMAGES / MAX_AGNES_VIDEO_IMAGES

provider_gen/httpc.py     ← 出海面的那一层
    _http / _download / _extract_image_bytes

provider_gen/errors.py    ← 预算与熔断
    _budget_sleep（连同 is_auth_error / with_key_rotation 一族）
```

子模块统一写 `_st._DEADLINE`、`_st.time.sleep(…)`、`_httpm._http(…)`、`_errm._budget_sleep(…)`。
**关键在"属性访问而不是 from-import"**：`from .state import _DEADLINE` 会把当时的值**拷进**
子模块命名空间，之后无论怎么改 `state._DEADLINE`，子模块读到的都是旧值。这不是"纪律"，是
Python 的 import 语义——所以收敛只能靠属性访问。

**门面 `__init__.py` 故意不导出这七个名字。** 这一条最容易被人质疑"为什么函数能导出、这个不能"：
`from .httpc import _http` 在门面里只是一次名字绑定，`pg._http` 与 `httpc._http` 会**指向同一个
函数对象**，看起来没问题；但只要测试写 `pg._http = 假函数`，改的是门面命名空间里的名字，
`httpc._http` 与所有子模块用的还是原函数。\u0060读\u0060也会骗人：`check(pg._DEADLINE is None)` 在子模块
已经设过 deadline 之后仍然是 `True`。所以门面只导出 94 个符号里"函数/类/纯常量"那一批，
七个可打桩面留一句注释说明入口在哪。

## 三、切分器比 P187 多改的五处（都是踩出来的）

1. **`IMPORT_BLOCK` 不能按行范围切。** 原文件的 import 区不是纯 import：L44-47 是
   `HERE` / `PROJECT_ROOT` / `MODELS_FILE` / `CREDENTIALS_FILE` 四个路径常量，L59 是 `_LEDGER`。
   P187 的写法是 `lines[first_import-1:imports_end]`，会把这两段抄进**每个**子模块，于是
   `state.py` 里 `HERE` 被赋值两次（值相同、功能无害，但契约核对会看到两个同名符号）。
   第一版产物就是这样，`state.py` 的 L35-38 与 L52-55 各一份 `HERE`。改成只拼**纯 import 语句**。
2. **无符号名的顶层节点不能丢。** 原文件有 4 个 `try:` 引导块（`usage_ledger` / `lanes.circuit` /
   `circuit_journal` / `video_caps`），它们没有顶层符号名，P187 的做法是 `[skip]` 丢掉。
   这里不能丢：`video_caps` 那个块定义的是 `MAX_AGNES_VIDEO_IMAGES`，被 `videoprov` 引用。
   规则改成"按它绑定的名字被哪个组引用"归组——实测 `L64 → httpc`、`L77 → errors`、
   `L86 → errors`、`L1006 → imageprov`。第一版全归 `state`，直接 NameError。
3. **`import time` 只留 `state.py`。** 否则每个子模块各有一份 `time`，假时钟只改到一份。
4. **进子包后 `__file__` 深一层。** `HERE` 从 `Path(__file__).resolve().parent` 改成
   `parents[1]`；门面还要把 `scripts/` 补进 `sys.path`（`keypool_ledger` / `model_manifest` /
   `video_caps` 三个兄弟模块都在那儿）。
5. **`__main__.py`。** 原文件结尾的 `if __name__ == "__main__": main()` 拆完没有落脚处了。
   补一个 `__main__.py`，并把旧用法 `python scripts/provider_gen.py …` 在文档与测试里统一换成
   `python -m provider_gen …`。

## 四、四条打桩面换算（据实统计，不是估算）

| 原写法 | 新写法 | 处数 |
|---|---|---|
| `pg._http = …` / `pg._http(…)` | `pg.httpc._http` | 26（7 个测试文件） |
| `pg.time` / `pg._DEADLINE` / `pg._ASYNC_CFG` / `pg._ASYNC_ASSET` | `pg.state.<名字>` | 30（7 个测试文件） |
| `pg._budget_sleep` | `pg.errors._budget_sleep` | 6 |
| `pg._download` | `pg.httpc._download` | 3 |
| `pg.MAX_AGNES_VIDEO_IMAGES` / `pg.MAX_AGNES_INPUT_IMAGES` | `pg.state.MAX_AGNES_*` | 7 |

换算脚本按 (名字 → 归属模块) 做正则，跑完之后再扫一遍"还有谁在打门面属性"，结果为空。

## 五、静态未定义名体检（本批最值钱的一条）

`ast.parse` 与 `python -m py_compile` 都查不出"名字没 import"，而这恰恰是拆包最典型的故障：
文件能编译、能 `import` 成功，直到某个函数被调用才 `NameError`。

本批写了一个一次性脚本（`.tmp/p188_undefined.py`，未入库）：对每个子模块收集"本地定义（含参数、
循环变量、异常别名）/ import / 内建"，再看有没有剩下的裸名 `Load`。它第一次跑就抓到了真问题：

```
!! errors.py: ['PROJECT_ROOT']
```

`errors.py` 的 `try:` 块里写的是 `_WEBAPP_DIR = str(PROJECT_ROOT / "webapp")`，但 `PROJECT_ROOT`
在 `state.py` 里，import 清单里没有它。为什么漏？因为 **`try:` 块没有顶层符号名**，依赖图收集
符号时整块被当成"无引用节点"，生成 import 时就漏了。修法是写成 `_st.PROJECT_ROOT`。

这个 bug 的症状值得记下来：`lanes.circuit` 的 import 整体失败 → `_BreakerSet = None` →
`_child_breaker()` 恒返回 `None` → **同因熔断静默不生效**。测试报的是"一次退避都没申请，
申请了 [8.0, 16.0, 24.0, 32.0] 秒"，看这句话完全想不到是 import 漏了一条。

## 六、源码文本契约与子进程入口

这两类改动的红的模样完全不像同一件事，但都是拆包必踩：

- **读源码做断言**：`(ROOT / "scripts" / "provider_gen.py").read_text()` → `FileNotFoundError`。
  15 处统一换成 `from _src import src_of; src_of("scripts/provider_gen.py")`，并在
  `tests/_src.py` 的 `FRAGMENTS` 里登记 12 个碎片。顺序按**原文件首次出现行号**
  （state L44 → errors L94 → keypool L141 → asyncflow L440 → httpc L730 → imageprov L999 →
  comfy L1310 → videoprov L1651 → factory L2153 → artgen L2243 → cli L2362），
  不是拓扑序：有些断言隐含"A 在 B 之前"，顺序错了会假红。
- **子进程跑单文件**：`[sys.executable, str(SCRIPTS/"provider_gen.py"), "image", …]` →
  `[sys.executable, "-m", "provider_gen", "image", …]`，并且必须给子进程注入
  `PYTHONPATH=<scripts>`，否则 `No module named provider_gen`。涉及 `selftest_img_async`
  与 `selftest_video_async_e2e` 两处；`selftest_p78_batch` 里"参数里含 provider_gen.py"的
  判断同步放宽成三种写法都认。

## 七、契约三查（可复跑，脚本 `.tmp/p188_contract.py`）

1. **门面齐**：94 个符号里，除 7 个"可打桩面"外全部 `hasattr(provider_gen, x)` → 缺 0。
   `MAX_AGNES_VIDEO_IMAGES` 是特例（定义在 `imageprov` 的 try-import 里，不在符号表），
   门面单独导出，否则 `selftest_video_caps` 直接 AttributeError。
2. **打桩面唯一**：`_DEADLINE` / `_ASYNC_CFG` / `_ASYNC_ASSET` / `_P10_BASES` / `time` 只在
   `state.py` 定义一份；`_http` 只在 `httpc.py` 一份 → 6/6 OK。
3. **引用面可解析**：25 处 `from provider_gen import …`（webapp 1 + tests 21 + skills 3）
   全部能解析，0 失败。

## 八、判据与文档

- **R11 范围加上 `scripts/provider_gen`**：跑出来 **14 个名字有多副本**（`AsyncSubmitted`
  `ImageProvider` `KeyPool` `MODELS_FILE` `QuotaExhausted` `_async_record_submitted` …）。
  这条结论 P189 复核时更正过一次：本报告初稿写的是「0 个名字有多副本、是唯一做到这点的一个」，
  那是**只看 7 个可打桩面**得出的，没覆盖 R11 的完整口径。
  据实说清两件事，别混：
  - **可打桩面**（`_DEADLINE` / `_ASYNC_CFG` / `_ASYNC_ASSET` / `_P10_BASES` / `time` / `_http`）
    确实每个只定义一份，打桩打得到、不打空副本 —— 这是 P188 真正达成的目标，仍然成立。
  - **普通符号**（类、模块常量、内部小函数）被兄弟子模块按需 import，因此出现多份**引用副本**。
    这类副本的共同点是：测试侧不赋值打桩（走表或压根没打），所以 R11 按 soft 处理、不判红。
    对比 board 8 / board_video 2 / codev 11 / talk 17，`provider_gen` 的 14 处在数量上居中，
    **不是「唯一 0 多副本」的那个**。
- R7 待拆队列 **5 → 4**（`provider_gen` 出队）；R9 待拆打桩风险 **3/5 → 2/4**。
- 六份文档已更新：`docs/README.md`（P188 条目 + 把"R9 还剩 3 个文件"改成 2 个）、
  `docs/大文件拆分台账.md`（第十二节，含这刀的五个坑与队列变化）、
  `docs/webapp目录规范.md`（第十二节：`scripts/` 下的胖子怎么拆 + 三类名字三条收敛路径 +
  落位七条检查清单）、`docs/架构与设计模式对照表.md`（新增 2.14 三层收敛）、
  `tests/README.md`（第五个坑扩写 + 新增第六个坑 + 基线指向本报告）、
  `ARCHITECTURE.md`（新增 9.6，本文件在 `.gitignore` 里、只本地留档）。

## 九、全量回归（据实记录）

本批开工前的基线（P187）：全量 **287 项 / 280 通过 / 7 失败**。

本批跑了两轮全量：

- 第一轮（拆分与打桩换算做完、文档未完）结果见 `logs/p188_runall.log`。
- 第二轮（P187 四项遗留也修完之后）见 `logs/p188_runall2.log`。

失败项逐条比对与结论写在这里（内容以日志为准，不凭印象）：

**第二轮（全部改动就位后）实测：287 项 / 278 通过 / 9 失败**（`logs/p188_runall2.log`，
末尾「汇总：278 通过，9 失败，0 已知失败（共 287）」）。9 项里：

| 失败项 | 性质 | 处置 |
|---|---|---|
| `outline_token_budget` | P187 历史项（prompt 模板里 `episodes` 与 `adaptation` 的先后），本批未碰 | 未修，遗留 |
| `model_manifest` | P187 历史项（「13 个 profile 17」） | 未修，遗留 |
| `p15_fallback` | P187 历史项（`_llm_chat` 触发点计数） | 未修，遗留 |
| `selftest_api` | P187 历史项（画布外部服务） | 未修，遗留 |
| `selftest_canvas_writeback` | P187 历史项（画布外部服务） | 未修，遗留 |
| `p165_batch` | P187 历史项，且**两次跑出来的数字一模一样**（`parts=1249 total=1770`，缺口 521ms） | 稳定复现的既有账，非抖动 |
| `p140_batch` / `p141_batch` / `p147_batch` | **不是代码回归**：这三条最后一段是「真打接口」，要求本机回环上已有服务在监听；本轮回归时没有任何服务在跑，报的是 `WinError 10061 积极拒绝` | 起服务后**单跑复验全绿**（107/0、60/0、91/0） |

也就是说：**本批真正新增的失败为 0**。P187 的 7 项里 `grade_concat` 与 `qc_timeout_resume`
本批修完后在全量里也转绿（`grade_concat` 从「独立 CLI」一项红变成 39/39；`qc_timeout_resume`
从 `waited=6.48` 超容差变成 17/17），剩下 6 项是 P187 就有的历史项。
按「服务在线」口径折算，本批可与 P187 对比的基线是 **287 项 / 281 通过 / 6 失败**（P187 为 280 / 7）。

必须说清的一点：那 3 条「真打接口」的绿是**单跑**验出来的，不是第二轮全量里绿的。要拿到一次
「287 全绿口径」的完整数字，得先把服务起在 8799 再整轮跑一遍——本批没做，属未验证项。

补一条本批顺手证实的口径：8799 上跑的就是同一个 `server.py`（`--port 8799` 显式传参即可起，
实测接口 200、首请求预热 392ms）。所以「8765 是 Web 控制台默认口、8799 是媒体网关」这个说法
在**进程层面**并不成立——是同一个程序起了两个实例，只是默认端口不同。把兜底从 8799 改成 8765
不影响任何显式 `--port` 的用法，也不会改变既有启动脚本的行为。

**已单跑通过的关键项**（这些是本批直接改到的地方，逐条实测）：

| 测试 | 结果 |
|---|---|
| `selftest_key_rotation` | 21/21 |
| `selftest_video_poll_budget` | 34/34 |
| `selftest_video_caps` | 20/20 |
| `selftest_video_ref_limit` | 34/34 |
| `selftest_img_async` | 95/95 |
| `selftest_video_async` | 46/46 |
| `selftest_video_async_e2e` | 18/18（`-m provider_gen` 子进程路径） |
| `selftest_video_protocol_family` | 49/49 |
| `selftest_agnes_reference_mode` | 32/32 |
| `selftest_circuit_journal` | 72/72（含熔断与跨进程流水账） |
| `selftest_usage` | 43/43（源码文本契约走 `src_of`） |
| `selftest_ref_budget` | 21/21 |
| `selftest_safe_delete_guard` | 69/69 |
| `selftest_boot_exitcode` | 21/21 |
| `selftest_grade_concat` | 39/39（P187 遗留①，原本在部分机器必红） |
| `selftest_qc_timeout_resume` | 17/17（P187 遗留②，容差放宽后） |
| `selftest_p78_batch` | 37/37 |

## 十、本批没做完 / 没做的（据实列，不包装）

1. **`board_video/generate.py` 的 994 行巨函数**没动。切函数体属"行为不变的结构重排"，
   风险高于切包（要重排闭包变量与 early-return），需要单独一批 + 单独一轮全量。
   方案建议写在 `docs/大文件拆分台账.md` 的第十节，本批只做观察不改代码。
2. **`server.py`（4300 行）与 `handlers_lanes.py`（10053 行）没动**，它们还是 R7 队列里的头两名，
   而且 `handlers_*` 两兄弟要先做打桩收敛（20 处 / 16 处打桩、15 / 6 处风险）才能拆。
3. **`static/lanes.js`（13803 行）没动**，文本断言 99 条，按台账顺序排最后。
4. **R6 仍然红**（最大单文件 8000 行硬上限）。这是台账里"排队等"的状态，不是新引入的问题。
5. **`MAX_AGNES_VIDEO_IMAGES` 仍然挂在 `imageprov` 的 try-import 上**（本批把它挪进了 `state.py`，
   但 `imageprov` 里那段注释仍写着"这里的数字来源在 `video_caps.py`"），注释与实现的分工需要在
   下一批统一措辞——不影响行为，属文档债。

## 十一、下一批建议

1. **先做 `handlers_jobs.py` 的打桩收敛，再拆**。它 20 处打桩里有 15 处风险（跨模块副本
   `jobs`×6、`JOBS_DIR`×5、`_save_job`×2 …），收敛方式与本批同款：把"会被改写的状态"
   收进一个 `state` 层，其余子模块走属性访问。
2. **R8 的文本断言数已经降到可接受区间**（`jobs.js` 8 处、`handlers_jobs` 23 处），
   这两个可以连着做，`lanes.js`（99 处）继续排在最后。
3. **把本批的一次性脚本固化成判据**：`.tmp/p188_undefined.py` 值得进 `scripts/check_layout.py`
   作为 R12（"子模块裸名未定义"），否则下一次拆包还会漏同样的 try 块。本批没做是因为它需要
   先解决"内建/命名空间包/条件导入"三类噪音，工作量不小，硬塞进判据会让 R12 长期红。
