# tests/ —— 本项目全部测试的集中地

所有**项目级**测试都在这里，按流水线步骤分门别类。技能包自带的自测仍留在各技能内
（见下方「为什么不搬技能自测」），由本目录的统一入口一并调用。

## 一键跑

```bash
python tests/run_all.py                          # 全跑：288 项，约 18 分钟
python tests/run_all.py --only webapp,finalize   # 改过后端/成片代码最常跑的两类（55 项）
python tests/run_all.py --only lanes             # 支路内核那 167 项（改 talk/codev/reverse/cut 必跑）
python tests/run_all.py --only video             # 只跑一类（可逗号分隔：video,image）
python tests/run_all.py --list                   # 只看清单（不跑，秒级）
python tests/run_all.py --skip-skills            # 跳过 skills/ 内自测（288 → 276 项）
python tests/run_all.py -q                       # 安静模式（只打失败明细 + 汇总）
python tests/run_all.py --timeout 900            # 单个测试超时秒数（默认 600）
```

**规模（2027-01-03 复核，以 `--list` 为准）**：289 项 / 约 18 分钟。

| 分类 | 项数 | 分类 | 项数 |
|---|---|---|---|
| `pipeline` | 2 | `model` | 3 |
| `script` | 10 | `webapp` | 49 |
| `stage` | 4 | `canvas` | 4 |
| `image` | 8 | `lanes` | 168 |
| `video` | 23 | `skills` | 12 |
| `finalize` | 6 | **合计** | **289** |

（旧版这里写的是「80 项，约 1.6 分钟」，那是支路之前的规模，早已过期。）

**两条环境要求，缺一条就出一批「假红」**：

1. **真机项要 `NODE_PATH`**，指向装着 playwright 的 `node_modules`：

```powershell
$env:NODE_PATH = '<装着 playwright 的 node_modules 目录>'
```

   不设的后果不是报错，而是那几个真机测试 `rc=1` 且断言全成 `None`——看着像代码坏了，其实是环境。
   （P179 那轮 p165/p178 就是这么红的；设上之后 50 项全过。）

2. **`import handlers_lanes` / `codev_*` 的测试要 `PYTHONPATH`**。`run_all.py` 起子进程时
   只补了 `SHUOHAO_SKILLS_DIR`，**没有注入 `webapp` / `scripts` 路径**，所以这类测试靠外部
   环境变量找模块；不设就 `ModuleNotFoundError`。

```powershell
$root = (Get-Location).Path
$env:LANES_ROOT = $root
$env:SHUOHAO_SKILLS_DIR = "$root\skills"
$env:PYTHONPATH = "$root\scripts;$root\webapp;$root\webapp\lanes;$root\tests\lanes;$root\tests;$root\canvas"
```

   实测：`selftest_p127_batch`（83 项）与 `selftest_p128_batch`（80 项）在缺 `PYTHONPATH` 时
   报 `No module named 'handlers_lanes' / 'codev_hi'`，补上后 **163 项全过**。这两个不是回归。

退出码：`0` 全通过；`1` 有失败。每个测试都是独立子进程，互不污染。

## 目录

| 目录 | 覆盖 | 对应流水线步骤 |
|---|---|---|
| `pipeline/` | 步骤顺序、前后端顺序一致性 | ①–⑫ 编排 |
| `script/` | 剧本告警、时长闭环、台词切分、未定义变量、坏 JSON 抢救 | ⑤剧本 / ⑦分镜 |
| `stage/` | 站位报告的展示 / 可操作 / 写回链路 | ⑥站位 |
| `image/` | 图片异步兜底、参考图预算、重出缓存、角色描述双路线、关键帧按内容跳过 | ③圣经卡 / ④美术 / ⑧关键帧 |
| `video/` | 视频异步回调、端到端、P1 三开关、协议族、冷却重试、走位连贯、H3 脱敏、只补缺失/单段重出纯函数、首帧未检/失败区分、空 prompt 留痕/交付完整 | ⑨视频 |
| `finalize/` | 成片 AIGC 隐式标识、音轨探测与静音成片告警、角色音色/分镜时间轴/字幕去 ID、Edge 线上音色校验 | ⑫成片 |
| `model/` | 模型 Manifest 合同、用量记账 | 配置中心 / 记账 |
| `webapp/` | handler AST 检查、续跑参数继承、安全删除守卫、前端增量刷新、单项资产重出、并发线程上下文继承、单集重跑 ⑧ 顺序、run.json 身份证、下游过期/交付完整度、runs gc 纯函数、Range/鉴权/body 上限/并发闸门、跨 run 资产复用、大纲/剧本编辑器、单集 ⑤ 剧本重生与 ⑦ 失败集定位、**口播枚举键（talk_engine/talk_render/talk_shot）规范化与非法值丢弃** | 服务端 / 前端 |
| `canvas/` | 画布 `canvas-core` 单测 + 只读服务 HTTP 测 | 画布 app |
| `lanes/` | 支路内核的逐批自测（158 个 `selftest_*.py`，按 P 批次累积：提交白名单、口径守卫、列表首屏、时间轴、渲染通道…） | 支路 talk / codev / reverse / cut |
| `skills/` | **只有 README**：说明技能内自测的位置与调用方式 | 技能包 |
| `legacy/` | **只有 README**：历史一次性脚本仍然放在 `output/_tests/`（已 gitignore） | — |

公共文件：

