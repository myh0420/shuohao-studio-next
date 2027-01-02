# P189：把 `handlers_jobs.py`（3346 行）拆成子包，并把「裸名未定义」固化成判据 R12

> 批次：P189　日期：2027-01-02　范围：`webapp/handlers_jobs.py` → `webapp/handlers_jobs/`；新增 `scripts/undef_scan.py` 与判据 R12；顺带修 P188 报告一处不实陈述。
> 口径：行数一律 `(Get-Content f).Count`（PowerShell），与 `splitlines()` 会有 1~2 行偏差，本报告内前后对比只用一种口径。

## 结论先说

1. **这一刀和前六刀不是同一种东西。** 前六刀切的是「一堆平级函数」，靠 `from X import *` 式的门面拼回去就行；`handlers_jobs.py` 里真正的主体是一个 **2801 行的 `Jobs_Mixin` 类、42 个 handler 方法**，方法必须留在类里、且要能访问 `self` 与类属性。所以切这个文件的实质是**切类**：按 handler 的职责把方法分到 7 个 mixin，门面再用多重继承组合成一个 `Jobs_Mixin`。对 `server.py` 的契约一个字都没改 —— 它仍然 `from handlers_jobs import Jobs_Mixin`，MRO 里仍然只有一个 `Jobs_Mixin`。
2. **判据先立是这次唯一正确的决定。** 切之前先写「裸名未定义」扫描器（`scripts/undef_scan.py`），它当场抓出三类真问题，其中一类（`from doc_editor import DocError, DocValidationError` 被我的切分器漏在 import 头外）如果留到运行期才暴露，会是「某个 handler 只在特定分支崩」这种最难查的形态。判据固化进 `check_layout.py` 成为 **R12**，现在有 13 条规则。
3. **契约三查全绿、测试全绿、判据剩两个红项（都不是本批引入的）。** 30 个辅助符号齐、门面 0 泄漏可打桩面、`deps` 5/5、`facts` 2/2、`Jobs_Mixin` 42 方法、`server.py` 引用面不变；6 个受影响测试文件（43 处打桩引用）全部改到新位置并通过；`R12` 扫 82 个子模块 **0 处裸名未定义**。
4. **踩到一个此前没记过的坑：别名撞车。** 我原本用 `_d` / `_f` 当 `deps` / `facts` 的别名，而原文件里这两个名字**本来就是局部变量**（`_d = _spans.get(...)`），结果 `UnboundLocalError: cannot access local variable '_d'`。改成 `_deps` / `_facts` 才好。**引入别名之前必须扫一遍原文的标识符集**，这条已进 `tests/README.md` 的坑列表。
5. **还有一件事没做，据实说：`board_video/generate.py` 的巨函数没切。** 实测它不是「一个 1000 行函数」，而是 1082 行里三个函数：`generate_videos_for_board` 113 行、`_step` 258 行、`_grade_one` **628 行**。真正的胖子是 `_grade_one`，切它需要真实视频样本做回归，本批没有这个条件，所以不动，方案写在下文第八节。

---

## 一、为什么这一刀排在 R9 队列的第一个

`check_layout.py` 在 P188 收尾时的状态是：R7 待拆队列 4 个（`jobs.js` 1868 / `handlers_jobs.py` 3346 / `handlers_lanes.py` 10053 / `lanes.js` 13803），R9 待拆打桩风险 2/4（`handlers_jobs.py` 风险 15 处、`handlers_lanes.py` 风险 6 处）。

排在 `handlers_jobs` 前面的是 R8 的文本契约成本：`lanes.js` 99 处、`handlers_lanes.py` 82 处、`handlers_jobs.py` 23 处、`jobs.js` 8 处。按「成本从低到高」的老规矩，本来该先动 `jobs.js`（1868 行、0 打桩、8 处文本断言、纯前端）。

