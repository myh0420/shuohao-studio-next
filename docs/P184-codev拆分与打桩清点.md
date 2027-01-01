# P184：拆 `lanes/codev.py`（3457 行 → 子包 8 文件），并把「打桩清点」做成判据 R9

## 一、结论

| 文件 | 拆前 | 拆后 | 内容 |
|---|---|---|---|
| `webapp/lanes/codev.py` | 3457 | **`__init__.py` 192** | 门面：显式 re-export 82 个符号 + 管线清单 + 自检 |
| `lanes/codev/core.py` | — | **145** | 常量、`_cfg` / `_flag` / `_aborted`、缩放与降噪口径、gate 日志 |
| `lanes/codev/gate.py` | — | **319** | gate open/prev/rotate/rounds、versions、补丁最小镜数、分镜表 |
| `lanes/codev/render.py` | — | **359** | `render_plan`、高清混排、版本停靠、SSIM、时长探针 |
| `lanes/codev/steps.py` | — | **1377** | 六步管线 C1 → C2 → C3 → C4 → C5 → C6 |
| `lanes/codev/edit.py` | — | **597** | 应用补丁、字段比对、v00 目标、编辑日志 |
| `lanes/codev/prev.py` | — | **501** | 上一版与钉住、重混音频 |
| `lanes/codev/cost.py` | — | **302** | 成本账追加 / 分桶 / 合并 / 撤销 |

68 个函数、14 个常量，函数体与原文件逐字一致，只是搬了位置。`from lanes import codev`、
`codev.xxx`、`from lanes.codev import render_plan` 三种调用方式一行都不用改。

## 二、为什么第二刀切它，而不是台账原来排第 2 的 `provider_gen`

台账上一版按「文本断言数」排，`provider_gen.py`（2678 行 / 12 条）排在第 2。本批先把
「打桩清点」做成了判据 R9，一跑就发现这个顺序还是错的：

| 文件 | 行数 | 文本断言 R8 | 打桩总数 | 其中会失效的风险 |
|---|---|---|---|---|
| `codev.py` | 3457 | 41 | **0** | **0** |
| `provider_gen.py` | 2678 | 11 | 21 | **13** |
| `talk.py` | 2276 | 22 | 0 | 0 |
| `board_video.py` | 1909 | 16 | 29 | **29** |
| `handlers_jobs.py` | 3346 | 24 | 20 | **15** |

`codev.py` 的 41 条文本断言看着吓人，但那是**机械活**：脚本批量把
`(ROOT / "webapp" / "lanes" / "codev.py").read_text()` 换成 `src_of("lanes/codev.py")`，
跑一遍全量就能验。打桩失效却是**静默**的——测试照样绿，只是不再测真函数。

所以本批的原则：**先拆零打桩风险的，哪怕它的文本断言更多**。台账据此重排，
`provider_gen` 从第 2 降到第 7，理由是它要先收敛 `_DEADLINE`×8、`_ASYNC_CFG`×3 这两类
模块全局。

## 三、怎么切的

函数级依赖图实测：**68 个函数 / 14 个常量 / 105 条边 / 0 个强连通分量**——纯 DAG，
可以按拓扑层任意切，不会出现循环 import。组级依赖（脚本按 AST 引用实测生成，不手写）：

```
core ← gate ← edit
            ← render
core ← prev
core ← cost
core ← gate/edit/render/prev/cost ← steps ← 门面
```

七组的划分依据是职责，不是行数：`_cfg` / `_flag` / `_aborted` / `_gate_log` 被最多函数调用，
所以进 core；`gate_*`、`versions*` 是同一件事（门禁与版本）；`_c1_edit`…`_c6_final` 是管线本身；
`cost_*` 与 `prev_*` 各自成账。**没有一组是「上半 2000 / 下半 2000」**。

## 四、三个坑（都已写进代码注释）