- `_paths.py` —— 统一路径锚点（`ROOT` / `SCRIPTS` / `WEBAPP` / `SKILLS` / `STATIC`）。
- `_src.py` —— **读被测模块源码的统一入口**（P182 加）。凡是要断言「某段字面代码存在」的测试，
  都改成 `src_of("handlers_lanes.py")` / `has("static/lanes.js", "...")`，别再自己拼
  `(ROOT / "webapp" / X).read_text()`。原因：这种断言把**文件位置**当成了契约，源文件一被拆分就整片变红，
  而且红得莫名其妙。`_src.py` 里有一张 `FRAGMENTS` 表，拆完一个文件只需登记碎片清单，
  几十条断言一行都不用改。专项说明见 `../docs/P182-拆前算价与测试解耦垫层.md`。
  **已有第一行真实登记（P183）**：`FRAGMENTS["creative.py"]` = core → outline → script →
  script_trim → 门面 五段，顺序按原文件里代码的先后（不按字母序，因为有的断言隐含「A 在 B 之前」）。
  五个测试的源码形状断言靠这一行继续有效，其中 `selftest_script_flow_hygiene.py` 与
  `selftest_outline_digest.py` 原来直接读 `Path(mod.__file__)`，改成 `src_of("creative.py")` 各一行。
- `run_all.py` —— 统一入口。
- `known_failures.json` —— 已知失败白名单（照跑照报，不计入失败、不染红套件）。修好后请删条目；当前无条目。

## 支路（lane）测试：哪些进套件、哪些要手动跑

支路测试分两档，别再混着说：

**① 进套件的**——根级 `tests/test_*.py` 共 8 个，`run_all` 的 `discover()` 会把它们
自动收进 `lanes` 分类（166 项里的 8 项）。以前这些只能手动直跑，漏跑一次就没人知道，
所以 P89 那批把它们统一收进来了。

| 文件 | 覆盖 | 耗时 |
|---|---|---|
| `test_talk_plan.py` | talk 纯函数：切句、时长估算、板型分类（含 timeline 跨度句式、单点时刻反例、flow/route/metrics 三类新命题）、分镜、**音轨截短不塌成 0 秒镜**、碎镜并镜、基线折参数（63 项） | <1s |
| `test_reverse_baseline.py` | reverse 纯函数：切点合并/去重、镜表、分位数、每 10s 切点、ass/srt 语速、`advice` 夹取、闭环四项阈值；**触表抽帧**（默认快定位 `-ss` 在 `-i` 前、`fast_seek=False` 回退、4 路并发真的重叠、帧文件按镜号零填充保证行序、`REVERSE_SHEET_WORKERS=1` 退回顺序）（90 项） | <1s |
| `test_lane_baselines.py` | 基线模板库：slug/中文名哈希、重名 `-2`、坏 JSON 跳过、`tpl:` 与裸 id 解析、画幅元信息、`talk.baseline_file()` 五级优先级（37 项，模板目录指向临时目录） | <1s |
| `test_talk_render_pil_boards.py` | Pillow 通道 **12 类板全覆盖**：拆解口径与 HTML 侧同源（`is` 同一函数）、拆不出元素返回 False 走兜底、渲出来不是纯底色、标题落在 kicker 金线下方、末行不塌、12 板逐块"有内容 + 有图形结构"、引文板左侧金竖条（83 项，只用 PIL） | ~4s |
| `test_talk_render_html.py` | talk 的 HTML 场景通道纯函数：中文数字/百分比解析、`build_data` 字段映射与竖屏标记、对照板 A/B 拆分、`build_html` 自包含性与内联 JSON 可解析、`frames.json` 的 mode 约定与 T4/T5 接线、**`scenes/manifest.json` 覆盖 12 板且 boot 必须最后**、三类新板提取器、**标题不许末行孤儿（fitHead/balancedLines 已被三块板采用）**（61 项，不需要 Chrome） | <1s |
| `test_voice_track_fallback.py` | T2 语音轨兜底 + 并发：`_synth_edge` 重试、失败后补**等长静音**占位、音轨不被截短、`silent_count` 落盘；`_synth_parallel` 4 路并发比顺序快 1.6× 以上、真的落在多线程、**并发下时间轴仍按句序单调累加**、失败按句隔离（21 项，打桩不联网，要 ffmpeg） | ~6s |
| `test_lane_concurrency.py` | 批量并发闸门 + 排队 FIFO：Chrome 池名额数=池大小（第 3 个拿不到）、换池重建信号量、`0`/脏值→不限、配置事实（talk≥2 / drama=1 / chrome_pool≥1）、两个键在 `_PIPELINE_CFG_KEYS` 白名单里、提交处按支路取上限且满额走排队；**排队先来后到**（序号排序、无序号不插队、取消/在跑的不占位、心跳停摆不堵路、放行要求队首、前端位次、**点开在跑/排队的任务会亮出进度卡**、点开已完成任务收起进度卡、排队卡片标题回落 `queue_note`）；**片段编码池**（`_clip_sem` 名额=池大小、换池重建、0=不限）与 **`ctx.run` 并发不串味**（两条真命令两线程，各自拿到自己的 stdout）；**reverse 触表抽帧池**（`_sheet_workers` = `sheet_pool` ÷ 支路上限：4/2→2、上限 1→4、池 3→1、0 与脏值回落默认、`--sheet-workers` 接线、步骤回执印「触表 N 路」）（56 项，纯静态+单元+两次 python 子进程，不需要起服务） | <1s |
| `test_talk_motion.py` | T5 镜头动效（Ken Burns）：逐镜出片且时长≈plan、画幅正确、**推拉方向量化**（无板型信息时偶推奇拉）、**方向按板型定**（时间轴/动线恒推、地点/人物恒拉，9 项）、`.build` 配方指纹（含 `preset`/`tune`，改档位必重编）、档位事实（ultrafast + `-tune stillimage`）、源图缺失返回 `[]` 让上层回落静帧、**片段 3 路并发比顺序快**且步骤按镜号排好（41 项，要 ffmpeg，自造 270×480 小图板） | ~13s |

**② 手动跑的**——`smoke_*.py` 真起一条任务把片子跑出来（十几秒到几分钟，依赖样本片），
**不进默认套件**。改到提交链、续跑、取消语义时跑它：