**没有先动 `jobs.js` 的理由是**：`jobs.js` 是纯前端、拆它不会暴露任何新的判据盲区；而 `handlers_jobs` 是**第一个「类」形态**的胖子，它会把「判据能不能覆盖类内部」这个问题逼出来。事实证明这个判断是对的 —— R12 的第一版只看模块级表达式，`bad_func` 那种「函数体里用未 import 的名字」它报空。

## 二、分组：4 个辅助模块 + 7 个 mixin + `deps` + 门面

顶层符号 33 个（25 个辅助函数 + 7 个常量 + 类本体），handler 方法 42 个。分组按「这个方法碰的是哪一类东西」：

| 组 | 行数 | 内容 |
|---|---:|---|
| `queue.py` | 146 | 队列序号与「前面还有几个」：`_QUEUE_SEQ_MAX` `_QUEUE_STALE_SEC` `_queue_key` `_next_queue_seq` `_queue_ahead` `_q1` |
| `cache.py` | 192 | 四张 TTL 缓存与其清空：`_HEALTH_CACHE` `_FLAGS_CACHE` `_TITLE_CACHE` `_cache_get` `_cache_put` `_health_flags_cached` `_flags_cached` `_title_cached` `_cache_clear_all` |
| `facts.py` | 192 | 任务快照的「真身」：`_facts_live` `_facts_for` `_abs_run_dir` `_rel_fingerprints` `_fix_zombie_steps` `_resolve_doc_base` |
| `glossary.py` | 228 | 支路口径与时间/job 标记：`lane_of` `lane_match` `_ua_tag` `_tmark` `_ts_job` `_codev_head` `_warm_list_views` |
| `mixins_delete.py` | 156 | 4 个删除类 handler |
| `mixins_get.py` | 790 | 15 个 `_h_get_*`（job / jobs / thumb / output / static / log / scenes / props / keyframes / videos / characters / tasks / root / jobs_archived / jobs_scope_log） |
| `mixins_char.py` | 374 | 人物描述、关键帧提交、单资产重生成（其中一个 207 行的长 handler） |
| `mixins_video.py` | 479 | 视频段重生、缺段补齐、失败重试、缩略图 |
| `mixins_run.py` | 995 | 起跑主链：prepare / run / confirm_plan / restart / fallback / gc（`_h_post_run` 单方法 637 行） |
| `mixins_render.py` | 250 | 画板渲染、动态分镜、投稿包 |
| `mixins_doc.py` | 431 | 文档读写与上传：doc / staging / storyboard / reconcat / upload_docx |
| `deps.py` | 37 | 外部活对象的唯一入口（`jobs` `JOBS_DIR` `_save_job` `_delete_jobs_cascade` `_cancel_job_runtime`） |
| `__init__.py` | 43 | 门面：`class Jobs_Mixin(七个 mixin)` + 导出 12 个辅助符号 |

合计 4313 行，比原 3346 多 967 行，来源两处：① 13 个文件各带自己的 import 头与 docstring；
② 每个文件 6 行的「⚠ 禁止重跑生成脚本」声明段（本批补回，约 78 行）。**这是分包与补声明的固定
成本，不是代码变多** —— 行为代码量没有增加。

**类名怎么起**：`JobsDeleteMixin` / `JobsGetMixin` / `JobsCharMixin` / `JobsVideoMixin` / `JobsRunMixin` / `JobsRenderMixin` / `JobsDocMixin`。门面里 `class Jobs_Mixin(...)` 七个父类，MRO 是线性的，没有同名方法冲突（42 个方法名两两不同，切分器算过）。

## 三、`deps` / `facts` 两个收敛层

P187 定的规矩是「被打桩的外部名字只留一份」，P189 沿用并分层：`deps` 收**外部活对象**（`server.jobs` 这个 dict、`JOBS_DIR`、三个外部函数），`facts` 收**本文件自己产出的、也被测试打桩的东西**（`_facts_live`、`_abs_run_dir`）。

这一步暴露了 R9 漏算两个名字：`_facts_live`（3 处引用，全在 `selftest_p77_batch`）与 `_abs_run_dir`（3 处，同样在 p77）也是「本文件定义、被测试直接打桩」的，R9 只列了 5 个（`jobs`×6、`JOBS_DIR`×5、`_save_job`×2、`_delete_jobs_cascade`×1、`_cancel_job_runtime`×1 = 15 处风险）。**合计实际是 7 个名字、43 处引用、6 个测试文件。**