1. **平铺 `lanes/codev_*.py` 会撞名**。`scripts/` 下已有 11 个 `codev_*.py`
   （`codev_plan` / `codev_render` / `codev_voice` / `codev_contact` …），平铺出来的
   `codev_render.py` 把 `import codev_render` 从 scripts 那个劫持掉，第一次部署直接
   `ImportError: cannot import name 'render_plan' from 'codev_render' (scripts/codev_render.py)`。
   改成子包 `lanes/codev/`，包内一律 `from .render import …` 相对导入，与 scripts 的
   绝对 import 互不干扰。**台账里给 `provider_gen` 定的「拆子包」也是同一个理由**——
   不是为了好看，是为了不与 `scripts/providers` 之类撞名。
2. **子包让 `__file__` 深了一层**。`SCRIPTS_DIR` 与 `_cost_path` 原来写
   `Path(__file__).resolve().parent.parent.parent`（`webapp/lanes/codev.py` → 仓库根）。
   进包后是 `webapp/lanes/codev/core.py`，同样三层只到 `webapp/`，必须多退一层。
   不改的后果：`SCRIPTS_DIR` 指向 `webapp/lanes/scripts`（不存在），成本账写到
   `webapp/lanes/logs/codev-cost.json`（跟真正的 `logs/` 不是一个地方）。
   切分脚本按行替换成 `parents[3]`，部署后实测 `SCRIPTS_DIR` = `<仓库根>/scripts`。
3. **头部不能整段搬**。原文件的 shebang + 模块 docstring 若跟着 import 块一起进子模块，
   每个新文件就有两个 docstring，`from __future__ import annotations` 也不再是文件首语句，
   直接 `SyntaxError: from __future__ imports must occur at the beginning of the file`。
   截取必须从**第一个 import 行**起，不是从第 1 行起。

另外做了一件 P183 没做的事：**切完先用 `dis` 做「未定义全局」自检**。逐层收集 `LOAD_GLOBAL`，
与「模块顶层定义 + import 进来 + 内置 + `__file__` 一类模块注入名」比对。7 个文件合计
**0 个未解析名**。这一步能在跑测试前就抓到「函数搬走了、它依赖的常量留在原模块」这类问题。

## 五、对外契约怎么保证

拆解最怕「调用方跑到某一步才 `AttributeError`」，所以核对了三件事：

| 检查 | 方法 | 结果 |
|---|---|---|
| 源文件 82 个顶层符号都在门面 | `hasattr` 逐个比 | 缺 0 个 |
| 全仓对 `codev` 的属性访问都能解析 | AST 找 `from lanes import codev as X`，收集全部 `X.attr`（37 个不同名字） | 缺 0 个 |
| 包内无环 | `core.py` 里相对 import 条数 | 0 条 |

第二项一开始报了 7 个「缺失」，逐个查完全是小问题：`_cv` 在这仓里既指 `codev` 又指
`codev_voice`（别名在不同文件里含义不同），`_cvd.get("static")` 里的 `_cvd` 是函数内部
重新赋值的字典。检查逻辑据此加了「同一别名多绑定」与「本地变量遮蔽」两条排除，
之后归零。**这类误报必须排除，否则契约检查会被当成噪音而废弃**。

## 六、判据口径修正：R9 新增、R7/R8 改按队列全量

- **R7 / R8 原来只在 `big`（>3000 行）里筛**，于是台账写着要拆的 `provider_gen`（2678）、
  `board`（2031）、`talk`（2276）判据一个都看不见——**台账说要拆、判据不管**，等于没闸门。
  改成直接解析台账「待拆队列」的表格行，按队列本身算。改完 `talk` 的 22 条文本断言、
  `board` 的 7 条才第一次出现在 R8 里。