| 文件 | 覆盖 | 耗时 |
|---|---|---|
| `smoke_talk_lane.py` | talk 端到端：全链 / 续跑 / 取消（stub 引擎，20 项） | ~40s |
| `smoke_reverse_lane.py` | reverse 端到端：全链 / 续跑 / 取消 / 坏输入（真 ffmpeg，33 项） | ~60s |

```bash
python tests/test_reverse_baseline.py         # 也可直跑，秒级
python tests/smoke_reverse_lane.py            # 可传参考片路径，默认用 16:9 演示成片
```


## 新增一个测试

1. 放到对应分类目录，命名 `selftest_<主题>.py` 或 `selftest<主题>.mjs`（`run_all` 按前缀发现）。
2. 头部用统一锚点，**不要写死父目录层数**：

```python
import sys
from pathlib import Path

# 统一路径锚点：tests/_paths.py 按标志文件向根，测试挪到更深层级也不会断。
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _paths import ROOT, SCRIPTS as HERE, WEBAPP  # noqa: E402
```

   Node 测试同理，用相对路径回指被侧模块，例如
   `path.resolve(__dirname, '..', '..', 'webapp', 'static')`。

3. 自测必须是**独立可执行**的：直接 `python tests/<类>/selftest_x.py` 就能跑，失败 `sys.exit(1)`。
4. 不联网、不写 C 盘；临时产物落仓库 `.tmp/` 或 `tempfile`。
5. 只读真实 run 时，用 `ROOT / "output"` 下最新目录，缺失要能跳过而不是崩。

## 为什么不搬技能自测

`skills/<pkg>/scripts/selftest.mjs` 是**技能包的一部分**：技能会被单独安装/分发，
自测跟着包走才能保证「装到别处也能自检」。搬出来会让技能包失去自洽性，
且各技能 `SKILL.md` 里写的都是包内相对路径。所以只把「项目级」测试集中到这里，
`run_all.py` 用子进程就地调用它们（会自动设置 `SHUOHAO_SKILLS_DIR`）。

## 十个常踩的坑

- **`--only` 分类名拼错**：`--only webap` 不会报错，它会挑出 0 项然后打印「全通过」。
  拼之前先 `--list` 看分类名（`pipeline / script / stage / image / video / finalize / model / webapp / canvas / lanes / skills`）。
- **真机项没设 `NODE_PATH`**：断言全成 `None`、`rc=1`，像代码坏了（见上面「一键跑」）。
- **行尾**：Python 的 `Path.write_text()` / 某些编辑器会把 LF 文件写成 CRLF，
  导致整文件 diff。脚本里写文件后统一 `read_bytes().replace(b'\r\n', b'\n')` 还原。
- **变量先用后定义**：`pyflakes` 能抓（`tests/script/selftest_undefined_name.py` 已覆盖
  `webapp/*.py`）。这类错误会被流水线的 `except Exception` 吞成「步骤失败」，很难现场定位。
- **模块拆成子包之后，打桩入口变了**（P187 起）：`board_video` 被拆成 `webapp/board_video/` 后，
  六个被打桩的外部名字（`time` / `_beat_job` / `_check_cancelled` / `run_checked` /
  `_find_ffmpeg` / `_find_ffprobe`）**只在 `webapp/board_video/deps.py` 里 import 一次**。
  打桩写 `board_video.deps.time = 假时钟`，不要再写 `board_video.time = …`（那是门面上的属性，
  没有任何子模块会用到它，桩静默失效、测试改成跑真函数，症状是"跑得慢但全过"）。
  同理 `board` / `lanes.codev` / `lanes.talk` / `scripts/provider_gen` 各自有子包，
  按名字打桩前先用 `scripts/check_layout.py` 的 R10 / R11 两条看有没有打在副本上。
- **拆完子包，测试里"读源码"和"跑单文件"都要换入口**（P188 起）：`scripts/provider_gen.py`
  拆成 `scripts/provider_gen/` 之后，两类写法会一起红，而它们红的样子完全不像同一件事 ——
  ① `(ROOT / "scripts" / "provider_gen.py").read_text()` → `FileNotFoundError`，
  一律改成 `from _src import src_of; src_of("scripts/provider_gen.py")`
  （`tests/_src.py` 的 `FRAGMENTS` 里登记了 12 个碎片，顺序按原文件首次出现行号）；
  ② `[sys.executable, str(SCRIPTS / "provider_gen.py"), "image", …]` → 子进程必须改成
  `[sys.executable, "-m", "provider_gen", "image", …]` **并给子进程注入 `PYTHONPATH=<scripts>`**
  （包在 `scripts/` 下，不给路径就 `No module named provider_gen`）。
  还有一类更阴的：测试里写 `pg._DEADLINE` / `pg.time` / `pg._http` —— 拆包后这些名字
  各只有一份，分别在 `provider_gen.state` 与 `provider_gen.httpc`，**门面故意不导出**
  （导出只会造值拷贝），所以要么打 `/state` `/httpc`，要么会静默失效。


## 本轮基线（2027-01-02 实测，供对照）

`NODE_PATH` 设好、`PYTHONPATH` 没设的那一轮：**287 项 / 1175 秒（19.6 分钟）/ 276 通过 / 11 失败**。

P187（`logs/p187_runall.log`）实测 **287 项 / 280 通过 / 7 失败**，
与 P186 逐条比对为**新增 0 / 消失 3**。

P188 的基线写在 `docs/P188-provider_gen拆分与三层收敛.md` 第九节（本 README 不再抄第二份数字）。

**P189（`logs/p189_runall.log`）实测 287 项 / 278 通过 / 9 失败**，汇总行原文：
「汇总：278 通过，9 失败，0 已知失败（共 287）」。9 个失败与 P188 **逐条相同**
（`outline_token_budget` / `model_manifest` / `p15_fallback` / `selftest_api` /
`canvas_writeback` 五个历史项 + `p140` / `p141` / `p147` 三个真打接口，需先起
`server.py --port 8799`），**新增 0 / 消失 0**。起服务后单跑 `p140` 107/0、
`p141` 60/0、`p147` 91/0 全绿 → 折算 **281 通过 / 6 失败**，与 P188 一致。