R9 的漏算原因值得记一笔：它是按「`server.py` 里定义、被本文件 import 的名字」筛的，`_facts_live` / `_abs_run_dir` 是**本文件自己定义**的，不在那个集合里。这说明 R9 的口径是「跨模块副本风险」，而「本文件自有的可打桩名」它天然看不见 —— 后者在拆类时同样会变成副本，只是副本落在 `facts.py` 里。**下批拆 `handlers_lanes.py` 时要先按这个更宽的口径重扫一遍。**

## 四、R12：裸名未定义，以及它第一版为什么不可靠

判据的形态：把每个 `.py` 的 AST 走一遍，维护一个带 `parent` 链的 `Scope`（模块 / 函数 / 类），每个作用域记 `bound`（赋值、import、def、参数、全局声明）与 `readable()`（自己 + 祖先链 + 内建）。任何 `Name` 节点读一个不在 `readable()` 里的名字，就报。

第一版只查模块级表达式，自造的 `bad_func`（函数体里用未 import 的名字）**报空**。补了作用域递归后还有两个洞：

- `bad_try`：模块级 `try` 块里漏 `import PROJECT_ROOT`，报空 —— 因为模块作用域自己没被当成一个作用域查。这正是 P188 那个真 bug 的形态（`except NameError` 兜底之后一路静默）。
- `_go` / `_attempt` 里的 `self` / `url` / `payload` / `prompt` 被**误报** —— 内层函数读外层函数的局部变量是合法的闭包捕获，第一版没算。

最终形态：`Scope` 带 `parent`，模块作用域单独查，内层函数把外层函数的 `bound` 并进 `readable()`。7 个正反自检用例（3 个该报、4 个不该报）现在全对，跑法 `python scripts\undef_scan.py --selftest`。

**它当场抓到的三类真问题**：

1. 切分器的 import 头只收 `from server import …` 与纯 `import …`，漏了 `from doc_editor import DocError, DocValidationError` —— 这两个名字在 `_h_post_upload_docx` 的异常分支里用。
2. mixin 模块引用兄弟模块的辅助函数（`_q1` `_queue_ahead` `_next_queue_seq` `_facts_for` `_rel_fingerprints` `_fix_zombie_steps` `_cache_clear_all` `_ua_tag` `_tmark` `_ts_job` `_codev_head` `_resolve_doc_base`）却是裸名，没有 import。
3. 模块级 `try` 块漏 import（上面那个洞，被自己的用例逼出来的）。

## 五、五个坑，按痛感排序

**5.1 `_d` / `_f` 别名撞车（最痛）**
原文件里 `_d` 与 `_f` 本来就是局部变量名（`_d = _spans.get(seg_id)` 在 `_h_get_job` 里）。我拿它们当 `deps` / `facts` 的别名，于是该函数里的 `_d` 从「局部变量」变成「模块级 import」，Python 直接 `UnboundLocalError: cannot access local variable '_d' where it is not associated with a value`。改成 `_deps` / `_facts`（原文未用）后消失。**规矩：起别名前先 `grep` 一遍正文的标识符集。**

**5.2 `jobs` 这个名字必须按作用域判定**
`jobs` 是文件里出现最多的名字（引用 `server.jobs` 的 dict）。个别函数里有同名局部变量，无条件改 `jobs` → `_deps.jobs` 会把「给局部变量赋值」变成「给属性赋值」。切分器改成：先用 `undef_scan.Scope` + `handle_body` 算出每个函数的绑定集，再 `shadows(lineno, name)` 取最内层包住该行的函数，命中同名就跳过。