- **R9（拆前打桩清点）** 是新增的判红项，两类风险：
  - **跨模块副本**：`fragile_names()` 用 AST 取「从别处 import 进来、随后以裸名调用」的名字。
    拆成 N 个文件就有 N 份副本，`mod.f = fake` 只改得动一份。
  - **模块全局**：`module_globals()` 用 AST 取「定义在模块级、又被本模块函数裸名读写」的名字。
    被别的模块 import 过去就是**值拷贝**，改门面打不到真身。
- R9 首跑 **5/8 红**，这不是「不准拆」，是「这 5 个拆前要先收敛」。收敛办法就是 P183 对
  `llm` 做过的那件事：裸名调用改成 `模块.名字(...)`，模块全局收进一个 core 并让测试改打 core。
- R9 只数**会被拆开打断**的那部分桩；读属性（`mod.f()` 这种调用）不算，因为门面 re-export
  之后照样解析得到。
- **R10（拆后复核）** 是拆完才补上的第三条，起因见第九节：R9 只算「拆前已存在的绑定」，
  而 `_probe_dur` 是**拆开之后才变成 fragile** 的（原来它就在 codev.py 自己家里）。
  R10 换一个角度查：门面登记在 `FACADES`，解析出「哪些名字是从子模块 re-export 的」，
  再扫测试里有没有 `门面.这些名字 = …`。有就红，并指名真身文件。
  不需要调用图——门面自己不定义这个名字，调用必然在子模块里，打到门面一定无效。

## 七、测试侧一共动了什么

| 文件 | 改了什么 |
|---|---|
| 37 个 `tests/lanes/selftest_p*_batch.py` | 41 处 `(ROOT / "webapp" / "lanes" / "codev.py").read_text(...)` → `src_of("lanes/codev.py")` |
| 同上 37 个文件 | 各补 2 行：`sys.path.insert(0, str(ROOT / "tests"))` + `from _src import src_of` |
| `tests/_src.py` | `FRAGMENTS["lanes/codev.py"]` 登记 8 个碎片（顺序按原文件代码先后） |

那 2 行 import 不是可有可无：这批 batch 测试原本只把 `scripts` 与 `webapp` 插进 `sys.path`，
**不含 `tests/`**。全量回归靠 `PYTHONPATH` 掩盖得住，单跑就 `ImportError`。
所以补的时候连路径一起补。

批量替换脚本共两次迭代：第一版插入的 import 带 4 空格缩进、插在模块级，
37 个文件全部 `IndentationError`；改成无缩进后一次通过，`compileall` 37/37 通过。

## 八、全量回归

`tests/run_all.py`，287 项。本批跑了三遍，第一遍抓出两条真红，修完再跑两遍。

| 遍 | 日志 | 通过 | 失败 | 差异 |
|---|---|---|---|---|
| 第一遍（拆完即跑） | `logs/p184_runall.log` | 275 | 12 | **新增 `selftest_p90_batch`、`selftest_p91_batch` 两条真红** |
| 第二遍（修桩后） | `logs/p184b_runall.log` | 276 | 11 | 两条转绿；剩 10 条与 P183 基线同名 + 1 条偶发 |
| 基线（P183） | `logs/p183_runall.log` | 277 | 10 | 对照物 |

**第一遍的两条真红是真红，不是环境**：`selftest_p90_batch` / `selftest_p91_batch` 都倒在
`FileNotFoundError: …/Temp/p90_*/run/codev_report.json`。不是断言写错，是 C6 压根没写出报告——
两个测试写 `lc._probe_dur = lambda …` 打在**门面副本**上，C6 在 `steps.py` 里调的真身在
`render.py`，探不到时长 → 判成半成品 → 删掉 mp4、不写报告 → 下一行读文件就炸。

修法两头都动（见第六节 R10 与第九节）：

1. `webapp/lanes/codev/steps.py`：`from .render import _probe_dur` 的裸名调用改成
   `_render._probe_dur(mp4)`，并在调用处留注释说明为什么不能裸名。