**这一轮的教训值得单记**：`handlers_jobs.py` 改成子包后，第一轮全量跑出 **17 个红**，
全是同一根因（文件不存在 / 路径表达式拿到的不是文本），但**单测跑绿了 6 个就以为完事**。
「改完一批测试就跑全量」这个顺序不能反 —— 局部绿只能证明局部对。


P186（`logs/p186_runall.log`）实测 **287 项 / 277 通过 / 10 失败**，
与 P184b / P185b（均 276 / 11）逐条比对为**新增 0 / 消失 1**（`selftest_qc_timeout_resume` 转绿）。

**P187（`logs/p187_runall.log`）实测 287 项 / 280 通过 / 7 失败**，汇总行原文：
「汇总：280 通过，7 失败，0 已知失败（共 287）」。对照 P186 为**新增 0 / 消失 3**
（`selftest_video_p1`、`selftest_video_theme_and_ref_fallback`、`selftest_writeback_impact`
三条长期红，P187 改成按真实形态断言后转绿）。

P186 那一轮的 11 项里有 2 项是上面「环境要求」第 2 条的假红（`selftest_p127_batch`、
`selftest_p128_batch`，补 `PYTHONPATH` 后 163 项全过）。真正红的一直是下面这一族：

| 分类 | 项 |
|---|---|
| script | `selftest_outline_token_budget` |
| video | `selftest_grade_concat`（「独立 CLI：没有 job_runtime 时不用可取消执行器」） |
| model | `selftest_model_manifest`、`selftest_p15_fallback` |
| canvas | `selftest_api`、`selftest_canvas_writeback` |
| lanes | `selftest_p165_batch`（分段账时序：`parts=1249 total=1770`） |

**这 7 项随机器状态浮动，别把清单当契约。** 判断有没有回归，看「本轮比上轮多了谁」，
而不是「总共红了几个」：上一轮（P179）红的 `selftest_qc_timeout_resume`、
`selftest_video_async_e2e`、`selftest_p178_batch` 后来都已通过；
`selftest_qc_timeout_resume` 会在负载重的时候红、负载轻的时候绿（P186 收尾那轮转绿），
所以它红不红只能当参考。

## P189 补的两个坑（六个 → 八个）

### 坑七：给收敛层起别名，别名撞上原文局部变量

拆类时为少打字，把 `deps` / `facts` 缩成 `_d` / `_f`。但原文件里 `_d` 与 `_f` **本来就是局部变量名**（`_d = _spans.get(seg_id)` 在 `_h_get_job` 里）。改成模块级别名后，该函数里的 `_d` 从「局部变量」变成「模块级 import」，Python 抛：

```
UnboundLocalError: cannot access local variable '_d' where it is not associated with a value
```

**规程**：起别名前先 `Select-String` 一遍正文，确认这个名字 0 次出现；或直接用作用域绑定集查有没有函数在 shadow。本批最终用 `_deps` / `_facts`（原文均未出现）。

### 坑八：源码文本断言会因为「改名」变红，而不是因为掉功能

`tests/_src.py` 的 `FRAGMENTS` + `src_of` 解决的是「文件被拆了、读不到了」（P182）。P189 撞上第二种情况：**文件读到了，但代码里的名字被改了** —— 切分器把 `jobs` 换成 `_deps.jobs`，于是断言写死的

```python
'_keep_rels = {(j.get("output_rel") or "") for j in jobs.values()}' in _hj_src
```

对不上，报 `✗ 剪枝用全量 jobs.values()`。**这不是掉功能，是改名。**

解法是 `_src.src_norm()`：读源码后把 `\b(?:_deps|_facts)\.` 前缀剥掉再返回。

```python
from _src import src_norm
_hj_src = src_norm("handlers_jobs.py")   # 断言仍按原字面写
```

**不要**改成 `"for j in _deps.jobs.values()"` —— 那会把断言锁死在别名这个实现细节上，下次换别名又要改一遍，与「文本契约只锁行为」的初衷相反。

**顺带记一条**：洗测试的打桩引用时要先确认别名指向哪个模块。本批批量把 `X.jobs` → `X.deps.jobs`，把 `selftest_p120` 里的 `H.jobs` 也改了，而 `H` 是 `handlers_lanes`（没有 `deps`）→ `AttributeError`。

### 坑九：`WEBAPP.glob("*.py")` 这种「扫目录找符号」会因为子包变假红

`selftest_gallery_handlers` 原来遍历 `WEBAPP.glob("*.py")` 找 `_h_get_job_*` 的定义。文件拆进 `webapp/handlers_jobs/` 后，顶层 glob 扫不到子目录，5 个 handler 报「不存在」—— 不是 handler 没了，是扫描范围没跟着走。

**修法**：改成 `WEBAPP.rglob("*.py")` 并剪掉明显不含 handler 的重目录（`electron` / `static` / `node_modules` / `__pycache__` / `.git`）。**别用 `rglob` 不剪枝**：`webapp/electron/` 下面有几万个前端文件，直接 rglob 会跑到超时。

**判据**：拆完一个文件后，凡是「按目录搜集符号」的测试都要回头看一遍 —— 它们对位置敏感，但对**目录层级**的敏感往往被忽略（P189 之前只防了「按文件名读」这一种）。

### 坑十：路径表达式统一成 `src_path()`，而不是把 `src_of` 铺到三十个文件里

P189 的实情：**32 个测试文件、36 处**都是「拿 `handlers_jobs.py` 的路径去 read_text」，写法五花八门 ——