**5.3 兄弟模块 import 会绕成环**
第一版给所有非 `facts` 文件统一加 `from . import facts as _f` → `cache → facts → cache`，报 `ImportError: cannot import name '_HEALTH_CACHE' from partially initialized module 'cache'`。改成按需加：`if "_deps." in body` / `if "_facts." in body and g != "facts"`，再按依赖方向分档（`queue` 无、`cache` 无、`facts` 只依赖 `cache`、`glossary` 依赖 `cache`+`facts`、7 个 mixin 全套）。

**5.4 `deps.py` 第一版 `NameError`**
它沿用了「已删掉 5 个可打桩名」的 import 头，`__all__` 里列的名字根本不存在。改成显式 `from server import (JOBS_DIR, _cancel_job_runtime, _delete_jobs_cascade, _save_job, jobs)`。**门面文件不要复制别的模块的 import 头，要按自己真正用到的名字重写。**

**5.5 切分器读源文件要指向备份**
原文件一删，切分器自己就 `FileNotFoundError`（幂等性要求）。`SRC` 改指 `archive/2027-01-02_p189/handlers_jobs.py.before_split`，这样重复跑不会因为「源没了」而失败。

## 六、43 处打桩引用与 5 个「读源码文本」的测试

**打桩引用**（6 个文件、43 处）按映射改：`X.jobs`→`X.deps.jobs`、`X.JOBS_DIR`→`X.deps.JOBS_DIR`、`X._save_job`/`X._delete_jobs_cascade`/`X._cancel_job_runtime` 同理；`X._facts_live`、`X._abs_run_dir` → `X.facts.*`。批量改完发现一处**误伤**：`selftest_p120_batch` 里的 `H` 是 `import handlers_lanes as H`，不是 `handlers_jobs`，它的 `H.jobs` 被改成了 `H.deps.jobs`（`handlers_lanes` 没有 `deps`）→ `AttributeError`。改回。**批量替换前先确认别名指向哪个模块，别按名字相像就动。**

**先是 5 个、后来发现是 32 个 —— 本批最值得记的一段弯路。**

开工时按 R8 的清单以为只有 5 个测试读 `handlers_jobs.py`（`p77` `p79` `p80` `p81` `p120`），改完这 5 个、六测全绿就起跑全量回归。**结果全量跑出 17 个红**，其中 15 个是同一个根因：`FileNotFoundError: webapp/handlers_jobs.py`。真实数字是 **32 个测试文件、36 处**。

为什么差这么多：R8 数的是「`某段字面 in src` 型断言」，而有大量测试是**只读源码做 AST 解析或关键字扫描**（`_h_post_run` 里有没有 `output_dir` 守卫、`run_job` 有没有接 `SystemExit`、头部有没有「禁止重跑」声明），它们读文件的方式根本不用 `in`，R8 不计入。

这 36 处的写法五花八门：

```python
(ROOT / "webapp" / "handlers_jobs.py").read_text(...)   # 最常见
(WEBAPP / "handlers_jobs.py").read_text(...)
_read(ROOT / "webapp" / "handlers_jobs.py")             # 自有 helper 收 Path
("handlers_jobs.py", "_h_post_run", "…")                # 元组第一项当路径
for fname in ("server.py", "handlers_jobs.py"):         # 循环里拼路径
src("webapp/handlers_jobs.py")                          # 又一个 helper
```

**没有把它们逐个改成 `src_of(...)`**（那要同时改三种 helper 签名，32 个文件里任何一个改错都要单独调试）。改成给垫层加 `src_path(rel)`：**返回一个真实存在的 Path**，内容是碎片拼接（且已剥别名）。于是六种写法**只换路径表达式这一个 token**，`.read_text()`、helper、元组、循环全部原样不动。文件落在系统临时目录（按 rel 哈希前缀隔离同名），内容变了才重写。

另外三处不属于「读文件」而是**「按目录搜集符号」**：`selftest_gallery_handlers` 遍历 `WEBAPP.glob("*.py")` 找 `_h_get_job_*` 的定义 —— 拆进子包后顶层 glob 扫不到，5 个 handler 报「不存在」。改成 `rglob` 并剪掉 `electron`/`static`/`node_modules`/`__pycache__`（不剪枝会跑到超时）。