2. `tests/lanes/selftest_p90_batch.py`、`selftest_p91_batch.py`：桩改打
   `from lanes.codev import render as _cv_render; _cv_render._probe_dur = …`。

修后单跑：p90 **84 过 / 0 败**、p91 **101 过 / 0 败**；第二遍全量里
p90 14.4s 绿、p91 55.7s 绿。

**第二遍剩 11 条，10 条与 P183 基线逐条同名**（`selftest_qc_*` 之外那批）：

```
✗ selftest_outline_token_budget      ✗ selftest_model_manifest
✗ selftest_grade_concat              ✗ selftest_p15_fallback
✗ selftest_video_p1                  ✗ selftest_api
✗ selftest_video_theme_and_ref_fallback   ✗ selftest_canvas_writeback
✗ selftest_writeback_impact          ✗ selftest_p165_batch
```

第 11 条是 `selftest_qc_timeout_resume`（`无进展时按 idle 判超时 :: waited=4.37`）。
**判定为负载敏感，不是本批引入**，依据三条：

1. 本批没碰 `pipeline/` 与 `qc` 任何一行（`git status` 里这两个目录零改动）；
2. P183 基线里它绿、本批第一遍里它也绿，只有第二遍红——第二遍同期还在跑别的东西；
3. 单跑三次：第 1 次红（waited=4.37），第 2 次、第 3 次各 **17 项全绿**。

它断言的是「idle 多久判超时」这种墙钟窗口，机器忙时必然漂。**记在账上、不包装成已完成**：
要稳，得把这条断言改成假时钟或放宽容差，属另一条线（与 `selftest_grade_concat` 同性质）。


## 九、没验证到的、以及下一批

- **「拆完才发现」这一次是本批最贵的教训**：R9 在拆前给 `codev.py` 打 0/0 放行，
  拆完却爆了两条真红。原因不是 R9 算错，而是**信息在拆前根本不存在**：`_probe_dur`
  拆前就在 `codev.py` 自己家里（既不是 import 来的、也不是模块全局），拆完才落到 `render.py`、
  才被 `steps.py` 裸名 import 成副本。这类风险任何「拆前数一遍」的判据都算不出来。
  所以补了 R10（拆后复核），并且拆解流程改成「拆 → 跑 R10 → 修桩 → 跑全量」。
  **R10 拆前一定是绿的，别拿它当放行依据。**
- **R10 自证过才留下**：空壳判据比没有判据更坏。做法是反向注入——把已修好的
  `_cv_render._probe_dur` 临时改回 `codev._probe_dur`，R10 必须报出「真身在
  `webapp/lanes/codev/render.py`」；改回来必须归零。两种状态都实跑过（1 处 / 0 处），
  文件逐字比对确认已还原。
- **没有真机跑一遍完整 codev 管线**（要 ffmpeg、要几十分钟）。本批验的是「import 链 +
  82 个符号可调用 + 37 处外部属性访问可解析 + 相关单测绿」，**不等于端到端跑过一集**。
- **`webapp/lanes/codev/` 是新目录，判据 R1 不检查子目录**。它管的是 `webapp/` 顶层族数，
  `lanes/` 下再开子包不影响。这是有意的：子目录本来就该分层。
- **`board.py` 与 `board_video.py` 必须一起动**（两文件常一起改，且有 29 + 6 处打桩风险）。
  下一批开工前先跑 R9 的收敛，不要直接切。
- **两条环境敏感断言仍未修**（P183 记 `selftest_grade_concat`，本批再加
  `selftest_qc_timeout_resume`）：前者应显式摘掉 `sys.modules["job_runtime"]`，
  后者应换成假时钟或放宽容差，而不是赌机器闲。属另一条线，建议合一批做。
- **架构图仍标旧名与旧端口**（自 P180 起悬着），且 `codev` 一格现在也变成子包了，
  图比代码更旧。是否重画需要一句话确认。