```python
(ROOT / "webapp" / "handlers_jobs.py").read_text(...)     # 最常见
(WEBAPP / "handlers_jobs.py").read_text(...)
_read(ROOT / "webapp" / "handlers_jobs.py")               # 自己的 helper 收 Path
("handlers_jobs.py", "_h_post_run", "…")                  # 元组第一项当路径
for fname in ("server.py", "handlers_jobs.py"):           # 循环里拼路径
src("webapp/handlers_jobs.py")                            # 又一个 helper
```

把这些统统改成 `src_of(...)`（拿文本）要同时改三种 helper 签名，容易改错。`_src.src_path(rel)` 反过来做：**返回一个真实存在的 Path**，内容是碎片拼接（且已剥别名前缀）。于是上述六种写法**只换路径表达式这一个 token**、其余一字不动：

```python
from _src import src_path
src = src_path("handlers_jobs.py").read_text(encoding="utf-8")
```

实现落在系统临时目录（`shuohao_src_frag/`，按 rel 的哈希前缀隔离同名），内容变了才重写。**注意**：它给的是「归一化后的拼接文本」，适合 `in` 判断与 `ast.parse`；**不适合**需要原始行号的场合。

## P190 补的坑（十一个）

### 坑十一：拆前端全局脚本，测试要么读碎片、要么读清单

`static/jobs.js` 拆成 6 个文件后，测试侧出现两型代价，处理方式完全不同：

- **读源码做断言**（`src` 里 `"某段字面" in src`、AST 解析、关键字扫描）→ 走 `src_of("static/jobs.js")`，
  它按 `FRAGMENTS` 里登记的 6 个碎片、按原文件行号顺序拼回一份文本。**顺序必须与 `<script>` 一致**，
  否则「A 在 B 之前」这类隐含依赖的断言会假红。本批在 `FRAGMENTS["static/jobs.js"]` 的注释里写明了这点。
- **把文件名当循环项做 `node --check`** → 不能用 `src_of`（那是文本不是文件）。改成引用
  `_src.JOBS_PARTS` 元组逐个 check。四处（`animatic` / `board_entry` / `run_params` / `submission`）
  统一改完，下一刀只改元组。

本批实测的分布（据实数，不是 R8 报的 8 处）：

| 型 | 文件数 | 处理 |
|---|---|---|
| `(WEBAPP/…/"jobs.js").read_text()` 直读 | 9 个 `.py` | `src_of("static/jobs.js")` |
| `_read(...)` / `_src(...)` 自有 helper | 3 个 `.py` | `_read(src_path(...))` / 保持本地 helper |
| 先赋路径、后 `read_text()` | 1 个 `.py` | `src_path("static/jobs.js")` |
| 文件名当循环项做 `node --check` | 4 个 `.py` | `JOBS_PARTS` 元组 |
| `.mjs` vm 沙箱数组加载 | 3 个 `.mjs` | 数组扩成七个文件名 |
| `.mjs` `slice(read('jobs.js'), 'function A', 'function B')` | 1 个 `.mjs` | 源文件改成函数实际所在文件 |

合计 **23 处 / 17 个文件**（13 个 `.py` 的 17 处 + 4 个 `.mjs` 的 6 处）。

后两类（`.mjs`）**只有跑全量才会红** —— `pytest` 收不到 `.mjs`，`run_all.py` 才收。
本批 4 个 `.mjs` 全是在 13 个 `.py` 单跑全绿之后才冒出来的。所以「改完先单跑」之后
必须紧跟一次全量，中间不要插别的改动。

另一个坑：**别在浏览器工具的隔离世界里用 `typeof window.xxx` 验证拆完还在不在**。
页面主世界的全局变量在隔离世界看不见，十个函数全报 `undefined`，看着像全炸了。
有效的验法是走界面（点列表、点详情、点日志、点清理浮层），看 DOM 里出来的是不是那几个文件生成的。

## P191 补的坑（十二个）

### 坑十二：拆完之后，打桩要改「两处」，不是一处

`handlers_lanes.py` 拆成 21 个文件、可打桩面收进 `deps.py` 之后，测试侧要做的不是「把打得响的桩改个地方」，
而是**两个动作**：

1. **写**：`HL.jobs = fake` → `HL.deps.jobs = fake`（桩打到真身上）；
2. **读**：同一文件里为了「事毕恢复原状」而先存一份真身 —— `real = HL.jobs` ——
   这行**也是属性访问**，也要改成 `HL.deps.jobs`。

只改第 1 个，`finally` 里 `HL.jobs = real` 或者 `real and HL.jobs(...)` 那一句就是
`AttributeError: module 'handlers_lanes' has no attribute 'jobs'`。本批先只改了赋值，
四处 `selftest_*` 集体报这个错，才补的读取。

固化成规程：**门面收敛之后，测试侧凡是 `ALIAS.NAME` 形态（读也一样）都要按 `ALIAS.HOME.NAME` 改一遍**，
替换规则写成幂等的（`ALIAS.detail._cold_cache_path` 不会再被二次替换）。

### 坑十三：给测试补 import，要插在 `#` 前面

批量脚本常这么干：找到 `from _src import a, b` 这行，在行尾追加 `, src_path`。
但真实文件里这行常带注释：

```python
from _src import src_of, src_norm# noqa: E402  P189：handlers_jobs 已拆子包
```

追加到行尾等于写进注释 —— 语法合法、`compileall` 不报错、`import` 里没有 `src_path`，
一直到 `NameError: name 'src_path' is not defined` 才现形。
正确做法：**按 import 语句解析，把新名字插进名字列表，注释原样保留在行尾**。

### 坑十四：批量改测试之后先做「改动面归因」

一次机械替换会顺手改到与本批无关的文件（本批 43 个：它们也有同样的 `from _src import` 行，
被追加了用不到的名字与一句注释）。提交前用

```
git status --porcelain   # 逐文件判断是否出现新 helper 调用 / 是否出现被拆文件名
```

筛出「两者都不涉及」的文件，`git checkout --` 还原。**先归因再跑测试** ——
否则跑出来的红项里混着噪声改动，定位成本翻倍。