**还有一处是「真丢了契约」**：原 `handlers_jobs.py` 头部有一段「⚠ 禁止重跑 `scripts/_split_handler_mixin.py`」的声明，切分器把它丢了 —— `selftest_safe_delete_guard` 查 `src` 头 600 字符抓到。补回 13 个子包文件的 docstring 里。**这条说明「读源码文本」的测试不全是包袱，有一类是在守不该丢的东西。**


**但只换读法不够**，还有第二层问题：断言写的是原文原字面（`for j in jobs.values()`、`_idx = list_view.load(JOBS_DIR)`），而切分器把 `jobs` / `JOBS_DIR` 改成了 `_deps.jobs` / `_deps.JOBS_DIR` —— 于是 P77 报 `ValueError: substring not found`、P79 报 `✗ 剪枝用全量 jobs.values()`。**这不是掉功能，是改名。**

解法是给垫层加一个 `src_norm()`：读源码后把 `\b(?:_deps|_facts)\.` 前缀剥掉再返回。这样断言不必知道别名叫什么，将来别名再换也不用动测试。**这是本批给垫层留下的第二个机制（第一个是 P182 的碎片拼接），比「把测试改成 `_deps.` 开头」更耐用** —— 后者会把测试锁死在「别名」这个实现细节上，与「源码文本契约只锁行为」的初衷相反。

## 七、验证与判据结果

**契约三查**（`.tmp/p189_contract.py`，一次性脚本，未入库）：

| 查项 | 期望 | 实测 |
|---|---|---|
| 30 个辅助符号在门面可访问 | 30/30 | 30/30 |
| 门面泄漏可打桩名 | 0 | 0（`deps` 5 个 + `facts` 2 个都不从门面导出） |
| `deps` 的 5 个名字 | 5/5 | 5/5 |
| `facts` 的 2 个名字 | 2/2 | 2/2 |
| `Jobs_Mixin` 方法数 | 42 | 42 |
| `server.py` 引用面 | `_hj._warm_list_views` + `Jobs_Mixin` | 不变 |

**判据**（`python scripts\check_layout.py`，13 条规则）：

| 规则 | P188 收尾 | P189 收尾 |
|---|---|---|
| R1 顶层族数 | ✓ 54/55 | ✓ 54/55 |
| R6 最大单文件（硬上限 8000） | ✗ `lanes.js` 13803 | ✗ `lanes.js` 13803 |
| R7 待拆队列 | 4 个 | **3 个**（`handlers_jobs` 出队；`jobs.js` 1868 / `handlers_lanes.py` 10053 / `lanes.js` 13803） |
| R9 待拆打桩风险 | 2/4（`handlers_jobs` 15 处、`handlers_lanes` 6 处） | **1/3**（只剩 `handlers_lanes` 6 处） |
| R11 包内多副本 | 0 hard / 4 soft | 0 hard / 4 soft |
| R12 裸名未定义 | —（新增） | ✓ 82 个子模块全干净 |
| 入库文件数 | 2865 | 2866 |

**测试**：6 个第一批受影响的文件全绿 —— `p77` 72/0、`p79` 56/0、`p80` 88/0、`p81` 35/0、`p120` 138/0、`p122` 139/0。`undef_scan.py --selftest` 7 过 / 0 败。

**全量回归**（`python tests\run_all.py`，`logs/p189_runall.log`）：**287 项 / 278 通过 / 9 失败**，汇总行「278 通过，9 失败，0 已知失败（共 287）」。

9 个失败与 P188 基线**逐条相同**：`outline_token_budget`、`model_manifest`、`p15_fallback`、`selftest_api`、`selftest_canvas_writeback` 五个历史项，加 `p140` / `p141` / `p147` 三个「真打接口」（本机回环没服务在跑）。**新增 0 / 消失 0。**

起本地服务（`--port 8799`）后单跑那三项：`p140` 107/0、`p141` 60/0、`p147` 91/0 全绿 → 折算 **281 通过 / 6 失败**，与 P188 完全一致。