### 坑十五：映射表里的「名字 → 归属模块」必须 grep 确认

本批把 `_cut_timeline` 的归属按「行号落在哪个区间」猜成了 `cutcheck`，真身在 `timeline`
（L5235 落在 5173–5839）。测试报的是
`AttributeError: module 'handlers_lanes.cutcheck' has no attribute '_cut_timeline'`，
一看就知道猜错，但如果名字在两个模块里都存在（跨组 `from .x import y` 引同一对象），
猜错也**不会报错**，只会静默打到一个没人在用的名字上 —— 那类只能靠 R10/R11 兜。


### 坑十六：`.tmp` 不是纯临时区，删之前先 grep

P191 清空间时把 `.tmp` 下 26 个历史探测目录整批删了，其中 `p17` 里放着
`E01_36s.mp4` —— 它是 `selftest_lanes_predict.py` 与 `selftest_reverse_force.py`
**共用的真实片样本**。删完这两条立刻红：

```
FileNotFoundError: [WinError 3] ...\tmpj9oao6pi\final\E01.mp4
```

崩在 `(out/"final"/"E01.mp4").unlink()`，看起来像测试自己的时序问题，
实际是「造片那一步 `if with_mp4 and SAMPLE.is_file()` 静默跳过了」。

判据：删 `.tmp` 下任何目录前，先跑

```powershell
cd <repo>
Select-String -Path tests\*.py,tests\lanes\*.py,tests\image\*.py -Pattern '\.tmp' | Select-Object Filename,LineNumber,Line
```

凡是 `ROOT / ".tmp" / "<名字>"` 出现在测试里的，那个名字就是样本，不能删。
已知的固定样本：`.tmp/p17/E01_36s.mp4`（36 秒 1280×720，`ffmpeg -f lavfi -i testsrc2=…`
重建即可）、`.tmp/p115_aspect.json`、`.tmp/p124ut_zoomrun`、`.tmp/p28_thumbs`。

## P192 补的坑（十七、十八）

### 坑十七：`func_of` 的缩进写死成 2，平铺之后一个函数都抽不出来

`lanes.js` 原来是一个 IIFE，顶层函数收尾是 `\n  }`（缩进 2），所以
`tests/lanes/_js.py::func_of(src, name, indent=2)` 把 2 写死在默认值里。

P192 把它切成 12 片、顶格平铺到 script 顶层，收尾变成 `\n}`（缩进 0）——
`func_of` 无论找哪个函数都返回空串，`selftest_p119_batch.py` 的 7 项跟着红，
报的是 `t.js:178` 那段渲染不出来。**症状在 JS harness，病根在抽取函数。**

修法：`indent=None` 作默认，走 `module_indent(src)` 按这块源码自己的层级算。

### 坑十八：修了 `func_of` 还在报同样的错 —— 病在它下游

改完默认值，`selftest_p119_batch.py` 依然 7 红。原因是 `module_indent()` 依赖的

```python
_DEF_ANY = re.compile(r"^( +)(?:async )?(?:const |function )", re.M)
```

`( +)` 只认 **1 个空格以上**。平铺文件的模块级声明是 0 缩进，它匹配不到，于是取到了
「函数体里的第一层」→ `module_indent` 仍返回 2 → `func_of` 还是抽不出。
把 `+` 改成 `*`（`^( *)`）之后 `module_indent=0`，`p119` **97/0**、`p177` **46/0**。

**规程**：一处判据修完还在报同一个错，说明病在它下游，别再在原来那处加打印；
先把「它依赖的下一层」单独跑一遍（本批就是先单跑 `module_indent(JS)` 打印出 2 才定位的）。

### 坑十九：分片之后，「这个函数在哪个 URL 里」成了测试要写清的事实

`selftest_p177_batch.py` 原来把 `JS_PATH` 指向单文件读文本、真机段取 `/static/lanes.js`。
分片后要改成 `PARTS = sorted(...glob("lanes_??_*.js"))` + `src_of`，语法检查逐片 `node --check`，
真机段分别取 `/static/lanes_01_boot.js`（验 `lanes:listStr` / `afterFirstPaint`）与
`/static/lanes_08_jobs_list.js`（验 `warmRetryBound`）。

**别嫌这一改麻烦**：它把「某函数属于哪一片」变成了测试里的显式断言，
以后谁把函数挪到别的片，这条会立刻红 —— 这正是分片后最需要的那层保护。

### 坑二十：在浏览器里读 `window.xxx` 全是 undefined，不代表脚本没跑

`tab.evaluate` 跑在**隔离上下文**，看不到页面主世界的全局变量：`window.__lanes`、
`window.afterFirstPaint` 一律 `undefined`，看着像 12 片全没执行。

判「JS 到底跑了没有」要用 **DOM 证据**，三样任取其一即可：

- JS 才会写的 DOM 属性 —— 本页是 `#jobList` 上的 `data-p177-bound="1"` 与 `data-warm-retry-bound`；
- `performance.getEntriesByType('mark')` 里 `lanes:*` 那一串（`jsStart` / `initStart` / `firstRow` /
  `listStr` / `listHtml` / `initJobs` / `initDone`）；
- 只有跑起来才会有的界面文本 —— 本页是耗时账「这次列表 1.19 秒：取任务 64 毫秒 / 判定 2 毫秒 /
  摘要 1.12 秒 / 拼装 1 毫秒」。


### 坑二十一：`output/_tests` 里也有共享样本，按 mtime 清理会连它一起删

P192 按用户口径清 `output/_tests`（只删 7 天前、近 7 天留样）时，删掉了 168 个顶层目录，
其中 **`p33-src` 不是测试产物，是 6 条测试的输入样本**：

| 谁用 | 用什么 |
|---|---|
| `selftest_cut_parallel` / `cut_precheck` / `cut_reconcile` / `cutlist` | `p33-src/E01_36s.mp4`（33.77 秒样片，时长被断言写死） |
| `selftest_media_bridge` | 同上 + `p33-src/E01_tts.mp3` |
| `selftest_reverse_read` | 同上 + `p33-src/E01_truth.txt`（台词，用于算字符相似度） |
| `selftest_cut_parallel` | `p41/rot/rot90real.mp4`（显示旋转 90° 的夹具，`rot=90` 读得到） |

删完 7 条测试红，症状各不相同（`总长 ≈ 33.77s` 断言对不上、`旋转夹具在盘上` 找不到文件），
看起来像「拆包拆坏了」，实际是样本没了。

**两条硬规矩**：

1. **删 `output/_tests` 前先 grep 测试里的 `_tests` 路径**（同坑十六，但范围更大）：
   ```powershell
   Select-String -Path tests\*.py,tests\lanes\*.py,tests\image\*.py,tests\webapp\*.py -Pattern '_tests' |
     Select-Object Filename,LineNumber,Line
   ```
   出现在 `SAMPLE = …` / `SRC = …` 这类**读入**位置上的，都是样本，不在清理范围。
2. **样本必须能重建**。`output/` 是 gitignore 的，样本删了就没有第二份 —— 所以
   `tests/samples/rebuild_p33src.py` 是真源：它用 edge-tts + ffmpeg 重建 `p33-src` 三件套
   与 `p41/rot/rot90real.mp4`，并保证片长精确 **33.770 秒**（cutlist / cut_reconcile 的
   `< 0.05` 断言依赖这个数）。

**重建时踩的两个坑**（脚本注释里也写了）：

- `ffprobe -show_entries format=duration -of csv=p=0` 读 edge-tts 出的 mp3 返回空串，
  被 `max(dur, 20)` 兜成 20 秒，后半段台词整段被裁 → 相似度掉到 84%。
  用 `scripts/voice_track.py::_ffprobe_dur`。
- 时长要**双向对齐**：长了裁 `-t`、短了 `apad` 补静音。只做「裁」这一条，
  合成比 33.77 短时片长就随机飘，断言照样红。


### 坑二十二：`output/_tests` 里还有「历史产物当输入」的一整类测试 —— 缺了要 SKIP，不要报红

坑二十一修的是 7 条**样本**测试。同一刀清理还打红了另外 **16 条**：它们拿更早批次的**真跑产物**
当输入（剪辑单 `edit.json`、成片、关键帧 jpg、体检账、`beds.json`、talk 试片 mp4）。这些产物
删了就没法「重建」—— 造一个形状对、内容不对的假货只会把断言骗绿。

所以引入 `tests/_fixtures.py`，口径是**缺夹具 → SKIP，且跳过得看得见**：

```python
from _fixtures import need
need("output/_tests/p96/gate3_9x16", why="p112 拿 edit.json 校验剪辑单")
```

- 路径都在：什么都不做，照常跑；
- 缺任一条：打印 `__SKIP__ 缺夹具：<路径>（<why>）`，`sys.exit(0)`；
- `run_all.py` 认 `__SKIP__` 标记，把这类测试单独计进**跳过**，既不算通过也不算失败，
  汇总里打印一行 `跳过 N 项（缺历史产物夹具，不是失败）：` 加原因。

为什么不让它 exit 1 然后进 `known_failures.json`：`known_failures` 的语义是「照跑照红、
已知有问题」，而这些测试**根本没跑**。混进去之后，真回归和「输入不在」就分不开了 ——
P192 这一刀之后，20 条红里有 16 条是「输入不在」，只有 4 条是真问题，这个比例说明一切。

**新写测试时的规矩**：凡是读 `output/_tests/**` 的，都在 import 之后加一行 `need(...)`；
夹具必须是**能在本机重造的东西**（样片、试片），或者干脆别依赖它 —— 用手写的 `sample_board()`
这类构造函数造输入，比读历史产物稳。

### 坑二十三：状态类接口的测试，断言「一次画对」是不够的

P193 修「启动预热一直显示正在预热…」，第一版改了 `warmLine` 的 `running` 分支，让它起轮询。
单测当时是绿的 —— 它只断言了「`running` 分支里出现了 `startWarmPoll()`」。真机上手一验就露了：
页面刷新后 0.8 秒画的是「这个进程没预热（或还没开始）」，那是 `idle` 分支，**那一支没起轮询**，
于是页面停在 `idle` 上不动，11 秒后仍原话。

**教训**：状态显示类功能，测试要断言的是**状态机**，不是某个分支的某一句话。P193 最后落成三条：

1. 终态才停：`if (st === 'done' || st === 'fail') stopWarmPoll();`
2. 其余（含 `idle`）都追：`else startWarmPoll();`
3. 轮询里用「只画」的 `paintWarm`，**不许回调 `warmLine`** —— 否则每轮都重新进状态机，
   60 秒预算被清零，等于没有上限。

写这类断言时还有一个真实陷阱：`JS.split("if (st === 'done') {", 1)[1]` 会切到**别人的代码**上。
全文里 `if (st === 'done') {` 第一次出现在列表行状态渲染那一带，必须先
`JS.split("function warmLine(w) {", 1)[1]` 把范围收进目标函数体内再切分支。P193 第一版就吃了这个，
断言红得莫名其妙（切出来的是列表行那段 5313 个字符）。

### 坑二十四：页面上的自动探测请求，会把「页面安静」类判据顶死

`server.py` 的 `_warm_quiet(idle=3.0, cap=90.0)` 判「页面安静满 3 秒才让预热动手」，
依据是 `_LAST_PAGE_HIT`，而 `_note_page_hit()` 在**所有请求入口**都记一笔。

P193 加了一条 1.5 秒一次的探测 `/api/lanes/warmup`，于是这条探测自己把门顶住了：
3 秒安静窗口永远等不到，预热一路被推到 90 秒上限，页面看起来就是「一直没预热」。
实测证据是网络面板里 50 多条探测全 200、服务端一直回 `idle`。