**这一轮的弯路要写下来，因为它比结果有价值**：第一轮全量跑出 **17 个红**，而同一条命令下我先单跑的 6 个测试全绿。原因是「只有 5 个测试读源码文本」这个认知错了三倍（真实 32 个文件 / 36 处），且没意识到「按目录搜集符号」是另一种位置耦合。**局部绿只能证明局部对**，改完一批测试必须立刻全量，不能攒。


## 八、没做的、以及为什么不做

**8.1 `board_video/generate.py` 的巨函数没切。** 实测与流传的说法不一致：它 1082 行里是三个函数 —— `generate_videos_for_board`（L83，113 行，13 个参数）、`_step`（L197，258 行）、`_grade_one`（L455，**628 行**），**不存在「1000 行单函数」**。要切的是 `_grade_one`。

不切的三条理由，据实写：
- 它的主体是「逐段取帧 → 量指标 → 判档 → 落账」，每一步都调 `ffmpeg` 并读真实视频。切函数必须在切前切后跑同一批真视频、比对判档结果一致才算过；本批没有这个条件（做验证要另起一批）。
- 不在 R5（3000 行）与 R7 队列里，1082 行也没触 R6 的 8000 硬上限 —— 它不是当前最疼的胖子。
- 切法不是「按行切」而是「按阶段切」，四段之间的中间数据结构（每段的指标字典）要先定下来，属于设计活，硬塞进结构批次里容易做成半成品。

**下批方案**（写给 P190）：`_grade_one` 按 `_probe_frame`（取帧+量 SSIM/清晰度）→ `_judge`（判档与阈值）→ `_record`（落账、写 steps）→ `_retry_policy`（是否重出）四段拆，`_grade_one` 只剩编排；验证用同一批已出好的视频跑 `p152`/`p165` 现有断言 + 判档结果逐段比对。

**8.2 三个红项没动，性质说清**：R6（`lanes.js` 13803 行，硬上限）与 R9（`handlers_lanes.py` 6 处打桩风险）仍在队列，是下一批的正事，不是本批的漏项。

**8.3 P188 报告第八节的不实陈述已改。** 原文写「`scripts/provider_gen` 跑出来 0 个名字有多副本 —— R11 现有的五个包里唯一做到这点的一个」。实测是 **14 个名字有多副本**（`AsyncSubmitted` `ImageProvider` `KeyPool` `MODELS_FILE` `QuotaExhausted` `_async_record_submitted` …）。这个错的来源是**只看 7 个可打桩面**就下了 R11 全口径的结论。两件事要分开说：可打桩面（`_DEADLINE` / `_ASYNC_CFG` / `_ASYNC_ASSET` / `_P10_BASES` / `time` / `_http`）确实各一份 —— P188 的目标仍成立；普通符号（类、常量、内部小函数）被兄弟子模块按需 import 而出现引用副本，这类「测试侧不见直打」，按 soft 处理。已按此改写第八节。

## 九、这一批能带走的三条

1. **「切类」与「切函数」要分开对待。** 切函数可以靠 `from X import *` 拼门面；切类必须让方法留在类里，于是切分粒度变成「哪个 handler 归哪个 mixin」，而混入顺序（MRO）本身就是新的契约面 —— 要额外查一遍「42 个方法名两两不同」，否则两个 mixin 同名方法会悄悄只生效一个。
2. **判据的价值在于它先于实现存在。** R12 抓到的三类问题，没有一个是运行时会立刻炸的（都是特定分支才走到），靠人眼过 3346 行发现不了。而判据自己也需要被用例逼一遍：第一版三个洞，全是自造的反例逼出来的，不是靠读代码想出来的。
3. **垫层的第二次演化：`src_norm`。** P182 解决的是「文件被拆了，读不到了」；P189 解决的是「文件读到了，但名字被改了」。两者合起来才构成完整的「源码文本契约」解耦 —— 前者解耦位置，后者解耦改名。下批拆 `handlers_lanes.py` 会有更多这类断言，这个机制先手就在。