修法不是放慢探测，而是**概念上分开**：只读探测不算「有人在用页面」。
`_note_page_hit(path)` 现在会先剥 query 再比对 `_QUIET_EXEMPT`，命中就不记；
四处调用点（GET 入口 / POST 入口 / `_send_html` 结尾 / `_send_json` 结尾）都补了 `path`。

**以后再加任何自动轮询**（列表 15 秒、明细轮询、心跳），都要先问一句：
它会不会把某道「安静才动手」的门顶住？会，就进豁免名单；不会，才按人操作计。

### 坑二十五：`setInterval` 轮询在慢响应下会叠请求，`setTimeout` 链不会

P194 把"追终态"抽成 `pollUntil()` 之前，预热和冷成本盘点各写了一份手写递归。
抽的时候第一版想用 `setInterval(fn, 1500)` 省事 —— 一验就看出问题：**`setInterval` 不会等上一轮回来**。
服务端预热那几秒正好在做语音探测与图板大件，响应偶尔 2 秒，于是两三轮请求同时在飞，
每轮都 `paintWarm()` 一次，页面上的步名开始跳（第 3 步 → 第 2 步 → 第 3 步）。

改成 `setTimeout(step, ms)` 链：上一轮 `resolve` 之后才排下一轮，间隔是从"上一轮结束"算的，不是在固定节拍上叠。
代价是慢响应时轮询变稀 —— 这正是想要的，追终态的界面不怕稀，怕乱。

单测怎么断言这件事：不要断言"用了 setTimeout"，那太脆。断言**行为**更好写：
给 `pollUntil` 一个 `fetchFn` 返回 pending 的 `Promise`，看第二次调用有没有在第一次 resolve 之前发生。
本批那 9 条断言里有 2 条是这个形态（用一个手工 `resolve` 的 Promise 卡住第一轮）。

### 坑二十六：前后端共用一份"枚举"，测试要断言逐字一致，还要指明哪端是权威

预热六步的名字后端在 `boot.py::_WARM_STEPS`、前端在 `lanes_12_init.js::WARM_STEP_ORDER`，
两边各写一份（跨语言，没法共享）。这类东西最容易"改了一边忘了另一边"：
后端加一步、前端不知道，界面上就会显示「第 7/6 步」。

本批的断言形态是**跨语言逐字一致**：测试里正则抠出两边的元组字面量，逐项比对，
多一条少一条都红。另外还要断言"哪端是权威"——本批约定**后端为准**，
所以测试的失败信息写的是「后端加了步，前端没跟上」，而不是含糊的"不一致"。

### 坑二十七：真机上走不到的分支，只能靠故障注入验；单测断言字符串不算"看到过"

`fail` 分支的文案「✗ 预热失败 …」在正常机器上根本进不去 —— 预热在冷启最长也只 14 秒，不会出错。
P193 的坑二十三已经教过一次"单测绿、真机白"，这次不再重复：给 `start_warmup` 加了个
`LANES_WARM_FAULT` 环境变量，命中就抛。

验完的流程也要写清，因为它涉及"把正在用的服务停掉"：
停 8799 → 删 `webapp\.jobs\server.lock` → 带 `LANES_WARM_FAULT=1` 起一次 → 刷新页面读 `#sysWarm` 拿文案 → 截图 →
**停掉、不带 fault 重起**（不把注入状态留给人用）。

顺带一个时序事实，验证时一定会撞：`main()` 里预热是「`sleep 4.0` → 自请求 `/lanes` 与 `/api/jobs` →
等页面安静 3 秒 → `start_warmup(delay=0.2)`」，所以起完服务立刻查 `/api/lanes/warmup` 一定是 `idle`。
第一版验证就是在这里误判成"预热没起来"，白等了两次。

## 本轮基线（P194 收尾实测，2027-01-03）

`logs/p194_runall.out`，全量 `tests/run_all.py`，**约 18 分钟**：

```
汇总：267 通过，6 失败，0 已知失败，16 跳过（共 289）
```

对照 P193（267 / 5 / 0 / 16 / 288）：**总数 +1**（新增 `selftest_p194_static_stamp_and_poll` 43 条断言），
**通过数持平** —— 因为本轮多出第 6 条红，下面单独说。

5 条历史红与 P193 逐条同名，不是回归：

| 测试 | 卡在哪一句 |
|---|---|
| `selftest_outline_token_budget` | `episodes 在 adaptation 之前（截断时关键字段先落地）` |
| `selftest_model_manifest` | `13 个 profile` 实为 17 |
| `selftest_p15_fallback` | `_llm_chat` 内触发点应 2 处，实为 0 |
| `selftest_api` | 本机无完整真实 run（`segments+frames>0`），run 级断言跑不了 |
| `selftest_canvas_writeback` | 同上，`GET /api/runs/<id>` 拿不到真实 run → 404 |

**第 6 条红（`selftest_p165_batch`）是并发噪声，不是回归。** 它卡在
「分段账与 total 对得上（缺口 < 500ms） parts=1418 total=2661」—— 这条断言读的是
`logs/startup.json`（服务启动时写的真值）。当时全量回归正在跑、我同时在重启服务，
`module_import` 被 CPU 竞争拉到 1178ms（平时 822ms），缺口 1243ms 主要来自
「解释器冷启动 → 第一段计时开始」这一截本来就不进 `parts`，竞争下被放大过 500ms 阈值。

**重启一次、不并发再单跑：`P165 单测：32 过 / 0 败`，缺口对得上。**
这条要记进坑二十七的尾巴：**读"真值时序数据"的测试，跑的时候不能有别的重活在抢 CPU**；
要么给这类断言加一句「并发时跳过」，要么把测量窗口锁住，别让它随机变红 —— 随机变红的判据比没有判据更糟。

16 条跳过仍是 P192 那 16 条（缺真实 run / 缺 fixture / 缺外部工具），本批未动。


