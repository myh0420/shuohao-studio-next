# shuohao-studio-next 使用说明

本文有两条主线，先认门：

- **剧情短剧（主线）**：一本小说进、一集成片出，十二步顺序跑 —— 见 [完整管线](#完整管线)、[Step 1–13](#快速开始从小说到分镜报告)。
- **支路工作台（`/lanes`）**：手里已经有一份东西（口播稿 / 参考片 / 剪辑单），只把它做成片子 —— 见 [支路工作台](#另一条主线支路工作台lanes2026-01-01-补)。

其余章节（多模型配置、故障排查、桌面版、config.json 速查、历史续修）两条主线共用。

## 环境变量参考（速查）

多数变量在对应技能章节也有提到，这里集中列出全部**实际生效**的环境变量，方便排查「某功能找不到 key / 找不到解释器」之类的问题。  
规则：**API 密钥一律走环境变量或 `webapp/credentials.json`（加密），绝不写进代码、镜像或 git**；本机专属路径用变量/本地配置（gitignored）注入，不写死绝对路径。

### 一、API / 凭据类

| 变量                                                  | 用途                                                                 | 何时必填                                             | 说明                                                                                                                                                                                                |
| --------------------------------------------------- | ------------------------------------------------------------------ | ------------------------------------------------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `AGNES_API_KEY`                                     | Agnes 图片 / 视频 / LLM 引擎密钥                                           | 用 `agnes` profile 时                              | 见 Step 3b / Step 9 及各技能 README                                                                                                                                                                    |
| `ARK_API_KEY`                                       | 火山 Ark（豆包 Seedream / Seedance）密钥                                   | 用 `ark` profile 时                                | 见「多模型配置中心 / 故障转移」                                                                                                                                                                                 |
| `CQ_API_KEY` / `CQ_API_BASE` / `CQ_API_MODEL`       | character-qc 漂移检测「远端视觉后端」——默认由配置中心 `vision_profile` 注入（不再硬绑 agnes） | 跑漂移检测时（或想手工覆盖 vision_profile 时）                  | `INTEGRATION.md` 有详述；`vision_profile` 可在「模型选择」卡片单独设                                                                                                                                               |
| `CQ_LOCAL_BASE` / `CQ_LOCAL_MODEL` / `CQ_LOCAL_KEY` | 漂移检测「本地视觉网关」（默认 8797）                                              | 可选，不设走远端                                         | 例：`http://localhost:8797/v1`。**注意**：默认模型名 `omnistudio-vision` 不在 8797 `/v1/models` 里，实测会被 `route=unknown_model` 改路由到别的模型；这条只在远端 api 链全挂时兜底，建议把 `CQ_LOCAL_MODEL` 改成 `/v1/models` 里真实存在且实测能看图的多模态模型 |
| `CQ_HTTP_TIMEOUT` / `CQ_HTTP_RETRIES`               | 漂移检测单次超时(秒) / 每后端重试                                                | 可选，默认 `120` / `2`                                | —                                                                                                                                                                                                 |
| `CQ_BACKENDS`                                       | 漂移检测「视觉后端故障转移链」：JSON 数组，由流水线按配置页「故障转移 → 漂移检测」顺序注入                  | 可选，流水线自动注入                                       | 每项 `{label,baseUrl,model,key}`；未设 / 空 / 坏 JSON 均退回 `api → local` 旧行为；CLI 显式 `--backend api\|local` 优先于链                                                                                           |
| `OPENAI_API_KEY`                                    | character-refs 的 `openai` 引擎 / character-qc 兜底                     | 可选                                               | —                                                                                                                                                                                                 |
| `COMFY_URL` / `COMFY_USER` / `COMFY_PASS`           | ComfyUI 本地出图引擎                                                     | 用 `comfyui_local` 时                              | `skills/character-refs/references/models.md`                                                                                                                                                      |
| `SHUOHAO_MASTER_KEY`                                | 凭据加密主密钥：加密 `webapp/credentials.json` 里的 API key（绝不存明文）             | 启用凭据加密时                                          | 可用 `webapp/master_key.json`（gitignored）替代；见 `server.py` / `encrypt_key.py`                                                                                                                        |
| `SHUOHAO_IMG_CB_KEY`                                | ④b 图片异步回调的 HMAC 共享密钥                                               | 可选；不设则由 8765 懒创建 `webapp/.jobs/img-callback.key` | 8765 与 `provider_gen.py` 必须读同一份，否则回调 401。见 Step 3b「3b-1 异步兜底」                                                                                                                                     |
| `SHUOHAO_IMG_ASYNC`                                 | ④b 异步兜底总开关（`0`/`false`/`no` = 关闭，走纯同步）                             | 可选，默认开启                                          | 排查同步路径或网关未升级时用；关闭后请求体与旧版一字不差                                                                                                                                                                      |
| `SHUOHAO_WEBAPP_PORT` / `SHUOHAO_WEBAPP_HOST`       | 8765 启动参数回写，供 ④b 拼回调地址（`/api/image-callback`）                      | 自动注入                                             | `server.py` 在 `main()` 里按 `--port/--host` 设置；手工跑流水线时才需要自己设                                                                                                                                        |

### 二、路径 / 运行时类

| 变量                                                             | 用途                                             | 何时必填                          | 说明                                                                                                                                              |
| -------------------------------------------------------------- | ---------------------------------------------- | ----------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| `SHUOHAO_PYTHON`                                               | 桌面端 Electron 拉起 server 时使用的 **Python 解释器绝对路径** | 可选；不设则回退 `python`/`python3`   | 路径匿名化引入：避免写死本机路径，并可锁定 3.13 绕过 PATH 上 3.14 起不来的坑。等价兜底：`webapp/electron/local-config.json`（gitignored）的 `python` 字段                               |
| `SHUOHAO_SKILLS_DIR`                                           | 指向项目 `skills/` 目录；report 脚本与 server 注入子进程时使用   | 通常自动推导，无需手动设                  | `server.py` 按仓库结构自动注入                                                                                                                           |
| `SHUOHAO_GATE_LOG_DIR`                                         | 质检门日志 `.gates.jsonl` 的归属 run 目录，避免多任务日志串台      | 自动按 run 注入                    | —                                                                                                                                               |
| `FFMPEG_BIN` / `FFMPEG_PATH`（及 `FFPROBE_BIN` / `FFPROBE_PATH`） | ffmpeg / ffprobe 可执行路径                         | 可选                            | 不设则按 `vendor/ffmpeg/` → `ffmpeg-static` → 系统 PATH 查找                                                                                            |
| `FONT_PATH`                                                    | 中文字体路径（合成字幕 / 水印用）                             | 可选                            | 不设则按系统（Win msyh/simhei、mac PingFang、Linux Noto CJK / 文泉驿）                                                                                       |
| `TEN_VIEW_REFS`                                                | 角色十视图「参考图模式」开关（`both`/`expr`/`mid`/`back`）     | 可选，覆盖 config                  | `skills/character-refs/references/ten-view-prompt.md`                                                                                           |
| `TTS_GATEWAY`                                                  | `finalize.py` 合成有声成片时的 TTS 网关基址（环境变量级覆盖）       | 可选，默认 `http://localhost:8796` | 独立 enhanced-tts-gateway；配置页「模型选择 → TTS 配音模型」选的 profile 优先（`--gateway-base`），环境变量仅在 `gateway` 引擎且未传 `--gateway-base` 时兜底。见 `scripts/finalize.py` |
| `CHAR_REFS_DIR`                                                | `fix_char_face_consistency.py` 的角色参考图目录        | 可选，默认 `character-refs`        | —                                                                                                                                               |
| `CHARACTER_REFS_CONFIG`                                        | character-refs 配置文件路径                          | 自测用，默认 `config.local.json`    | —                                                                                                                                               |
| `HTTPS_PROXY`                                                  | 出网代理（部分网络需要）                                   | 可选                            | 失效端口会拖死全流程，见 `scripts/README.md`                                                                                                                |

> 设置示例（PowerShell）：`$env:AGNES_API_KEY = "你的密钥"`；bash：`export AGNES_API_KEY="你的密钥"`。  
> 桌面端本机 Python 若不在 PATH，推荐在 `webapp/electron/local-config.json` 写 `{"python":"C:/.../python.exe"}`，或在启动前 `set SHUOHAO_PYTHON=...`，二者等效。

### 路径约定：REPO_ROOT（代码内常量，不是环境变量）

`REPO_ROOT` 是 Python 脚本里的一个常量，用来**取代写死的本机绝对路径**（如 `E:/AI/shuohao-studio-next/...`），让仓库克隆到任何机器、任何目录都能直接运行，且代码里不暴露开发者的真实路径（即「路径匿名化」的核心约定）。

定义方式（两种，取决于脚本所在层级）：

```python
from pathlib import Path
# 仓库根目录下的脚本（如 resume_monitor.py）：
REPO_ROOT = Path(__file__).resolve().parent
# scripts/ 子目录下的脚本：
REPO_ROOT = Path(__file__).resolve().parent.parent
```

- `__file__` 是当前脚本自身的路径；`resolve()` 解析符号链接并转为绝对路径；`parent` 往上层数：根目录脚本上 1 层即到仓库根，`scripts/` 下的脚本上 2 层到仓库根。两种写法最终都指向同一个仓库根，不要「统一」成同一种，否则层级会错。
- 用法：所有产物路径都用 `REPO_ROOT / "相对子路径"` 拼接，**不要再写任何以 `C:/`、`E:/`、`/Users/`、`/home/` 开头的绝对路径**。

```python
OUT = REPO_ROOT / "output" / "run-1792845435" / "frames"   # ✅ 相对仓库根，可移植、无个人路径
```

注意：

- `REPO_ROOT` 是**代码常量，不是环境变量**，不需要在 shell 里设置。
- 个别脚本里 `output/run-1792845435` 的 `run-1792845435` 是本项目某次运行的 **run 目录名（产物 ID）**，不是个人路径；它属于「运行产物」范畴，与 `REPO_ROOT` 的「仓库根」是两回事，不影响可移植性。

## 完整管线

```
小说原文
  │
  ▼
① novel-outline        改编大纲五件套        （模型写）
  │  outline.json
  ▼
② novel-characters     角色设定              （模型写 → cast.json）
  │
  ▼
③ novel-art            美术设定              （模型写 → art.json）
  │
  ▼
④ novel-script         剧本                  （模型写 → script.json）
  │
  ▼
⑤ novel-staging        开场站位              （模型+程序 → staging.json）
  │
  ▼                              ↓
⑦ novel-storyboard ← ⑥ character-refs
   分镜编排 + 圣经卡注入     十视图圣经卡生成
   → board.json + report.html
   （现编号：③圣经卡在 ②角色之后、④美术之前；⑦分镜仍在站位之后）
  │
  ▼
⑧ 报告                 四份报告挂图（分镜/角色/美术/站位 → report.html）
  │
  ▼
⑨ 视频生成              （外部：H3 / Wan / Seedance，可叠加电影质感）
  │  生成 frames/E{ep}-{n}.mp4
  ▼
⑩ 漂移检测（character-qc）  （VLM 比对，可跳过）
  │  results.json + qc-report.html
  ▼
⑪ 合集视频             每集合成一条完整 mp4 + 电影质感（ffmpeg 拼接，需装 ffmpeg）
```

![运行流程图](docs/流程图_运行流程.png)

**关键：按「是否调用模型/Web 网关」分层——只要经网关（含本机 8797 免 key 网关）就算 API 调用**

> 口径：**纯程序** = 不调任何模型/网关，确定性脚本即可完成；**文本模型 API** = 经 `llm_spec`（默认本机 8797 `free-llm-gateway`，免 key 但**仍是 API 调用**，只是不花外部 key 的钱）；**图片/视觉 API** = `has_img` 图片网关、`has_vid` 视频网关、VLM 视觉模型。旧文案「①→⑤ 无 API key 也能跑」把「免 key」误写成「无调用」——本机 8797 同样是网关请求，只是不出外网。

| 层次       | 步骤                                    | 真实调用                | 关掉的办法                                     |
| -------- | ------------------------------------- | ------------------- | ----------------------------------------- |
| 纯程序（零模型） | ①b 设定锚、⓪ 自检、① 数组规范化、⑥站位、⑧报告           | 本地脚本/规则             | —（本来就不需要）                                 |
| 文本模型 API | ①大纲、②角色、④美术、⑤剧本、⑦分镜（seed 骨架 + LLM 填充） | `llm_spec` → 8797 等 | 无（seed 只出骨架，填充必须有文本模型）                    |
| 图片 API   | ④b 场景/道具、③十视图、⑧关键帧                    | `has_img` → 图片网关    | `skip_scene_props`（仅④b）；③/⑧ 是核心产物，关了就出不了图 |
| 视觉模型 API | ⑩漂移检测                                 | VLM                 | `skip_drift_qc`                           |
| 视频 API   | ⑨视频                                   | `has_vid` → 视频网关    | 无（⑨的产物）                                   |

**执行顺序 ②→③→④ 只调整「图片 API 步骤」的位置，不改变上表任何归属**：③仍走 `has_img`，②④仍走 `llm_spec`，无 key/无网关时③优雅跳过（`has_agnes` 守卫 + try/except），不阻断②④。前移的收益是把最耗时、最易失败的十视图提前暴露；代价是纯文本模式下③会多空转一轮（被吞成 skip）。

---

## 快速开始：从小说到分镜报告

![代码架构图](docs/流程图_代码架构.png)

### 准备工作

```bash
cd <repo-root>
WORK=examples/我的短剧    # 你自己的工作目录
mkdir -p $WORK/{outline,characters,art,script,staging,storyboard,cast,frames}
```

### Step 1 — 改编大纲

```bash
cd skills/novel-outline/scripts
# 若只有原始小说，先确定性切分章节（仅切分，不生成内容）：
node novel-outline.mjs chunk "$WORK/小说原文.txt" "$WORK/volumes"
# 大纲正文需要 LLM：由 novel-outline 技能（Agent 驱动）产出 outline.json。
# 校验已存在的大纲：
node novel-outline.mjs checkup "$WORK/outline/outline.json"
```

产出：`outline.json`（改编说明、人物表、爽点表、分集梗概、资产清单）  
注意：`novel-outline` 的「内容生成」依赖 LLM（Claude/Codex 等 Agent）；本仓库脚本/服务端只做确定性编排，不会自动生成大纲正文。

### Step 2 — 角色设定

```bash
cd ../novel-characters/scripts
node novel-characters.mjs seed "$WORK/outline/outline.json" > "$WORK/characters/cast.json"
# 可选：人工补充 cast.json 里留空的 layers（face/hair/build 等）
```

产出：`cast.json`（角色画像、形象提示词、音色提示词）

### Step 3 — 美术设定

```bash
cd ../novel-art/scripts
node novel-art.mjs seed "$WORK/outline/outline.json" > "$WORK/art/art.json"
```

产出：`art.json`（场景锚点、光照变体、道具白底提示词）

> **道具如何出图（2026-11-06 续修 5）**：道具走「大纲 → ④美术 → ④b 出图」链路。大纲需带 `props[]`（id/name/function/beatIds，由 `_generate_outline_agnes` 提示词要求，对未来所有小说自动生效）；`novel-art seed` 预填骨架，④a 填充步（`_fill_art_scenes`）**逐件补 `image.prompt`**（此前只填场景不填道具，导致 ④b 空 prompt 静默跳过、道具 0 张）；④b 对 `art.json.props` 里 `image.prompt` 非空的逐件出图到 `scene-props/P01.png`。剧本引用了但美术没登记的道具，④ 自愈会**自动补登**进 `art.json`（不再移除引用）。

### Step 3b — 场景/道具出图（可选，需要图片生成 API Key）

出图引擎由 `config/models.json` 的 `defaults.image_profile` 决定，支持 Agnes / 火山方舟(豆包 Seedream) / OpenAI / ComfyUI 本地。

```bash
# 设置环境变量（按所选 profile，示例为 Agnes）
export AGNES_API_KEY="你的密钥"

# 批量生成场景和道具图（按 profile 自动走对应引擎）
python ../character-refs/scripts/agnes_sceneprops.py \
  --art "$WORK/art/art.json" \
  --outdir "$WORK/scene-props"

# 或者只出指定场景/道具
python ../character-refs/scripts/agnes_sceneprops.py \
  --art "$WORK/art/art.json" \
  --outdir "$WORK/scene-props" \
  --only S01
```

**切换引擎**：编辑 `config/models.json` 的 `defaults.image_profile`，或在启动 server 前设置 `image_profile` 环境变量。各引擎要求：

- `agnes`：设 `AGNES_API_KEY`
- `ark`（火山方舟）：设 `ARK_API_KEY`；图生图用顶层 `image` 字段
- `openai`：设 `OPENAI_API_KEY`
- `comfyui_local`：无需 key，ComfyUI 需在界面预加载模型/工作流

**注意**：`art.json` 里的 `image.sheet` 字段会被自动回填，分镜报告可以直接引用这些图。

#### 3b-1 异步兜底（2026-11-25）：同步优先 + 网关回调

单张图 8~9 分钟时，纯同步链会两头吃亏：我方单请求 300s 先断开、④b 总预算又在第 2 张就被看门狗 kill，结果是「网关出了很多张、run 里只落 1 张」。现在图片链路**三处都支持**（不是只有场景/道具）同步优先 + 异步兜底：**④b 场景与道具**（`provider_gen.py`）、**③ 十视图**（`studio_tenview.py` 分格 / `studio_direct.py` 整卡）、**⑧ 分镜关键帧**（`agnes_keyframes.py`）。

| 环节                  | 行为                                                                                                                                                 |
| ------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------- |
| 请求体（仅在启用时）          | 追加 `task_id` / `sync_callback_url` / `sync_callback_token` / `mode`；`max_sync_seconds` 只在显式配置时发（默认不发，让网关用它自己的 `sync_budget_sec` 判「够快就同步、否则 202」）   |
| 网关 200 带图           | 照旧同步落盘，**与旧版完全一致**                                                                                                                                 |
| 网关 202 + `poll_url` | 抛 `AsyncSubmitted`（**不算失败**，不切下一个模型、不换桶重试），调用方记一条 `.img-async/<task_id>.json` 后继续下一张/格                                                             |
| 网关回调                | `POST http://localhost:<port>/api/image-callback`，`Authorization: Bearer <HMAC>`；8765 校验后**原子写记录里的 `dest`**（不是猜 `scene-props/`），把记录改 `done/failed` |
| 收口                  | ④b / ③ / ⑧ 各自在子进程退 0 后轮询记录，**全部终态或预算耗尽**才放行下一步                                                                                                     |
| 晚到的图                | ④b 补回 `image.sheetImage`；③ composite 重拼贴、direct 走 `--settle` 后处理；⑧ 重跑一遍补 thumb/manifest                                                            |
| 网关不认新字段             | 400 → 自动摘字段同请求重试一次，本进程后续改走纯同步（**网关没升级也不会挂**）                                                                                                       |

`dest` 直写是关键设计：同一套回调服务三类目标，落点各不相同（`scene-props/S01.png` / `parts-studio/<格>.png` / `frames/E01/s01/f01.png`），靠 `asset_id` 猜不出来 —— 所以由**出图方**在请求前登记绝对路径，回调只做「写这个文件」。目标必须落在本 run 目录内，越界一律 400。

direct 整卡另有一条专属约定：`studio_direct.py` 撞 202 时返回**退出码 3**（不是失败、不回退 composite），`character-refs.mjs` 原样上报、③ 把步骤状态从 warn 纠回 ok；③ 的收口调 `studio_direct.py --settle`，只做「重采样 1920×1080 / 写副本 / 写 meta / 派生参考图」，**绝不重跑整卡**（它没有「已有就 skip」语义，重跑等于白烧 1~3 次请求）。

关键约定（三处实现必须一致：`webapp/img_cb.py` / `scripts/provider_gen.py` / `webapp/pipeline_steps.py`）：

- `task_id = <run_id>@<asset_id>`（run_id 自带 `-`，所以用 `@` 作分隔符，按 `rsplit` 解）；**必须我方生成** —— 网关回包里的 `id` 是它内部编号（`img_xxx`），拿来当 task_id 会让回调路由不到本 run
- direct 换桶时 asset_id 带桶号（`<角色>-img2img1/2/3`）：契约规定「同 task_id + 参数不同 → 409」，而换桶靠的就是 prompt 空白差异，共用一个 task_id 会让后几桶全废（`selftest_img_async.py` J 段验证 3 桶 3 个 id）
- **只有本机 P10 网关走异步**：`async_allowed_for_url()` 只认 `config/models.json` 里 media-gateway 的 api_base 与本机回环端口。failover 到 agnes/openai/ark **直连上游**时自动退回纯同步 —— 这些上游不认回调字段、也不会 POST 回来，带上只会白写 submitted、让收口空等满预算
- 收到 202 的那一方必须立刻 `_async_record_submitted(a)`：③ 锚图/分格、⑧ `run_one`、③ direct 的 `_record_async` 都已接；漏写会让回调退化成 `scene-props/<asset_id>.png` 错落点
- `AsyncSubmitted` 在任何 failover 链里都必须 `except AsyncSubmitted: raise` 前置，否则被 `except Exception` 当模型故障切下一个（⑧ 真机因此连发 4 次请求）
- 资产登记 `async_asset()` 是**线程局部**的（`provider_gen._ThreadLocalAsset`）：③⑧ 并发时不会把 A 格的 dest 写成 B 格
- 回调签名 `token = HMAC-SHA256(共享密钥, task_id)`；密钥在 `webapp/.jobs/img-callback.key`（0600，懒创建，已被 `.gitignore` 覆盖）。④b 走 CLI 参数，③/⑧ 走 `SHUOHAO_IMG_CB_KEY` 环境变量（pipeline → node → py 只能靠 env 继承）
- **同步语义的调用点必须显式关掉异步**：⑧ QC 重出（`qc_loop.regen_argv`）、⑧ 收口后的补登记（`board.py`）、③ composite 收口后的补拼贴（`pipeline_steps.py`）都传 `--async-mode sync`。否则它们跑在流水线 env 下会继承回调三要素，脚本 202 秒退，而调用方拿着「重出成功」却没有图；收口已经结束，也没有第二轮等待。手动重出接口（`server._regen_keyframe` / `handlers_jobs`）用的是 `os.environ.copy()`，没有回调变量，天然纯同步
- 回调**同步落盘后立刻回 2xx**（实测 1.6MB 图 <3s，网关 `push_timeout_sec` 是 30s），落盘失败回 500 让网关按 1/5/15/60s 重推。刻意不做「先 ack 再后台写」：那样落盘失败会变成「已 ack 但没图」，网关标 `pushed` 永不重推，反而丢图
- 兜底：记录里存 `poll_url` + `gw_base`，等待期每 20s 无回调就 `GET /v1/tasks/<id>` 拉一次（网关保留 24h，我方重启也能拿）
- 回调只写 `scene-props/`，**不碰 jobs/steps**；步骤状态仍由父进程统一维护（避免跨进程双写入方抢写）
- 幂等：同一 `task_id` 重复回调直接 200 且不覆盖已落盘的图

```bash
# 手动单跑（补图）也可用同一套异步参数；不传则纯同步、payload 一字不改
python scripts/provider_gen.py image --profile agnes --art "$WORK/art/art.json" \
  --outdir "$WORK/scene-props" --only S01 \
  --callback-base "http://localhost:8765/api/image-callback" \
  --callback-key "<与 webapp/.jobs/img-callback.key 相同>" \
  --run-id "$(basename "$WORK")" --async-dir "$WORK/.img-async"

# 排查同步路径时整机关闭异步兜底
SHUOHAO_IMG_ASYNC=0 ...
```

回归：`python tests/image/selftest_img_async.py`（95 项：task_id/签名/穿越、回调落盘+幂等+1.6MB 时延、鉴权与失败、provider_gen 组包与 202、真实子进程三态（sync / async / strict-400 降级）、真实 HTTP 往返、dest 直写与越权拒绝、poll 兜底、收口等待、③ direct 的 202 与 `--settle`、换桶 3 桶独立 id、并发不串格、直连上游不搭载异步字段）。

### Step 4 — 剧本

```bash
cd ../novel-script/scripts
node novel-script.mjs seed "$WORK/outline/outline.json" --eps 1-2 > "$WORK/script/script.json"
```

产出：`script.json`（逐集场次+节拍流，含台词和动作）

### Step 5 — 开场站位

```bash
cd ../novel-staging/scripts
node novel-staging.mjs seed "$WORK/script/script.json" --art "$WORK/art/art.json" > "$WORK/staging/staging.json"
# 在 HTML 报告里拖动调整站位，导出 staging.json
```

产出：`staging.json`（每场开场站位，分镜的走位句从这里来）

> **webapp 里**：⑥站位跑完即渲染 `staging/staging-report.html`（不必等 ⑧报告）。任务详情的「🗺 站位报告」和向导⑤的交付物都能打开它；报告里拖拽改位后可点页眉「保存到任务」直接写回当前 run，无需下载覆盖。

### Step 6 — 分镜（核心：接圣经卡）

```bash
cd ../novel-storyboard/scripts
node novel-storyboard.mjs seed "$WORK/script/script.json" --staging "$WORK/staging/staging.json" \
  --aspect 16:9 --eps 1-2 > "$WORK/storyboard/board.json"
```

然后人工填写 `board.json` 里每个 segment 的 `cuts`（镜号、景别、运镜、画面描述、镜头正文），注意 blocking 来自 staging.json。

**先出角色圣经卡（Step 7），再渲染报告。**

### Step 7 — 角色圣经卡（十视图）

**推荐：成功逻辑版（`gen-studio`，分格生成 + 代码拼贴 + 锚图驱动）**

这是《平安如意渡仙途》项目里反复打磨出的正确方案，已通用化为「读 asset.json 直接出图」：  
右区六格是 **6 张统一正面、同一个人、只换表情**（平静/微笑/严肃/愤怒/悲伤/思索）的头像，  
不再是旧版「45°转头/低头抬头/开心生气」那种角度混合格（那种会被模型画成重复或缺格）。

出图引擎由 `config/models.json` 的 `defaults.image_profile` 决定（默认 agnes，与旧版一致）：

```bash
cd ../character-refs/scripts
for char in "$WORK"/cast/*/; do
  c=$(basename "$char")
  # 按当前 image_profile 出十视图（成功逻辑版）
  node character-refs.mjs gen-studio "$char/asset.json"
done
```

**指定引擎**：`--profile` 可显式覆盖 `config/models.json` 的默认 profile：

```bash
node character-refs.mjs gen-studio "$char/asset.json" --profile ark   # 火山方舟
node character-refs.mjs gen-studio "$char/asset.json" --profile openai
node character-refs.mjs gen-studio "$char/asset.json" --profile comfyui_local
```

产出：`$WORK/cast/$c/default/ten-view.v1.png`（下游 `loadCharRefs` 读取；同时生成  
`ten-view-studio.v1.png` 带标签同源副本 + `parts-studio/` 各单格素材，可单独重出）。

|                                                     |     |                |
| --------------------------------------------------- | --- | -------------- |
| 可选参数：`--force`（全重出）、`--concurrency N`、\`--only expr | mid | back\`（只重做某区）。 |

**旧版备选（`gen ten-view`，单张合成卡）**：`node character-refs.mjs gen <asset.json> ten-view`  
或拼图版 `node character-refs.mjs compose <asset.json>`。新逻辑已验证更稳，默认走 `gen-studio`。

#### 两种生成模式（配置页「十视图模式」下拉 / config `ten_view_mode`）

③ 支持两条路线，默认仍是 **代码拼接**，在跑任务与已有产物零扰动：

| 模式                       | 命令           | 出图请求/角色 | 特点                                                                                                                          |
| ------------------------ | ------------ | ------- | --------------------------------------------------------------------------------------------------------------------------- |
| **代码拼接**（`composite`，默认） | `gen-studio` | ~18     | 分格生成 + 代码拼贴 + 锚图驱动；一致性可控可解释、坏一格只重出一格（`--only`）；agnes / ark / openai / comfyui **都支持**                                       |
| **直接生成**（`direct`，自动档）   | `gen-direct` | ~~1~~3  | 整卡一次出图（强布局 prompt 分区）；两个子模式（图生图 / 纯文本）按 `ten_view_direct_priority` 排序依次尝试，任一达标即落盘 → 全链失败自动回退代码拼接；**不产 `parts/`**，仅 agnes 系稳 |

**直接生成的自动决策链（`studio_direct.py`）**——子模式顺序由「直接生成优先级」决定：

```
priority=img2img（默认，零扰动）：
① 图生图出整卡（payload 带 face-front 定妆图）
     宽 ≥1900（1923 档）→ 重采样 1920×1080 → 落 ten-view.v1.png → 完成
     宽 <1900（1312 降级档会崩：表情溢出/细节条消失）→ prompt 前缀加空格换桶重试 ≤3
     仍不合格 / 无定妆图 → ②
② 纯文本出整卡（不传图，CHARACTER SOURCE 段从 asset.json 动态生成）
     宽 ≥1000（用户实测 1312×736 即合格品）→ 重采样落盘 → 完成
     不合格 → ③
priority=txtonly（2026-11-11 可配置）：
① 纯文本出整卡（≥1000 即收，不换桶）→ 达标落盘 → 完成
② 图生图兜底（带定妆图、agnes 换桶 ≤3）→ 达标落盘 → 完成
     不合格 → ③
③ 两子模式都没达标 → 返回退出码 2 → character-refs.mjs 自动回退 gen-studio 分格拼接保底
```

**直接生成优先级（2026-11-11，`ten_view_direct_priority`）**：仅 `direct` 模式生效，`composite` 完全不受影响。

- **配置页**：选「直接生成」后下方出现「直接生成 · 子模式优先级」下拉——`图生图优先`（默认，锁身份最稳）/ `纯文本优先`（无参考图视觉竞争更干净、1312 即收不换桶，省一次请求）。

- **config**：`config.json` 的 `ten_view_direct_priority`: `img2img`（默认）/ `txtonly`；后端经环境变量 `TEN_VIEW_DIRECT_PRIORITY` 透传给脚本（非法值自动归一回 `img2img`，不会让流程停摆）。  
  
  |     |     |
  | --- | --- |

- **CLI**：`gen-direct ... --priority img2img|txtonly`（显式参数优先于环境变量）；`python studio_direct.py <asset.json> --priority txtonly` 同理。

- 两子模式的**验收门、换桶、重采样、落盘、回退 composite 契约全部不变**，优先级只改变尝试顺序；每角色 `ten-view-direct.json` 新增 `priority` 字段记本次配置值，`records` 按实际执行顺序记录，便于排障。

- **验收门按子模式分流**：图生图认 agnes 的 1923 档、1312 判废换桶；纯文本 1312 就合格（无参考图视觉竞争，布局反而更完整），不换桶。落盘前一律本地重采样到 `1920×1080`，因此 `validate_ten_view` 尺寸门、⑩漂移检测、分镜、⑧关键帧**全部零改动**。

- **布局骨架一字不动**照搬用户实测定稿（`<<<ABSOLUTE LAYOUT RULE>>>` / ZONE A 五竖带 / ZONE B 六细节 / 一致性规则）；其余**与角色/题材相关的描述全部从 asset 派生或中性化**：背面发式（`asset.layers.hair`）、背面服装与 `backCue`、年龄段与性别（按 `age`）、服装标签（`OUTER GARMENT` 等）、贴身配饰（腕/颈原文，仅 asset 明确「无颈饰」才输出否定）、ZONE B 六物件、画风（`photographic character design`，不锁「中国古装」）——换角色、换题材都不串。

- **题材自适应**（2026-11-10 修）：早期 direct 模板写死过一批《平安如意渡仙途》古装 / 如意专属串（`Chinese costume`、`OUTER ROBE`、`back of robe`、`hair ornament`、`red ritual cord`、`robe back panel` + 共享 spec 的古装 `_ERA_LOCK`「禁现代皮鞋/拉链」），换到现代都市 / 西装 / 警服 / 牛津鞋角色（如 `b984ee9a`）会被强画成古装、年龄 42/60 岁被写成 `a young man`。现所有写死串已清除或中性化，**共享 `studio_tenview_spec.py` 一字未改**（默认 `composite` 古装链零扰动）；direct 侧消费 `spec.macro` 时只认真实 asset 物件项、丢弃古装 pad 兜底。回归锁 `output/_direct_mode_test/verify.py` t14（真实现代资产双模式 + 古装链不误伤）。

- **ZONE B 微距区重构**（2026-11-11，用户选「保留六格 + 织物多角度/空白」退路；诊断见项目根 `ZONE_B_微距区诊断清单.md`）：旧 `build_zone_b` 三处硬伤——① pad 用 `fabrics[fi%len]` 取模复制，同款布一字不差重复（诊断 15/15 角色有重复行）；② `split('.',1)[0]` 砍掉共享 spec 的 `Absolutely NO skin/arm/...` 护栏；③ details 的 hair/neck/sleeve 槽混着否定句/发型/袖型/around the neck/revealing skin，被当独立道具喂进去，与 ZONE_B 头 `NO body parts` 正面冲突。新逻辑（全收敛 `studio_direct.py::build_zone_b`，**共享 spec 与六格布局定稿一字不动、composite 零扰动**）：真物件走白名单（玉佩/发簪/发冠/工牌/卡包/腕表/眼镜/钢笔等）→ 剥掉穿戴语境、只留物件核心、补回护栏，纯否定/袖型/发型句整条丢弃；凑不满 6 格改用同角色织物「6 角度（纹理/内衬/走线/衣摆/纽扣/色卡）× 衣物名」正交组合，同款布也不重样；织物本身不足才退「空白背景无物体」panel。修复后 15/15 角色「重复 0 / 身体词 0 / 否定句 0 / 恒 6 行」。回归锁 `output/_tests/_zone_b_test/verify.py`（116 项）。**首次真用仍需出图冒烟**：本轮未烧真实出图请求。

- **题材一致性双锁 + 穿越剧**（2026-11-10 补）：为解决「古代角色被画上现代皮靴 / 拉链」，CONSISTENCY 段注入两条锁——① **中性 wardrobe 锁（恒注入，所有题材）**：只要求「每个分区照抄 asset 原文的衣服/鞋/发/配饰、全卡一致、不自行脑补异时空单品」，措辞纯正向、不点名任何具体服饰（防扩散模型反向激活）；② **方向锁（可选叠加）**：题材明确且非穿越时才加，古装禁现代 / 现代禁古装做双保险。题材判定 `_era_profile()` 优先读显式 `asset.era / genre / period`（含 `穿越` / `重生` / `crossover` / `time-travel` 直接判 `crossover`），否则按「身份声明 → 服装/鞋投票」派生；**自动穿越检测**：身份↔穿着古今反差且两侧各 ≥2 票 → `crossover`。`crossover` / `neutral` **只留中性锁、不叠加方向锁**——穿越剧（现代穿古代 / 古代穿现代）本就身份与穿着错时空，硬套方向禁会误伤其「混搭」。回归锁 t15（21 真实资产零误判 + 显式/自动穿越双向退化 + `suitable`/`hairpin` 词边界 + `neutral` 兜底 + 三锁避开 t14 红线）。上游若要把大纲 `params.genre` 透传成 `asset.genre`，direct 侧零改动即自动采信。

- **为什么默认图生图优先**（2026-11-10 用户定，2026-11-11 改为可配置）：带定妆图做身份锚，比纯文字描述更能保证与已产出的 `front-full` / `face-front` 一致；纯文本易漂脸。若某引擎/题材下纯文本出图更稳（实测纯文本 1312 档布局反而更完整、且省一次换桶），可在配置页或 CLI 切 `txtonly` 优先。

- **代价**：direct 未达标前会先烧 1~3 次请求才回退（比直接 composite 多花）；失去 `--only` 单格补跑；`comfyui_local` 不支持 direct（自动回退）；建议仅 agnes 系（默认 `media-gateway-image` / 8798）使用。  
  
  |     |     |
  | --- | --- |

- CLI：`node character-refs.mjs gen-direct "$char/asset.json" [--profile p] [--attempts 3] [--priority img2img|txtonly] [--force]`。

- 排障：每角色 `default/ten-view-direct.json` 记录本次 `priority` 配置值 / 最终子模式 `final_mode` / 各次 via / 宽度 / 尝试次数；`records` 按实际执行顺序罗列，能直接看出先跑了哪个子模式。

### Step 8 — 渲染分镜报告（带圣经卡引用）

```bash
cd ../novel-storyboard/scripts
node novel-storyboard.mjs render "$WORK/storyboard/board.json" \
  --script "$WORK/script/script.json" \
  --char-refs "$WORK/cast" \
  --html > "$WORK/storyboard/report.html"
```

关键：`--char-refs` 会让报告中每段自动注入该角色的十视图卡，并显示 `角色名·圣经卡✓` 标记。

#### 手工重出汇总报告（改了 json 后不重跑流水线）

第⑧步产出的根 `report.html` 是**合成器** `report.mjs` 把各段报告拼成的单页。改了某段 json、想让报告立即更新（质量门面板是实时从 json 算的），直接重出即可，不用重跑整条流水线：

```bash
SHUOHAO_SKILLS_DIR="$REPO_ROOT/skills" \
node "$REPO_ROOT/skills/shuohao-report/scripts/report.mjs" \
  --out "$RUN/report.html" --lang zh \
  --outline "$RUN/outline/outline.json" \
  --cast    "$RUN/characters/cast.json" \
  --art     "$RUN/art/art.json" \
  --script  "$RUN/script/script.json" \
  --staging "$RUN/staging/staging.json" \
  --storyboard "$RUN/storyboard/board.json" \
  --qc      "$RUN/qc-results.json" \
  --warnings "$RUN/run-warnings.json"
# 有 frames/episodes.json 时再加：--video "$RUN/frames/episodes.json"
```

> **⚠️ 每个面板都要显式传对应 flag 的 json，漏一个就少一个面板。** 合成器只有在给了 `--from <run目录>` 时才自动发现各段；显式列 flag 的模式下一律按给出的参数出面板。曾因只传 `--outline/--cast/--art/--script` 漏了 `--staging`，导致「站位」面板从总报告里消失（文件 `staging/staging.json` 明明还在）——这是手工重出最常见的坑。
> - **不设 `SHUOHAO_SKILLS_DIR` 会报 MODULE_NOT_FOUND**（合成器默认去找 `skills/shuohao-report/skills/`）。
> - 方位检视器入口自动探测 `staging/orientation-report.html`，存在就挂、无需额外参数。
> - 只重出报告**不改任何流水线数据**，也不会触发 8765 重启。

### Step 9 — 视频生成（多引擎支持）

视频引擎由 `config/models.json` 的 `defaults.video_profile` 决定，支持 Agnes / 火山方舟(豆包 Seedance) / fal.ai(Seedance) / MiniMax H3 / ComfyUI 本地。

```bash
# 设置环境变量（按所选 profile）
export AGNES_API_KEY="Agnes 密钥"
export ARK_API_KEY="火山方舟密钥"   # 可选：选 ark 时用
export FAL_KEY="fal.ai 密钥"        # 可选：选 seedance(fal) 时用
export MINIMAX_API_KEY="MiniMax 密钥" # 可选

# 方法 A：全自动（用 run-full-pipeline.ps1/sh，自动走当前 video_profile）
cd ../../../scripts
./run-full-pipeline.sh --novel "$WORK/input.txt" --output "$WORK" --skip-character-refs

# 方法 B：手动逐段生成
cd ../character-refs/scripts
for seg_dir in "$WORK/frames"/E*/; do
  if [ -f "$seg_dir/seedance.md" ]; then
    # 转换提示词
    python convert-to-agnes.py --seedance "$seg_dir/seedance.md" \
      --out "$seg_dir/agnes-prompt.json"
    # 提取提示词文本
    prompt=$(python -c "import json; print(json.load(open('$seg_dir/agnes-prompt.json'))['prompt'])")
    # 生成视频（provider_gen.py 按 image_profile / video_profile 自动选引擎）
    python ../../scripts/provider_gen.py video \
      --profile "$IMAGE_PROFILE" \
      --prompt "$prompt" \
      --out "$seg_dir/../$(basename $seg_dir).mp4" \
      --duration 10 \
      --resolution 720P
  fi
done
```

**原理**：

1. `convert-to-agnes.py` 把 Seedance 结构化提示词转成自然语言格式
2. `provider_gen.py video --profile X` 按 `defaults.video_profile` 选对应引擎（agnes/ark/seedance/minimax/comfyui）异步出视频
3. 每段 10s 视频保存到 `frames/E01-01.mp4` 等

**切换视频引擎**：编辑 `config/models.json` 的 `defaults.video_profile`：

- `agnes`：设 `AGNES_API_KEY`
- `ark`（火山方舟 Seedance）：设 `ARK_API_KEY`；走 `/content/generation` 异步 task
- `seedance`（fal.ai）：设 `FAL_KEY`
- `minimax_h3`：设 `MINIMAX_API_KEY`
- `comfyui_local`：无需 key，ComfyUI 需在界面预加载视频工作流（SVC/AnimateDiff/Wan2.1）

#### 9-1 视频「同步 + 异步」投递（2026-11-26，对齐网关 P11）

视频比图片更极端：一段 720P/10s 常要 5~15 分钟，同步连接撑不住那么久。旧行为是「网关里视频早就出好了（任务 `succeeded`、文件在网关磁盘），我方请求先超时断开 → 成品永远传不回来，board 记 warn，人以为失败」。

网关侧契约见 **`EnhancedGatewaysPlus/docs/P11-VIDEO-SYNC-ASYNC.md`**。它有**三条取结果的通道**：同步（`max_sync_seconds`/`wait`）、回调（`sync_callback_url`）、轮询（`GET /v1/videos/{id}`），由 `delivery` 决定要不要现场等；**给了回调地址就一定推**。我们取「`delivery=async` + 回调 + 轮询兜底」三保险。

| 环节       | 行为                                                                                                                                                                 |
| -------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 提交       | `POST /v1/videos` 带 `task_id` / `sync_callback_url` / `sync_callback_token` / **`delivery: "async"`**；另带 `wait=1` 只为兼容不认 `delivery` 的老网关（P11 下 `async` 会忽略 `wait`） |
| 网关同步就给成品 | 回包带 `local_url` / `local_path` / `url` → 当场下载落盘，与旧版一致                                                                                                              |
| 网关回 202  | 抛 `AsyncSubmitted` → `provider_gen.py` 打印 `⏳ 视频已提交异步生成` 并 **`exit(3)`**；board 记 `queued: true`，**不跑质感、不算失败**，继续提交下一段                                               |
| 段内拿不到 id | 走一次 `?wait=600` 同步长等（`timeout=600`），仍拿不到才抛错                                                                                                                        |
| 收口       | 全部段提交完后 board 调 `_settle_video_async()` → `img_cb.wait_pending(run_dir, video_async_budget, kinds=("视频",))`，**全部终态或预算耗尽**才往下走                                      |
| 回调       | `POST /api/image-callback`（网关 P11 §5），写记录里的 `dest`（`<run>/frames/<seg>.mp4`），记录改 `done/failed`                                                                     |
| 回调没到     | 收口期每 20s 用 `poll_url`（`/v1/videos/<id>`）拉一次；**404 或空**则退回 `task_url`（`/v1/tasks/<我方 task_id>`，带 `push.state`，终态包在 `result` 里，24h 有效）                               |
| 晚到       | 收口逐段查 mp4 是否落盘 → 回填 `⑨视频-<seg>` 状态、清 `queued`、补做质感评分                                                                                                               |

**① 投递用 `delivery`，绝不能用 `mode`（视频）**：P11 §3.1 明确 `mode` 是**生成模式**（`text`/`keyframe`/`reference`），同步/异步走 `delivery`。而且网关 `normalize_video_params()` 只要看到显式 `mode` 就走「只设 mode、**不搬运 `image`**」的分支 —— `MediaGatewayVideoProvider` 为此刻意不传 `mode`，靠 `image` 在场自动推断 `keyframe`。若误传 `mode:"async"`：老网关会归成 `text` → **首帧被丢弃、图生视频静默退化成文生视频**（⑨ 用 QC 通过帧当首帧等于白做）。所以 `_async_payload_fields(for_video=True)` 只发 `delivery`、不发 `mode`；图片相反（图片没有自己的 `mode` 语义，仍走 `mode`）。

**② POST 超时必须给足（默认 300s，P11 §2.4/§7）**：`delivery=async` 只表示**不等出片**，提交阶段仍要等上游接单 —— 队满时网关按 `queue_full_retry`（3×30s）原地重试，单次提交超时 `submit_timeout_sec=240s`。客户端提前断开**不会**取消网关侧提交，但我们拿不到 `id`、连异步记录都写不出来，结果只能空等回调。`SHUOHAO_VIDEO_POST_TIMEOUT` 可调；实际值还会被 `--max-wait` 预算夹住（⑨ 每段 240s）。

> **实测（2026-11-26，上游队满）**：8799 的**提交阶段自身**耗了 **214s** 才返回失败（`upstream congested (budget exhausted)`），全程没出 202。也就是说旧的 `timeout=60` 必然先断开、连失败原因都拿不到；而 ⑨ 每段 240s 预算刚好够拿到这次失败并进入下一段。上游队列空闲时提交是**几百毫秒**级，300s 只是个上限。

**③ `task_id` 是 24h 幂等键 —— 重试现在安全**：同一 `task_id` + 同一组参数在 24h 内重复提交，网关直接返回既有任务（`202` 重放或 `200` 终态），不重跑上游。所以：

- 提交失败可以重试（我们 `tries=2`），不会像改造前那样造重复任务/僵尸任务；
- **改了参数再重跑同一 run 的 ⑨** 会撞 `409 task_id_conflict`（`task_id = <run>@<segment>` 没变、prompt 变了）。`_http` 会自动给 id 加一次性后缀 `~rNNNNN` 重提，并**按新 id 重签 token**（`token = HMAC(key, task_id)`，不重签回调必 401）。契约原话是「换了输入就换 id」（§7）。

**退出码 3 是约定，不是失败**：`provider_gen.py video` 只有在「已成功提交异步」时才退 3。board 的 `_step()` 把 `(0, 3)` 都算 ok 并打 `queued` 标；任何把 3 当失败的调用方都会误杀已提交的段。反过来，退 3 的段**不能**跑质感（还没有文件）、**不能**进合集。

**回调体字段**（P11 §5.1，`inline_video` 默认 `false`，视频不内嵌 base64）：`video.local_path`（同机直读，优先）/ `video.local_url`（`http://localhost:8799/files/<name>`，同机不同盘时走这个）/ `video.file` / `video.url`（上游临时地址，会过期，最后才试）。回调端实现只有一份 —— `img_cb._decode_cb_image()`，`handlers_image_cb._icb_png_bytes()` 直接委托给它，避免两处漂移。

**参数与配置**：

| 名称                                   | 位置       | 默认                                    | 说明                                                                                       |
| ------------------------------------ | -------- | ------------------------------------- | ---------------------------------------------------------------------------------------- |
| `--async-mode`                       | CLI      | video 默认 **`async`**（image 默认 `auto`） | `sync` = 老行为（**不启用异步**、原地轮询到出片）                                                          |
| `--callback-base` / `--callback-key` | CLI      | 空 = 不启用                               | board 自动用 `img_cb.cli_args_for(run_dir)` 填                                               |
| `--async-dir`                        | CLI      | `<run>/.img-async`                    | 记录目录，图片视频共用                                                                              |
| `--max-sync-seconds`                 | CLI      | 不传                                    | 传给网关做同步预算（`delivery=async` 下被忽略）                                                         |
| `SHUOHAO_VIDEO_POST_TIMEOUT`         | env      | **300**                               | 提交 POST 超时；仍受 `--max-wait` 夹                                                             |
| `video_async_budget`                 | `cfg`/表单 | **1800**（秒）                           | 收口最长等待；到点未完成按「晚到」处理，不强杀                                                                  |
| `video_fail_cooldown_sec`            | `cfg`    | **1200**（秒 = 20 分钟）                   | 连败 5 段后的冷却时长；非法/≤0 回落默认                                                                  |
| `video_fail_max_rounds`              | `cfg`    | **12**（轮 ≈ 4 小时）                      | 冷却重试软上限；`0` = 不设上限（一直重试）；非法/负数回落 12                                                      |
| `video_submit_mode`                  | `cfg`/表单 | **`auto`**                            | ⑨ 提交模式：`auto`=配了 8799 回调走异步、没配走同步串行；`sync`=强制同步串行（尾帧续接生效）；`async`=强制异步。仅网关回调链路生效，直连上游恒同步 |
| `video_tail_frame`                   | `cfg`/表单 | **false**（关）                          | ⑨ 尾帧续接：段 N 出片抽末帧 → 同集同 `sceneIndex` 的段 N+1 优先作首帧；换景/跨集不链、抽不出自动回落。异步提交下本轮不生效              |
| `video_max_inflight`                 | `cfg`/表单 | **0**（不限）                             | 仅 `video_submit_mode=async` 生效：最多 N 段在途，落盘 1 段补提 1 段；`0`=全提完再统一收口                        |

**④ 提交节奏三开关：同步/异步、尾帧续接、在途窗口（2026-11-26 落地）**：三项都在「新建任务 → 🎞️ 电影质感」卡里，默认值与旧行为一字不差。

| 开关                   | 取值与行为                                                                                                                                                                                                                   | 边界                                                                                                                                     |
| -------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------- |
| `video_submit_mode`  | `auto`（默认）= 配了 8799 回调就异步提交、没配就同步串行；`sync` = 即使配了回调也不附加回调参数，一段出完再提下一段；`async` = 强制异步，没拿到回调 key 会写告警并回落同步                                                                                                                | **只影响网关回调链路**；直连上游（agnes / ComfyUI 等）恒同步串行，此值不改变行为。`auto` 与改造前一致                                                                       |
| `video_tail_frame`   | 关（默认）= 完全旧行为。开 = 段 N 同步出片（含质感重编码后的最终 mp4）就用 ffprobe 拿时长、取 `时长−0.1s` 那一帧存 `frames/<seg>/tail-frame.png`（无 ffprobe 退 `-sseof -0.1`）；段 N+1 提交时若同集、同 `sceneIndex` 且上段尾帧已落盘，就用 `--ref-image` 覆盖 `video_first_frame` 的场景图/关键帧 | 换场景 / 跨集不链；引擎不支持参考图（`_ref_ok=false`）跳过；抽不出 / 文件缺失 / 无 ffmpeg 静默回落，不阻断出片。**异步提交下本轮不生效**（下一段提交时上段还没出片），异步收口落盘后会补抽尾帧供下一轮使用；要本轮连贯请配 `sync` |
| `video_max_inflight` | `0`（默认）= 一次性提交全部段、最后统一 `wait_pending` 收口。设 N>0：仅异步提交（退 3）路径生效，已提交未落盘（img_cb「视频」kind 的 status 非 done/failed）达到 N 就每 5s 刷心跳等名额，落盘 1 段补提 1 段                                                                               | 等待预算 1800s，耗尽则照常继续提交（退化为全量提交，**不丢段、不死等**）；同步 / 直连忽略。网关真实并行度仍由 `rate_limit.max_concurrency` 闸门决定，设得比它大不会更快，只起「提交节奏保护」作用                 |

命中时步骤列表会写 `⑨视频提交模式`，开关开启时写 `⑨尾帧续接`（含命中段数），可据此核对是否真的生效。回归：`python tests/run_all.py --only video`（含 `tests/video/selftest_video_p1.py` 64 项：尾帧抽取、在途窗口、配置链路、映射健壮性）。改的是 `webapp/*.py`，**需重启 8765 生效**；前端控件已随构建号 `20261126-7` 带出。

**失败不熔断，改为冷却重试（2026-11-26）**：⑨ 主循环用待处理队列，**失败的段重新排到队尾**，连败 5 段就插入一条 `⑨视频·冷却等待(第N轮)` 步骤，等 20 分钟后继续下一轮，**直到所有段都完成**；中途任意一段成功就把连败计数清零。网关回 202（`exit 3`）算「已提交」，也算上游恢复，会清零计数且不再重排。

**软上限（2026-11-26 追加）**：默认最多冷却 **12 轮（约 4 小时）**。到上限后写一条 `⑨视频·重试上限` 告警，**不再重排已失败的段，但队列里尚未尝试过的段仍会各跑一次**——避免又变成「白丢后面 80 段」。循环结束再写一条 `⑨视频·未完成段` 列出放弃的段，可用「单集重跑」补，或调大 `video_fail_max_rounds` 后重跑本步。设 `0` 则回到无限重试（上游真挂了会一直 `running`，需手动点「停止」）。上限告警只写一次，不刷屏。

- 冷却期间**持续刷心跳**（看门狗 45 分钟无进度会杀任务），步骤里有倒计时与待重试段名；点「停止」几秒内就能中断，不用睡满 20 分钟。
- 适合 `video_queue_full` / 配额耗尽这类**暂时性**故障：旧策略「连败 5 段熔断、余下段跳过」会在 90 段里白丢 80+ 段，只能手动逐集补跑。
- 上游真挂了（额度耗尽/key 全失效）时**默认 4 小时后自动停**，不是无限等；要更长就调大上限，要无限就设 0。
- 回归：`python tests/video/selftest_video_retry.py`（54 项：调度纯函数、多轮队列模拟、心跳/分片 sleep/取消、软上限配置与「到点停但不丢未试段」、结构锁）。

**落盘位置**：`<run>/frames/<seg_id>.mp4`（如 `frames/E01-01.mp4`）。回调兜底也走这条路径，所以即使记录里没 dest 也不会乱写到 `scene-props/`。

**一键回退**：`SHUOHAO_IMG_ASYNC=0` 关闭全部异步（图片+视频），退回纯同步、请求体一字不改。排障同步路径时用这个。

```bash
# 手动单段补视频（同一套异步参数）
python scripts/provider_gen.py video --profile media-gateway \
  --prompt-file prompt.txt --out "$WORK/frames/E01-01.mp4" --duration 10 \
  --callback-base "http://localhost:8765/api/image-callback" \
  --callback-key "<webapp/.jobs/img-callback.key>" \
  --run-id "$(basename "$WORK")" --async-dir "$WORK/.img-async"
# 退出码 3 → 已提交，别当失败；成品会由回调写入 frames/E01-01.mp4

# 网关侧自检（P11）
curl -s --noproxy '*' localhost:8799/status              # key 池 / 队满统计
curl -s --noproxy '*' localhost:8799/v1/tasks/<task_id>   # 回调库视图（含 push.state）
```

**网关侧前提**：`EnhancedGatewaysPlus/video/video-config.json` 的 `async_callback.enabled` 必须为 `true`（2026-11-26 已改）。这个开关**不需要重启网关**：`_async_video_hook()` 在每次任务终态都 `AP.load_cfg(CFG)` **现读**磁盘配置（启动时只缓存 store/pusher，推送参数没改就无影响）。

回归：`python tests/video/selftest_video_async.py`（46 项：异步字段只喂本地网关、视频发 `delivery` 不发 `mode`、POST 超时默认 300s、409 自动换 id 且 token 重签、202→`AsyncSubmitted`、同步快路、关闭异步行为不变、回调三态解码、`result` 嵌套、`video.local_url` 下载、`task_url` 兜底、端点落盘/幂等/401、视频缺 dest 兜底路径）+ `python tests/video/selftest_video_async_e2e.py`（18 项：stub 网关按 P11 202 形状回显 `task_id`/`task_url` + 主动回调 + 真实 CLI 子进程，断言退出码 3 / <20s 返回 / payload 带 `delivery=async` 且无 `mode` / 回调落盘 / 记录翻 done）。

### Step 10 — ⑩ 漂移检测（⑧关键帧之后、⑨视频之前）

> **2026-11-09 起前移 + 闭环**：⑩ 只依赖 ⑧ 关键帧与 ③ 十视图身份圣经卡，
> 不再拿 ⑨ export 产出的 `seedance-manifest.json` 当开关，因此排在 ⑨视频 / ⑪合集**之前**。
> 检测对象始终是**静态关键帧 PNG 对比十视图身份圣经卡**，不是视频文件（不读 mp4、不抽帧、不做时序一致性）。
> 结果现在会被下游消费：未通过帧按定妆图自动重出并只复检这些帧；⑨ 视频默认用 ⑩ 通过的关键帧作首帧；
> `qc_fail_action=block` 时复检仍不过就阻断 ⑨/⑪。
> 
> **2026-11-04 起流水线已全自动**：⑩门会自动聚合各集 `frames/E*/manifest.json` 生成
> `frames/qc-manifest.json`、注入 `CQ_API_BASE/MODEL/KEY`（agnes-2.5-flash vision）、
> 按比对规模动态算看门狗超时、并发 3 跑——不需要手动跑下面这些命令。
> 
> **2026-11-10 起有实时进度**：⑩ 是整条流水线最长的步骤（几百组 VLM 比对，可达 1~2 小时），
> 现在任务详情弹窗顶部与新建任务页进度日志会显示 `已完成/总组数 · 百分比 · 已用时长 · 预计剩余`，
> 逐组刷新，不用再干等。原理：`character-qc.mjs` 每组打印 `[45/360] 帧 × 角色 …`，
> `webapp/job_runtime.py::run_checked` 的 `progress_label` 模式逐行读并解析，主线程回填 `job["progress"]`
> 供前端轮询（进度写入与 `cb()` 写 steps 都在主线程，无并发竞态；不传 `progress_label` 的其余步骤零扰动）。
> 进度写入同时兼做看门狗心跳，受控长子进程不会再因 45 分钟无进度被误杀。
> 
> **2026-11-11 起修掉两条整批假阳性**：① `character-qc` 的 VLM 提示词里严禁写死任何具体作品/角色的
> 专属物件与伤疤（曾把某部样例小说的石刀 / 火纹河石 / 素玉坠 / 左额角旧疤当成所有剧集的必检清单，
> 都市现代剧 190 行 fail 里 158 行由配饰维度触发）；本剧配饰线索改由 `asset.json` 的
> `outfits.default.details` 动态提取，只作参考、不是必备清单。② 新增 `undetermined`（无可比对锚点）档：
> 两图都看不到该维度依据时不判漂移、不触发配饰硬 fail、不阻断 ⑨/⑪。同时帧→角色改按分镜声明的
> 画内在场角色（见下方 manifest 说明）。`board.py` 切镜 few-shot 里同类的专属人名/道具也一并换成中性占位。

```bash
# 手动批量扫描（可用参数：--concurrency N 并发数；--manifest-only 只扫 manifest 里有的帧，
# 跳过缩略图/场景图；backend 走 CQ_API_BASE/CQ_API_MODEL/CQ_API_KEY 环境变量）
node character-qc/scripts/character-qc.mjs scan "$WORK/frames/" \
  --char-refs "$WORK/cast" \
  --manifest "$WORK/frames/qc-manifest.json" \
  --manifest-only --concurrency 3 \
  --out "$WORK/frames/qc-results.json"
# 出报告
node character-qc/scripts/character-qc.mjs report "$WORK/frames/qc-results.json" --out "$WORK/frames/qc-report.html"
```

manifest 格式：`{"E01-01-c1.png": ["角色甲", "角色乙"], ...}`（键为帧文件名，值为该帧**实际出场的角色**；示例名只是占位，不要照抄）。
⑩ 聚合 ⑧ 的 `frames/E*/manifest.json` 时优先取每帧的 `onScreenCharacters`（= 分镜 `cut.characters` / `@角色` 精确注入），
只有旧 run 无此字段才回退 `characters`。**不要直接把 `characters` 当在场清单**：⑧ 为出图注入参考图会从画面描述文本里
按角色名（甚至名字前 2 字）「补人」，实测地点名「林玥公寓玄关」把角色林玥补进只有男主的画面 → ⑩ 拿女性圣经卡比男主帧、八维全 5/5。
⚠️ 不要把 `seedance-manifest.json`（段级附件清单）当角色映射用——查不到映射会退化成每帧×全部角色，
比对次数爆炸。视觉后端必须能看图（agnes-2.5-flash 已验证支持 images），key 用环境变量注入、不落盘。

闭环判定逻辑在 `webapp/qc_loop.py`（webapp 与 `scripts/qc_loop_cli.py` 共用一套纯函数）：

| 配置键（`webapp/config.json`） | 默认         | 作用                                                                                                |
| ------------------------- | ---------- | ------------------------------------------------------------------------------------------------- |
| `qc_regen_rounds`         | `1`        | 未通过帧按 `agnes_keyframes.py --cut E01-01:1 --force` 重出并只复检这些帧的轮数；`0` = 只出报告（老行为），上限 3               |
| `qc_fail_action`          | `report`   | `report` = 只记录不阻断；`block` = 复检后仍不过则跳过 ⑨视频与 ⑪合集                                                    |
| `qc_block_max_fails`      | `0`        | `block` 模式下容忍的未通过帧数，给 VLM 误报留余量                                                                   |
| `video_first_frame`       | `keyframe` | `off`=文生视频；`scene`/`true`=④b 场景图；`keyframe`=⑧ 关键帧（有 ⑩ 结论时只取 pass/warn）；`qc_passed`=没有 ⑩ 通过结论就不给首帧 |

复检走 `scan --manifest <只含重出帧的临时 manifest> --manifest-only`，不会把全部帧重新烧一遍 vision；
合并后的结论写回 `qc-results.json`，`qc-report.html` 是最终视图。
CLI 通道（`.sh` / `.ps1`）已同步前移并调用 `scripts/qc_loop_cli.py` 跑同一闭环，
但 ⑨ 首帧关键帧模式目前只在 webapp 主链路生效（CLI 仍走文生视频）。

### Step 11 — 画布（可选，可视化编排）

```bash
cd ../../../apps/canvas
python -m http.server 8080
# 打开 http://localhost:8080
```

### Step 12 — 合集视频（每集合成一条完整 mp4）★ 新增

视频生成是**按分镜段（segment）** 逐段出视频（`frames/E01-01.mp4` …）。本步把每集下所有 segment 视频按 board 顺序拼接成**一条完整 mp4**，方便直接预览/交付整集。

```bash
# 前提：ffmpeg 在 PATH，或设置环境变量 FFMPEG_BIN 指向 ffmpeg 可执行文件
# Web 端「运行流水线」⑨视频 之后会自动执行；单集重跑也会只重拼该集

# 也可手动触发（等价逻辑）：
python - <<'PY'
import sys
sys.path.insert(0, "webapp")
import server
server.concatenate_episode_videos(
    "output/<run>/storyboard/board.json",
    "output/<run>/frames",
    {}, steps := [], lambda: None)
PY
```

**输入/输出**：

- 输入：每集 segment 视频 `frames/E{ep:02d}-{n:02d}.mp4`（顺序取自 board.json 的 `episodes[].segments`）
- 输出：
  - `frames/episodes/E{ep:02d}.mp4` —— 每集一条完整视频
  - `frames/episodes.html` —— 带 `<video>` 播放器的合集预览页（浏览器直接打开即可看全部集）
  - `frames/episodes.json` —— 清单（每集视频路径、片段数、缺失片段）

**行为细节**：

- 单段集：若开启质感则重编码加电影质感，否则直接复制
- 多段集：用 ffmpeg `filter_complex` 直接多输入拼接（无需临时 list 文件，兼容性最好；重编码为 H.264/yuv420p）
- 某段视频缺失：自动跳过并在报告注明「跳过缺失 N 段」，不中断其余集
- `frames` 下无任何 `.mp4` 时整体跳过（例如只跑了出图没跑视频），但仍写出占位 `episodes.html` 保证报告区入口可点
- `only_eps=[ep]` 时只重拼指定集（单集重跑复用同一函数）

**🎬 电影质感（去 AI 图感）**：
拼接时默认叠加一层 ffmpeg 调色滤镜串 `_GRADE`（参考「用 ffmpeg 去掉 AI 图感」一文），把 AI 视频常见的"平 / 边缘太干净 / 无镜头语言"三类破绽补回真实质感：

- `eq=contrast=1.08:saturation=1.12:gamma=1.0` —— 轻对比 + 提饱和，揭掉灰纱（治"平"）
- `vignette=angle=PI/7:mode=forward` —— 柔和暗角，引导视线、藏边缘瑕疵（治"平板"）
- `noise=alls=4:allf=t` —— 逐帧胶片颗粒，`allf=t` 让每帧噪点不同，制造"被拍下来"的时间感（治"太干净"，最关键）

降级阶梯（保证一定能出片）：完整 `_GRADE` → 去掉 `noise` 层 → 纯拼接。ffmpeg 任一滤镜异常会自动退到更简组合。

**两个独立开关（均可在 Web 端「新建任务 → 🎞️ 电影质感」勾选，默认开启）**：

- `video_grade`（⑨ 单段视频质感）：每段视频下载后用 ffmpeg 重编码叠加 `_GRADE`，单段本身即带电影质感（每段约 +10~20s）。
- `episode_grade`（⑪ 合集质感）：合集步骤对最终成片叠加 `_GRADE`。

关闭方式任选其一：

- **Web 端**：新建任务时取消「🎞️ 电影质感」下对应勾选；

- **CLI 全自动脚本**：`run-full-pipeline.ps1` 用 `-VideoGrade:$false -EpisodeGrade:$true`，`run-full-pipeline.sh` 用 `--video-grade false --episode-grade true`；
  
  |     |     |
  | --- | --- |
  
  - 两个脚本的 ⑨ 都是**真实生成视频**（导出投产包 → board 内联 agnesPrompt / convert-to-agnes.py 转换 → `generate-video.py` 逐段出片，已有 mp4 自动跳过断点续传），⑪ 合集后自动跑；`.sh` 额外支持 `--resolution 720P|1080P` 参数；

- **单段预览/生成脚本** `scripts/generate-video.py`：加 `--grade` 开关（默认不加），例如 `python generate-video.py --prompt-text "..." --out seg.mp4 --grade`；
  
  |     |     |     |
  | --- | --- | --- |

- **手动调用共享模块** `scripts/grade_concat.py`：`concat --episode-grade true|false`（⑪ 合集）、`grade-clip --grade true|false --src a.mp4 --out b.mp4`（⑨ 单段）；

- 或在 `config/models.json` 的对应 profile 里加 `video_grade` / `episode_grade`。

> 提示：`video_grade` 与 `episode_grade` 是两个独立开关，可分别控制。两者都开时单段带质感、合集再叠一层"最后一道保险"。
> 这两个开关的**唯一实现**在 `scripts/grade_concat.py`（电影质感滤镜串 + ffmpeg 拼接/重编码 + 降级阶梯），Web 端（webapp/server.py）与 CLI 流水线（ps1/sh）都 import/调用它，单一事实来源，不会各写一份导致不一致。
>
> 2026-12-09 修复：`grade-clip` 输入=输出时不再让 ffmpeg 原地覆盖，而是同目录临时文件 + `os.replace` 原子替换；`concat` 先逐路 `scale/pad/setsar/fps/format` 归一化到整个 board 素材的主流规格，再进 `concat`，避免混合分辨率（如 1260×720 与 1280×720）触发 `Input link parameters do not match`，也避免同一部剧各集分辨率不一致。

---

### Step 13 — 换新小说不跑偏：锚点、稳定化与容错（长期加固）

> 换一本新小说重跑时最容易踩的不是「模型不会画」，而是**信息在某一环断掉**。
> 下面这些机制就是为此加的，全部是默认生效，不需要手动开。

#### 13.1 世界观设定锚（`webapp/story_bible.py`）

①b 由 `genre + look` 生成唯一一份 bible（时代 / 服制规范 / 绝对禁止清单 / 外貌兜底），②角色档案、④美术、③圣经卡、⑦分镜**共用同一份**。
③ 出图前还有一道「服化道闸门」：扫描 intake 英文描述里的现代/西式元素（无袖紧身、系带皮靴、拉链、战术装备…共 17 条硬规则），命中就定向改写，LLM 挂掉则走确定性兜底替换，复检残留记 warn。

#### 13.2 角色名稳定化（`webapp/cast_anchor.py`）

LLM 每次跑给同一个人起的名可能不同（死士统领 / 死士首领 / 夺念死士）。手写权威设定按文件名查找，一旦改名就静默失效。现在走五级解析：

| 级   | 规则                                      | 例子                       |
| --- | --------------------------------------- | ------------------------ |
| 1   | 精确文件名                                   | `死士统领.json`              |
| 2   | 别名表 `config/cast-intakes/_aliases.json` | `{"死士首领": "死士统领"}`       |
| 3   | 文件内 `aliases` 数组                        | `{"aliases": ["夺念死士"]}`  |
| 4   | `characterId` 绑定                        | `{"characterId": "C05"}` |
| 5   | 核心词相似（剥掉首领/统领/群/众…后缀）                   | 死士首领 ≈ 死士统领              |

命中非精确级时**自动把映射写回 `_aliases.json`**（自愈 + 可人工审计）。最稳的写法是在权威设定里加 `"characterId": "C05"`，跨 run 完全锁定。

#### 13.3 群体角色（宗门众弟子 / 黑衣人群）

名字命中 `众/群/们/队伍/族人/门人/兵卒/士兵/百姓/喽啰` → 判为群体：

- intake 的 identity 改写成「6-8 名装束完全一致的成员并列」，不再画成单人；
- **不画十视图**（对一群人生成六种表情毫无意义，省 15 张图）；改生成 N 个面貌各异、同款服制的成员定妆图，**再用 PIL 拼成一张带编号的 contact sheet** `default/mob-sheet.v1.png`（默认 6 人，`config.mob_members` 可调），拼好后删除独立分图、清理旧 `member-*` 视图——**每个群演只占 1 张参考图额度**（参考图有硬上限：ComfyUI/Qwen 工作流最多 3 张，一个镜头「场景 + 主角 + 群演」正好 3 张）。画面尺寸按人数自适应（6 人 3×2 = 1136×1022，4 人 2×2 = 762×1022）；
- 差异不靠轮选多张图，而靠**编号 + 提示词**：`asset.json` 记 `mob.sheetCount=N`，关键帧 `pick_char_ref` 返回这张 sheet 并按镜头 `key` 的 md5 哈希算出 `focal`，向出图提示词注入「「XX」以参考图里的第 k 张面孔为主（共 N 张各异面孔，编号见参考图）」+「背景人群由多名面貌各异的群众组成，切勿多人共用同一张脸」，同一群演跨镜头自动换主角脸，仍是 1 张图（2026-11-06 续修 5 → 续修 6 升级）；
- 续跑：`mob-sheet` 已存在且人数与配置一致则整步跳过；改了 `config.mob_members` 会自动删旧表重拼；PIL 不可用时兜底退回旧的 `member-*` 多图逻辑（不会中断流水线）；
- ⑦ 分镜的角色描述追加「群体角色：画面必须出现多名成员，不可画成单人特写」。

#### 13.4 场景图真正被消费

以前 ④b 出的场景图写在 `scene-props/S0x.png`，而下游找 `frames/scenes/<场景名>.png`，等于美术白花钱。现在三处打通：

1. **④c 场景图归位**：出图后自动复制到 `frames/scenes/<场景名>.png`（关键帧脚本与报告都认这个路径）。
2. **场景锚注入**：⑦ 分镜把 art.json 的 `场景名 + 视觉锚点（anchors 前 3 条）` 钉进**每一镜的 frame**，同一座演武台不会在十个镜头里长成十种样子。
3. **首帧参考**：`config.json` 的 `video_first_frame` 控制 ⑨ 的 image-to-video 首帧。
   默认 `"keyframe"` = 用 ⑧ 关键帧作首帧，且 ⑩ 判定未通过的帧自动回退文生视频；
   `"scene"` / `true` = 用 ④b 场景图；`"qc_passed"` = 严格模式，没有 ⑩ 结论就不给首帧；
   `false` / `"off"` = 纯文生视频。部分模型不支持 image 模式，`provider_gen` 会自动回落文生视频并打印 warn，不会让整段作废。

> **直连 Agnes 的首帧契约（2026-11-27 修）**：`AgnesVideoProvider` 单图走 `mode=keyframe` + `first_frame`（dataURI / URL 均可），**不再传 `aspect_ratio`** —— 上游硬校验「keyframe mode cannot set aspect_ratio，输出跟随输入图」，旧版 `mode=reference` + `image` + `aspect_ratio` 必回 HTTP 400。纯文生视频仍是 `mode=text` + `aspect_ratio`，行为不变；`profile.video.ref_field` 可覆盖首帧字段名。8799 网关链路不受影响（其归一化与 `request_overrides` 自己处理这些字段）。

#### 13.5 任务不再永久卡在「运行中」（看门狗）

- 服务重启时，磁盘上遗留的 `status=running`（上次进程被强杀）会被自动标成失败并写明原因；
- 运行期间每 60s 巡检：工作线程已死但状态没落 → 判失败；连续 **45 分钟无任何进度更新** → 判卡死、**强制终止运行中的子进程**并记录。

> **看门狗「真终止」修复（2026-11-04）**：早期版本看门狗只把 `status` 改成 `error` 就 `continue`，**不杀 worker 线程、也不杀它正在跑的 `subprocess`**。于是出现"任务列表显示失败、但底层 pipeline 仍在持续调用外部 API"的诡异现象（典型如任务 `680307e7` 被标 error 后，其 worker 仍在反复请求 `free-llm-gateway` / 本机 8787）。现改为：
> 
> - `run()` 每步开头检查取消标志；`subprocess.run` 改为 `subprocess.Popen`，把子进程句柄挂到 `job["_proc"]`（不落盘，避免 JSON 序列化报错）；
> - 看门狗卡死分支现在会设 `job["_cancel"]=True` 并 `terminate()`/`kill()` 当前卡住的子进程（即正在对外部 API 的调用），真正中断运行；
> - `run_job` 收尾加护栏：已被看门狗判 `_stalled` 的任务保持 `error`，不会被 worker 收尾逻辑覆盖成 `done`/`cancelled`。
>   效果：任务判卡死后，对应 LLM / 图片 / 视频引擎的调用立即停止，不再有"假死但仍烧资源"的情况。

#### 13.6 失败分级：致命 vs 告警

以前任何一处非致命失败（单个角色卡出图失败、某集视频段超时）都会把整个任务判「失败」，但 90% 产物其实是好的。现在分开：

- **errors（致命）**：缺大纲、⑤剧本完全失败 —— 任务判失败；
- **warnings（告警）**：单角色卡失败、④b 缺图、某段视频超时等 —— 任务照常 **完成**，告警数量和明细显示在结果卡片与任务详情里。

#### 13.7 三端编排一致性自检（`scripts/check_parity.py`）

同一套流水线有三份编排（`.ps1` / `.sh` / `webapp`）。历史上「改一处忘两处」造成过多起事故（.sh 缺 `--resolution`、.sh 缺 ⑪ 合集、新开关只在 webapp 生效）。

现在每次任务开始会自动跑一次 `⓪编排自检`：把 `.sh` 的 `--seg-duration` 转成驼峰与 `.ps1` 的 `-SegDuration` 比对，并检查 ①~⑪ 步骤是否三端齐全；有差异记 warn 并列出具体项。手动执行：

```bash
python scripts/check_parity.py            # 人读报告，有差异 exit 1
python scripts/check_parity.py --json     # 机器可读
```

> 本轮就靠它抓到 `.sh` 缺 `--seg-duration` 与 `--skip-scene-props`，以及 `.sh` 根本没有 ④b 场景出图步骤——都已补齐。

---

## 另一条主线：支路工作台（/lanes）（2026-01-01 补）

上面 Step 1–13 讲的是**剧情短剧**那条主线：一本小说进、一集成片出、十二步顺序跑。
但还有一类活——**手里已经有一份东西（口播稿、参考片、剪辑单），只想把它做成片子**。
这类活不需要大纲、角色、圣经卡，走十二步纯属浪费。它们走 `/lanes` 支路工作台。

**一条硬规矩先说在前面**：支路的配置键必须同时出现在 `webapp/server.py` 的
`_PIPELINE_CFG_KEYS` 白名单里，否则 `_sanitize_cfg` 会直接把它丢掉——表现是
「表单里填了，跑起来还是默认值」，而且一句报错都没有。P86（插画四键）、P87（对账出 9 个两路都进不来的键）、
P129（4K 降噪）都在这个坑里摔过。加键顺手加白名单，别只加前端。

### 六条支路

| 支路 | 中文名 | 一句话 | 出片 | 产物子目录 |
|---|---|---|---|---|
| `drama` | 剧情短剧 | 小说 → 大纲 → 分镜 → 关键帧 → 视频 → 成片 | 是 | 走主线，不在工作台里 |
| `talk` | 图形口播 | 口播稿 → 语音轨 → 图形编排 → 图板 → 合成（0 次 AI 视频调用） | 是 | `voice/ frames/ final/ boards/` |
| `codev` | 代码视频 | 剪辑表 → 场景 → 逐帧 → 接触表 → 配乐 → 合成（0 次模型调用、0 份素材） | 是 | `frames/ final/ audio/` |
| `reverse` | 拆片分析 | 参考片 → 切镜/响度/语速画像 → `pace_baseline.json` | 否（只出画像） | `probe/` |
| `cut` | 轻剪辑 | 源片 + 剪辑单 → 真切/真拼 | 是（唯一会写盘的支路） | `parts/ final/ bundle/` |
| `persona` | 数字人出镜 | 口播稿 + AI 人物 + 口型同步 | 未开放 | `voice/ cast/ shots/ final/` |

`drama` 登记在注册表里是为了让「有几个支路」只有一份真源，但它**不在工作台里**：
入口还是 `/`，`GET /api/lanes/jobs` 缺省就不含它（口径表 `lanes.jobs = lanes`）。

真源：`webapp/lanes/registry.py`（有哪些支路、每支路跑哪些 step），
`webapp/lane_scope.py`（中文名与顺序、口径）。**别在别处再抄一份步骤表。**

### 打开

- 浏览器：`http://localhost:8765/lanes`；控制台左侧「口播支路」也进这里。
- 桌面壳：同一页面，同一份皮肤定义。
- 创作库：`/lanes/studio`（数字人形象库 + 模板模型，P163）。
- 顶部六个 tab 切支路，`数字人出镜` 带「· 待开放」；皮肤按钮与主管线共用。

### 共同界面

三块，从左到右、从上到下：

1. **提交表单**（左侧）：每条支路一组字段，底部「分镜提案 / 开始配音出片 / 批量提交」。
2. **任务列表**（右侧）：搜索框、清空、全选筛出的 N 条、删除选中。
3. **详情页**（点开任意一行）：上层播放器、右侧分镜缩略图（点一格跳一镜）、左侧这一跑的账。

列表行上标的东西（都能当筛选词用）：缩略图、状态、任务号、时间、画幅、
时长/句数/图板数、TTS 与语速、校验结论、体检标签。
三类诊断块（耗时统计、告警聚合、失败聚类）**默认收起**，点「诊断 N」才展开——
它们不该夹在操作条与第一行数据之间。

顶部还有三条只读账：

- **启动预热条**：启动时先算摘要与缩略图，滚到时不再等。
- **冷成本盘点**（`GET /api/lanes/coldcost`，`?run=1` 起一轮，约 30–60 秒）：
  每档「多少秒 / 多少 MB」，提交前就能知道这一档的代价。
- **列表耗时账**（`GET /api/lanes/list-time`）：六支路冷/热耗时，哪支慢了三倍会明说。

### 图形口播（talk）

**输入**：把口播稿粘进文本框，一句一行（一句一块图板）。表单实时算字数 / 句数 /
预计时长 / 预计图板 / 批量篇数。

**表单能填的键**（也就是后端会收的键，其余一律丢弃）：

| 键 | 默认 | 说明 |
|---|---|---|
| `talk_engine` | `edge-tts` | 不可用时 `voice_track` 自动降级为 stub，不阻断 |
| `talk_voice` | `zh-CN-YunxiNeural` | 14 个中文音色，带出处（`GET /api/lanes/voices`） |
| `talk_rate` | `+18%` | 实测 `+0%` 仅 244 字/分，`+18%` ≈ 275 字/分 |
| `talk_style` | `mystery-dossier` | 八套美术风格，各自带安全区说明 |
| `talk_render` | `auto` | `auto`=能起 Chrome 走 html、否则 pil；`pil`=静帧（快、稳）；`html`=Chrome 逐帧（板会动，约 2 分钟/40 秒片） |
| `talk_shot` | `jpg` | 只对 html 生效：jpg 约 99–197ms/帧，png 约 3 倍慢但边缘更净 |
| `talk_motion` | `kenburns` | 只对 pil 生效：每镜 3% 缓慢推/拉交替；`still`=纯静帧 |
| `talk_min_shot` / `talk_max_shot` | `4.5` / `12.0` | 单镜时长上下限（碎镜并镜按它） |
| `talk_art` / `talk_art_dir` | 1 / 空 | 背景层插画；缺图自动回落纯色底 |
| `talk_art_max` | `6` | 一条片最多配几张插画（`0`=不限）。这是「张数上限」不是「花费开关」 |
| `talk_art_scrim` / `talk_art_auto` | 空 / 1 | 压暗值显式钉住 / 关掉自适应 |
| `talk_scene` / `talk_scene_strength` / `talk_scene_seed` | 1 / 0.6 / 7 | 程序化氛围层（光斑+颗粒+扫描线）与种子 |
| `talk_recipe` / `talk_zoom` / `talk_dir` | 空 | 镜头配方 id 会展开成显式键落进 job.config（只存 id 会让旧任务跟着新配方变） |
| `talk_align` / `talk_align_gap` / `talk_sub_align` | 1 / 空 / 1 | 稿声对齐（T3.5）与字幕断行是否用它 |
| `talk_baseline` | 空 | 套用某份演算基线（`GET /api/lanes/baselines`） |
| `talk_proposal` | 空 | 前端确认过的分镜提案整份塞进来，落 `proposal.json` 并核对句数 |

**三个「重算还是沿用」**（最容易踩的坑）：

- 每步默认「产物比上游新就沿用」。同一目录只改语速/音色再交一次，会整条 skip——
  2 秒完成、数字一个没变，看着像「没生效」。
- `talk_force=1`：整条重算。
- `talk_force_step`：只关某一步的判据。图板缺一张时用这个，别整条 force
  （整条会把稿子、语音一起重做，很贵）。

**产物**：`final/E01.mp4` + `voice/*.mp3` + `boards/` + `frames/*.jpg`。
详情页会说这次哪几步真跑了，以及目录里每件是什么、多大、重算还是复用。

### 代码视频（codev）

**输入是一张结构化剪辑表（JSON）**。它不吃「一句话」「简报」——那两档要先把话拆成镜头，
是上游的事；看不懂的表宁可整表拒收，也不渲一条「默认片」。

表长这样（字段名与必备项以 `scripts/codev_plan.py` 的 `SHOT_TYPES` 为准）：

```json
{
  "title": "一条口播的账",
  "fps": 30,
  "shots": [
    {"type": "title", "dur": 4, "title": "0 次 AI 视频调用", "kicker": "lanes", "sub": "图形口播"},
    {"type": "kpi", "dur": 5, "num": "7.8", "unit": "s", "label": "点开一条要多久", "cap": "P179 实测"},
    {"type": "bars", "dur": 6, "title": "两条支路的模型调用", "items": [{"k": "口播", "v": 0.0}, {"k": "主线", "v": 1.0}]},
    {"type": "line", "dur": 6, "title": "帧耗时", "points": [12, 9, 15, 8], "labels": ["c1", "c2", "c3", "c4"]},
    {"type": "steps", "dur": 6, "title": "四步出片", "items": ["稿", "语音", "图板", "合成"]},
    {"type": "quote", "dur": 5, "text": "断网也能出片。", "by": "lanes"}
  ]
}
```

六种镜头与必备字段：

| type | 必备 | 可选 |
|---|---|---|
| `title` | `title` | `kicker` `sub` |
| `kpi` | `num` | `label` `unit` `cap` |
| `bars` | `items[{k,v}]`（v 是 0–1 占比） | `title` |
| `line` | `points[]`（按最大最小值归一） | `title` `labels` |
| `steps` | `items[文字]` | `title` |
| `quote` | `text` | `by` |

**硬边界**：总时长 15–60 秒、单镜 1–12 秒、最多 30 镜。越界整表拒收，报的是哪一条越界。

**逐镜转场**：每镜可带 `trans`——`dissolve`（默认，0.25s 交叉溶解）/ `cut`（硬切）/
`wipe`（从左擦过）。连着三个 `kpi` 必须用 `cut`：交叉溶解会让两个数字在 0.25 秒里
叠成一个「两个数都看得见」的错帧，成片看着像花屏。转场是逐镜属性，所以它在表里，不在配置里。

**关键配置**（都进白名单）：

| 键 | 默认 | 说明 |
|---|---|---|
| `codev_style` | `signal` | `signal` / `archive` / `cold` 三套配色 |
| `codev_fps` | 30 | 帧率 |
| `codev_shot` | `jpg` | jpg 约 60–90ms/帧；png 更清楚但慢三倍 |
| `codev_reuse` / `codev_max_copy` | 1 / 6 | 静帧复用开关与上限（上限 6 帧 = 0.2s，防进度条被冻住） |
| `codev_music` / `codev_music_seed` | 1 / 20261224 | numpy 合成底乐与种子（同种子同波形，才敢说「只差在画面」） |
| `codev_music_bed` / `codev_music_intensity` | `pad` / 0.6 | 铺底方式（pad/piano/pulse）与卡点强度（0–1） |
| `codev_sfx` / `codev_sfx_kit` / `codev_sfx_gain` | 1 / `auto` / 空 | 三个动作音、音效套子（auto/pad/data/soft）与总增益（0–2） |
| `codev_voice` / `codev_voice_name` / `codev_voice_rate` | 1 / 空 / 空 | 旁白开关与音色（`voice=0` 退回只有配乐） |
| `codev_voice_fit` / `codev_voice_gap_ms` | 1 / 空 | 语速按句占镜长自适应、句前留白（毫秒） |
| `codev_contact` | 1 | 渲后接触表（20 秒看完 30 镜） |
| `codev_gate` / `codev_gate_wait` | 0 / 900 | **接触表当门**：渲完停在这儿等人点头，最多等 900 秒 |
| `codev_preview` | 0 | 试片秒数（`0`=整段）。想先看一眼就填 3 |
| `codev_scale` / `codev_hi_shots` / `codev_denoise` | 1 / 空 / `light` | 输出倍率、按镜 4K（`"2,5,7"` / `"2-4"`）、4K 降噪 |
| `codev_prev_keep` | `1h` | 上一版对照片留多久（`off` 省体积 / `manual` 30 天） |
| `codev_ssim_budget_sec` | 空 | 逐镜 SSIM 的预算（秒），空=不设上限 |
| `codev_sheet_rows` / `codev_sample_keep` | 6 / 6 | 判不了的点附表最多几行、采样表留几份 |

**门怎么用**：`codev_gate=1` 时管线渲完接触表就停下，页面出现「确认/改表」；
点头走 `POST /api/job/<jid>/confirm`，改一镜走 `POST /api/job/<jid>/codev/patch`
（改的是 `edit_src.json` 源表，重采受影响的镜，不新建任务）。改表最多给门续期 3 次——
「人在场」不能变成「门永不关门」。

**产物**：`final/*.mp4` + `frames/` + `audio/`（含 `sfx.wav`、`voice_text.json`）
+ `edit_src.json`（源表）/ `edit.json`（算出来的时间轴）+ `edit_log.json`（改了哪一镜、旧值是什么）。

### 拆片分析（reverse）

**只读支路**：给它一段参考片，它切镜、量响度、算语速，出 `pace_baseline.json`。
这份画像之后能被口播支路的「参考基线」下拉直接套用——用真实的镜长与语速，
而不是凭感觉说「这条太快了」。

| 键 | 默认 | 说明 |
|---|---|---|
| `reverse_src` | 空 | 参考片路径（也可走 `input.txt`） |
| `reverse_scene` | 0.30 | 场景切换阈值（实拍换景靠它） |
| `reverse_sheet` | 8 | 接触表最多画几镜（每镜 3 帧） |
| `reverse_sheet_on` / `reverse_compare` | 1 / 1 | 触表开关与前后的对照 |
| `reverse_force` / `reverse_force_step` | 0 | 忽略已有产物重算（改了切镜灵敏度要复核时用） |
| `sheet_pool` | 4 | 触表抽帧的总池；`lanes/reverse.py` 按「池 ÷ 支路上限」算出 `--sheet-workers` 发下去 |

产物落 `probe/`。**它不写别的目录、不出片**——这条支路的产物是「一份可以复用的判断依据」。

### 轻剪辑（cut）

**唯一会写盘的支路**，但只写自己的 `output_dir`；源目录靠前后指纹比对兜住。

| 键 | 默认 | 说明 |
|---|---|---|
| `cut_src` | 空 | 源片路径 |
| `cut_edits` | 空 | 剪辑单，一行一条：`0-3.2` / `0:03.2-0:07.8` / `20.4-end` |
| `cut_crf` | 20 | 片段重编码质量（统一重编码是为了 copy 拼接不断） |
| `cut_workers` | 3 | 片段并发编码名额（0=不限） |

产物：`final/E01.mp4` + `bundle/edit.json` + `parts/`。
坏单在提交那一刻就退，不会渲到第 4 段才报错。

### 数字人出镜（persona）

`enabled=False`，注册表里写清原因：**高风险；2026-12-20 单句门禁未通过
（嘴唇不张合、280× 实时），暂不立项。** 页面 tab 上标「· 待开放」。

形象库与模板（`/lanes/studio`、`/api/lanes/persona`、`/api/lanes/templates`）已经能用：
`POST /api/lanes/persona/clip` 可以渲一条形象试片（写盘，同步十几秒）。
这条支路的管线在，只是不放行。

### 支路之间谁能看见谁（口径）

`jobs` 是一张表、四个工作台共用。谁读这张表、缺省拿多少，全在 `webapp/lane_scope.py`
的 `ENDPOINTS` 里表过态：

| 入口 | 缺省口径 | 含义 |
|---|---|---|
| `jobs.list` | `all` | `GET /api/jobs` 公用接口（桌面壳/脚本在用），不能改缺省 |
| `lanes.jobs` | `lanes` | `GET /api/lanes/jobs` 支路工作台，缺省不含剧情短剧 |
| `jobs.delete` | `all` | `DELETE /api/jobs` 只有显式传 `lane` 才收窄 |
| `job.restart` | `drama` | 支路一律拒（支路走自己的 `rerun`） |
| `watchdog` | `drama` | 兜底看门狗不许自动拉起支路任务 |
| `runs.gc` | `all` | `POST /api/runs/gc` 清盘全局，行上标 lane |
| `trend` | `drama` | ⑩ 质量趋势只算主线 run |

新增消费点必须来这张表加一行，否则 `tests/lanes/selftest_p80_batch.py` 的守卫项会失败。
取数口径每读一次都记一行到 `webapp/.jobs/list_scope.jsonl`（滚动上限 400 行，
同入口同口径 30 秒内不重复落盘，可用 `SHUOHAO_SCOPE_LOG_SEC` 覆盖，0=每行都写）——
排查「列表怎么突然少了」时先看这笔账：是口径变了，还是数据变了。

### HTTP 接口一览（够脚本化用）

| 方法与路径 | 用途 |
|---|---|
| `GET /lanes` | 工作台页面 |
| `GET /api/lanes` | 支路注册表（label / desc / enabled / default_cfg） |
| `GET /api/lanes/jobs?lane=talk` | 任务列表，带口播摘要（时长/镜数/是否通过） |
| `POST /api/run` | **提交入口**（所有支路共用，body 带 `lane` 与上面那张字段表） |
| `GET /api/job/<jid>/talk` `…/codev` `…/reverse` `…/cut` | 各支路详情（**不复用同一条**：talk 读句子/图板/音轨，codev 没有句子也没有音轨，硬塞只会得到一屏空值） |
| `POST /api/job/<jid>/rerun` | 支路续跑（只认 `job.config`，挂了照原样再来） |
| `POST /api/job/<jid>/codev/reopen` | 改完再出：收走旧门票、从 C1 重跑到 C6，不新建任务 |
| `POST /api/job/<jid>/confirm` | 接触表门的「点头」 |
| `POST /api/job/<jid>/codev/patch` | 门停着时就地改一镜 |
| `DELETE /api/job/<jid>`、`DELETE /api/jobs` | 删一条 / 按口径批量删（`clear_lane` 可收窄到某支路） |
| `GET /api/lanes/voices`、`…/recipes`、`…/baselines` | 音色表、镜头配方、基线模板 |
| `POST /api/lanes/baselines/save`、`…/delete` | 基线模板存/删 |
| `POST /api/lanes/codev/draft`、`…/voice-try` | 一句话 → 剪辑表草稿（只回文本、不建任务）/ 音色试听 |
| `GET /api/lanes/codev-cost`、`GET /api/lanes/coldcost?run=1` | 成本账 / 冷成本盘点（起一轮约 30–60 秒，后台线程） |
| `GET /api/lanes/precheck?lane=talk&output_dir=…` | 提交前预检 |
| `POST /api/runs/gc` | 清盘（标 lane） |

提交仍然**只走 `POST /api/run`**：工作台的接口全是只读 + 这几个写口，没有第二套提交路径。

### 支路常见问题

**1. 表单填了没生效** → 先查这个键在不在 `_PIPELINE_CFG_KEYS` 白名单里；不在就是被静默丢了。

**2. 交了两次，第二次 2 秒就完成、数字没变** → 每步「产物比上游新就沿用」。要重算用 `talk_force` / `reverse_force`，只重一步用 `*_force_step`。

**3. 口播没声音** → ⑫ 的 TTS 有两种 engine，`edge-tts` 要能联网（或本地包），网关模式要 8796 在跑。页面判据是「整条轨没声音就算失败」，不会给静音片装成功。

**4. 图板是纯色块** → `talk_render` 落到了 `pil` 且关掉了 `kenburns`，或插画上限压得很低。

**5. 代码视频渲出一条「默认片」** → 不会发生：看不懂的表整表拒收。真出现了，说明表被上游改写成了合法表，去看 `edit_src.json`。

**6. 门一直停着** → 默认等 900 秒，超时判定人不在、把工作槽让出来；改表最多续期 3 次。

**7. 点开一条很慢** → 先看列表耗时账与详情页的账（P179 后划过再点 23 ms）；8 秒内再点同一条是零重拼。

**8. 支路任务在主管线列表里看不见 / 混进来一堆** → 这是口径问题，不是数据丢了：`/api/lanes/jobs` 缺省不含 `drama`，`/api/jobs` 缺省全量。看 `list_scope.jsonl` 那一笔账。

**9. 想加一条新支路** → `registry.py` + `lane_scope.py` + `handlers_lanes.py` + `static/lanes_*.js`，
再把新键写进 `server.py` 白名单；顺序别倒，中间缺一步页面会拿 400 而不是渲染空壳。

> P192 追记：前端不是单文件了。`static/lanes.js` 已切成 12 片（`lanes_01_boot.js` … `lanes_12_init.js`），
> 按职责找片 —— 首屏与状态条在 `lanes_12_init.js`，列表在 `lanes_0x_*` 的列表那一片，别往 `core.js` 里塞业务。
> 改完跑 `python scripts\check_js_parts.py`（J1–J7，J5 比的是入库基线，纯改代码不会红）。

## 运行可回溯与磁盘清理（2026-12-06）

### `run.json`：run 的身份证

每个 `output/run-*/run.json` 在**第一次开跑时写一次**，续跑/阶段重跑不覆盖首次快照。里面只放复现所需信息，不放明文密钥：

- git commit / branch / dirty / 改动文件数；
- Python、Pillow、ffmpeg、Node 版本；
- 五类 profile 名、能力与 model id；
- 脱敏后的 config、`stage_plan`、seed；
- `input.txt` / `outline.json` / `script.json` / `board.json` 的 sha256、size、mtime；
- 各 Skill 目录的聚合 hash；
- 收尾回写的 `usage` 与 `usage_by_step`。

分步 usage 在 Runner 每个 Step 边界采样 `.usage.jsonl` 的增量。异步视频回调可能落到下一步，这是边界采样的已知误差。

### 下游过期检查

只读 mtime，不改产物、不自动重跑：

- `script.json` 比 `board.json` 新 → 分镜可能过期；
- `board.json` 比 `frames/E*/manifest.json` 新 → 关键帧可能过期；
- `board.json` 比 `frames/<seg>.mp4` 新 → 视频可能过期。

命中时任务详情和报告顶部会出现 `下游过期检查` warn；产物更新后自动消失。

### 交付完整度

终态按 `board.json` 的预期集/段，统计实际关键帧、段视频、合集，缺项写成 `交付完整度` warn。任务状态仍是 `done`，但详情会明确写“缺 N 集 / N 段”。

### `scripts/runs_gc.py`

```bash
python scripts/runs_gc.py list --kind runs
python scripts/runs_gc.py list --kind all
python scripts/runs_gc.py plan --keep 5 --older-than 30d
python scripts/runs_gc.py delete --keep 5 --older-than 30d --yes
```

`plan` 只打印，不删；`delete` 必须显式 `--yes`。默认跳过 `webapp/.jobs/jobs.db` 里被任务引用的 run，避免任务卡链接变成 404；`output/_tests` 不混进正式 run 的清理计划。

### HTTP 运行层加固（2026-12-06）

- **Range / ETag**：`/api/output` 与 `/static/` 返回 `Accept-Ranges: bytes` 和 `ETag`；视频支持单段 `Range`（206 + `Content-Range`，可拖进度条），`If-None-Match` 命中返回 304。非法 Range 返回 416，不再整文件读进内存。
- **请求体上限**：JSON 8MB、multipart 64MB；超限 413 且不读 body，非法 `Content-Length` 返回 400。
- **非 loopback 鉴权**：默认 `localhost` 不变；`--host 0.0.0.0` / 局域网绑定才启用。优先读 `SHUOHAO_ACCESS_TOKEN`，否则启动时生成并打印。首次用 `/?token=...` 打开会种 HttpOnly Cookie，也支持 `X-Auth-Token` 与 `Authorization: Bearer`；`/api/image-callback` 继续走原 HMAC。
- **并发闸门**：`max_concurrent_jobs` 默认 1，超限返回 429；配置页“并发设置”可改为 0 关闭，或 2–8 允许并行。概览页已有“运行中”计数。

---

## 各技能详细说明

### ① novel-outline（改编大纲）

输入：小说原文 + 目标参数（集数×时长、题材）
输出：`outline.json` + Markdown

核心产出：

- **人物表**：主角/重要配角/功能性角色分档，下游 cast 直接拿来用
- **爽点表**：每集爆发点，下游 script 用来对账
- **分集梗概**：叙述体，不是剧本台词
- **资产清单**：自动汇总，给 art 用

质量门：14 道（角色上限、爽点间隔≤3集、主场景上限随集数动态计算……）

> **生成难点预警清单（G9）自动登记（2026-11-08 修）**：质量门 `risk-flag` 要求梗概里扫到「雨戏 / 肢体接触 / 人群 / 手部特写」时，该集 `episodes[].warnings` 必须列出对应标签。旧版大纲生成 prompt 只给了 `"warnings": []` 的空示例、没有任何规则，`checkup` 又只打印 ✓/✗ 不改文件，且只在「上传大纲」分支跑，于是报告里长期出现「✗ 生成难点已进预警清单 — 第 1 集缺「人群」…」。现在：
> 
> - `novel-outline.mjs fix-warnings <outline.json>` 复用 G9 的 `RISK_PATTERNS` 扫描三栏文本、自动补登缺失标签（幂等、保留模型已写的标注），关键词只维护一份，Python 侧不复刻；
> - 流水线 ①大纲 的上传 / 沿用 / 生成三条分支之后**统一**先 `fix-warnings`、再 `checkup`，报告面板自动从 ✗ 变 ✓，进度里也能看到「①生成难点预警」登记了哪几条；
> - 大纲生成 prompt 同步写明登记规则（模型侧配合）；
> - ⑦分镜 `_creative_prompt()` 按集把 `warnings` 变成切镜约束（人群分组出镜 / 雨戏一致性 / 手部特写单独稳定镜 / 肢体接触遮挡连贯），预警清单不再只是报告里的标签。
> 
> 注意：这条门说的是「难点有没有被登记」，不是「剧情里的雨戏/人群要不要删」。自动补登是修正数据，难点本身仍保留，由下游生成按约束拆解。

### ② novel-characters（角色设定）

输入：outline.json（seed）+ 小说原文
输出：`cast.json` + HTML 报告

核心产出：

- **人物画像**：每层的 en/text 双语描述
- **形象提示词**：左半身像 + 右全身三视图 + 细节条（**这是 character-refs 的前置，但不产出十视图卡**）
- **音色提示词**：供 TTS 用

边界：**只产提示词，不出图**。出图是 `character-refs` 的活。

### ③ novel-art（美术设定）

输入：outline.json（seed）+ cast.json
输出：`art.json` + HTML 报告

核心产出：

- **一致性锚点**（每景 3-5 个）：观众靠它认场景，QC 靠它核对生成帧
- **光照时段变体**：每个状态落成完整提示词
- **空景出图提示词**：无人物，纯环境
- **道具白底无手**：可抠图，带尺度短语

边界：不做分镜、不写剧本、不管角色。

> **美术 10 道质量门：质检没过就别进下一步（2026-11-08 修）**
> 
> 旧行为：报告里「✗ 4 项未过」（反向提示词禁人 / 出图提示词全部英文 / 道具尺度参照 / 道具设定图纯白背景），
> 点多少次「✏️ 重跑本步」还是同样 4 项；一键成片也一样。原因是 `checkup` 只诊断、`render` 只展示，
> 而 ④ `seed` 每次从大纲重建 `art.json`、④a LLM 填充只补 `image.prompt`，从不修 `sheet`、中文残留、
> 尺度短语与禁人词——重跑等于把同一份坏输入再喂一遍。更关键的是 **④b 会拿这些提示词直接出图**，
> 场景图又会被关键帧当参考图：缺禁人词 → 参考图里出现人、被当成固定锚点；混中文 → 出图理解漂移；
> 缺 `handheld scale` → 手持道具被画成家具尺寸；`sheet` 是图片路径 → 白底可抠的门必挂。
> 所以这不是「报告好不好看」，是会实打实污染下游产物。
> 
> 现在的质量门是「**确定性修补 → 复检 → 不过就阻断**」：
> 
> - `node skills/novel-art/scripts/novel-art.mjs fix-gates <art.json> --cast <cast.json>`：
>   幂等、不调模型、原子写回。补禁人/禁手词、机器字段去中文、`lighting`/`states` 中文字符串转
>   `{state, 英文 prompt}`、`scale` 归一成中文枚举、连字符 `handheld-scale` 改成门认的 `handheld scale`、
>   锚点补到 3–5、失效变体与角色名清理；**旧版出图脚本把图片路径写进 `image.sheet`** 的根因一并修掉
>   （路径迁到 `image.sheetImage`，`sheet` 重建成含 pure white background / 尺度短语的英文版面指令）。
>   跑完立刻复检 10 道门，仍有未过项 `exit 1` 并把剩余条目写进 stderr。
> - 流水线 `_repair_art_gates()` 挂两处：**④a′ 在 ④b 出图之前**（图才会按修好的提示词生成，不是事后刷绿报告）、
>   **④b′ 在剧本对账之后**（④ `_fix_script_gates()` 会补登空道具与中文光照状态，把刚修好的门重新打挂；
>   先 refill 空提示词再修补）。复检不过直接抛错 → 任务判 error 并列出剩余项，**不进下一步**。
>   步进「重跑本步」与「一键成片」共用这条路径，不会再出现「重跑 N 次报告一模一样」。
> - `scripts/provider_gen.py` 出图后只写 `image.sheetImage`，不再覆盖 `image.sheet`；
>   `novel-art.mjs render` 优先认 `image.sheetImage`。⑧报告是无条件步骤，重跑本步会重渲染，
>   新建任务页 `art` 节点现在直接给「美术质检报告」链接，修补结果当场可核对。
> - 兜底守护「失败自动重启续跑」对这类**确定性阻断**自动豁免（同一份输入重启多少次结果都一样，
>   不该空转到 `fallback_max_restarts`）；用户改好数据后手动重启不受影响，不落任何持久开关。
> 
> 实测：那次 run 的 `art.json` 副本 63 处修补后 10/10 全绿，第二遍「无需修补」且文件逐字节不变；
> `novel-art` 自测 156 → 180 项。

### ④ novel-script（剧本）

输入：outline.json（seed）+ art.json（可选，对账光照/道具）
输出：`script.json` + HTML 报告

核心产出：

- **逐集时长预算**：台词按语速折算 + 动作按节拍估时
- **节拍流**：动作 ⇄ 台词交替，结构化数据（非散文）
- **开场钩子 + 结尾悬念**：`hookBeat` 认领冷开场，每集前 3 拍内兑现
- **爽点认领**：大纲说有爆点，剧本必须有戏认领

边界：**不分镜头、无镜号、不写生成提示词**。分镜是下游的活。

### ⑤ novel-staging（开场站位）

输入：script.json + art.json（认场景图）
输出：`staging.json` + HTML 交互报告

核心产出：

- **场景图家具识别**（4-20 件东西）：站位只落在图上真有的东西旁
- **俯视平面**：透视难说清，摆平一目了然
- **开场走位句**：程序按站位写，一字不差交给分镜的 blocking 字段

边界：只管开场那一刻，中途走动是分镜的事。

### ⑥ novel-storyboard（分镜编排）★ 改造点

输入：script.json + staging.json + art.json（可选）+ cast.json（可选）
输出：`board.json` + HTML 报告（中文/英文界面）

核心产出：

- **分镜段切分**：一段一次生成，≤15s，自动算段数和切点
- **H3 / Seedance 双协议提示词**：按官方格式逐字拼好
- **走位句透传**：blocking 字段来自 staging.json
- **配音对齐单**：按切点精确到帧，台词对镜头

★ **改造内容**：

- 第 19 道质量门：`char-refs` 圣经卡对账
- `--char-refs` 参数：扫描十视图卡并注入 Seedance 提示词
- `tvChips`：批次单显示 `角色名·圣经卡✓/✗`

质量门：19 道（含 12 道剧本对账 + 7 道分镜格式）——**这是本节记录当时的版本；当前为 22 道，见文末「一致性工程」**

### ⑦ character-refs（角色参考图）★ 改造点

输入：角色描述（intake JSON）+ 画风预设
输出：`asset.json` + PNG 图片集 + HTML 报告

核心产出：

- **锚点式出图**：一张正面全身锚点，其余只参考这张
- **分档出图**：tier 1（锚点）→ tier 2（大头+侧面+背面）→ tier 3（细节）→ tier 4（45°）
- ★ **十视图圣经卡**：单张合成卡（左脸特写+中三身站姿+右六格表情+底部配饰拆解带）
- ★ **全风格画质库**：47 个预设，A~J 10 家族

★ **改造内容**：

- 新增 `ten-view` 视图类型（tier 5，ratio 21:13，kind 'bible'）
- `looks.mjs` 补全 A~J 10 家族 47 个预设
- gates 跳过 bible 卡的纯白校验（允许画风中性底）
- ★ **成功逻辑版 `gen-studio`**（项目实战打磨方案通用化）：分格生成 + 代码拼贴 + 锚图驱动；
  右区六格 = 统一正面、同人、只换表情（平静/微笑/严肃/愤怒/悲伤/思索），背面图不镜像正面装饰，
  微距道具脱离人体。实现见 `scripts/studio_tenview.py` + `studio_tenview_spec.py`。
  **多引擎支持**：出图引擎由 `config/models.json` 的 `image_profile` 决定（默认 agnes），
  支持 `agnes` / `ark`(火山方舟 Seedream) / `openai` / `comfyui_local`；
  不同引擎的参考图传参协议不同（agnes 用 `extra_body.image`，ark/openai 用顶层 `image`），
  脚本自动按 profile 分流，调用方无需关心。CLI 可用 `--profile` 显式覆盖。
  与旧 `gen ten-view` / `compose` 并行不互斥。

质量门：11 道（尺寸、格式、过期标记、画风一致性……）

### ⑧ character-qc（漂移检测）★ 新增技能

输入：生成帧 + 角色圣经卡目录
输出：`results.json` + HTML 报告

核心产出：

- **八维度漂移打分**：脸型/五官/发型/服装/**配饰(2x权重)** /肤色/气质/体态
- **双做后端**：视觉 API 主力 + OmniStudio 本地视觉兜底
- **容忍解析**：VLM 夹带废话/markdown 围栏都能处理
- **2026-11-04 加固**：单次请求 120s 超时 + 失败重试 2 次（抗 SSL 抖动）；scan 支持
  `--concurrency N`（默认 1，兼容旧行为）与 `--manifest-only`（跳过 `*_thumb.webp` 缩略图与
  manifest 外的图）；API 后端从 `CQ_API_BASE/CQ_API_MODEL/CQ_API_KEY` 读，缺省回落
  `AGNES_API_KEY`（`agnes-2.5-flash` 已验证可做 vision 比对）

★ **这是全新技能**，2.x 没有

结论阈值：全≤1=pass / 最高2=warn / 任一≥4或配饰≥3=fail

### ⑨ canvas（无限画布）★ 新增应用

输入：board.json + cast.json
输出：可视化画布（浏览器版 / Electrobun 桌面版）

核心功能：平移/缩放、拖拽节点、连线镜头顺序、角色贴纸、左侧栏定位、右侧检视器

**写回主链路（2026-11-29）**：从 segment 右侧锚点拖到目标节点改顺序 → 点「写回 storyboard」
经 8765 的 `POST /api/storyboard/save` 原子写 `board.json`（镜头内容原样保留，校验无任务在跑）；
写回后落 `writeback-impact.json`，报告顶部显示「写回后待处理」（需重拼的集 / 需重出关键帧视频的段），
画布点「重拼受影响集」经 `POST /api/reconcat` 只重编码受影响集。纯换序**不重出**单段 png/mp4
（按 segment id 命名，不受影响），只有镜头内容变了的段才需重出。

**方位检视器第⑧步静态产物**：流水线自动产出 `<run>/staging/orientation-report.html`，单文件全内联、
`file://` 双击即看，不依赖画布服务 8087。

★ **这是全新应用**，2.x 没有（原来只有 novel-staging 的单场站位 HTML）

---

## 关键依赖关系

```
outline.json ──→ cast.json ──→ character-refs (gen ten-view)
     │                │
     └──────────→ art.json ──→ character-refs (--look 画风)
                          │
                          └──────────→ staging.json
                                        │
                                   script.json
                                        │
                 ┌──────────────────────┼──────────────────────┐
                 │                      │                      │
           novel-storyboard      character-refs        character-qc
           (--char-refs 连接)    (生成分镜报告)         (检测漂移)
                 │                      │                      │
                 └──────────→ board.json ────────────────────────┘
                                  │
                            canvas (可视化)
```

---

## 多模型配置中心

项目通过 `config/models.json` 统一管理对话(llm)/图片(image)/视频(video)/漂移检测视觉(vision)/配音 TTS(tts) **五类** profile，各步骤跟随各自 profile 走（互不干扰，可单独切换）。配置页「🤖 模型选择」卡片有五个对应下拉：

```bash
# 查看当前默认 profile
python webapp/tools/model-config.py get image    # 输出当前 image_profile 及 key 状态
python webapp/tools/model-config.py get video    # 输出当前 video_profile 及 key 状态
python webapp/tools/model-config.py get vision   # 输出当前 vision_profile（⑩ 漂移检测用的视觉模型）及 key 状态
python webapp/tools/model-config.py get tts      # 输出当前 tts_profile（⑫ 配音引擎）及 key 状态
python webapp/tools/model-config.py list         # 列出所有已配置 profile（含视觉/TTS 能力标记与默认值）

# 切换默认 profile
python webapp/tools/model-config.py set image ark    # 图片切到火山方舟
python webapp/tools/model-config.py set video ark    # 视频切到火山方舟
python webapp/tools/model-config.py set vision openai  # 漂移检测视觉模型切到 OpenAI（如 gpt-4o）
python webapp/tools/model-config.py set tts tts-gateway  # ⑫ 配音切到本机 8796 TTS 网关

# 设置 API Key（支持多 key 池）
python webapp/tools/model-config.py credentials ark "sk-volc-xxx"

# 测试连接
python webapp/tools/model-config.py test image
python webapp/tools/model-config.py test video
```

#### 模型 Manifest 合同（2026-11-26）：协议差异写进配置，不再硬编码在 Python

以前各家 API 的差异（agnes 参考图走 `extra_body.image` 且最多 6 张、fal.ai 用 `Key ` 而非
`Bearer `、本地网关不发鉴权头、响应字段各家不同）只写在 config 的 `note` 注释和 Python
分支里。现在每个 profile 多了 `manifest` 段，把这些**潜规则升级成机器可读的声明**：

```jsonc
"agnes": {
  "manifest": {
    "apiVersion": "shuohao/v1",
    "auth": "bearer",                                  // bearer | key | none
    "image": { "ref": { "style": "extra_body",
                        "field": "extra_body.image", "max": 6,
                        "onOverflow": "truncateTail" } },   // truncateTail | reject
    "video": { "delivery": "poll",
               "response": { "taskId": ["id"], "status": "status",
                             "videos": ["video.url", "url"] } }
  }
}
```

| 字段                        | 作用                                         | 缺省行为                               |
| ------------------------- | ------------------------------------------ | ---------------------------------- |
| `auth`                    | `provider_gen` 生成鉴权头：`bearer`/`key`/`none` | `bearer`（与旧版逐字一致）                  |
| `ref.style` / `ref.field` | 参考图写进请求体的位置（点分路径）                          | 顶层 `image`                         |
| `ref.max` / `onOverflow`  | 输入图上限与超限策略                                 | 名字含 agnes 时兜底 6 张，其余不限             |
| `response.*`              | 响应字段归一（点分路径，`[]` 取数组首个有效值）                 | `data[].b64_json` / `data[].url` 等 |
| `delivery`                | `sync`/`poll`/`callback`，文档与配置页展示用         | 不改调用路径                             |

**接第 14 个模型不用改代码**：只要新 profile 用已有的底层 `provider`（如 `openai` 兼容类），
在配置里声明 auth / ref / response 三项即可——工厂层 `build_provider()` 会把 manifest 注入
provider，鉴权头、参考图写入位置、响应字段都按声明走。真正需要改代码的情况只剩「新协议
要写新 adapter 类」和「`build_provider` 的 mapping 要加一行」。

**零行为变化**：manifest 缺席时 `scripts/model_manifest.py` 的所有函数退回旧硬编码行为；
11 处鉴权头构造已统一到基类的 `_auth_headers()`，agnes 仍是 Bearer、fal 仍是 Key、
媒体网关仍不发头。原 `ref_style` / `note` 字段一字未动，老代码照常读。

回归：`python tests/model/selftest_model_manifest.py`（73 项：13 profile 校验、鉴权三态、
参考图截断/拒绝/字段位置、响应归一、工厂注入、配置写错回落、**第 14 模型零代码**、AST 结构锁）。

> **⑩ 视觉模型的能力判定（2026-11-15 实测修订）**：⑩ 发的是「身份圣经卡 + 待检帧」双图 `image_url` vision chat，所以**模型必须真能看图**。早期 `supports_vision = has_llm` 把所有对话 profile 都标成「视觉」，是错的；现在 profile 的 `llm` 段用 `vision: true/false` 显式标注，配置页下拉以 **👁**（已标注）/ **?**（老配置未标注，兼容保留）区分，能力表新增「视觉⑩」列，`get_fallback_chain("vision")` 与 `profile_usable` 会剔除 `vision: false` 的纯文本模型，避免主模型失败时回落到「假视觉」。
> 
> **但不要只看模型名**：本机 8797 增强网关的 `route_audit` 会把部分模型名改路由（`enhanced_route.reason=upstream_fallback` / `unknown_model`），实际服务的模型与请求里的名字可能完全不同。三轮实测（单图简答题 / 项目真实 `runQC` / 双图 JSON 严格对照）结论：当前默认 `free-llm-gateway`（`agnes-2.5-flash`）在 ⑩ 的真实契约下**稳定看图且未被改路由**，语义判定也最细，因此默认保持不变；`glm-4v-flash` 同样稳定，已作为可选专用 VLM 加进 `free-vision-gateway` profile。带 `:free` 后缀或被改路由的模型表现不稳定（时而读图、时而空正文），不建议作 ⑩ 主模型。
> 
> 另外 `backends.mjs::chatVisionOnce` 现在会兜底 `message.reasoning_content`：推理型上游在短 `max_tokens` 下可能把答案全写进 reasoning、`content` 为空，旧版会误判成「后端不可用」而整批跳过 ⑩。

> **⑫ TTS 模型选择**：配置页第五个下拉「TTS 配音模型」写的是 `defaults.tts_profile`，可选 `tts-edge`（edge-tts 本地免费）/ `tts-gateway`（本机 8796 网关）。⑫ 从该 profile 读出 engine / voice / model_id / api_base，自动拼 `--tts` / `--voice` / `--tts-model` / `--gateway-base`；任务 `config.json` 里若显式写了 `tts_engine` / `tts_voice` / `tts_key`，仍以任务级为准（向后兼容）。**注意**：真正决定音频的是所选 `engine`（本地 edge-tts 还是 8796 网关）；`model_id` 只作为请求体 `model` 传给网关，8796 按自身固定引擎链取首个成功者、不按 model 选（当前实测落在 bosonai/higgs-tts-v3，且 bosonai 会覆盖 model、忽略 voice），本地 edge-tts 则完全忽略 model、由 `voice` 决定音色。Agnes 平台不提供 TTS 端点（2026-11-15 实测 `GET /v1/audio/speech` → 404），不列入可选 profile。详见「⑫ 成片」小节。

**支持的 profile**：

| profile         | 图片  | 视频  | LLM | 说明                                       |
| --------------- | --- | --- | --- | ---------------------------------------- |
| `agnes`         | ✓   | ✓   | ✓   | 默认，Agnes AI（需 AGNES_API_KEY）             |
| `ark`           | ✓   | ✓   | ✗   | 火山方舟 豆包 Seedream/Seedance（需 ARK_API_KEY） |
| `openai`        | ✓   | ✗   | ✓   | OpenAI GPT Image（需 OPENAI_API_KEY）       |
| `deepseek`      | ✗   | ✗   | ✓   | DeepSeek 对话（需 DEEPSEEK_API_KEY）          |
| `seedance`      | ✗   | ✓   | ✗   | fal.ai Seedance（需 FAL_KEY）               |
| `minimax_h3`    | ✗   | ✓   | ✗   | MiniMax H3（需 MINIMAX_API_KEY）            |
| `comfyui_local` | ✓   | ✓   | ✗   | ComfyUI 本地工作流（无需 key，需在界面预加载模型）          |

**参考图协议差异**（十视图 expr2-6 用到）：

- `agnes`：参考图走 `extra_body.image`（Agnes 私有协议）
- `ark`：参考图走顶层 `image`（火山方舟官方协议）
- `openai`：参考图走顶层 `image`
- `comfyui_local`：参考图会先 POST `/upload/image`（文件名带内容哈希前缀防串台）。`ipadapter.enabled=false` 时明确写日志并退化为纯文生图；启用时把**身份定妆图**接成 `LoadImage → CLIPVisionLoader / IPAdapterModelLoader → IPAdapterApply` 支路注入 `KSampler.model`

#### ⑧ 关键帧 / ⑨ 视频首帧的三网关协议（2026-11-09 修正）

上面是 ③ 十视图的协议；**⑧ 关键帧与 ⑨ 视频走 `scripts/provider_gen.py`，是另一套链，协议不能混用**。以网关目录下的「三网关API使用示例.md」入站契约为准：

> **端口口径（2026-11-15）**：Enhanced Gateways 把 LLM / 图片 / 视频网关从 `8787/8788/8789` 迁到 `8797/8798/8799`（面板 `8897`；唯一源 `config/enhanced-config.json`，`EG_*_PORT` 环境变量优先，改端口需重启该组件）。本项目的 `config/models.json` 三条 `api_base` 与 label、`TTS_GATEWAY` / `CQ_LOCAL_BASE` 两处旁路默认值、以及全部当前配置说明均已同步为新端口。**下文带日期的「续修 / 历史 bug」引用块仍保留当时的旧端口，属历史记录，不是当前配置**。网关端口现可配置，项目侧目前仍是固定值：若下次再改端口，需同步 `config/models.json` + `scripts/finalize.py`（TTS） + `skills/character-qc/scripts/backends.mjs`（漂移 QC）三处；项目侧暂未实现自动读取网关配置或 `EG_*_PORT` 覆盖。

| 通道                                     | 端点                                      | 参考图 / 首帧字段                                                   | 说明                                                                                                                                |
| -------------------------------------- | --------------------------------------- | ------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------- |
| `media-gateway-image`（8798，**默认出图**）   | `/v1/images/generations`                | 顶层 `image`：dataURI **数组**                                    | 网关按 `agnes-image.img2img` 用 `pack_img2img()` 从顶层 `image` / `image_url` 收集，再翻译成上游 `extra_body.image`。**入站直接写 `extra_body` 会被整段忽略** |
| `media-gateway-video`（8799，**默认出图视频**） | `/v1/videos`                            | 顶层 `image`：dataURI **字符串**，且**不传 `mode`**                    | `normalize_video_params()` 只在未显式指定 `mode` 时推断 `mode="reference"` 并转发 `image`；显式传 `mode` 会走另一分支，反而不转发 `image`                      |
| `agnes` **直连**                         | `/v1/images/generations` / `/v1/videos` | 图片 `extra_body.image` 数组；视频 `mode="reference"` + `image` 字符串 | 不经网关，用 Agnes 私有协议；网关那条「顶层 image」是给 8798/8799 用的                                                                                   |
| `openai` / `ark`                       | `/v1/images/generations`                | 顶层 `image` 数组                                                | 保持不变                                                                                                                              |

⑧ 的 `refs_b64` 由 `agnes_keyframes.py::b64_file()` 产出，是**裸 base64**；`_gw_ref_uri()` 会规范成 `data:image/png;base64,...`，与 ③ 十视图及网关文档一致（已是 dataURI / URL / 本地路径则原样透传）。

> **历史 bug（已修）**：⑧ 曾把参考图放进 `extra_body.image`（那是 agnes 直连协议），经 8788 时网关完全不读入站 `extra_body` → 271 张关键帧的场景图与角色定妆图全部被丢弃，实际是纯文生图，⑩ 漂移检测只能事后补救；⑨ 首帧曾传 `image=[dataURI]` 数组 + `mode="image"`，上游按字符串解析直接失败，被 `VideoProvider.generate()` 的「首帧失败回落文生视频」兜底静默吞掉，导致「⑨ 用 ⑩ QC 通过帧作首帧」一直没真正落地。

##### 模型族 → 提示词协议绑定（2026-11-25）

⑨ 不再对任何引擎都发 `agnesPrompt`。`webapp/board.py::_video_profile_family()` 读 `config/models.json` 里 `video_profile` 对应的 `provider` 字段，按族选提示词源：

| provider 族                | 提示词源                                        | 首帧参考图           | 说明                                        |
| ------------------------- | ------------------------------------------- | --------------- | ----------------------------------------- |
| `agnes` / `media-gateway` | `segment.agnesPrompt`（零扰动）                  | 支持，`image` 字符串  | 默认链路，行为与改动前逐字一致                           |
| `seedance` / `ark`(volc)  | `frames/<段>/seedance.md`（结构化镜头表，不写秒数）       | 支持，`image_url`  | fal 组用 `Key` 鉴权；方舟走 `/content/generation` |
| `minimax_h3`              | `segment.h3Prompt`（含 `<Picture k>` 对齐与切点时刻） | **默认不支持**，需显式配置 | 见下                                        |

**H3 参考图不臆造字段**：各聚合网关的 H3 参考图字段互不兼容（`image_urls`+`@Image1` / `refers[]` / `content[].role` / `first_frame_image` 都出现过），本项目直连 `api.minimaxi.com` 没有可确证契约。因此 `MinimaxVideoProvider` 默认声明 `supports_ref_image=false`，⑨ 在 `video_first_frame` 非 `off` 时写一条「⑨首帧参考图(不可用)」告警并**明确按纯文生视频生成**——不再像旧版那样静默吞掉图片。部署方确认了自家端点字段后，在 `config/models.json` 写 `"video": {..., "ref_field": "first_frame_image"}` 即可启用；命令行临时试字段可用 `provider_gen.py video --ref-field <字段名>`。多图对齐用 `--ref-images`（逗号分隔路径，按 h3Prompt 的 `<Picture k>` 顺序），⑨ 在 H3 + 首帧模式下自动传该段全部关键帧。

**Agnes 链路零扰动**：`agnes` / `media-gateway` 的 `agnes-prompt.json` 文件名、内容来源、首帧字段全部保持原样。回归自测 `tests/video/selftest_video_protocol_family.py`（41 项）覆盖能力声明、族映射、告警与零扰动分支。

##### 协议细节与 2026-11-09 实测结论

| 项                        | 结论                                                                                                                                                                                                                                                                                                                                                                                                             |
| ------------------------ | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `response_format`        | 8798 的 `agnes-image` 组 `supports_response_format=false`，网关组装上游 `fwd` 时会剥掉该字段（实测强制 `b64_json` 还可能拿到空 `b64_json` + 有效 url）。⑧ 现在**不发**该字段；③ 十视图发 `"url"` 也无害                                                                                                                                                                                                                                                      |
| 图片响应解析                   | 网关同时返回 `data[].url`、`saved[].local_path`、`saved[].local_url`。`_extract_image_bytes()` 按「`b64_json` → 各 URL → 本地路径」逐项兜底，任一 URL 下载失败不再直接抛错。原因是网关拼 `local_url` 依赖 `CFG['host']`，comfyui 分支的默认值曾写成 `127.0.0.`（少一位）                                                                                                                                                                                                 |
| 鉴权                       | 8798 **不读取入站 `Authorization`**，上游 key 一律取组内成员自己的凭证；本适配器不发该头（旧注释说「原样转发、失效 key 会 401」已更正）                                                                                                                                                                                                                                                                                                                        |
| 连通性探针                    | `is_reachable()` 对纯 host 优先 `GET /healthz`（现 8797/8798/8799；`/healthz` 返回 200 并带 `service` 标识），失败回退 `/`；若调用方已给具体路径（ComfyUI `/system_stats`、网关 `/status`）则原样探测，不改写 URL                                                                                                                                                                                                                                          |
| **`--size 1280x720` 实测** | 直连 agnes 上游发「`extra_body.image` 数组 + dataURI + `1280x720`」，**HTTP 200 / 42.5s**，返回 1312×736 PNG（上游按 16 的倍数重对齐，比例仍约 16:9），输出与红色参考图一致。即 `image-config.json` 声明的 5 档**不是硬性拒绝条件**，无需加尺寸映射；继续依赖 `normalize_16x9()` 事后裁到 16:9，不要删                                                                                                                                                                                    |
| `--tts gateway`          | **已改指独立 TTS 网关 8796**（8797 是 LLM 网关，本来就没有 TTS 端点）。2026-11-15 实测：8796 `GET /v1/audio/speech` 200、`/v1/models` 列出 `tts-1` / `higgs-tts-v3` / `zh-CN-XiaoxiaoNeural` / `kokoro`；用项目 `finalize.py::_tts_http` 指定 `zh-CN-XiaoxiaoNeural`（网关内 edge-tts 引擎、零付费消耗）真实合成出 **15,500 字节 ID3 MP3**，`gateway_tts_supported()` 探测通过。`finalize.py` 仍保留合成前 GET 探测：404 就明确告警并跳过整集配音，不逐行白发注定失败的 POST；默认 `edge-tts` 与 `agnes` 不受影响 |

#### ComfyUI IP-Adapter（代码就绪，默认关闭）

IP-Adapter 是「事前」锁身份：给扩散模型加一条独立的图像特征通路，把参考人的身份向量注入每一步去噪；云端 API 的 `image` 参数只是把图塞进上下文「看一眼再重画」，身份保持是概率性的。⑩ 漂移检测是「事后」检验，两者不互斥。

当前状态（**只落代码与配置，不装模型、不启用**）：

| 项                                                               | 状态                                                                       |
| --------------------------------------------------------------- | ------------------------------------------------------------------------ |
| 工作流构造 / checkpoint 探测 / 参考图上传 / 提交轮询                            | 已统一到 `scripts/provider_gen.py` 公共层，④b / ③ / ⑧ 共用                         |
| `config/models.json` → `profiles.comfyui_local.image.ipadapter` | 已加，`enabled: false`（未启用时工作流与旧版 7 节点**逐字一致**）                             |
| 本机 ComfyUI 8188 / 插件 / CLIP Vision / IP-Adapter 权重              | 均未安装，后续再说                                                                |
| 显存                                                              | SDXL + IP-Adapter 约需 8–12GB；本机 GTX 1060 Max-Q 6GB 不够，仅 SD1.5 方案可能塞下但画质下降 |

本次一并修掉的历史问题：

1. `ImageProvider` 基类没有 `generate_with_refs()`，⑧ 无条件调用 → `AttributeError` 被 failover 吞掉、整条 comfyui 通道被标 dead（不是「退化」，是根本没参与出图）。
2. `studio_tenview.py` 的 comfyui 分支写死虚构 checkpoint 名（必然 400），且在 `call_api` 里直接丢掉 `ref_path`；现与 `provider_gen.py` 共用一份工作流。
3. `agnes_keyframes.py::build_keyframe_providers()` 把免 key 的 `comfyui_local` 当需 key profile，空池直接跳过；现走 `comfy_local_ready()` 的 8188 探针 + 占位池。
4. ③ 以前只凭 profile 名放行，8188 没起也白烧一轮出图；现加可达自检并回退旧 ten-view。
5. UI 在配置页新建同名 profile 会整块冲掉扩展配置；`model_families.py` 现已保留 `ref_style` / `ipadapter` 块。

**身份参考图策略**：⑧ 的 `refs_b64[0]` 在中远景里是**场景图**，绝不能拿去锁脸。`agnes_keyframes.py` 现显式标注 `id_ref_b64` = 第一个非群体角色的定妆照（空镜 / 纯群演帧留空）；只有声明 `wants_id_ref` 的 provider 消费它，云端 provider 签名不变。十视图那边参考图链全是角色定妆图，直接取第一张。

**启用前提**（以后要接时）：启动 8188 → 装 `comfyui_ipadapter_plus` 及 CLIP Vision / IP-Adapter 权重 → 把 `ipadapter.enabled` 改 `true`（`ipadapter_file` / `clip_vision` 留空时由 `/object_info` 自动挑第一个）→ 换 ≥8–12GB 显存或云 GPU。节点名不符可在 `ipadapter.nodes` 里改。**显式启用但插件/模型没就绪会直接抛错**，不会静默退化成「以为锁住了」的纯文生图。未启用时任何参考图只写一行日志说明被忽略。

### 故障转移（配置页可编排）

主模型异常时自动切到下一个可用模型，这套能力现在**可在配置页直接开关与排序，无需改代码**：

- 配置页「模型选择」卡片下方有「🔀 故障转移」卡片：**总开关**（默认开）+ 对话 / 图片 / 视频 / **漂移检测视觉（⑩）** 四类各一条**可拖拽 ▲▼ 的优先级列表** + 「恢复自动」+「💾 保存故障转移设置」。
- 保存即写入 `config/models.json` 的 `failover` 块（`enabled` / `<type>_order`，例 `image_order`）；后端接口 `POST /api/models/failover` 负责写回，读取经 `GET /api/models` 返回当前配置。
- 调用引擎 `server.py::get_fallback_chain()` 已原生支持该排序：
  - **未配置 `failover.<type>_order`（自动模式）**：`[默认 profile] + 其余「支持该类型且有可用 key / 环境变量」的 profile`；
  - **已显式排序**：按你拖出来的顺序调用，**不做 key 校验**——因此 `comfyui_local` 这类「真·无 key」引擎也能被排进链（运行时由 `provider_gen.py` 直接调本地/内网服务，详见下文 `scripts/README.md`）；
  - `failover.enabled=false` 时只走默认 profile，不做转移。
- LLM 链另有总预算上限 `llm_total_budget`（默认 900s）：所有模型都超时则提前停止并报「已尝试 N 个模型」，防假死。

**长输出：P14 一次出优先，P15 只在失败时兜底**（2026-11-27，网关 8797）：

- **P14 能力路由**是默认路径——`config/models.json` 里 `free-llm-gateway.llm.model_id = "auto"`：调用方只声明 `max_tokens`，网关从候选池挑一个 `out_max` 装得下的模型**一次出**（如 16192 → nemotron-65536，实测 43s 出完整 JSON）。点名模型装不下时网关自动降到能承接的模型，不硬发截断。
- **P15 长输出续写**是兜底，默认关闭（`llm_long_output` 不配或 `false`）。设为 `true` 后，正常请求**仍不带 P15 头、仍走 P14**；仅当出现以下两种「一次出失败」才带 `X-EG-Long-Output:1` **重投一次**：
  1. HTTP `413 output_budget_deadlock`（所有候选模型 `out_max` 都装不下 `need`）；
  2. 响应 `finish_reason == length`（输出被预算截断成半截 JSON，即此前「①大纲缺 episodes」的形态）。
- 重投只做一次、不进故障转移链、失败沿用原结果；`llm_long_timeout`（默认 600s）只作用于兜底那次，不改正常请求的 180s 超时。
- 非 8797 上游会忽略该头，行为不变。配置键值与 P14/P15 契约见网关 `EnhancedGatewaysPlus/docs/P14-CAPABILITY-ROUTE.md` 与 `P15-LONG-OUTPUT-CONTINUATION.md`。
- 回归入口：`python tests/model/selftest_p15_fallback.py`。
- **⑩ 漂移检测走同一套链**：`vision_order` 的默认项来自「模型选择」里的 `vision_profile`。
  profile 里没有独立的 `vision` 能力段（vision chat 复用 `llm` 段），所以
  `get_fallback_chain("vision")` 与 `POST /api/models/failover` 都按 `llm` 能力筛选，
  纯图片 / 视频 profile 不会混进这一列；**2026-11-15 起额外剔除 `llm.vision=false` 的纯文本对话模型**，
  避免主视觉后端失败时回落到「假视觉」（`profile_usable` 同步加了这个过滤）。流水线 ⑩ 把整条链序列化成 `CQ_BACKENDS`
  交给 `character-qc`，主后端报错时由 `backends.mjs` 自动切下一个，步骤日志会写出
  「后端 A → B → …」。单任务若显式设了 `drift_qc_api_base` / `drift_qc_model`，
  则不启用链，避免用户指定的端点被悄悄换掉。

---

## 故障排查

| 问题                                               | 原因                                                                                                                                                                                                                                                                                                                                 | 解决                                                                                                                                                                                                                                                                                                           |
| ------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `EISDIR: illegal operation on a directory, read` | `--char-refs` 指向文件而非目录                                                                                                                                                                                                                                                                                                             | 确认路径是目录                                                                                                                                                                                                                                                                                                      |
| 质量门 19 报错「缺圣经卡」                                  | 角色没出 ten-view 图                                                                                                                                                                                                                                                                                                                    | 先跑 `character-refs gen <asset> ten-view`                                                                                                                                                                                                                                                                     |
| 漂移检测 fetch failed                                | 无 API key                                                                                                                                                                                                                                                                                                                          | 用 `--dry-run` 或配置 `config.local.json`                                                                                                                                                                                                                                                                        |
| 画布白屏                                             | GPU 与 WebView2 不兼容                                                                                                                                                                                                                                                                                                                 | 加 `--use-gl=swiftshader` 启动参数                                                                                                                                                                                                                                                                                |
| Seedance 提示词缺圣经卡                                 | `--char-refs` 路径不对或角色无十视图                                                                                                                                                                                                                                                                                                          | 检查路径和 `ten-view.v<N>.png` 是否存在                                                                                                                                                                                                                                                                               |
| `gen-studio` 报「缺少 API Key」                       | 当前 image_profile 无 key                                                                                                                                                                                                                                                                                                             | 检查 `config/models.json` 的 `defaults.image_profile` 对应 profile 是否配 key                                                                                                                                                                                                                                        |
| 火山 Ark 出图返回错误                                    | ARK_API_KEY 未设或模型 ID 拼错                                                                                                                                                                                                                                                                                                            | `ARK_API_KEY` 写环境变量，或用 `webapp/tools/model-config.py test image` 验证                                                                                                                                                                                                                                                       |
| ComfyUI 十视图参考图失效                                 | ComfyUI 不支持 ref 节点                                                                                                                                                                                                                                                                                                                 | 降级为纯文生图，expr2-6 一致性下降；建议改用 agnes/ark 出十视图                                                                                                                                                                                                                                                                    |
| 点「📄 报告」完全没反应                                    | ①桌面版 Electron 旧版 `setWindowOpenHandler` 把站内 `target=_blank` 一律 deny；②关掉桌面时 8765 服务被一起清掉，页面只是缓存                                                                                                                                                                                                                                     | 现版桌面会为站内报告开独立子窗口；服务掉线时任务列表顶部显示红字提示，重新双击 `start-desktop.bat` 或 `start-webapp.bat` 即可                                                                                                                                                                                                                          |
| 任务数比 `output/` 里的文件夹多 / 两条任务详情看着一模一样             | 六步向导单步重跑、重启续跑都会**沿用原 run 目录**，每次运行生成一条新任务记录；报告/合集是产出目录级共享文件，不同任务打开的是同一份                                                                                                                                                                                                                                                            | 现按「主任务 → 子任务」缩进分组：主任务显示「含 N 个子任务」并可折叠，子任务标 `↳ 分步任务`/`↳ 续跑任务` 与本次阶段；详情弹窗画出父子关系、可点 id 跳转，并说明报告共享。不需要的记录用卡片 🗑 单独删，删主任务时最早的子任务会自动升为主                                                                                                                                                                            |
| 详情弹窗不显示「打开报告」按钮 / 产出目录显示 `—`                     | `GET /api/job/<id>` 只返回 `output_rel`，前端读的是 `output`                                                                                                                                                                                                                                                                                | 接口已补 `output` 别名 + `report_ready`/`storyboard_report_ready`/`episodes_ready`，刷新页面即可                                                                                                                                                                                                                          |
| SQLite 里任务缺 `parent_id` 等层级字段 / 写库像没生效           | `jobdb.py` 的 `_SCHEMA` 曾在老库补列**之前**建 `idx_jobs_parent(parent_id)`，`executescript` 整段抛 `no such column`，`JobDB.ok=False` 后所有 upsert 被静默吞掉；`JobDB.delete_job()` 又对 jobs 表误用 `WHERE job_id=?`（主键实为 `id`）                                                                                                                              | 索引已移到补列之后逐个容错创建，删除改用 `id=?`；现已是 SQLite 单源，启动从 DB 加载，不再有「JSON 写了、DB 没写」的分叉。另修了 `FALLBACK_COOLDOWN_SEC` 被上一行注释吞掉导致看门狗 `NameError` 的隐患                                                                                                                                                                          |
| 🧩 运行环境里「✗ 输出目录可写」但提示让我挂载 `/app/output`          | 该项只是往 `output/` 写 `.write_probe` 临时文件再删掉来验证写权限；旧版把 Docker 的修复文案套在所有环境上，且异常原因被吞掉，Windows 裸机上看着像路径错了                                                                                                                                                                                                                                 | 与流水线无关，不会阻断已生成的产物；现在 `error` 会显示具体异常（如 `PermissionError: ...`），hint 按容器/裸机分别给。裸机常见原因是服务进程被沙箱限制写盘、目录只读/ACL、磁盘满或安全软件拦截；点「🔄 复检」或重启 8765 服务即可                                                                                                                                                                   |
| 美术报告「✗ 参考图无人：反向提示词禁人」「✗ 出图提示词全部英文」               | `novel-art` 的确定性门禁查 `image.negativePrompt` 是否含 `people/human/figure/character/crowd`（缺就 4 个场景全挂），以及 `image.prompt / negativePrompt / sheet / lighting.prompt / states.prompt / tags` 是否含中日韩字符。本次 `art.json` 的反向词只列了现代物件、S02/S03 的 prompt 混了中文；另外 `lighting` 被写成中文字符串数组（规范是 `{state, prompt}` 对象、prompt 必须英文），旧门禁只读 `l.prompt` 反而漏检 | 2026-11-06 先修了数据本身（反向词补禁人 + `Absolutely no people anywhere`、prompt 去中文、lighting 改对象数组、门禁加 `machineText()` 兜底）；**2026-11-08 起不再需要手工改数据**：`fix-gates <art.json> --cast cast.json` 确定性修补全部 10 道门并写回，流水线在 ④b 出图前 / ⑤ 剧本对账后各跑一次、复检不过就硬阻断。详见「③ novel-art」章节。历史 run 可直接对旧 `art.json` 跑一次 `fix-gates` 再重渲染报告；新任务自动生效 |
| 子任务点「🔄 重启」跑成了全流程                                | `_do_restart()` 只从脱敏后的 `config` 恢复参数，而 `stage_plan` 被 `_sanitize_cfg` 白名单剔除、只存在 job 顶层，门控因此全开                                                                                                                                                                                                                                      | 现从 `job.stage_plan` 单独恢复：分步子任务只重跑点名阶段，主任务/续跑才是全量断点续跑；REST 回 `scope`，前端确认框写明范围                                                                                                                                                                                                                                |

---

## 相关文件

- `INTEGRATION.md` — Phase 1-3 改动清单
- **`tests/`** — 全部测试的集中地（`tests/README.md`）：按流水线步骤分 `pipeline/ script/ stage/ image/ video/ finalize/ model/ webapp/ canvas/`，一键 `python tests/run_all.py`（也跑 skills 自带自测）；新增测试一律放这里，历史一次性脚本仍在 `output/_tests/`（不入库）
- `skills/*/SKILL.md` — 各技能详细步骤
- `examples/尘镜归墟/` — 仙侠短剧样板（已走完 outline→cast→board）
- `apps/canvas/README.md` — 画布详细文档
- `webapp/` — Web UI（浏览器界面，纯 stdlib，零依赖）
  - `server.py` — HTTP 服务器，端口 8765
  - `start-webapp.bat` / `start-webapp.sh` — 一键启动脚本
  - 访问 http://localhost:8765
  - **单项资产重出（报告页/详情弹窗画廊）**：任务详情底部有 关键帧/场景/道具/**角色** 画廊，每张图挂「↻ 重出」按钮，只重出这一项、不碰其他。`POST /api/regen-asset`（`output_dir`/`kind`/`id`，可选 `prompt`/`description`/`cascade`/`view`），返回后台任务 id 可查进度
    - **角色改描述（2026-11-18）**：角色「重出」会先弹一个可编辑文本框（预填当前英文描述，按【身份】【面容】【发型】【上身】【下身与鞋】【鞋履细节】等分行）。改完保存 → `description` 随重出提交，后端 `webapp/char_desc.py` 把它**同时写回** `resolvedDescription`（composite 路线读）与 `layers`/`outfits`（direct 路线读）对应字段，两条生成路线都吃到；取消则用原描述直接重出。只认【】后的英文（出图吃英文），中文 `.text` 不动；`hash` 会失效清空（无代码消费）
    - **修复（Failed to fetch）**：角色画廊加载曾因 `_h_get_job_characters` 漏解包 `ctx.m` 抛 NameError → `Failed to fetch`（`tests/webapp/selftest_gallery_handlers.py` AST 锁）
    - **修复（点了没反应）**：重出按钮原先取 jid 漏了 `charGallery`、又依赖打开旧任务详情时不会更新的 `currentJobId` → 请求根本没发。现按钮自带 `data-jid`，`regenAsset` 优先读它（`tests/webapp/selftest_gallery_regen.mjs` 25 项）
  - **单集重跑视频（后台任务，2026-11-06 修复，2026-12-06 扩展）**：任务详情（👁 详情）底部有各集「▶ 第N集」按钮，改完走位占位后只重切（⑦分镜）+ 重出该集关键帧（⑧）+ 重出该集视频（⑨）+ 重新合集（⑪），`POST /api/regen-episode`（入参 `output_dir`/`episode`/`parent_jid`；可选 `from_script=true` 先重生本集剧本⑤；`script_only=true` 只重生剧本、不依赖 board/staging），不碰其他集；重切依赖已配置的对话模型。`from_script` 默认 false，只改目标集、旧稿先备份，生成失败整份回滚。任务详情每集另有「✍ 第N集剧本」独立入口。
  - **只补缺失视频（2026-12-03 新增）**：视频生成到一半停掉/失败后，详情里点「➕ 只补缺失视频」，后端按 `board.json` 的全部段比对 `frames/<段id>.mp4`——**文件不存在或为 0 字节才算缺失**，已出片的段一律跳过不重烧时间；只跑缺失段（`generate_videos_for_board(only_segs=[...])`）+ 只重拼受影响集（保留其它集清单）+ 补报告。`POST /api/job/<jid>/regen-missing-videos`，返回 `submitted`/`skipped`/`affectedEps`；全部已出片时 submitted=0、提示无需补跑。前置门与「停止本阶段」一致：目录被别的任务占用返回 409
  - **视频画廊 · 单段重出（2026-12-03 新增）**：详情底部「🎞 视频画廊」列出每段（✓已出片/○未生成 + 大小），点文件名直接打开 mp4，点每段「↻ 重出」只重出这一段（`POST /api/job/<jid>/regen-video-seg` `{seg:"E01-03"}`），不碰其它段、不重切分镜；重出后只重拼该段所属集。数据源 `GET /api/job/<jid>/videos`（段 id 必须来自 board）
  - **画廊固定高度滚动（2026-12-03 新增）**：关键帧/场景/道具/角色/视频画廊的内容网格统一加 `.rp-gallery-scroll`（`max-height:360px; overflow-y:auto`），标题行固定不滚；段/图再多也只在盒子内滚动，不会把详情弹窗和页面撑变形
    - **修复①（无反馈 → 后台任务）**：点击不再卡死无反应——改为后台线程执行，HTTP 立即返回任务 id，切镜/出视频/合集步骤实时写入「任务列表 / 详情」可随时查看进度
    - **修复②（每段10秒=1切 → 段内多切）**：`每段时长（秒）` 现在只作「段长」（≤15s），单切（cut）锁定 2–5 秒自动切成多镜（此前误把段长当单切长，导致「每段10秒=1切」且质量门报「每个分镜 2–5 秒——E01-01#1 10 秒」）
    - **修复③（同框缺拆解说明 → 自动补）**：分镜生成 prompt 已要求模型输出 `note`，`_fix_cut` 回写、`_assemble_episode` 对 >3 人同框自动合成拆解说明，质量门「同框≤3人需带拆解说明」不再漏报
    - **修复④（台词装不进分镜 → 通用根治）**：旧 `_assign_seconds` 把带台词的 cut 硬压进 `hi=5` 秒，长台词（6–10 秒）必然装不下、质量门 dialogue-fit 100% 失败。现改为「装得下」语义——`d≤5` 守 2–5 秒、`d>5` 放宽到 `min(dialogue_ceiling=10, ceil(d+0.3))`；`novel-storyboard.mjs` 的 cut-length 门同步豁免长台词 cut（上限 10 秒）。纯画面 cut 仍守 2–5 秒。任意小说都不再需要手动调短台词或放宽阈值。
  - **手动摆位保护**：全量重跑时 ⑥ 站位若已含手动摆位则自动跳过重新生成，编辑不会被覆盖
    （需强制重建站位时在 `/api/run` 传 `force_restage`）
  - **报告自动挂图**：⑧ 一次渲染**四份报告**（report.html 分镜 / characters/characters-report.html
    角色卡 / art/art-report.html 美术 / staging/staging-report.html 站位），关键帧按 `E01-01/f1.png`
    或 `E01/s01/f01.png` 两种布局查找，场景图回落 `frames/scenes/<场景名>.png`，
    角色卡自动取 `cast/<角色>/default/ten-view.v<N>.png` **最新版本**（迭代修复产生的多版本图只显示
    版号最高的钦定版）；图存在才挂、缺图显示占位；⑨ 出图完成后自动补渲染全部报告，
    「未生成」占位换成真图

## 后端模块划分（2026-11-07 起，P4/P5/P6）

`webapp/server.py` 仍是唯一启动入口（`python webapp/server.py --port 8765`）与 HTTP 组装点，
业务实现已按领域与流水线步骤拆开，改某一步不必再动几千行的主文件：

| 模块                  | 约行数  | 职责                                                 | 依赖                                                        |
| ------------------- | ----:| -------------------------------------------------- | --------------------------------------------------------- |
| `app_state.py`      | 68   | 路径常量 / 共享锁 / 代理探测缓存 / `KeyPool`                    | 零上层依赖                                                     |
| `text_utils.py`     | 293  | docx 解析 / LLM 返回 JSON 修复 / 正文提取                    | 纯 stdlib                                                  |
| `creds.py`          | 270  | 主密钥 / 加解密 / profile 与密钥池                           | `app_state`                                               |
| `llm.py`            | 305  | spec 解析 / 故障转移链 / `_llm_chat`                      | `app_state` + `creds` + `text_utils`                      |
| `job_runtime.py`    | 272  | 取消信号 / 活跃子进程表 / `run_checked`                      | `app_state`                                               |
| `creative.py`       | 1984 | ①大纲 ②角色 intake ④美术 ⑤剧本                             | 上述 infra + `story_bible`                                  |
| `board.py`          | 1099 | ⑦分镜 ⑨关键帧 / 视频 ⑧报告                                  | 上述 infra + `story_bible` / `cast_anchor` / `grade_concat` |
| `pipeline.py`       | 392  | `PipelineContext` / `Step` 策略接口 / `Runner` 模板方法    | 上述 infra                                                  |
| `pipeline_steps.py` | 1002 | 16 个 Step（11 个 stage_plan 门控 + 5 个无条件）             | `pipeline` + 上述 infra                                     |
| `server.py`         | 3035 | HTTP 路由 / 看门狗 / Composition Root（`init_runtime()`） | 全部                                                        |

**流水线编排**：`run_pipeline()` 现在只有 8 行——构造上下文后交给 `Runner(PIPELINE).run(ctx)`。
`Runner` 只管遍历、`should_run()` 门控、跳过记录、早退与结果汇总；每个 Step 的 `run(ctx)`
是原 `run_pipeline` 对应源码区间**逐字搬运**的业务代码，首尾只加「从 ctx 解包 / 回写共享状态」两行，
因此可脱离 HTTP 与 Runner 单独调用、单测或替换。新增一步 = 写一个 `_step_*(ctx)` + 在 `PIPELINE` 注册一行。

**依赖严格单向**：下层不 import 上层，P3/P4/P5 的模块都不 import `server`。
因此 `import creative` / `import board` / `import pipeline_steps` 不会触发
`server.lock` / `JobDB` 初始化，可脱离 HTTP 独立单测。

`jobs` / `jobs_lock` 是唯一例外：`server.py` 在导入期构造 `JobStore` 后调用
`job_runtime.bind_jobs(jobs, jobs_lock)` 显式注入同一个对象引用，取消层与编排层不会分裂成两份状态。
**新增后台动作若需取消检查，仍走 `run_checked()` / `_check_cancelled()`，不要自己起 `subprocess.run`。**

### P6：Composition Root 与「import 零副作用」（2026-11-08）

`server.py` 顶层现在只留纯内存占位：`jobs_lock`、`JOBDB=None`、`_SERVER_SINGLETON=None`、
`_RUNTIME_READY=False`，以及一个尚未绑定数据库的 `JobStore` 空壳。
**`import server` 不会**创建 `.jobs/`、不抢 `server.lock`、不建 `jobs.db`、不跑迁移、不起看门狗线程；
领域函数与 HTTP handler 因此可以直接 import 单测。

所有带 I/O / 锁副作用的组装集中在 `init_runtime(jobs_dir=None)`，由 `main()` 显式调用，
顺序固定为 `mkdir → try_singleton_lock → JobDB → 迁移/对账 → jobs.bind_db(JOBDB)`：
取锁失败立即返回 `False` 并退出，**连库都不打开**（旧版取锁失败仍会建库、跑迁移）。
`main()` 之后才依次 `_load_jobs()` → `_start_watchdog()` → `ThreadingHTTPServer(...).serve_forever()`。

单测可显式传目录隔离运行状态：

```python
import server
assert server.init_runtime(jobs_dir=<临时目录>) is True
# 之后才调用 _load_jobs() / HTTP handler
```

`JobStore` 对象身份在 import 时就固定并已注入 `job_runtime`；`bind_db()` 只换数据库、不换对象。
`init_runtime()` 同时把 `JOBS_DIR` 显式注入 `app_state`（路径常量单一归属）与 `board`
（它按值绑定过该常量），避免两处读到不同目录。

**顺手修掉的 P5 遗留隐患**：`pipeline.py` 原先用 `from job_runtime import jobs, jobs_lock`
按值绑定，而 `bind_jobs()` 只改 `job_runtime` 模块属性，不会更新已绑定的名字 ——
`ctx.is_cancelled()` 会永远读到默认空 `dict` 和另一把锁，取消信号失效。
现改为 `import job_runtime as _jr` 后动态读 `_jr.jobs` / `_jr.jobs_lock`。

**CLI 脚本受益**：`scripts/recut_storyboard.py` 这类只取纯函数的脚本 `import server` 时，
不会再抢占主服务的 `server.lock`、也不会打开 `jobs.db`。

> `server.py` 里仍偏大的是 `Handler`（约 1600 行）与任务存储 / 看门狗；
> 方案里建议的 `app/` 子包与 `handlers_*.py` 物理拆分**未实施**（保持平铺模块 + 零框架），留待后续。
> P4/P5/P6 未改任何对外契约：`stage_plan` / `resume` / `mode` / `.gates.jsonl` 与所有 HTTP 接口行为一致。

## Web 控制台功能（http://localhost:8765）

以上「相关文件」列的是 webapp 的基础能力；下面是近期加的控制台功能速览，全部向后兼容。

### 画廊与缩略图体系

- 任务详情底部画廊：**🖼 关键帧** / **🎞 视频** / **🏞 场景** / **🎬 道具** / **👤 角色**，一次只展开一个；关键帧/场景/道具可一键「生成缩略图」（视频画廊按段列出，无需缩略图）。
- 缩略图协议：每张 png 旁伴随 `<name>_thumb.webp`（400px webp q82）；页面 `src` 用缩略图、`data-full` 存原图，点击灯箱看 1080p 原图——报告页不再被几十张全尺寸图拖卡。
- `⑧关键帧` 步骤内置 `make-thumbs`：流水线跑完缩略图自动就位，无需手动回填。
- 所有画廊内容网格带 `.rp-gallery-scroll`（固定高度 360px + 内部滚动），标题行固定；100+ 张图/段也不会把弹窗撑变形。

### ⏹ 停止本任务 / 🛡️ 兜底守护 / ✂ 重试失败镜头（任务详情）

- **⏹ 停止本任务（详情弹窗，2026-12-03）**：正在跑的任务不必关弹窗回列表找按钮，详情里步骤列表下方直接有「⏹ 停止本任务」，与列表卡片共用同一个 `DELETE /api/job/<jid>` 停止语义。停止前先 `GET` 查状态：任务恰好跑完时只提示「任务已结束，无需停止」，**不会把已完成记录删掉**（DELETE 对已结束任务是删除记录）。停止后按钮就地消失、重启入口就地出现，无需重开弹窗；后端仍有步骤在跑的假停止（status=cancelled + running 步骤）显示「⏹ 强制停止」。自测 `node tests/webapp/selftest_detail_stop.mjs`（54 项）。
- **兜底守护**（任务级开关）：任务列表和详情里点「🛡️ 兜底」开启后，任务**失败/被取消时自动重启续跑**（只对该任务生效，从断点接着来，不重头跑）。
- **批量勾选（☑ 全选 / 🗑 删除选中）**：只勾选非运行中任务（运行中请用「⏹ 停止」）；列表每 2s 轮询一次，勾选状态与滚动位置都会跨重绘保留，中途新完成的任务**不会**被自动勾上（避免误删），需要再点一次全选。
- **固定操作行 + 列表独立滚动**：顶部「📋 全部任务 / 🚀 新建任务 / ☑ 全选 / 🗑 删除选中 / 🧹 清空 / 🔄 刷新」这一行常驻不动，只有下方任务卡片区滚动。实现是 `switchPage('jobs')` 给 `.content` 加 `.jobs-mode`（flex 列 + 禁止整页滚动），`#jobsList` 独占剩余高度并 `overflow-y:auto`；滚到任意位置都能直接点全选/删除/清空，不用滚回顶部。
- **重试失败镜头**：`⑧关键帧` 生成时每镜头的成败都记进任务库（`agnes_keyframes.py --jobdb`，含错误与重试次数）；任务结束后点「✂ 重试失败镜头」只重跑 tasks 表里 failed 的镜头，按集分组、每集一次调用（`--cut` 多值），不浪费已成功的帧。
- 出图引擎自动降级：`agnes_keyframes.py --fallback-profiles`（默认 `agnes`，带多 key 池自动轮询）——主 profile 失败时自动切备用，无需人工干预。

### 💰 用量记账（usage，任务详情，2026-11-26）

- 每个 run 的 token / 调用次数可见：**任务详情顶部「💰 本次用量」面板**，总量（调用次数、总 token、输入/输出拆分）+ 按类型（文本/LLM、图片、视频）+ 按模型聚合。老任务、上游未返回 usage、仍在运行时整块不渲染（零视觉噪音）。
- 落盘：`<run>/.usage.jsonl`（append-only 每行一条 JSON，多进程/多线程并发只追加不覆盖），任务进入终态（done/error/cancelled）时汇总写进 `jobs.usage_json` 随任务入库，详情接口原样透传 `job.usage`。
- 覆盖两条链：④b/③/⑧/⑨ 图片视频走 `provider_gen._http()` 唯一出口（按 url 分 kind），①②④⑦ 的 LLM 走 `llm._llm_chat()`（kind=llm）。多任务并发时 LLM 侧 run 目录取线程本地上下文（不写进程级 env，避免串 run），子进程侧用 env `SHUOHAO_USAGE_STATE`。
- 零副作用：上游响应缺 usage 就不记（不臆造数字）；账本读写/路径异常一律静默吞，绝不影响出图或 LLM；未注入账本路径时 CLI 直跑行为逐字不变。
- 抽取兼容 OpenAI `usage.prompt_tokens/completion_tokens/total_tokens`、agnes `input_tokens/output_tokens`、顶层 `total_tokens` 与 `meta.usage`；total 缺失时由输入+输出求和补齐；布尔/负数/垃圾串一律不认。
- 自测：`python tests/model/selftest_usage.py`（43 项，含并发不丢行、老库补列、两链接线 AST 锁）。手动查账本：`python scripts/usage_ledger.py --state <run>/.usage.jsonl --json`。

### 模型能力一览（配置页）

「📋 模型能力一览」卡片列出全部 profile 的能力与密钥状态；「⚡ 全部探测」只测网关连通（GET api_base、3 秒超时、不发生成请求），★ 标当前默认。数据源 `POST /api/models/probe`。

### 📝 Skill 编辑（导航独立页）

- 在线编辑各技能的 `SKILL.md`（提示词源头），**保存即生效**（下次运行直接用新提示词，无需重启服务）。
- 保存前自动快照（保留 20 份，存 `.snapshots/`）；恢复快照前还会再备份 `*-pre-restore.md`——改坏了随时回滚。
- 编辑器不经过 i18n 翻译（保持原文）；skill 名有路径穿越防护。

### 六步向导（任务详情 → 🧭 六步向导）

| 步骤     | 内部阶段                     | 依赖                  |
| ------ | ------------------------ | ------------------- |
| ① 项目   | `project`（①大纲/大纲锚/⓪自检）   | 无                   |
| ⑤ 剧本   | `script`                 | 需要 ① 的 outline.json |
| ②③④ 素材 | `assets`（②角色 ③圣经卡 ④美术）   | 需要 ⑤ 剧本/角色产物        |
| ⑥⑦ 分镜  | `storyboard`             | 需要素材与场景图            |
| ⑧⑨ 生成  | `generate`（⑧关键帧 ⑨视频）     | 需要 board.json 与圣经卡  |
| ⑩⑪ 拼接  | `assembly`（⑩QC ⑪合集 + 报告） | 需要关键帧/视频与 manifest  |

- **点 ▶ 只跑该一步，不连带后续**：`POST /api/run {output_dir, stage_plan:["<step>"]}`，未列出的阶段在步骤列表里记为 `(阶段跳过)`；⑧报告 每次都会刷新。
- **每次阶段运行都是挂在主任务下的一个新子任务**（产物落同一 run 目录，旧任务保持不变）。因此「任务列表里 2 条记录、`output/` 里只有 1 个文件夹」是正常现象：全流程主任务 + 在该目录上做单步重跑/续跑的子任务共用一份产物。列表按「主任务 → 子任务」缩进分组并显示可折叠的子任务数；不需要的旧记录可单独 🗑 删除，删除不会动产物目录，删主任务时最早的子任务会自动升为主。
- **实时进度就在弹窗里**：点 ▶ 后弹窗底部出现「阶段任务 + 状态行 + 逐步骤列表（✓/⟳/⊘/✗）+ 完成后的错误/告警摘要」，每 2s 刷新；按钮右上角的完成度点会合并同一 run 目录下所有任务的步骤（● 完成 ◉ 运行中 ✕ 失败 ◐ 跳过 ○ 未跑）。
- 依赖缺失时该步会报错（不会自动帮你补跑前置），按左→右顺序补跑即可。
- **⏹ 中途可停**（2026-11-05 新增）：阶段运行中，进度面板底部有「⏹ 停止本阶段」——立即终止正在执行的子进程（出图/视频等分钟级步骤不必干等），进程内的 LLM 填充循环（②角色档案/④美术设定/⑤剧本逐集生成）也会在「下一次调用前」响应取消；已完成的产物保留，结束后面板出现「🔄 重启续跑」。主流程「🚀 开始制作」同样在「📊 运行进度」卡片右上角有「⏹ 停止任务」按钮，状态翻成「已取消」后自动收尾。

### 两种运行模式：一键成片（auto）与 步进手动（step）（2026-11-07）

新建任务面板顶部有两个互斥单选：**一键成片** 与 **步进手动**。两种模式共用同一套流水线（`run_pipeline`），区别只在"推进节奏"由谁掌控。

- **模式 A · 一键成片（auto，默认）**：选好素材后点「🚀 开始制作」，后端一次性把 ①大纲 → ②角色 → ③圣经卡 → ④美术 → ⑤剧本 → ⑥⑦分镜 → ⑧⑨生成 → ⑩⑪拼接/QC → ⑫成片 全跑到底，中途不暂停，结束时直接给成品短片（含配音+字幕）。③圣经卡只依赖 ②角色的 cast.json（+①b 世界观锚），故排在 ④美术之前，早跑早暴露出图失败。适合"喂素材→要成片"的直出场景。
- **模式 B · 步进手动（step）**：点「🚀 开始制作」后，后端**只先建目录 + 跑 ①大纲**，然后暂停，进度面板切成细粒度 12 节点步进器（project → characters → art → assets_chars → script → storyboard_pre → storyboard → keyframes → videos → qc → concat → finalize）。每一步完成后：
  - 面板展示该步的**成果链接**（大纲/角色卡/美术设定/分镜板/关键帧报告/合集视频/成片播放页等），可立即点开检查；
  - 底部三个动作：**✅ 确认，继续下一步 ▶**（只跑下一个节点）、**✏️ 重跑本步**（重做当前节点，沿用其余产物）、**⏩ 从此步起转全自动**（把剩余节点一次性跑完，等价于从 B 切回 A）。
  - 每一步都是挂在主任务下的独立子任务（同 `output/` 目录、`run_kind=stage`），断点续跑与父子层级照常生效；`mode` 字段随任务落库（`jobs` 表新列），刷新页面/轮询后仍能正确渲染步进器。

> 两种模式的核心差异：auto 由后端一口气推完、用户只在最后看片；step 由用户每步"确认/改/重跑"后再推进。step 不会取代 auto——「⏩ 转全自动」可在任意节点一键回到 auto 的体验。

#### 步进模式的进度显示（2026-11-08 修）

- **「新建任务」页的「📊 运行进度」卡片就是步进主视图**：`progressLog` 逐条刷本次实际跑过的步骤、`stepIndicator` 刷 ①~⑫ 阶段状态、下方 12 个节点圆点按同一 run 目录所有任务合并完成度刷新；右上「⏹ 停止任务」同样可用。本步结束后卡片里直接出现「✅ 确认，继续下一步 ▶ / ✏️ 重跑本步 / ⏩ 从此步起转全自动 / 👁 本步任务详情」和该步成果链接，不必切到任务列表。
  - 旧版把实时进度只交给详情弹窗里的 `_wizWatch()`，而那套 DOM 只在「任务详情」弹窗中生成 → 新建任务页永远停在一句静态提示，既看不到步骤，也没有下一步入口。
- **详情里的「步骤」只列本次实际走到（含）之前的记录**：`mode=step` 时后端 `Runner` 不再为「本次点名阶段之后、用户还没走到」的门控阶段预先写 `(阶段跳过)`，所以一次 `stage_plan:["project"]` 的运行只会有 ①切分章节 / ①大纲 / ①设定锚 / ⓪编排自检 / ⑧报告 这类真实执行过的记录，而不是把 16 个 Step 全铺满。后续节点要等点「继续下一步」才逐条出现，节点圆点也保持「○ 未跑」而不是「◐ 已跳过」。
  - 六步向导（`mode=auto`）保持原语义：未点名的阶段仍全部记为 `(阶段跳过)`。
  - ⑧报告 是无条件步骤（每次运行都刷新报告便于审阅），所以即使点名的是 ①大纲，它也会出现在本次记录里。
- **网关监控**：步进模式跑完一步就暂停，网关「正在处理的任务」变空、不再产生新调用是预期行为；点「继续下一步」才会发起下一批模型调用。
- 后续每个阶段子任务都会带 `mode: "step"` 落库（旧版只有首个任务带），刷新页面后仍能正确显示步进操作入口；重启续跑也从 `job.mode` 继承该语义。
- **改了表单参数要能生效（2026-11-08 修）**：旧版「✏️ 重跑本步」的 `/api/run` 只发 `output_dir / stage_plan / mode`，表单里改的单集时长、集数根本没提交；后端 `cfg = load_config()` 退回 `config.json`，而 ①大纲「沿用」分支又只读取 `params.episodes`、从不回写 `secondsPerEpisode`，所以把 90 改成 120 后看起来毫无变化。现在：
  - `core.js::collectRunParams()` 是表单参数的唯一收集点，`submitJob` / `submitStepJob` / `runWizardStage` 三处共用，改了表单就一定带得过去；
  - ①大纲沿用分支按当前任务 `_episode_seconds(cfg, outline)` 回写 `params.secondsPerEpisode` / `minutesPerEpisode`，步骤名显示「①大纲(沿用·单集时长 90→120s 已同步)」，下游剧本 / 分镜按新秒数重算；
  - 进度卡比对 `job.config` 与当前表单，不一致时列出差异（非 `project` 节点只提示按新参数重跑本阶段，不会指向不存在的按钮）；
  - `project` 节点额外提供「🔄 按新参数重生成大纲」：从 `input.txt` 恢复原文、备份旧 `outline.json`、重新调用对话模型改写剧情（后续步骤需重跑）；失败则恢复原稿、只记 `warn` 不判死。`regen_outline` 只在 `stage_plan` 含 `project` 时生效，并用运行期 cfg 副本注入，不落 `job.config`。

**⑫ 成片（finalize，两种模式共用）**：⑪ 合集做 ffmpeg 拼接（**保留⑨分段的音轨**：⑨ 提示词里带 `台词：「…」`，agnes 直出的 mp4 自带 AAC 人声与环境音，旧版 `concat a=0` 会把对白整条丢掉；任一段缺音轨时回落无声并告警），⑫ 在其后补"字幕 + 音轨"产出真正可发布的成片（`<run>/final/E0x_final.mp4` + 播放页 `final/episodes.html`）。**音轨来源由 `--audio-source` / 任务 cfg `final_audio_source` 决定**（2026-12-14）：

- `auto`（默认）：合集带 ⑨ 模型原声就**沿用原声**（只过一条 `loudnorm=I=-14` 响度链，不跑 TTS）；合集没有音轨（老产物、混合缺轨）才退回 TTS。默认这样是为了避免同一句台词被模型念一遍、TTS 再念一遍，且 TTS 与模型口型时间轴对不上。
- `model`：强制用合集原声（无音轨时仍退回 TTS，避免产出哑片）。此模式不跑 MuseTalk 口型（口型已由模型出片决定）。
- `tts`：旧行为，用 TTS 音轨整条替换合集音轨（字幕结束时间按 TTS 实际时长回填）。
- `none`：只烧字幕、无声（等价旧 `--no-audio` / `skip_finalize_audio`）。

**口型（MuseTalk）默认不跑**（2026-12-17）：`--lipsync` / 任务 cfg `final_lipsync` 三档 `auto`（默认）/ `none` / `musetalk`。判定在 `resolve_lipsync`：只要音轨来源是 `model`（沿用 ⑨ 模型原声），一律不跑——模型出片时嘴形已经按台词画过一遍，再套 MuseTalk 是负收益；只有「合集没原声、被迫用 TTS 重配」这种口型必然对不上的情况，`auto` 才跑。每集日志会写清是「沿用原声，未跑 TTS 与口型」还是「跳过 MuseTalk：原因」，⑫ 步骤行也会带一句音轨说明。

字幕时间轴与音轨来源无关：按分镜 `board.json` 的台词标签顺序 + `frames/E0x-0N.mp4` 实际分段时长排布，再按成片总时长缩放；不是逐帧 forced alignment，所以沿用模型原声时字幕与语音起点可能有零点几秒偏差。TTS 引擎可插拔、可配置：

- `edge-tts`（免费免密钥）、`gateway`（本机 8796 TTS 网关）、`kokoro`（本机 8880，按角色选音色）、`none`（仅烧录字幕、不出声）。Agnes 云端 TTS 不存在（实测 `https://apihub.agnes-ai.com/v1/audio/speech` GET → 404 `Invalid URL`），旧 `--tts agnes` 现会明确告警并整集跳过配音，不再对每行对白发注定失败的请求。
- **角色音色（2026-12-09）**：⑫ 读 `characters/cast.json`，按 `speaker` 给每个角色分配音色（C01 陆沉 `zh-CN-YunxiNeural`、C02 苏晓 `zh-CN-XiaoxiaoNeural` …；未知角色按性别轮流取池），不再让整集所有台词由同一个音色念完。⑫ 默认优先 `edge-tts`（清晰度明显好于 Kokoro 中文小模型）；未安装 edge-tts 时，配置页选 `tts-gateway` 且本机 `localhost:8880` Kokoro 在跑，会自动切到 `kokoro`。启动时会用 `edge_tts.list_voices()` 核对线上 zh-CN 音色，角色表里已下线/不可用的音色（如 `zh-CN-XiaochenNeural`）会按性别回落默认音色；同音色复用的角色再叠加轻微 `pitch` 偏移（如老吴 -18Hz、周成 +18Hz），避免两个角色听起来完全一样；按角色基础语速和句尾语气做单句 rate/pitch 微调（问句略快上扬、省略号放慢下压），减少匀速播音腔；单行偶发 1007/限流会退避重试，并在整集合成后再补配一次失败行。因为 8796 网关首选 `bosonai` 且 `omit_voice=true`，会忽略传入的 voice。要强制走网关，可显式在任务 `config.json` 写 `tts_engine: "gateway"` 并停掉 8880（或在网关侧改引擎链）。
- **配置页「模型选择 → TTS 配音模型」**：写的是 `config/models.json` 的 `defaults.tts_profile`。可选 `tts-edge`（本地 edge-tts，免费免 Key）/ `tts-gateway`（8796 网关）。⑫ 自动把选中 profile 的 `tts.engine` / `voice` / `model_id` 与 profile 的 `api_base` 映射成 `--tts` / `--voice` / `--tts-model` / `--gateway-base`；`--tts-model` 会进 TTS 请求体的 `model` 字段（缺省仍是 `tts-1`）。**`model_id` 不是引擎选择器**：8796 网关 `synthesize()` 按固定引擎链（`bosonai → edge-tts → kokoro`）取首个成功者，`model` 不参与选择；bosonai 的 `model_override=higgs-tts-v3` 会覆盖传入的 model、`omit_voice=true` 会忽略 voice，edge-tts 引擎则忽略 model、用 voice 定音色。
- **优先级与已知错配**：任务 `config.json` 显式写的 `tts_engine` / `tts_voice` / `tts_key` > 配置中心 `tts_profile` > 代码默认 `edge-tts`；但 `--tts-model` 只从配置中心取，若任务级覆盖了 `tts_engine`，会出现「A 引擎 + B 模型 ID」的组合（本地 edge-tts 下 model 无效、网关下也只是占位）。旧版只认 `config.json` 的做法保留为兼容路径。另：网关远端引擎偶发慢响应（实测一次 60s 超时、重试 2.4s 成功），`_tts_http` 单行 `timeout=60` 且失败只跳该行，可能出现个别对白缺声。
- 其余配置项：`skip_finalize_audio`（只出字幕版）、`final_audio_source`（`auto`/`model`/`tts`/`none`，见上文音轨来源）。
- **字幕与时间轴（2026-12-09）**：字幕按分镜 `board.json` 每个 segment 的 `<d>…</d>` 台词标签顺序定位，段内多条台词均分段时长；标签数与剧本 cue 数不一致时才退回全集均分。时间轴优先按 `frames/E0x-01.mp4…` 的**实际分段时长**排，而不是 board 里的理论 `cuts[].seconds`——实际视频段常多 0.3~0.5 秒，用理论值会让中后段台词整体漂移。字幕只写台词，不再把 `【C01】` 这类内部角色 ID 当前缀。单条配音比镜头段长时先做 ≤1.4x 轻度加速塞进本段，仍超长才裁尾，避免串到下一场。注意这不是逐帧口型同步（那需要重生成视频或 forced alignment），但不会再出现“人物还没开口，声音已经念到下一场”。
- **成片清单与报告（2026-12-09）**：⑫ 产出 `final/episodes.json`（每集时长、是否有音轨、文件大小），`final/episodes.html` 是可播放的成片页；⑫ 结束后会补渲染一次根 `report.html`，主报告新增「成片」面板（读 `final/episodes.json`），与「合集视频」面板区分开。前端 ⑫ 节点同时给「成片报告」和「成片播放」两个入口。单集重出可用 `python scripts/finalize.py ... --ep E10`，只重跑指定集，其余成片保留。
- **状态与音轨校验（2026-12-09）**：⑫ 启动时立即把 `running` 写回任务库，不再等 10 集 ffmpeg 全部结束后才出现记录；结束后用 `ffprobe` 按 `E0x_final.mp4` 逐集检查音轨。全部有音轨才记 `ok`；无音轨或部分缺音轨记 `warn`，并明确写“字幕版/未检测到音轨”，不再把静音成片误报成“带字幕/配音”。`skip_finalize_audio` 显式跳过配音时仍记 `ok`。

### 主任务 / 子任务层级 与 任务存储（2026-11-06）

**为什么「任务数 > 文件夹数」**：完整流水线新建一个 `output/run-<ts>/`；六步向导单步重跑、失败后重启续跑都**沿用**这个目录，只是各自新建一条任务记录。旧版把记录平级铺开，看起来像重复任务，详情里的产出目录和报告还完全一样。

**数据模型**（`jobs.db` → `jobs` 表，唯一持久源）：

| 字段           | 含义                                                  |
| ------------ | --------------------------------------------------- |
| `parent_id`  | 主任务 id；空串表示自己是主任务                                   |
| `run_kind`   | `main` 全流程主任务 / `stage` 六步向导分步 / `restart` 续跑重跑     |
| `stage_plan` | 分步任务本次只跑的阶段（如 `["generate"]`）                       |
| `mode`       | `auto` 一键成片 / `step` 步进手动；步进模式每跑完一步暂停、展示成果、用户确认后再继续 |

- 新建任务时 `_resolve_parent()` 按产出目录找主记录，找不到就自己当主任务；启动服务时 `_backfill_job_tree()` 按目录归组、幂等回填历史任务（老记录的 `stage_plan` 被脱敏白名单过滤掉了，用步骤里的 `(阶段跳过)` 反推是否为分步任务）。

- 列表按主任务分组、子任务缩进，主任务上有「▾ 收起 / ▸ 展开 N 个子任务」；折叠只切 `display`，子任务 DOM 仍在，勾选状态不会被折叠清掉，但隐藏项**不参与全选 / 删除选中**（避免误删看不见的子任务，取消全选会把它们一并清空）；父记录已删的孤儿仍按顶层显示。

- **概览「📋 最近任务」与列表共用同一套渲染**（`buildJobGroups()` + `renderJobGroupedHtml()` + `jobCardHtml()`）：同样的主/子徽标、缩进、折叠、产出目录、最新步骤，以及报告 / 合集 / 兜底 / 重启 / 停止 / 详情 / 删除按钮；差别只是概览不显示批量勾选框，且只显示「最近 5 组」（按组内最近活动排序，老主任务今天单步重跑也会带着子任务一起出现），顶部有「查看全部任务」入口。折叠状态两处共享；异常链（父记录本身又是子任务）会沿 `parent_id` 回溯到根主任务挂靠，不会被拆成独立顶层。概览 5s 轮询、列表 2s 轮询且切页互斥，增删改后 `refreshJobs()` 会强制同步两处。
  
  |     |     |
  | --- | --- |

- **重启范围（2026-11-06 修）**：点「🔄 重启」是**原地重启这一条任务记录**（`steps` 清空重写、`started_at` 重置，不新建子任务、不改父子关系），复用它的 `output_dir` + `config`。主任务 / 续跑任务 → 全流水线 ①~⑪ 从断点续跑；六步向导分步子任务 → 只重跑它 `stage_plan` 点名的阶段（其余记为 `(阶段跳过)`）。旧版 `_do_restart()` 只从脱敏后的 `config` 恢复参数，而 `stage_plan` 被 `_PIPELINE_CFG_KEYS` 白名单剔除、只存在 job 顶层，导致子任务重启时门控全开、跑成全量（和主任务没区别）；现从 `job.stage_plan` 单独恢复，REST 返回 `scope=stage|full`，前端确认框与 toast 按范围显示。

- **详情范围**：`GET /api/job/<id>` 的「步骤」是**这一条任务本次执行**的步骤，`config / errors / warnings / result` 也都是它自己的；`parent` 是直接父，`children` 是递归收集的整棵子树（带 `depth` / `parent_id`，BFS、防环、深度上限 8），详情弹窗按层级缩进列出，多个子任务或子任务下又挂子任务都能看见；`sibling_count` 说明同层兄弟数。报告 / 合集是产出目录级共享文件，六步向导圆点是同目录所有任务合并后的完成度——这就是不同任务详情看着一样、但步骤数不同的原因。

- 详情弹窗显示主/子徽标、父任务或子任务列表（点 id 可跳转），并写明「报告/合集是产出目录级共享文件」——这就是两条任务详情看着一样的原因。

- 删除主任务时 `_reparent_children()` 把最早的子任务升为主、其余改挂到它下面；批量删除会排除本次一并删掉的 id，不产生幽灵主任务。

**任务存储（2026-11-07 起：SQLite 主 + JSON 镜像双保险）**

| 层                                 | 角色                                                                                                                                          |
| --------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `webapp/.jobs/jobs.db` → `jobs` 表 | **主权威**：状态、配置、步骤、错误、主子层级、`archived` 全在这里；`projects`/`episodes`/`characters`/`shots`/`assets`/`tasks` 供 `/api/tasks` 与失败镜头记账，`meta` 存一次性迁移标记 |
| `server.jobs`（`JobStore`）         | 运行态缓存：`MutableMapping` 代理，赋值/删除立即落库；`_thread`/`_cancel`/`_proc` 这类不可序列化字段只留在内存，不入库                                                          |
| `webapp/.jobs/<jid>.json`         | **双保险镜像**：每次落库与 `jobs.db` 同步写入（原子写：临时文件 + `os.replace`），SQLite 静默失败或彻底损坏时作为唯一可恢复数据源，启动时双向对账                                                 |

- `_save_job()` 与 `JobStore.__setitem__` 改为 **SQLite + JSON 镜像双写**，任一成功即不丢；SQLite 写失败时打印告警并回退 JSON 镜像，**不再静默 `except pass` 吞掉写库异常**（这正是「JobStore 写库失败静默丢状态」的旧坑）。
- `_load_jobs()` 启动双保险：SQLite 可用 → `jobs.reload()` 加载后调 `_sync_job_mirrors()` **双向对账**（JSON 比 SQLite 新的记录——曾静默丢写的——补回 SQLite；SQLite 新的则修齐 JSON）；**SQLite 不可用**（`JOBDB.ok=False`，如 schema 初始化失败）→ `_load_from_json_mirrors()` 从 JSON 镜像全量恢复内存，**绝不空库启动**。
- `config` 里的 `api_key`/`api_keys` 入库前由 `_persist_safe()` 按流水线参数白名单脱敏；`JobDB` 全部读写加 `RLock` 串行化（HTTP/worker/看门狗共用一个连接）。
- 删除任务：SQLite 删行 + 删对应 `<jid>.json` 镜像，两份同步清理，避免分叉。
- **一次性收敛**（2026-11-06）：旧架构「JSON 权威 + DB 并行镜像」已漂移（DB 28 条 vs JSON 2 条），切换时把所有 DB 记录标 `archived=1`、再用 JSON 里 2 条覆盖出 active；`meta.json_consolidated=1` 保证只跑一次，26 条历史镜像一条没删（`GET /api/jobs/archived` 可查）。改动前快照在 `webapp/.jobs/jobs.db.bak-pre-sqlite-only`。
- 想换机器/备份：优先拷 `jobs.db`（含 WAL 需先 checkpoint 或 `sqlite3.Connection.backup()`）；`.jobs/<jid>.json` 镜像作兜底恢复。

### 界面中英切换（i18n）

- 顶部右上角 `🌐 English / 🌐 中文` 按钮切换，选择存 `localStorage.uiLang`（默认中文，向后兼容）。
- 实现：`webapp/static/i18n.js` 在 DOM 层做中→英替换（精确词典 + 动态串正则 + MutationObserver 补译），**不改页面里成百上千处中文调用点**；`TEXTAREA/PRE/CODE` 与 `[data-no-i18n]` 不翻译（SKILL.md 编辑器、脚本预览保持原文）。
- 新增中文文案若想被翻译：在 `i18n.js` 的 `EN` 里加 `'中文原文': 'English'`，或加前缀/正则规则。

### 桌面版（可选）

```bash
webapp\start-desktop.bat      # 首次会自动 npm install electron（npmmirror 镜像）
```

- 8765 已有服务 → **复用**（但若不是本桌面拉起的进程，关窗时也会一并清理，避免旧 server 残留导致下次又复用旧代码）；没有 → 自动用 `python server.py --port 8765` 拉起，退出时连带清理。
- **报告/分镜报告/合集链接开独立报告窗口**（2026-11-06 修复）：Electron 的 `setWindowOpenHandler` 对 `target="_blank"` 返回 `deny` 就是「什么都不发生」，旧版只把外链交给系统浏览器、站内链接全 deny，于是点「📄 报告」没有任何反应。现 `routeWindowOpen()` 把 `http://localhost:8765/...` 交给 `openAuxWindow()` 开子窗口（子窗口自身的外链仍走系统浏览器），关主窗口时一并关闭所有报告窗口；日志新增 `[AUX]` 频道。
- 关掉桌面时 8765 也会被清理，若浏览器里还开着旧页面，列表是缓存、报告链接必然打不开。现任务列表顶部会在连续 2 次轮询失败后显示红字提示，说明需要重新启动服务。
- 解释器锁定：`startServer()` 优先用已验证的 `<本地 Python 3.13 解释器（路径因机而异，运行时从环境变量/本地配置读取）>`，PATH 上的 Python 3.14 仅作兜底（避免 3.14 起不来导致 40s 超时）。
- 控制台日志带**实例标识 + 角色频道**：每行形如 `[shuohao-electron shuohao-studio-next@5664#a1b2c3] [MAIN] …` / `[SERVER pid=12345] …`；`[MAIN]`=主进程、`[SERVER]`=python 服务、`[REUSE]`=复用外部服务、`[RENDERER]`=网页窗口。多桌面/多 electron 同时跑时靠 PID+SID 区分谁是谁。完整日志落 `<repo-root>/../.electron-logs\run-<ts>.log`（不占 C 盘）。
- 缓存/用户数据全部落 `<repo-root>/../`（不写 C 盘）；`ELECTRON_RUN_AS_NODE` 会被启动器清除。
- **启动器行为（2026-11-05 修正）**：双击 `start-desktop.bat` 后，bat 通过 `webapp/launch-desktop.vbs`（`WScript.Shell.Run(..., 1, False)` —— **正常显示窗口** + 异步不等待）**独立**拉起 electron。bat 的 cmd 控制台**会立即自动消失**（bat 末尾直接 `exit`，与窗口样式无关），之后没有任何 cmd 窗口残留；electron 的父进程由系统接管（不是 cmd），因此**关闭任何 cmd/控制台窗口都绝不会影响已弹出的桌面**。应用层日志统一写 `<repo-root>/../.electron-logs\run-<ts>.log`（已带 UTF-8 BOM，记事本/VS Code 打开中文正常），不再依赖 cmd 控制台输出。
  - ⚠️ **坑（2026-11-05 二次修复）**：VBS 的 `Run` 窗口样式**绝不能用 `0`（SW_HIDE）**——那会把 electron 主窗口也一起隐藏，表现为「cmd 闪退、桌面却不弹」（进程活着、日志也说已显示，但窗口被隐藏）。必须用 `1`（SW_NORMAL）。electron 是 GUI 程序，要给它可见窗口样式。

> **2026-11-05 修复速览**（详见 [INTEGRATION.md Phase 6](INTEGRATION.md)）：
> 
> - **⑤剧本校验现在跑全量质量门 + 通用化自愈（2026-11-06 续修 4）**：此前 webapp 调 `novel-script validate` 漏传 `--outline`/`--art`，只查了时长，把"角色引用对账 / 爽点逐集认领 / 场景·光照·道具对账"整块静默跳过（顶栏显示 △ 警告"没给 --outline"）。现已补传，这些检查如实执行，且**在 ④ 校验前由流水线确定性自愈**——`_fix_script_gates()` 在生成剧本后自动：① 把 outline 要求的爽点 `type` 并入 `ep.beatsClaimed`（爽点逐集认领）；② 清理 scene.characters 里未在 outline 登记的角色、未登记说话人改标 `VO`（角色引用对账）；③ 剧本用到的光照补登进 `art.scenes[].lighting`、未登记 props 移除并回写 `art.json`（场景·光照·道具对账）；④ 晚钩子（落点超出前 3 拍）把 `hookBeat` 拨回 `[1,1]`（钩子具象）。这 4 类违规**对任意小说导入都会自动对齐**，不再需要手动调短台词或放宽阈值。`hookBeat` 按**本集内**拍序算 `pos`（旧文案误写"全集第 N 拍"已修正）。它们只报 △ 警告、**不会让任务判失败**。
> - **三道报告质量门根因修复（2026-11-11）**：针对《门没锁》run 报告「2+1 项未过」逐一验证并修根因，均对**新跑**生效、旧 run 既成报告不自动刷新：
>   - **④ `action-prose` 门**：以前用正则一刀切拦 `action` 里所有引号，把「新闻标题赫然写着『记者陆沉涉嫌恶意炒作』」这类**画内文字**误判成台词。现按展示上下文（写着/屏幕/字幕/招牌…）放行画内文字，真台词与「画内文字 + 真台词」混合句仍照拦。
>   - **④ `action-prose` 门续修（2026-11-17）**：① **画内文字白名单补上书写类动词**（写下/写在/笔下/题写/刻着/记下/誊写/抄写/书写…）——「他在对比纸侧写下『主动替换』四个字」这类**写在纸上的字**是叙述体，不是台词，之前被误判（实测《门没锁》run 报「第 5 集 S01」未过）。② **补确定性修复端 `fix-prose`**：这道门以前只有诊断、没有修复端，LLM 一旦把引号台词写进动作就永久红着（同一 run 连报 6 次未过，时长闭环修不了它）。现新增 `novel-script.mjs fix-prose <script.json> --outline … --write`——把混进动作的引号台词**原样搬进 `dialogue` 字段**（一个字不改写），说话人认得出才搬（名字对上本场人物 / 场景唯一角色 / 上一句台词的说话人），**认不出就如实报未修交回 LLM**（猜错＝台词安到别人头上＝TTS 用错音色，比门红着更糟）。搬完跑全门复检：别的门退化、或把时长带内的集推出目标带、或钩子被顶出 3 拍窗口，立刻回滚。③ **接线到 ⑤ 剧本流水线**：`webapp/pipeline_steps.py` 在 LLM 填充后先搬一轮（搬完估时变了，好让后面的时长闭环按新估时再平衡）、补拍/裁剪后再搬一轮（收尾闸门），`strict=False` 只记 △ 警告。生效：白名单与 `fix-prose` 是 skill `.mjs` 子进程现读、立即生效；**流水线接线是 `webapp/*.py`，需重启 8765**。
>   - **④ 三条执行告警根因修复（2026-11-17 晚）**：报告页「执行告警」挂 3 条（⑤剧本部分集用骨架 / ⑤剧本裁剪第4轮无可删 / ⑤剧本校验 1 处违规），逐一验证并修根因：
>     - **① ④ `line-length` 门补修复端 `fix-lines`**：超长台词（> 35 字）这道门以前**只有诊断、没有修复端**，LLM 写出一句 41 字台词就永久红着。新增 `novel-script.mjs fix-lines <script.json> --write`——按中文句读（。！？；）把超长台词拆成几句，**一个字不改、说话人不变**；整句没有句读可切（拆开就丢内容）就如实报未修交回 LLM（擅自截断会丢台词，比门红着更糟）。
>     - **② 「动作+台词同拍」拆分**：LLM 偶尔把画面动作和人物台词塞进同一拍（`{"action": …, "speaker": …, "line": …}`），schema 要求二选一 → validate 报「有节拍既不是动作也不是台词」、估时也算不准（动作拍 2.5s 与台词字数÷4.5 混在一拍里）。现 `_clean_episode` 清洗层与新增的 `_split_mixed_beats()` 都确定性拆成「动作拍 + 台词拍」两拍，并同步顺延 `hookBeat`。
>     - **③ 单集生成失败原因可见 + 抢救轮**：以前 `_log` 只写进程 stderr，**run.log 里连一行 `script-gen` 都没有** → 失败后完全查不到原因（只留一句「第 5 集生成失败，已用骨架顶替」）。现① `script-gen` 日志进 run.log；② 返回值带上每集真实原因；③ 主轮 3 次全败的集再给一轮**抢救**（放宽节拍下限 + max_tokens 翻倍 + 追加「只输出 JSON」硬约束），专治「正文为空 / 输出被 max_tokens 截断 / 返回非 JSON 文本」三类病。**注：当时翻倍值是 8192→16384；现行已按实际产出收紧为主轮 4096 / 抢救 8192**（16384 这类全覆盖值会被网关按 `out_max` 预筛整批跳过可用模型），详见下方「LLM 输出预算按实际产出去虚高」。
>     - **④ 裁剪端补确定性回退**：以前模型给的下标全落在保护位（首拍/末拍/钩子拍/台词拍）时，裁剪端直接放弃报「没有可删的节拍」→ 超时长永远修不掉（实测第 4 轮第 9 集只超 0.8 秒）。现① 配额 `max(1, …)`——只超 0.8 秒的集也算 1 拍（以前算成 0 拍整集被跳过）；② 模型给的下标全被过滤时，**本地自己挑**可删拍（倒序、跳过全部保护位）；③ 模型压根没提这个超标集时，本地跨场自己找。⚠️ 两处回退都**只在模型对该集一拍拍都没删时才补**（`removed_by_ep` 里没有它）——否则模型给 3 拍、我们又补 5 拍会删过头。
>     - 生效：①② 是 skill `.mjs` 子进程现读、立即生效；③④ 与流水线接线是 `webapp/*.py`，**需重启 8765**。
>   - **⑤ 任务线程被「安全守卫」静默杀死（2026-11-17 深夜，最隐蔽的一个坑）**：症状是任务**永远停在 running**、步骤列表为空、run.log 一行不写、没有任何 traceback、看门狗也不管——`py-spy dump` 只能看到 MainThread。
>     - **根因**：WorkBuddy 通过 `PYTHONPATH=…/vendor/shim` 给 Python 注入 `sitecustomize.py`，劫持 `os.unlink/os.remove/shutil.rmtree` 走 safe-delete（移入回收站）。同一 session 下的**删除计数按 tool call id 分桶**，服务进程继承的是**启动时那个已失效的 tool call id**，桶计数只增不减（实测见过 49/133/1404），迟早撞阈值（默认 20）→ 守卫返回非零 → `sitecustomize` 用 **`raise SystemExit(1)`** 表达「需要确认」。**SystemExit 不是 Exception 子类**，`except Exception` 捕不到 → 整个线程静默死亡。
>     - **放大器**：`_mirror_job_json()` 每次保存任务状态都先 `final.unlink()` 再 `os.replace`——**保存即删除**，等于给每个服务进程埋了一颗地雷。`os.replace` 本身就原子覆盖，压根不需要先删。
>     - **落码**：① `_mirror_job_json` 去掉 `unlink`，只留 `os.replace`；② `runlock.py` 新增 `_safe_unlink()` 统一封装（`OSError`/`SystemExit`/`Exception` 全兜住，删不掉就留着）；③ `runlock.py` / `board.py` / `creative.py`（含 `shutil.rmtree`）全部改走 `_safe_unlink`；④ `_save_job` / `run_job` 的 worker / `_watchdog_loop` 三处各加 `except SystemExit` 分支——**看门狗自己绝不能死**（它死了就没人再判「线程没了」，任务永远挂 running）。
>     - **验证**：用已超阈值的桶复现——旧实现（unlink+replace）第一次就 `SystemExit`；新实现连续 30 次保存全部成功（对照实验，两条路径同环境同桶）。
>     - **通用教训**：**服务进程里不要用「先删后写」**。`os.replace` 一行就够；真需要删文件，一律走 `_safe_unlink`。
>   - **⑦  白名单补「界面语境搭配」（2026-11-17 深夜）**：白名单原有 72 个**孤立**展示词（屏幕/标题/字幕/便签…），但漏了**界面控件与界面内容**——「鼠标悬停在「举报删除」按钮上」「他点击「保存」」「输入关键词「嘉誉置业 中标公示」」「新消息预览：「你已经在怀疑了。」」「与开场那张相同：「不要碰那些替换过的纸」」这 5 处都是画面上的字，却被当台词拦（实测《门没锁》第 6 集 S01 报 5 处）。
>     - ⚠️ **不能直接加孤立名词**：「按钮」「关键词」「预览」在**真台词里也会出现**（「他说：「按那个红色的按钮。」」）——加了就会放行真台词，比门红着更糟（台词安不上 TTS 音色）。
>     - **解法：只认「语境 + 界面名词」的搭配**：悬停在…「 / 点击「 / 按下…「 / 输入…「 / 关键词「 / 预览： / 消息： / 与…相同：「。实测 5 处界面字全放行、3 句真台词全照拦。
>     - 已知局限（门判据固有，非本次引入）：**展示词与引号落在同一子句**时，展示词会顺带放行该子句的引号内容（「陆沉盯着屏幕：「预览里什么都没有。」」漏检——「屏幕」本就是既有白名单词）。要收紧得逐个改造 72 个既有词的语境，改动面远大于收益，暂不动，已在代码注释里写明。
>     - 自测：novel-script **241 项**（新增 9 项：5 正例 + 4 反例）。
>   - **⑧ 坏 JSON 抢救：整集不再退化成 4 拍骨架（2026-11-17 深夜）**：LLM 返回的 JSON **整体语法坏掉**（少一个逗号 / 字符串里有未转义引号 / 中间截断）时，`_repair_json` 的围栏、注释、尾逗号、全角、尾部补齐全都救不回 → 整集判「JSON 不可用」→ 退化成 4 拍骨架（估 10s，目标 90s，**欠 66.5 秒**），时长门必然红。实测《门没锁》第 8 集**连续 5 次**（主轮 3 + 抢救轮 2）都栽在这。
>     - 解法①：`text_utils.rescue_scenes_from_broken_json()`——坏文本里往往**嵌着几个完整可解析的场次**（只差最外层一点东西），逐个定位 `{"sceneId"` 起点、按括号配对截出候选、单独解析，能救的救回来；`_gen_one` 在整体解析失败时走这条兜底，救回来的场次照常进剧本。**整份丢弃太浪费。**
>     - 解法②：**裁剪端同一个病**——裁剪 JSON 解析失败时以前直接 `return False` → 整轮空转 → 报「没有可删的节拍」，超时长永远修不掉。现改为**不放弃**：走已有的确定性回退（本地自己按「离钩子最远、离末拍最远」倒序挑可删动作拍），并在返回值里注明「已改用本地确定性回退」。
>     - 回归：新增 `tests/script/selftest_rescue_broken_json.py`（12 项）+ `selftest_script_alerts.py` 的 [7] 组（端到端：LLM 永远返回坏 JSON → 流水线产出 2 个场次而非 4 拍骨架）。
>   - **⑨ 抢救器的「同名场次合并」（2026-11-17 深夜续）**：抢救器上线后暴露新问题——坏 JSON 里同一场常被切成好几段（`{"sceneId":"S01",…}` 出现十几次），直接当独立场次会让**一集变成 33 场**（实测《门没锁》第 5 集），下游美术锚点、时长估时全乱；其中 9 个碎片场只有台词没有动作 → validate 报「每场至少一个动作节拍——纯对白的场是广播剧」×9。
>     - 解法：`text_utils._merge_same_scene()`——**按 sceneId 合并**，flow 顺次拼接、场景级字段取第一个非空值、完全相同的 flow 只留一次（去重键必须含 flow **内容**，只看拍数会把内容不同的两段误判成重复而丢掉）。合并后第 5 集 = `S03 + S01` 两场，**与大纲指定的 `sceneIds: ['S03','S01']` 完全吻合**；第 9 集合并后 = `S06` 一场（大纲也只给一场）。
>     - 去重键踩坑（改过一次）：用 `(sceneId, len(flow))` 会把「拍数相同、内容不同」的两段当重复丢掉；必须用 `(sceneId, flow 的 JSON 序列化)`。
>     - 定位缺口的教训：**自测文件里内联了一份抢救器的拷贝**（旧版实现），于是自测报「合并失败」而生产代码其实是好的。**拷贝必然漂移**——自测一律 `import` 生产实现，并在自测里加一条断言「被测函数来自生产模块」兜住这种假象。现 `selftest_rescue_broken_json.py` **27 项**全绿（直接测生产实现 + 合并器单测 + 空格变体 + 括号配对器单测）。
>     - 抢救器顺手放宽场景定位：`{"sceneId"` 硬找会漏掉模型写成 `{ "sceneId": …`（左花括号后有空格）的场次 → 改用正则 `\{\s*"sceneId"\s*:`。
>   - **⑩ `action-prose` 门根治：翻转判据，不再穷举画内载体词（2026-11-17 深夜终版）**：
>     - **走过的弯路（勿重蹈）**：最初的判据是「默认所有引号都是台词，除非命中**画内载体白名单**」——先 72 词的 `ON_SCREEN_RE`，再补 7 类引号级豁免（命名/宣读/界面/量词/物件/张贴/消息），每部新剧冒出新载体（短信、便签、审批意见栏、告示…）就加一条词。这是**打地鼠**：① 词表永远列不完；② 加孤立名词会误放行真台词（「他开口：「按那个红色的按钮。」」里的「按钮」）；③ 更糟的是门判据（白名单方向）和 `fix-prose` 修复端（"有说话动词+说话人"方向）**根本不一致**——门红了但修复端认不出说话人，报「交回 LLM」，LLM 重跑还写成一样 → **告警永远清不掉**。
>     - **根治**：判据翻转成正向识别——**只有「说话动词 + 说话人」引出的引号才算台词混进 action**（`dialogueQuoteSpans()`）。说话动词是**封闭集**（说/道/问/喊/朗读/宣读…），不随剧本变化；其余任何载体的画内文字**默认放行**，不再需要任何词表。门 `hasNarratedDialogue` 与修复端 `planProseFix` **共用这一个判据**，门红的必定能修，彻底消除「门红修不了」的告警。
>     - **公文体豁免**：朗读/宣读/背诵引出、且内容是公文体（≥10 字含「，/；」）的引号 = 被宣读的文书 → 画内文字放行；口语短句（「他朗读情书：「我爱你。」」）照拦照搬。
>     - **明确取舍**：没有说话动词引出的裸引号（「他双手举起「投降吧」」）现在按画内文字放行。这类形态修复端本就安不上说话人（猜错音色比门红着更糟，是红线），LLM 重跑也写一样——放行不损失 TTS，反而让告警能清零。
>     - 效果：真实剧《门没锁》13 条画内文字（文件名/便签/按钮/提示框/短信/回复/界面/张贴/淡字…）**全部放行、0 误报**，3 种真台词形态（「陆沉说：「…」」/「老周喊「…」」/「他低声道：「…」」）**照拦**；validate 的「动作描述叙述体」违规降到 0，报告页该条告警消失。
>     - 自测：novel-script **266 项**（含 13 条真实剧画内文字的「根治锁」——锁的是「不依赖词表」本身，防后来者退回加词表）。
>   - **⑪ 单集生成失败时把 LLM 原始正文落盘（2026-11-17 深夜续）**：坏 JSON 事后无从查证——错误信息只有「正文 4172 字」，看不出到底是少一个逗号、字符串里有未转义引号，还是被 `max_tokens` 截断。现 `_gen_one` 每次失败**或走抢救**都把原文写到 `<run>/staging/script-fail-ep<NN>-attempt<K>.txt`（带 `[err]` / `[chars]` 头），有了原文才能精确定位——抢救器本身就是靠原文才发现「内容其实完整、只是整体语法坏掉」的。
>   - **⑫ 剧本「结构缺口」三件套确定性补齐（2026-11-17 深夜续）**：真实 run 反复出现的三个「LLM 少给字段」类缺口，全部本地补齐，不再靠 LLM 重写：
>     - **集级字段补全**（`_clean_episode`）：LLM 返回的 JSON 可能**少了 `hook` / `cliff` / `beatsClaimed`**（实测《门没锁》第 3 集）→ validate 报「缺 beatsClaimed」+「开场钩子与结尾悬念都落在纸面」。现一律从**大纲**补齐——大纲是这集的唯一真相源（钩子/悬念本来就写在那里）；`hookBeat` 缺失兜底 `[1,1]`。坏 JSON 抢救出来的集同样受益（抢救时只带了 `scenes`）。
>     - **台词拍漏填说话人**（`_fix_script_gates`）：模型偶尔写出 `{"speaker": null, "line": …}` → validate 报「有台词缺 speaker」+「null 不在本场人物里」。现确定性补：① 同场**上一句有说话人的台词拍**（且中间的动作描述里没出现别的角色名）→ 按它推定；② 本场只有一个角色 → 该角色；③ 都推不出 → 标画外音 `VO`（不猜具体是谁）。猜错的代价是 TTS 用错音色，所以宁可落到 VO 也不硬安给人。
>     - **相邻完全重复的拍只留一个**（`_clean_episode`）：模型偶尔把同一拍连写两遍（实测第 3 集「屏幕特写：…」+「备注写的这几个字」连着出现两遍）→ 估时虚高、画面重复。现只删「与前一拍 JSON 序列化后完全一致」的，不改任何内容。**这只是最初一版；现行节拍卫生已扩展为整场去重 / 补拍去重 / 单场拆分三件套，详见下方「剧本节拍卫生」。**
>     - 自测：`tests/script/selftest_script_alerts.py` 新增 [8] 组（集级字段补全 + 重复拍去重）与 [9] 组（说话人三条推定路径）。
>   - **⑥ 流水线单步异常不再静默杀死整条任务（2026-11-17）**：`webapp/pipeline.py` 的步骤循环加了 `try/except` 兜底——任一步抛异常，记一条带完整堆栈的 failed 步骤 + 继续往下跑，让用户能看见「哪一步失败、为什么」，而不是只看到「任务线程已退出但没有写入结果」。
>   - **③/④ `refs-scenes` 光照对账门**：以前某场景首次美术填充失败（`image.prompt` 没写上）时，④b′ 复修补会二次重填该场景，把 ④ 补登的剧本光照 state **整体覆盖**掉 → ⑧ 报告重新报「光照没在美术设定里登记」。现 `_fill_art_scenes` 写 lighting 改为**按 state 去重合并、保留已有补登项**，④a 首次填充（无已有项）行为不变。
>   - **① `refs` 引用完整门**：以前大纲 LLM 偶发「定义了场景却没排进任何一集」→ 报「场景 Sxx 从未被用到」、③ 还白出一张废场景图。现 `_generate_outline_agnes` 生成后**确定性移除零引用场景**（保底留 ≥1 个，不碰只出现 1 次的场景），并在 prompt 里要求「每个场景至少被一集引用、只以视频/照片出现的不列进 scenes」。**用户上传的大纲不走此逻辑，绝不替用户删创作内容。**
>   - **⑬ 纯对白场补动作拍（has-action 门的确定性修复端，2026-11-17 夜）**：抢救器从坏 JSON 抠场次时可能抠出「全是台词零动作」的场（实测《门没锁》第 8 集 S05 咖啡杯对话 5 句台词无动作）→ validate 报「纯对白场是广播剧」，而门只诊断、没有修复端。现 `ensure_scene_action()` 在**两处**调用——`_clean_episode`（生成时）+ `_fix_script_gates`（校验前兜底：fix-lines/裁剪/补拍/fix-gates 都可能中途删掉某场唯一的动作拍，只在生成时补一次不够）。**只在该场门会红时**（flow 非空且无任何动作拍）补一个最小动作拍——① 优先从该场台词已有的**可视 delivery**（盯着…/微微后仰…）派生（表演提示本就是画面信息，不算臆造）；② 无可视 delivery → 用本场第一个角色 + 通用画面「{角色}看着对方，继续说」兜底（任何对白场都成立，动作拍没有 TTS 音色问题，只是给美术一个画面锚点）。正常场一个字不动（幂等）。**注意**：可视 delivery 词表**不收裸「看」**——「看不出波澜」「看情况」里的「看」不是视觉动作，误收会派生出假动作；只收「盯着/凝视/看向/目光/后仰/皱眉…」这些明确搭配。回归：`tests/script/selftest_script_alerts.py` [10] 组 5 项。
>   - 生效：前两项是 `webapp/creative.py`，**需重启 8765**；④ `action-prose` 是 skill `.mjs` 子进程现读、立即生效。
> - **填充期间顶栏不再误报「启动中…」**：④/②/③ 的 LLM 填充调用前会先把对应 step 标记为"运行中"，结束后翻 ok/warn，UI 顶栏会显示"正在执行：⑤剧本(LLM填充)"等。
> - **重启桌面才能真正换代码**：关窗时新逻辑会清理复用来的 8765 进程，重开即拉全新 server.py（含上述修复）。
> - **cmd 控制台自动关闭 + 中文乱码修复**：旧版 bat 用 `start "" electron --enable-logging=stderr` 启动，electron 会**反向 attach 父控制台**，导致「cmd 关不掉 / 一关 cmd 桌面跟着死 / 控制台中文乱码（UTF-8 被 GBK 误解）」。现改为 `launch-desktop.vbs` 异步独立启动（窗口样式 `1`/SW_NORMAL，去掉 `--enable-logging`）：cmd 自动消失、桌面与 cmd 完全解耦、窗口正常弹出；日志文件再补 UTF-8 BOM 保证中文正常。文件 `run-<ts>.log` 经核实头字节为 `EF BB BF`，中文显示正常。
> - **「cmd 闪退但桌面不弹」二次修复**：上一版 VBS 误用窗口样式 `0`（SW_HIDE），把 electron 主窗口也隐藏了（日志仍报"已显示"但窗口不可见）。已改回 `1`（SW_NORMAL），桌面正常弹出。旧 `launch-hidden.vbs` / `start-desktop.vbs` 均已删除。
> - **★ ⑥角色出图全线 401 根因修复（Key 池串了）**：`server.py` 把 `llm_spec["pool"]`（当前默认对话模型是本机 8787 免 Key 网关 `free-llm-gateway`，池里只有占位串 `local`）注入 `AGNES_API_KEY` 给所有子脚本；而 ⑥ 的 `custom:agnes` 适配器 `agnes_charrefs_adapter.py` **直连官方 apihub.agnes-ai.com**，拿 `local` 当 Bearer → `HTTP 401 Invalid token`，于是 `front-full` 锚图出不来 → `face-front` 报「还没有锚点」→ 十视图补跑空转 931s 全 skip。现改为 `agnes_pool = resolve_profile_keys("agnes")`（credentials.json 里 2 个加密 Key 实测均 200），缺则回退 config/env；LLM 网关的 `local` 不再外泄给官方 API 子脚本。注意 **不要把 `local` 加进 `PLACEHOLDER_KEYS`**：本地网关正是靠它让 `_llm_spec()` 非空。
> - **④b 场景出图超时**：旧版沿用 `run()` 默认 300s，4 张场景图（每张约 50~60s + 重试）必然被打满 → 子进程被 kill、只落 2 张，再报「(缺图)」。现按待出图数量动态给 `max(600, n×150)` 秒。
> - **★ ④b「✗ + ⊘(缺图) 跳过」三层全挂根因与诊断（2026-11-06 续修 7）**：出图链是「8788 本地媒体网关 → 云端 agnes → 本地 ComfyUI(8188)」三层故障转移。实测一次三层全挂：① 网关 `HTTP 429 所有图片上游均不可用`（`/v1/models` 列出 40+ 模型名只是**路由表**，实际可用上游池可能只剩一个已挂的 `local-comfyui::stable-diffusion-v1-5`，换 `flux`/`cogview` 仍 429）；② agnes 直连 `HTTP 401`（凭据失效）；③ ComfyUI `HTTP 400` —— **代码 bug**：工作流写死占位符 `your_image_model.safetensors`，而界面真实加载的是 `sd_xl_base_1.0.safetensors`，换成真实名 POST `/prompt` 立刻 200。现 `provider_gen.py` 加 `_comfy_ckpt()` 运行时从 `/object_info/CheckpointLoaderSimple` 探测真实 checkpoint（20s 超时 + 3 次重试，避免 SDXL 推理期间被误判不可用），图/视频两个 provider 都不再用占位符；顺带修了 `size="1280x720"` 被解成 `height=1280,width=720` 竖版的尺寸颠倒。另修三个通用缺陷：① ④b 告警以前只写「出图接口失败或提示词为空」，把 429/401/400 全埋了 —— 现透传子进程完整 stderr + `_diagnose_img_failure()` 按错误类型给「该配哪个 key / 该起哪个服务」的可操作提示；② `gen_images_from_art` 以前是「全或无」，S01 一挂后面 9 张一张都不试 —— 现逐张容错、部分成功也回填 `image.sheet`，连续 2 张全链失败则提前止损不空转；③ `_gen_with_fallback` 以前只抛最后一个模型错误（400），前两个 429/401 全丢 —— 现抛汇总（列出每个模型失败原因），空 `model_id` 也不再显示成空白。**注意：修 key/网关属环境侧**，本项目代码只能做到让 ComfyUI 兜底层真正可用 + 让原因可见；配好 `webapp/credentials.json` 的 agnes key 或修复 8788 网关上游后，单步重跑 ④b 即可补图，不用整本重跑。
> - **十视图不再假成功**：`studio_tenview.py` 旧版无论 `fail` 多少都退出 0，`ok=0 skip=13 fail=2 素材未齐跳过拼贴` 也被上层标 ✓；现有失败格返回 2（`strict=False` 只记 △ 警告，不把任务判失败），`character-refs.mjs` 的错误文案也改成中性。
> - **错误信息不再被截断**：`models.mjs` 旧版把 `{out}` 当字面量打印、且只取 stderr 前 300 字，重试日志把 `HTTP 401` 响应体挤掉，前端又只显示前 60 字 → 用户只看到「HTTP 40」。现取 stderr 尾部并打印真实输出路径；步骤列表完整错误挂 `title`（悬停可见），`skip` 图标由误导性的 ✗ 改为 ⊘。
> - **任务列表勾选不再秒变未选中（全选框 + 单个任务复选框）**：`pollJobsPage` 每 2s 调 `renderJobs()` 整体重建 `#jobsList` 的 `innerHTML`，所有 checkbox 被换成未勾选的新节点（且 `mousedown→mouseup` 之间 DOM 被换掉会让 click 直接丢失），`syncJobSelection()` 随即把全选框反算成 false、禁用「删除选中」。现在：① 勾选状态存 `_selectedJobIds` Set、重绘时按任务 id 恢复；② `jobsListSignature()` 让列表数据未变时不重绘；③ 列表内 `pointerdown`/`change` 后 1.2s 冻结自动重绘（交互保护）；④ 重绘前后保存/恢复 `scrollTop`，否则每次刷新都被弹回顶部。删除/清空成功后同步清理 Set。
> - **任务列表操作行常驻 + 卡片区滚动**：`.content.jobs-mode` 把任务页切成 flex 列，`#jobsToolbar` 固定（另加 `position:sticky` 兜底）、`#jobsList` 独占剩余高度滚动；细滚动条按暗色主题着色。滚到任意一行都能直接全选/删除选中/清空/刷新。
> - **列表页补上「🚀 新建任务」按钮（2026-11-05）**：翻查会话记录里的历次前端改动，任务列表工具栏从 **2026-10-22 20:49** 最早版本起就只有「🔄 刷新」，**2026-10-24 晚**加「全选 / 删除选中 / 清空」，2026-11-04 的 i18n 页面文本清单仍是这 5 项 —— 列表页**从来没有**放过「新建任务」按钮，不是被拿掉的。原有入口是左侧导航「🚀 新建任务」与「概览 → 🚀 快速开始」卡片按钮（两处都还在）。现把它作为常驻操作行的首个按钮加回（`switchPage('newjob')`），滚到任意位置都能直接新建；i18n 字典原本就有 `'🚀 新建任务': '🚀 New job'`，无需改动。
> - **单集时长统一按秒（2026-11-05）**：新建任务页「单集时长（分钟）」改为「单集时长（秒）」（默认 120）。为防「只改一处、下游仍按分钟」，全链路一起改：① 新增 `default_episode_seconds` 作唯一真相源，`server.py::_episode_seconds()` 统一解析（新秒字段 > 大纲 `params.secondsPerEpisode` > 大纲 `params.minutesPerEpisode×60` > 极老根级分钟 > 旧 `default_duration×60` > 120）；② ①大纲 prompt 与 `params` 同时写秒和分钟双字段，上传 outline.json 时把 UI 的秒写回 `params`；③ ⑤剧本 `_target` 直接取秒——顺带修了旧代码读 `outline["minutesPerEpisode"]`（根级）而字段实际在 `params` 里、导致换算恒回退到 cfg 的 BUG；④ `novel-script.mjs` 的 seed 优先读 `secondsPerEpisode`，避免 95 秒 → 1.583333 分钟 → 浮点误差；⑤ 任务详情（旧任务按 `分钟×60` 兼容展示）、i18n、脚本预览命令、CLI 两端（`-EpisodeSeconds` / `--episode-seconds`，旧 `-Duration` 分钟参数自动 ×60 兼容）全部同步。`run-full-pipeline.ps1` 末尾把耗时变量从 `$Duration` 改名 `$Elapsed`，不再覆盖同名参数。
> - **六步向导/主流程支持中途停止**：① 阶段运行中弹窗底部新增「⏹ 停止本阶段」、主流程进度卡新增「⏹ 停止任务」；② 后端停止时**立即 terminate 正在跑的子进程**（原来只置 `_cancel`，要等分钟级步骤自然跑完）；③ 进程内的 LLM 填充循环（②/③/④）在每次调用前检查取消信号，`_PipelineCancelled` 异常中断且任务落「已取消」而非「失败」；④ 顺带修复：批量删除里停止运行中任务时旧代码把任务 `pop` 出列表，worker 的取消检测失效、**后台会把剩余步骤全部跑完**——现在保留在列表里（与单任务停止一致）。
> - **⑧报告四处渲染断链修复（2026-11-05，任务 b6c2282f 实测）**：① 合成总报告里点角色头像整块空白——`report.mjs::scopeHtml()` 只给 `id` 加了 `characters--` 前缀、漏了 `data-target`，`a.id === btn.dataset.target` 永远 false；现按「值确实指向本面板 id」条件同步改写引用型 `data-*`，并补 4 条回归断言（合成器自测 94→98 项）。② 左栏/关系图谱里没有十视图的角色（如「青阳宗弟子群」只有 `front-full.v1.png`）缩略图空白——`novel-characters.mjs` 加 `front-half → front-full → face-front` 回落，单图用 `cover + 顶部对齐` 裁出半身。④ 美术页 4 个场景只显示 3 张——`server.py` ④c 场景图归位直接拿场景名当文件名，S04「青阳城上空**/**失衡虚空」的斜杠让 `copyfile` 抛异常且**整批循环当场中断**；现按与 `slug()` 同规则清洗文件名并逐张容错，`novel-art.mjs` 另加 slug 名 / id / `scene-props/` 直查回落（历史 run **只重渲染报告**即可补图，无需重跑流水线）。④ 分镜页 90 处「主分镜图 · 未生成」——分镜渲染器只认 `frames/E01-01/f1.png` 与 `E01/s01/f01.png`，而 ⑨关键帧实际写 `frames/E01/E01-01-c1.png`；现 `ctx.image('frame')` 逐套回落并加目录宽松扫描；同时把独立分镜报告的 `cwd` 改到 `storyboard/`（否则 src 写成 `frames/…` 而报告在子目录，全断）。顺带把 `_render_run_reports` 的 step 名带上产物文件名，日志里 5 条同名「⑧报告」不再像重复执行。静态 HTML 不会自愈：新任务自动生效，历史 run 需重渲染报告。
> - **「已停止却还在生成视频」根因修复（2026-11-05，任务 b6c2282f 实测）**：22:28 点停止后任务立刻显示 `cancelled`，但 ⑨ 视频仍一段接一段跑到 23:20（71 段 × 300s 超时）。三个叠加原因：① `DELETE /api/job/<id>` 只 `terminate(job["_proc"])`，而 `_proc` 只在 `run_pipeline` 内层 `run()` 里挂过；`generate_videos_for_board` / `_generate_keyframes` / `_render_run_reports` 等模块级函数各自用 `subprocess.run`，既不登记句柄，循环里也不查 `_cancel`；② 前端 `pollJob` 一看到 `cancelled` 就停轮询并隐藏「停止」，造成"假停止"；③ 再点一次停止时状态已是 `cancelled`，后端走「删除已结束任务」分支把内存记录 `pop` 掉，worker 的取消检测彻底失效。
>   现新增统一取消层：`run_checked()`（启动前查取消 + 全局 `_ACTIVE_PROCS` 登记 + 运行期每 0.3s 查取消 + `taskkill /T /F` 杀整个进程树）、`_cancel_job_runtime()`、`_check_cancelled()`、`_job_worker_alive()`、`_set_current_job()`（线程上下文，让没显式传 job_id 的老函数也能被取消）；`server.py` 内全部长耗时 `subprocess.run` / `Popen` 收敛到 `run_checked`，⑨视频 / ⑨关键帧循环加检查点，⑪合集 / ⑩QC 前也加；DELETE 单任务、批量删除、看门狗、🔄重启统一走 `_cancel_job_runtime`；**状态已 cancelled 但 worker 线程仍活着的任务一律走取消分支、绝不 pop**；前端在 `cancelled` 且 steps 仍有 `running` 时继续轮询并保留「⏹ 强制停止」，`stopMainJob` 也允许再次发 DELETE。
>   验证：正常返回 / 用户取消 / 超时 / HTTP 二次停止 四项实测通过（子进程 PID 确认被杀），`py_compile` + HTML 内联 JS `new Function` 全过。**改的是 `server.py`，必须重启桌面（或后端服务）才生效；只刷新页面不够。**
>   附带发现：该 run 的 90 段视频**全部失败**（19 段卡满 300s 超时 + 71 段被终止），`frames/*.mp4` 产出 0。日志显示视频模型 `限流 429`（30s/45s 各重试一次），且 seedance / ark / minimax_h3 都「无可用 key」，兜底链实际只有 agnes 一路 —— 属于视频 Key 配额问题，与停止逻辑无关。

> - **视频兜底链 / 429 重试全链路排查（2026-11-05，任务 b6c2282f 续查）**：90 段视频产出 0 个 mp4，逐层核对后确认不是单个任务的数据问题，而是五层叠加：
>   ① **上游只剩一条且几乎全忙**：`<repo-root>/../gateways/video/video-config.json` 中 `zhipu-video` / `novai-video` 两组 `enabled: false`，agnes 付费成员 `agnes-video-2.5` 也 `enabled: false`，实际只剩 `agnes-video-2.5-flash` 一把免费 key；`video-key-stats.json` 记录 1108 次调用仅 8 次成功、1081 次 `queue_full`（97.6%）。
>   ② **故障转移链是空的**：`failover.video_order` 写了 6 个，但 `seedance` 凭据是占位 `fal-test`、`ark`/`minimax_h3` 未配置（日志三行「跳过 xxx（无可用 key）」），`agnes` 官方直连与 8789 网关是**同一个上游同一个队列**，`comfyui_local` 本机 8188 未启动。
>   ③ **重试预算远大于单段 300s 硬超时**：网关 `queue_full_retry=3 × 30s` + 提交最长 240s、客户端 429 退避 15/30/45/60s、异步轮询上限 800s；第一个 provider 就吃满 300s，后面的备用模型从未被走到。
>   ④ **网关把「冷却中」误判成「配额耗尽」**：`_submit()` 的 cooldown 分支没给 attempt 打 `transient` 标记 → `all_congested=False` → 120s 冷却被回成 `429 insufficient_quota「所有视频上游均不可用 (已尝试 0 个)」`。
>   ⑤ **无熔断**：前 20 段已全部失败，仍串行跑完 90 段，白烧约 100 分钟。
>   修复：`video-gateway.py` 冷却标记 transient 并回 `503 upstream_cooling + retry_after_sec`；`scripts/provider_gen.py` 新增 `--max-wait` 总预算（429 `insufficient_quota` 立即切下一个模型、尊重服务端冷却时长、轮询与备用模型共享预算）；`webapp/server.py` ⑨ 每段传 `--max-wait 240`（300s 硬超时只作兜底）、连续 5 段失败即熔断并写明确告警、新增 `profile_usable()` 按「是否真能调用」过滤兜底链（兼容免 key 网关，不再靠 `"local"` 占位串侥幸判 True）。
>   验证：`py_compile`×3 + AST 结构断言；provider_gen 6 项实测（配额耗尽 0.17s 快速失败 / 冷却 120s 超预算立即放弃 / 服务端 1s 冷却按 1s 重试 / 请求超时被预算压缩 / 轮询预算 / 不限预算）；server 桩测试 10 段只跑 5 段即熔断；故障转移链由 6 个收敛到 3 个真实可用（`media-gateway-video` / `agnes` / `comfyui_local`）。
>   **后续更正（2026-11-26）**：上面这条「连败 5 段即熔断、余下段跳过」已按用户要求改为
>   **失败段重排队 + 冷却 20 分钟再重试，直到所有段完成**（实现移到 `webapp/board.py`，
>   见 9-1 节）。上面的验证记录是当时的历史快照，不代表现行策略。
>   **生效方式**：`video-gateway.py` 要重启 8789 网关（当前进程 18:56 启动，仍是旧代码）、`server.py` 要重启桌面/后端；`provider_gen.py` 是子进程每次加载，即时生效。
>   **仍需你决策（本次未改配置/密钥）**：给 agnes 付费视频充值并启用 `agnes-video-2.5`；或启用智谱 / NovAI 组（历史 429 率 84% / 79%，需评估）；或先勾「跳过视频生成」只出关键帧，等上游恢复再用「单集重跑」补视频。

> - **桌面启动「cmd 先报错 + 等一会才弹窗」修复（2026-11-06）**：双击 `webapp/start-desktop.bat` 时控制台固定打印 3 行假报错
>   （`'?electron' 不是内部或外部命令` / `'ach' 不是内部或外部命令` / `系统找不到指定的文件`），随后十几秒没有窗口。根因不在 Electron：
>   ① bat 里的中文 `rem` 注释是 UTF-8，cmd 按 GBK 解码成乱码；注释又含 `run-<ts>.log` 的尖括号、圆括号等元字符，
>      cmd **会解析 rem 文本里的重定向符** → `<ts>` 被当输入重定向（找不到文件），乱码片段被当命令执行（假报错）。
>   ② 窗口原本要等「8765 健康检查通过（~5s）」+「BrowserWindow ready-to-show（本机软件渲染 ~14s）」才 show，合计约 19s 黑屏。
>   修复：`start-desktop.bat` 注释全部改纯 ASCII 且不含元字符、trace 用 `%DATE:~0,10%` 去掉中文星期；`launch-desktop.vbs` 注释同样 ASCII 化；
>   `electron/main.js` 改为 `bootstrap()` 开头就 `createWindow()`（`show:true` + data URL 启动页），服务就绪后 `loadApp()` 再切 8765 主页；
>   冒烟判定从 `ready-to-show` 挪到主页面 `did-finish-load`。实测 bat 控制台 stderr **3 行 → 0 字节**，窗口可见 ~7s、启动页 ~10s、主页 ~13s（原 ~19s），
>   主页 `did-finish-load http://localhost:8765/` 成功。剩余 ~7s 是 Electron + SwiftShader 软件渲染冷启动（本机 Pascal GPU 兼容限制），不再叠加服务等待。
> - **视频三上游低耗探测（2026-11-06，每个上游仅 1 次提交请求）**：密钥取自 `gateways/shared/env.local.bat`，直连上游、不轮询、不改配置。
>   `zhipu-video` → **429「该模型当前访问量过大」**（1.25s，凌晨仍限流，历史 250 次仅 40 次成功）；
>   `agnes-video-2.5-flash` → **503 video_queue_full**（43s，历史 1108 次仅 8 次成功、97.6% 队列满）；
>   `novai-video` → **200 queued**（59s，当时唯一能提交成功的上游，但配置里 `enabled:false`）。
>   `novai-daily.json` 按 `time.localtime()` 计日，记录 `day=2026-11-05, video=5/5`，跨到 11-06 后网关调用会自动清零。
>   结论：**值得把 `novai-video` 组启用为兜底**，但它只有 5 次/天免费额度且单次提交 ~60s，只够验通/补几段，撑不起 90 段；
>   智谱维持关闭（限流率 84%）、agnes 免费队列别再空等。正式出片仍需 agnes 付费额度，或先勾「跳过视频生成」只出关键帧。

### 运行时依赖与运行环境预检

统一解析器：`scripts/runtime_deps.py`（仅标准库，裸机 / 容器共用一套逻辑）。

```bash
python scripts/runtime_deps.py check          # 人类可读预检（缺项给修复建议，退出码 0/1 可用于 CI）
python scripts/runtime_deps.py check --json   # 机器可读，webapp 的 /api/system/deps 就是它
python scripts/runtime_deps.py which ffmpeg   # 只看解析到的路径与来源
python scripts/runtime_deps.py env            # 环境画像（平台/容器判定/项目根）
```

**ffmpeg / ffprobe 查找顺序**（先命中先用，`_find_ffmpeg()` 与 CLI 流水线都走这里）：

1. 环境变量 `FFMPEG_BIN` / `FFMPEG_PATH`（ffprobe 用 `FFPROBE_BIN` / `FFPROBE_PATH`）
2. 项目自带 `vendor/ffmpeg/`、`tools/ffmpeg/` —— **免安装分发的最省事做法：把 ffmpeg.exe 丢进去就行**
3. 本地 npm 的 `ffmpeg-static`
4. 系统 `PATH`（Docker 里 `apt install ffmpeg` 的 `/usr/bin/ffmpeg` 走这条）
5. Windows 历史安装落点兜底（兼容老环境，不影响新机器）

字体同理：`runtime_deps.find_font()` 依次找 `FONT_PATH` 环境变量 → Windows msyh/simhei → macOS PingFang → Linux Noto CJK / 文泉驿。

**Web 端「🧩 运行环境」卡片**：概览页顶部，展示 Python / Node / ffmpeg / ffprobe / Pillow / 输出目录可写六项，带版本、来源标签（env / project / PATH / pip / fs）与修复提示，点「🔄 复检」刷新（60 秒内复用上次结果，不拖慢概览）。数据源就是 `GET /api/system/deps`。

**「输出目录可写」到底在测什么**：`scripts/runtime_deps.py::_writable()` 往 `output/` 写一个 `.write_probe_<pid>_<tid>` 临时文件再删掉，能写能删才算通过。它**不是流水线报错**，路径显示的本机 `E:\...\output` 就是正确目录。失败时 `error` 字段给出具体异常（如 `PermissionError` / 磁盘满），`hint` 按环境区分：容器内才提示挂载 `/app/output`；裸机提示检查只读属性/ACL、磁盘空间、安全软件，以及「服务进程被沙箱限制写盘」。旧版把 Docker 文案套在 Windows 上，且吞掉异常、同一轮探测跑两次，容易误判，已修正。

### Docker 部署（可选）

**本机没有安装 Docker，也不需要装。** 仓库里的 `Dockerfile` / `docker-compose.yml` / `.dockerignore` /
`.env.docker.example` / `requirements.txt` 纯属定义文件，只在「搬到服务器 / NAS / 另一台机器」时才有用；
日常继续双击 `webapp\start-webapp.bat` 即可，两者互不影响。

```bash
cp .env.docker.example .env.docker    # 填 AGNES_API_KEY（该文件不进镜像）
docker compose up -d --build          # 需在已装 Docker 的机器上执行
docker compose exec studio python scripts/runtime_deps.py check   # 进容器先自检
```

详见 `docker/README.md`：卷挂载策略（`output` 绑定挂载、任务库用命名卷避开 Windows SQLite 锁表）、
健康检查、代理/时区/权限排查，以及「刻意不放进容器」的两类东西（Electron 壳、绑定特定 run 的历史脚本）。

### config.json 配置开关速查（webapp/config.json）

所有开关都写在 `webapp/config.json`（界面「🌐 代理设置 / ⚙️ 配置」可改其中一部分），未列出的键走默认值。

**流水线开关**

> **单位约定（2026-11-05 起）**：单集时长一律按**秒**，唯一真相源是 `default_episode_seconds`（新建任务页默认 120 秒）。
> 旧字段 `default_duration`（分钟）只作兼容输入，不参与计算；`default_duration_seconds` 是「每段视频/生成段」的秒数，和单集时长是两个不同的量。
> 所有换算集中在 `webapp/creative.py::_episode_seconds()`（P4 从 `server.py` 抽出，server 仍以同名函数导入），下游一律直接拿秒，不再自行 ×60。

| 键                                                       | 默认                              | 作用                                                                                                                               |
| ------------------------------------------------------- | ------------------------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| `default_episodes`                                      | 5                               | 总集数                                                                                                                              |
| `default_episode_seconds`                               | 120                             | **单集时长（秒）**——全链路唯一口径：UI → outline → 剧本 `targetSeconds` → 分镜 → 视频                                                                 |
| `default_duration`                                      | 2                               | 遗留兼容：单集时长（分钟）。仅旧任务/旧 CLI 读取；新任务由前端写成 `秒/60`                                                                                      |
| `default_duration_seconds`                              | 10                              | **每段（生成段/单镜）时长（秒）**；与单集时长无关                                                                                                      |
| `default_genre` / `default_look` / `default_resolution` | 仙侠古风 / xianxia-cinematic / 720P | 题材、画风、分辨率                                                                                                                        |
| `skip_scene_props`                                      | false                           | 跳过 ④b 场景/道具出图（只出角色卡时用，省时间）                                                                                                       |
| `skip_video_generation`                                 | false                           | 跳过 ⑨ 视频，只出关键帧                                                                                                                    |
| `skip_drift_qc`                                         | false                           | 跳过 ⑩ 漂移检测（省掉 vision 调用）                                                                                                          |
| `skip_aigc_label`                                       | false                           | 跳过 ⑫成片的 AIGC 隐式标识写入（国标 GB 45438-2025，默认写；一般勿关）                                                                                   |
| `aigc_producer`                                         | shuohao-studio                  | AIGC 隐式标识里的「生成服务提供者名称/编码」，投稿/发布有主体编码时填这里                                                                                         |
| `force_restage`                                         | false                           | ⑥站位已有人工摆位时仍强制重建（默认保留编辑）                                                                                                          |
| `video_grade` / `episode_grade`                         | true / true                     | ⑨单段 / ⑪成片 是否叠加电影质感重编码（每段 +10~20s）                                                                                                |
| `video_first_frame`                                     | keyframe                        | ⑨ 首帧模式：`off` / `scene` / `keyframe`（⑧关键帧，⑩ 通过才用）/ `qc_passed`（严格）                                                                |
| `video_submit_mode`                                     | auto                            | ⑨ 提交模式：`auto`（配网关→异步 / 没配→同步串行）/ `sync`（强制串行，尾帧续接生效）/ `async`（强制异步）。仅网关回调链路，直连恒同步                                                |
| `video_tail_frame`                                      | false                           | ⑨ 尾帧续接：同集同场景上段末帧作本段首帧（异步提交下本轮不生效）；抽不出自动回落                                                                                        |
| `video_max_inflight`                                    | 0                               | ⑨ 异步最大在途段数：`0`=不限；`N>0` 时限流提交（落盘 1 段补提 1 段），预算耗尽退化为全量提交                                                                          |
| `roll_call_assign`                                      | true                            | ⑦点名制三门开关：报告渲染与 ⑦validate 共用同一优先级（cfg > env SHUOHAO_ROLL_CALL_ASSIGN > 默认开）；关掉后报告不再误显示「未检」                                        |
| `qc_regen_rounds`                                       | 1                               | ⑩ 未通过帧自动重出并复检的轮数（0=只出报告，上限 3）                                                                                                    |
| `qc_fail_action`                                        | report                          | ⑩ 复检仍不过：`report` 只记录 / `block` 阻断 ⑨视频与 ⑪合集                                                                                       |
| `qc_block_max_fails`                                    | 0                               | `block` 模式下容忍的未通过帧数（防 VLM 误报）                                                                                                    |
| `character_full_turn_views`                             | false                           | 是否多出 `side-full` / `back-full` 转身图（十视图不依赖它们，默认省 2 次出图）                                                                           |
| `ten_view_refs`                                         | both                            | 十视图参考图模式：`both` / `face` / `front`（仅 composite 模式生效）                                                                             |
| `ten_view_mode`                                         | composite                       | ③ 十视图模式：`composite` 代码拼接（默认，稳、可单格补跑，~18 次出图）/ `direct` 直接生成（自动档，~1~3 次出图；配置页有下拉）                                                 |
| `ten_view_direct_priority`                              | img2img                         | 仅 `direct` 生效：子模式优先级 `img2img` 图生图优先→纯文本兜底（默认，零扰动）/ `txtonly` 纯文本优先→图生图兜底（更干净省请求）；非法值归一回 `img2img`。配置页下拉 / CLI `--priority` 均可设置 |
| `llm_concurrency`                                       | 3                               | ⑤剧本 / ⑦分镜切镜逐集 LLM 并发路数（1=串行，上限 6）；也可 env `SHUOHAO_LLM_CONCURRENCY` 覆盖。配置页「并发设置」可填                                                |
| `keyframe_concurrency`                                  | 4                               | ⑧关键帧并发出图数（1=串行，上限 8）；也可 env `SHUOHAO_KEYFRAME_CONCURRENCY` 覆盖（优先级更高）。配置页可填                                                       |
| `drift_qc_concurrency`                                  | 3                               | ⑩漂移检测并行比对组数（1=串行，上限 8）。配置页可填                                                                                                     |
| `tenview_concurrency`                                   | 3                               | ③十视图 `composite` 分格并发出图数（1=串行，上限 8），仅代码拼接模式生效；direct 整卡不受影响。配置页可填                                                                |
| `https_proxy`                                           | 空（直连）                           | 出站代理。**只在代理此刻真的在跑时才填**——保存时后端会探测，不通会自动改直连并告警                                                                                     |
| `max_concurrent_jobs`                                   | 1                               | 同时允许运行的主任务数（0=关闭闸门）。默认 1，避免两个 run 同时抢网关与 CPU；分步/续跑任务同样受此限制                                                              |

### 成片 AIGC 隐式标识（2026-11-26，国标 GB 45438-2025）

⑫ 成片（`finalize.py`）在 ffmpeg 烧字幕/混流时，会往 `final/E0x_final.mp4` 的元数据里写**一份** AIGC 隐式标识，满足《人工智能生成合成内容标识办法》第五条与 GB 45438-2025 附录 E（投稿七猫 / 发短视频时平台可核验，避免被判「未声明的生成内容」）：

- 字段：`Label=1`（属于生成合成）、`ContentProducer`（默认 `shuohao-studio`，可用 `aigc_producer` 改成有备案的主体编码）、`ProduceID`（由输出路径派生的稳定 UUID，同一内容重导编号不变）、`ContentPropagator`/`PropagateID`（首次写入=生产者/内容编号）、两个预留字段。
- 容器里同时写标准 `comment` 键与 `AIGC` 自定义键，值相同、语义上是同一条标识；`AIGC` 自定义键依赖 `movflags +use_metadata_tags`，任何 MP4 解析器都能读到 `comment`。
- 校验：`ffprobe -v error -show_entries format_tags -of json final/E01_final.mp4`。
- 关闭：`config.json` 设 `skip_aigc_label: true`（或 CLI `--no-aigc-label`）；带标识的 ffmpeg 失败会自动去掉标识重试，**成片优先、零副作用**。
- 注意：显式标识（画面角落「AI 生成」字）不在本功能范围；本项只做元数据隐式标识。自测 `python tests/finalize/selftest_aigc.py`（真实出片 + ffprobe 读回，26 项）。

**并发（多线程）设置（配置页「⚙️ 并发设置 · 多线程数量」卡片 / config.json，2026-11-11）**

四个并发旋钮统一在配置页暴露、存进 `config.json`，全部保持历史默认值 → **改动前已在跑的任务、已有产物零扰动**，只影响之后新提交的任务。越高越省墙钟时间，但会同时占用更多上游 API 配额；网关限流（503 / queue full）时适当调低。另有 `max_concurrent_jobs`（默认 1）控制“同时跑几个 run”，与下面四个线程旋钮不是一回事。

| 旋钮                     | 默认 / 范围 | 作用于                     | 透传链路                                                                                                                                        |
| ---------------------- | ------- | ----------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- |
| `llm_concurrency`      | 3 / 1–6 | ⑤剧本、⑦分镜切镜逐集并行调 LLM      | `webapp/llm.py::llm_concurrency()`（cfg > env `SHUOHAO_LLM_CONCURRENCY` > 默认 3，cap 6）→ `creative.py` / `board.py::parallel_map`              |
| `keyframe_concurrency` | 4 / 1–8 | ⑧同集各镜头关键帧并发出图           | `board.py` / `pipeline_steps.py` 读 cfg（env `SHUOHAO_KEYFRAME_CONCURRENCY` 可覆盖）→ `agnes_keyframes.py --concurrency`                          |
| `drift_qc_concurrency` | 3 / 1–8 | ⑩视觉模型并行比对「帧×角色」         | `pipeline_steps.py` → `character-qc.mjs --concurrency`                                                                                      |
| `tenview_concurrency`  | 3 / 1–8 | ③十视图 `composite` 分格并发出图 | `pipeline_steps.py` → `character-refs.mjs gen-studio/gen-direct --concurrency` → `studio_tenview.py --concurrency`（**旧版未透传=恒用脚本默认 3，本轮修好**） |

- 边界由后端统一归一到 `[1, 上限]`，配置页输入框也带 `min/max` + 前端钳制；`0 / 空 / 非法` 回落默认值，不会让流程停摆。
- `direct`（直接生成）整卡串行，不吃 `tenview_concurrency`；只在它失败回退 `composite` 时才用该并发数。
- 回归锁：`output/_tests/_concurrency_config_test/verify.py`（后端 50 项）+ `verify.js`（前端 config.js vm 真跑 33 项）。

**⑩ 漂移检测（QC）预算**

| 键                                      | 默认                                                                                           | 作用                                                 |
| -------------------------------------- | -------------------------------------------------------------------------------------------- | -------------------------------------------------- |
| `drift_qc_concurrency`                 | 3                                                                                            | 并发比对数（越大越快，也越吃并发配额）                                |
| `drift_qc_per_check_timeout`           | 60                                                                                           | 单组比对的预算估值（只用于算初始预算；真正的单请求上限是 `CQ_HTTP_TIMEOUT`，默认 120s） |
| `drift_qc_timeout`                     | 按规模动态算                                                                                       | 初始预算；不填则按 `组数 ÷ 并发 × 单组超时 + 300` 计算                 |
| `drift_qc_idle_timeout`                | 900                                                                                              | 连续多少秒没有新结果才判超时；有进度就自动续期，慢速 VLM 不会被固定预算误杀          |
| `drift_qc_api_base` / `drift_qc_model` | 跟随 `vision_profile`（当前默认 `free-llm-gateway` / `agnes-2.5-flash`，配置中心可单独改；缺省回退 `llm_profile`） | 覆盖 QC 用的 vision 端点与模型（单任务级，优先级高于 `vision_profile`） |

⑩ 每完成一组比对就原子写入 `qc-results.json`，整步跑完才写 `qc-results.json.complete`。被超时/取消打断后再跑本步会自动带 `--resume`，跳过已落盘的组接着检；后续四层验收 / QC 结论 / QC 报告在未拿到完整结果时会标为「跳过」并给出告警，不会把「没检」报成「通过」。

**LLM 调用（大纲 / 剧本 / 切镜 / 补拍裁剪都走这套）**

| 键                       | 默认  | 作用                                                                                                                           |
| ----------------------- | --- | ---------------------------------------------------------------------------------------------------------------------------- |
| `llm_timeout`           | 180 | 单次请求超时秒数                                                                                                                     |
| `llm_tries`             | 3   | 每个模型的重试次数                                                                                                                    |
| `llm_total_budget`      | 900 | 整条故障转移链的**总预算**秒数；耗尽即放弃剩余模型（防「N 模型 × M 重试 × 单次超时」把步骤拖成几十分钟假死）                                                                |
| `llm_concurrency`       | 3   | ⑤剧本 / ⑦分镜切镜的逐集 LLM **并发**路数（1=串行，上限 6）。降墙钟时间，不减请求数；受上游网关并发配额约束                                                               |
| `cast_persona_batch`    | 4   | ②角色档案的**分批合并**大小 K：每 K 个角色一次 LLM 调用，请求数 N→⌈N/K⌉（1=旧「每角色一次」，上限 8）。减请求数、不增并发；批失败/漏吐自动降级为逐角色重试，补全率不降；单批 `max_tokens=K×1600+400` |
| `fallback_max_restarts` | 5   | 兜底守护单任务自动续跑次数上限（上游持续故障时防无限重启循环）                                                                                              |

#### LLM 输出预算按实际产出去虚高（2026-11-26，无需配置）

`max_tokens` **不是越大越好**：本机 free-llm-gateway（`model=auto`）按 `need_out` 从候选池挑模型，预算填太大 → 只有 `out_max` 装得下的大模型能进池，一批可用免费模型被预筛直接跳过、反而更容易撞 429/0；填太小才会截断。现在各调用点按**实际产出**定预算，不再是全覆盖值：

| 调用             | `max_tokens`                   | 依据                                                                                 |
| -------------- | ------------------------------ | ---------------------------------------------------------------------------------- |
| 大纲（按集数放大）      | 8192 起，每多一集 +1600，封顶 16384     | 大纲字段全在一集结构里，10 集旧值 8192 必断在 `beats`                                                |
| ⑤剧本逐集主轮        | **4096**                       | 单集有 `_max_beats` 天花板，实测完整单集最大 2133 token（中位 ~1050）；降到 4096 让 `out_max=4096` 的模型也进池 |
| ⑤剧本抢救轮         | **8192**                       | 主轮 3 次没出完整 JSON 的集再给一轮，翻倍足够；不再用 16384                                              |
| ②角色档案逐角色 / 分批  | 1600 / `K×1600+400`（cap 12000） | 按单角色 schema 线性放大                                                                   |
| ④美术场景填充        | 2400                           | 按实际产出收紧，不求大                                                                        |
| intake / 时长修剪等 | 4096 / 8192                    | 够用即可                                                                               |

**这是代码内定值，不是配置项**；要改只能改 `webapp/creative.py` 对应调用点（改完需重启 8765）。单集时长配到 150s+ 时逐集预算可能需要调回 8192。

#### 剧本节拍卫生（2026-11-26，确定性、无需配置）

LLM 写长戏时的「复述」和「堆拍」是估时虚高、画面重复的根源，流水线在生成/补拍阶段确定性清洗，四类函数都在 `webapp/creative.py`（改完需重启 8765）：

- **整场去重** `dedupe_scene_flow()`：同一场里**完全重复**的拍只留第一处（相邻与隔几拍都算）。短台词（< 8 字，如「嗯。」）允许重复；台词相同但说话人不同不算重复。实测 EP10 一场 32 拍里有 8 拍是复制。
- **补拍去重** `merge_new_beats()`：补拍端重灾区——模型为凑时长把原动作原文抄回来加一句一个词的台词（「…/ 位置。」「…/ 盒。」），这类拍不推进剧情却把估时算够，合并前先丢掉与已有节拍及本批内部重复的。
- **超拍拆分** `split_oversize_scenes()`：单场拍数超过上限（默认 20）就拆成多个**同 sceneId** 的连续场，`sceneId`/光照/角色/道具字段原样复制 → 美术锚点、场景图、分镜引用全不受影响（等于按机位拆段）。切点尽量落在动作拍上，每段保证有动作拍；纯台词尾段并回上一段。实测 EP10 一场 32 拍把四处地点压进同一置景，拆分后节奏与出图恢复正常。
- **钩子认领跟随** `remap_hook_beat()`：拆场重排场号/拍号后，`hookBeat` 按**节拍对象身份**跟到新位置（不按序号猜）；那一拍被别的修复端删了就原样保留，交回 `_fix_script_gates` 兜底改回 `[1,1]`。

#### 用户任务设定优先（2026-11-10，无需配置，自动识别）

如果 `input.txt`（小说原文）开头带一块**任务设定 / 人物档案**，系统会用**纯代码解析、确定性回填**，不再让 LLM 凭空推断——这些是你写死的确定值，重编只会跑偏（实测把「藏青夹克 + 左眉旧疤 + 档案柜小钥匙 + 34 岁」编成「运动鞋 + 腕表 + 30-35 岁」）。识别格式：

```
书名：门没锁
题材：都市现实悬疑
一句话简介：……

人物简要（投稿简介，非正文）
陆沉：34岁，前刑侦组员，现市局档案科……

人物档案｜样貌·身材·声音·习惯细节
陆沉｜男，三十四岁
样貌：……
穿着：……
声音：……
小动作：……
随身物：……
```

- **顶层**：`书名` / `题材` 覆盖大纲的 `source` / `params.genre`，且在 ①b 世界观锚**之前**生效——`build_bible` 拿到用户写死的题材，「都市现实悬疑」不会被当古装、题材锁方向正确。

- **角色**：`样貌+穿着+随身物`→`persona.appearance`、`小动作`→`persona.habits`、`声音`→`persona.temperament` + `voice` 中文六字段、`姓名｜性别，年龄`→精确 `gender`/`ageRange`、`人物简要`→`persona.identity`。

- **省请求**：设定完整覆盖的角色**跳过 persona 提取 LLM**；唯一仍需 LLM 的是把「声音中文描述」中译英成 TTS 的 `voice.prompt`，**全批合并成 1 次**调用。没写到的角色 / 字段仍走原 `cast_persona_batch` 分批提取，补全率不降。

- **穿透到出图**：③ 圣经卡读到 `persona.briefSource=user_brief` 标记后，把设定原文升级为「逐字照抄、禁止增删配饰鞋履」的权威锁，喂进十视图出图——设定真正锁进人物图，而不只停留在报告。没有设定的角色行为完全不变（零扰动）。

- **性别最高优先级**：设定里 `姓名｜男/女` 是确定值，性别自愈门对它短路，不被 appearance 里的亲属称谓带偏（如「证件夹里夹着女儿的照片」曾把 `male` 误翻成 `female`）。
  
  |     |     |
  | --- | --- |

- **优雅降级**：识别不到设定区（纯正文）→ 全走原分批 LLM，零影响；没配 LLM → 设定照样回填写回。兼容竖线 `|` / 英文逗号 / 阿拉伯数字年龄 / 「外貌·着装·衣着·习惯」等字段别名。

- 回归锁：`output/_tests/_task_brief_test/verify.py`（75/0）。

> 故障转移链按 `config/models.json` 的 `failover.<type>_order`（对话=`llm_order` / 图片=`image_order` / 视频=`video_order` / 漂移检测=`vision_order`）排序；**未配置该 order 时**退化为「默认 profile → 其余有可用 key/环境变量的 profile」。
> 显式 `order` 会覆盖自动派生，且**不校验 key**——因此 `comfyui_local` 等免 key 引擎也能排入顺序（运行时若被设为主模型或排进 fallback，由 `provider_gen.py` 用占位池放行并直接调用本地/内网服务）。
> 主模型超时/失败会自动切下一个；每个模型内部还会轮换 key 池。

### 重启后看不到执行进度（已修，2026-11-06 续修 8）

现象：点「🔄 重启」后任务变成「⟳ 运行中...」，但列表里不显示任何步骤，看起来像卡住 / 没在跑。

原因：`/api/jobs` 默认不返回 `steps`（只有 `/api/jobs?with_steps=1` 才返回，原为六步向导设计），而任务卡片与列表重绘签名都依赖 `j.steps` → 卡片上的「最新步骤」永远渲染不出来，轮询签名也不随步骤变化。重启链路本身没问题，任务在后台正常跑。

已修：任务列表页 / 概览页统一请求 `with_steps=1`；卡片显示「正在执行: <步骤> ⟳ · 共 N 步」，步骤为空时显示「等待首个步骤回传…」；重启成功后自动打开详情弹窗看实时步骤流（六步向导仍用自己的进度面板）。

**注意**：改动在 `webapp/static/index.html`，服务端无需重启。若页面是改动前打开的，需**刷新一次页面（Ctrl+F5）** 才会加载新版 JS；静态页本身是 `no-store`，刷新即生效，不会打断正在跑的任务。

#### 进度是增量静默更新的（续修 9）

进度**不需要刷新页面**：任务列表卡片与详情弹窗每 2s 只把变化的那一小段文字 patch 进去，数据没变时一个 DOM 节点都不动，不会闪、不会丢勾选 / 滚动位置 / hover 的错误详情。

- 列表/概览卡片：`data-progress-for` 定点更新「正在执行 / 最新: <步骤> · 共 N 步」。
- 详情弹窗步骤流：按序号逐条比对，只替换状态变化的一条、只 append 新步骤；重启清空步骤时才整体重置一次。
- 详情弹窗操作区（⏹ 停止 / 🔄 重启续跑）：随任务状态就地切换，只在 HTML 真变了时才写，停止按钮不会每 2s 被重建而打断点击。
- 卡片结构（状态、按钮、层级）变化才整块重绘，步骤推进不会。
- 前端代码升级后，已打开的页面会在空闲时**自动静默同步一次**并回到原页签，无需手动 Ctrl+F5；这只在代码版本变化时发生，与进度更新无关。

> 维护提示：以后改 `webapp/static/` 下的前端代码，必须同时 bump `webapp/static/core.js` 里的 `APP_BUILD` 常量和 `webapp/static/app-build.json` 的 `build`（两者保持一致），否则已打开的页面检测不到新版本。

### 质量门出现 ⊘「未检」而不是 ✓（2026-11-07 续修 10）

`art/art-report.html` 与总报告里的「提示词不含角色名」以前显示 `✓ 未提供 cast.json，本门跳过（视为通过）`——那是**假通过**：`report.mjs` 其实已经把 `--cast` 传给 art 面板，但 `novel-art.mjs render` 分支从不解析它，`gateReport` 永远拿不到角色名。

现在：

- 独立报告由 `server.py` 补传 `--cast`，总报告由 `report.mjs` 按 `needs` 传，门会**真的检查**角色名，命中即 `✗`。
- 确实没给 `--cast` 时，该门显示 `⊘ 未检`，**不计入通过数与分母**，徽章追加「· 未检 1」，`checkup` CLI 同样显示 `⊘`。
- 维护提示：新增依赖外部输入的门，务必给 `gateReport` 传 `skipped` 标记，别再用「跳过（视为通过）」冒充 ✓。

### 分镜报告的两道跳过门不再假绿 ✓（2026-11-11 续修 11）

`storyboard-report.html` 里 `shot-recipe` 与 `char-refs` 两道可选门以前显示 `✓ … 本门跳过（视为通过）`——语义是「未检」却画成绿色通过，和上面 novel-art 那条是同一类假通过。按上面的维护提示，这次在 novel-storyboard 落地对齐：

- `gateReport()` 的 `add()` 加第 5 参 `skipped`；缺可选上游的门 `ok` 仍为 `true`（不拖垮 `validate` 与失败日志），但报告渲染画中性 `⊘`，文案改为「本门跳过（未检，不参与判定）」。
- 徽章与 `checkup` CLI 同步三态：`质量门 17 / 17 · 未检 2`（未检**不计入通过数与分母**，与 novel-art 口径一致）、页头徽章转中性 `partial`、结尾「⊘ 已检全部通过 · 2 门未检（不参与判定）」，不再假称「全部通过」。
- `char-refs` 门把「压根没传」与「挂了 `--char-refs` 但目录不存在／空／角色没出卡」分成两句文案，后者能直接指向 ③ 没出卡。
- 中英 i18n 同步补齐（`char-refs` 英文标签与两条跳过说明原先缺失），`GATE_SKIPS_EN` 旧 key 全量更新；`renderMarkdown` / `validate` 不渲染门清单，无需改。
- 回归：selftest 385/0（新增 28 条三态断言），CLI 与真实 HTML 报告实测 17 ✓ + 2 ⊘。

### 角色漂移检测整批假 fail 的三条根因（2026-11-11 续修 12）

⑩ 报告里出现「圣经卡未展示石刀 / 火纹河石 / 素玉坠 → 配饰漂移 5/5 · 认人依据完全丢失」，
以及「分镜 E01-05-c1 描述是男主陆沉，报告却拿女性角色林玥的圣经卡比对 → 八维全 5/5」。
这两类都不是真漂移，是三条独立缺陷叠加：

1. **提示词写死了样例小说的专属设定**：`character-qc/scripts/core.mjs` 的 `accessory.ask`
   写着「腰间石刀+火纹河石、颈间素玉小坠」，`skin_makeup.ask` 写着「如左额角旧疤」，
   `references/drift-dimensions.md` / `SKILL.md` / `README.md` 也写死沈砚、苏泠。
   `userPrompt()` 把这些 `ask` 逐条拼进 VLM 请求 → VLM 当成所有剧集的必检清单。
   最新 run 335 行结果里 190 行 fail、**158 行由配饰维度触发**、113 行理由直接出现这些物件名。
   修复：维度定义改通用口径；本剧配饰线索由 `buildAccessoryHint(asset)` 从 `asset.json` 的
   `outfits.default.details` 动态提取，`userPrompt(charName, {accessories})` 注入，并明确
   「只是线索、不是必备清单，两图没出现不得扣分」。
2. **帧→角色复用了出图用的「补人」清单**：⑧ `agnes_keyframes.py` 除 `cut.characters` 外还会从画面描述
   文本里按角色名（甚至名字前 2 字）补人最多 2 个，用于「保证服装/长相锁定」；这份 `characters`
   被 `qc_loop.py::build_qc_manifest()` 原样搬进 `qc-manifest.json`。实测 `E01-05 c1` 分镜声明
   `['C01']`（陆沉），但画面写「林玥公寓玄关」→ 地点名把林玥补进来 → ⑩ 拿女性圣经卡比男主帧。
   修复：⑧ 另写 `onScreenCharacters`（分镜声明 / `@角色` 精确注入），⑩ 优先读它；旧 run 无该字段
   才回退 `characters`，已落盘 manifest 仍可用。
3. **判定档只有 pass / warn / fail，缺「无锚点」**：`verdict()` 里 `accessory >= 3` 直接 `level='fail'`
   且该维度权重 2.0。VLM 明知「圣经卡和待检帧都没有某配饰」也没有「不可判定」这一档，只能给 5/5。
   修复：新增 `NO_ANCHOR_RE` + `undetermined` 数组，`note` 含「无可比对锚点 / 两图均未见 / 证据不足」
   等字样的维度不参与 `max`、不进 reasons、不触发配饰硬 fail；结果标 `level='undetermined'`
   （`qc_loop.py::_RANK` 与 pass 同档、不阻断），报告标灰显示「证据不足 N 维（不判漂移）」。
   `systemPrompt()` 同步要求 VLM 在这种情况下给 0 分并写明无锚点，不要猜测。

顺带把 `webapp/board.py` 切镜生成 few-shot 里同类的专属人名/道具（沈砚、苏泠、石刀、素玉坠、
玄衡叟、执法长老、死士首领）换成中性占位与 C 编号——那是给 LLM 的示例，会被照抄进分镜正文。

> 维护提示：任何写进 VLM / LLM 提示词的「举例」都必须中性，或用占位符、或从本剧 `asset.json`
> 动态取；不得把某部样例作品的角色名、道具、伤疤当成全局标准。新增判定档时同步检查
> `qc_loop.py::_RANK`（未知 level 会 KeyError）与报告的 badge CSS。

### 镜头配方卡库 shot-recipes 接入 + ⑧ 出图提示词去写死（2026-11-11 续修 13）

续修 11 里 `shot-recipe` 门一直显示 ⊘「未挂载配方卡库」——因为 `skills/shot-recipes/` 当时没装、`webapp/` 全目录也没有 `--shots`。现在卡库已放到 `skills/shot-recipes/`，接线补齐：

- `webapp/board.py` 新增 `_shot_recipes_dir()` / `_shots_args()`：只要 `skills/shot-recipes/references/cards/` 里有 `.md` 卡，就自动给 `novel-storyboard` 的 **validate（⑦ 切镜闭环）与 render（⑧ 分镜报告）**追加 `--shots <卡片目录>`。卡库没装／目录被移走时不追加，行为零扰动；高级用法 `SHUOHAO_SHOT_RECIPES=0` 关闭、`SHUOHAO_SHOT_RECIPES_DIR` 覆盖目录。
- 实测最新 run：挂上后 `checkup` 第 18 道门从 `⊘ 未检` 变成 `✓ 本批分镜没有引用配方`，未检门数 3 → 2。**「没有引用配方」是诚实结论、不是假绿**：现有流水线 ⑦ 切镜不写 `recipe` 字段，门确实检了，只是没有引用可查。
- **中文提示词兼容（挂卡库的必要前提）**：卡片 `must_phrases` 是英文，而本项目 `frame` 是中文（`frame-prompt` 门就要求中文）。旧门逐条只认英文原词，一旦 cut 引用配方就必挂 —— 「挂了反而被拦，下次就不挂了」。现在 `RECIPE_FIELDS` 增收 `must_phrases_zh`，逐条按「英文原词 **或** 对应中文释义任一原样出现」判定：中文 `frame` 写「过肩取景、前景肩虚化」即过，英文 `frame` 写原词也过，两者都没有才拦。与 shot-recipes 自己的 `checkRecipes`（遇中文提示词跳过并计数）同口径，但这里是**真检**而非放过。
- 回归：novel-storyboard selftest 385 → **390/0**（新增 5 条中文释义断言）；真实卡库 71 张卡 `lint` 20 项全过、`selftest` 244/0，中英必备短语 71/71 一一对应。
- **同批清掉 ⑧ 出图提示词里最后一处写死**：`skills/character-refs/scripts/agnes_keyframes.py` 的 `CHAR_OVERRIDE`（按 C01 写死古装长衫／黑发低束、按 C06 写死宗门弟子群配色）、`CID_NAME` 写死角色表、`cid != "C05"` 判非人，三条全清：`CID_NAME` 改空表、由 `load_cid_map()` 从本剧 `cast.json`／目录动态覆盖（读不到宁可空表也不回退写死名）；角色级额外硬约束改从各角色 `asset.json` 的 `intake.promptLock` 动态读，不声明就不注入；「非人特征」护栏改成通用的「以定妆照为准、不得凭空添加参考图中没有的特征」，不再按编号豁免。通用【服装锁定】与群体多样性护栏保持不变，跨题材零专属词残留。
- **生效边界**：`webapp/board.py` 是后端 `.py`，**需重启 8765**；skill 的 `.mjs` / `.py` 是子进程现读、下次新跑即生效；旧 run 未动、旧报告不重渲染。
- **⑦ 切镜主动按配方卡出分镜：已在下方续修 14 完成**（本次续修 13 只挂卡库，门真检但零引用）。
- 另：`skills/character-refs/scripts/render_keyframes.py`、`fix_char_face_consistency.py` 与 `scripts/` 下若干一次性脚本里仍有按某部戏写死的角色名／场景名，但它们是绑定特定 run 的历史脚本、不在主流水线调用链上，按「只改确认范围」未动。

### ⑦ 切镜按配方卡出分镜 + 配置页开关（2026-11-11 续修 14）

续修 13 挂上卡库后，第 18 道门虽然真检，结论却恒为「本批分镜没有引用配方」——缺的是**生产端**：没有任何代码往 cut 写 `recipe`。本次按确认方案（A 档补全 / 默认开启 / 做配置页开关）补齐整条链：

- **novel-storyboard 新增两个子命令**（复用 `loadRecipes()`，卡解析仍只有一份）：`recipe-index --shots <目录>` 输出纯 JSON 紧凑索引，**只含 `kind: recipe` 的 17 张卡**（技法卡也有 `must_phrases`，不能混进 prompt）；`fix-recipes <sb.json> --shots <目录>` 幂等修补并原子写回，透明打印「N 处引用 · 补 N 处必备短语 · 降级 N 处」。
- **修补纪律（A 档）**：三遍走完 —— ① 白名单（无效 id / 技法卡清引用）→ ② 连排下限复核（segment 内连续同 id 的 run 不够 → 整组降级）→ ③ 中文必备短语补全（只补还活着的引用，追加 `；构图要求：…` 到 `frame` 末尾）。**只碰 `cut.recipe` 与 `cut.frame`，不动 `shot` / `h3Prompt`**（后两者由分镜结构拼成，改了会连锁触发 h3 首行对齐门与台词 `<d>` 对账门）。降级过的 frame 不留补全残句；修不动的一律清引用，**不伪造镜头内容**。
- **`webapp/board.py` 生产端**：`_recipe_index()` 取索引 → `_creative_prompt()` 注入 17 行紧凑索引（`id｜卡名｜格数｜中文必备短语`）与 `recipe` 字段说明（**卡片正文一个字不进 prompt**，正文含具体作品人物／道具／示例帧，塞进去会重演刚清掉的「样例小说写死污染」）→ `_fix_cut()` 白名单透传 `recipe`（原来是白名单重建 cut，不显式透传会被抹掉）→ `_normalize_recipes()` 收敛引用（无效 id、跨场断开、超卡片 `cuts` 上限截断、会被 `_group_segments` 拆段的 run 整组降级）→ `_validate_board()` 入口跑 `fix-recipes`。
- **为什么修补挂在 `_validate_board()` 而不是切镜里**：⑦ 只有「整批重切 3 轮」，配方门一挂就是三倍 LLM 成本且重切不保证修好；挂在校验入口可同时覆盖「全量三轮重切」与「单集重切」两条路径，修补幂等、validate 前零违规才进校验。`_group_segments` 本身**一行未改**：与其撑大段长撞 `segment-cap` 门，不如把跨段的配方组降级。
- **配置页开关**：`recipe_assign`（默认 `1` 开）。`server.py` 的 `DEFAULT_CONFIG` + `_PIPELINE_CFG_KEYS`（续跑快照不丢）、`index.html` 新增「🎬 镜头配方（⑦ 分镜）」卡片、`config.js` 回填/写回/保存提示；`core.js::APP_BUILD` 与 `app-build.json` 同步 bump 到 `20261111-2`。优先级 **cfg > env `SHUOHAO_RECIPE_ASSIGN` > 默认开**；`0` / `off` / `false` 关。底层挂载开关 `SHUOHAO_SHOT_RECIPES` 保持不变（仍自动挂 `--shots`）。**关掉时四个入口全部零扰动**：不注入、不透传、不编排、不修补，新跑分镜与旧版逐字一致；卡库没装时无论开关都自动回落为关。
- **口径不变**：`sizes` / `cameras` 仍只提示不设门，`seconds` 不新设门，配方门逻辑本身未改（只给 `RECIPE_FIELDS` 加了 `kind` 以支持按族筛卡）。
- **回归**：novel-storyboard selftest 390 → **412/0**（新增 22 条索引与修补断言：幂等／白名单／连排／中文补全／不破坏 frame 与 h3 门／降级不伪造）；新增 `output/_tests/_recipe_assign_test/verify.py` **63/0**（配置链、索引、生产端、跨段降级、CLI 端到端、真实 run 只读 checkup 对照）；全量 skill 9/9、webapp node 6/6、python 15 通过 + 2 个长期既有无关失败（`_gateway_contract_test` 的 `ImageResolveError`、`_kf_concurrency_test` 自建 manifest 缺失，与本次改动文件无交集）。真实 run 对照：不挂 `--shots` 为 `⊘ 未挂载配方卡库`，挂后为 `✓ 本批分镜没有引用配方`。
- **生效边界**：`webapp/board.py` / `server.py` 是后端 `.py`，**需重启 8765**；skill 的 `.mjs` 子进程现读、下次新跑即生效；前端改动 bump 构建号后旧页面自动重载。**未推 GitHub、未重启 8765、旧 run 未动、旧报告未重渲染**。

### 角色性别、群演与十视图画面的常见坑（续修 10）

- **角色性别以大纲为准**：`outline.json` 的 `characters[].from` 里写「女主 / 男主」是结构化事实，②角色档案会直接采用，并在 LLM 输出后由 `_fix_cast_gender()` 二次自愈。若发现角色被画成相反性别，先查 `characters/cast.json` 的 `persona.gender` 与 `cast/<角色>/asset.json` 的 `layers.identity.gender`，改对后重跑 ②→③。
- **微距格只放配饰道具**：`outfit.details` 里 `slot:feet` 的鞋靴会被自动排除，不会在十视图底部画出皮鞋/布鞋。direct 模式凑不满 6 格时**不再取模复制同款布**，改用同角色织物 6 种不同角度（纹理/内衬/走线/衣摆/纽扣/色卡）补齐，织物也不足才留「空白背景无物体」panel（详见 Step 7 的 ZONE B 微距区重构条目）。
- **群演成员表 `mob-sheet.v1.png`**：只占 1 张参考图额度。若发现六宫格全是灰格，说明成员图没落盘；新版会在生成后校验每格像素方差，坏表自动作废重拼并给出明确 warn，不再静默登记假成功。
- **③ 圣经卡报「缺英文（en）」**：清中文后会自动补英文兜底；若仍失败，后续 gen/十视图会连环 ENOENT，属正常连锁，先看 `intake-check` 的第一条报错。

### 多任务并发隔离（2026-11-07 全链路自检）

同时跑好几个不同任务是受支持的，隔离靠三层锁，不需要手动排队：

1. **每个任务独占产出目录**：`/api/run` 不带 `output_dir` 时自动生成 `output/run-<时间戳>-<jid>`（秒级时间戳后加 jid，杜绝同秒碰撞）。六步向导、重启、单集重跑、失败镜头重跑这些「按设计复用同一目录」的动作会先抢目录占用锁；**若目录正被别的任务占用，接口返回 409 + 占用者任务 id**，前端直接显示原因，绝不静默串数据。
   - **目录边界（2026-12-03）**：所有收 `output_dir` 的接口统一经 `resolve_output_dir()`——相对路径按项目根拼（不再受服务进程 CWD 影响），绝对路径也只准落在项目目录内，项目根本身不接受。传项目外路径会直接 400，不会在外面临时建目录。
2. **跨进程文件锁**：产出目录内 `.run.lock` 是文件句柄级独占锁（Windows `msvcrt.locking` / POSIX `flock`），进程被强杀会自动释放，不会留下永久锁文件。
3. **服务单实例锁**：`webapp/.jobs/server.lock` 保证同一套 `jobs.db` 只有一个 server 进程。第二个 `server.py` 会在打开数据库、加载任务**之前**就打印提示并退出，避免把主服务正在跑的任务标成 `error` 或双写状态。

配套隔离：

- `config.json` / `config/models.json` / `credentials.json` / `master_key.json` / `cast-intakes/_aliases.json` 的读改写全部加锁并走原子替换（同目录临时文件 + `os.replace`），不会读到半截 JSON，也不会互相丢别名映射。
- 质检门日志 `.gates.jsonl` 由 `SHUOHAO_GATE_LOG_DIR` 指到各自 run 目录；异常堆栈写各自 run 的 `.pipeline_err.log`，全局日志只留一行带 jid 的索引。
- 临时文件 `_reseed_tmp-*.json` / `_mob_tmp-*` 带 job_id + 随机后缀，不会互相覆盖或在 `finally` 里被误删。
- `/api/jobs` 的磁盘探测移到锁外；`steps` 进度回调改深拷贝，避免与轮询线程共享可变 dict。
- 任务状态写库（2026-12-03）：SQLite 仍同步写（权威源），JSON 双保险镜像改为入队后由单后台线程串行落盘——`_save_job` 不再持 `jobs_lock` 做 `os.replace`，长任务每步不再阻塞所有 HTTP 读；同 jid 只写最新快照，进程退出前收尾 flush。
- SQLite 故障不再完全静默：限流写 `.jobs/jobdb-error.log`（30s 一条），排障先看这个文件。
- 配置保存会剔除运行期私有键（stage_plan/output_dir 等）并钳制已知数值键；并发上限 1–32、兜底重启 1–50。浏览器后台标签的轮询自动暂停，切回前台下一轮恢复。
- 前端版本静默同步在**有任务在跑时一律推迟**，不会刷新页面丢掉进度轮询。
- 所有 worker（全链路 / 重启 / 单集重跑 / 失败镜头重跑）都登记 `_thread` 并在 `finally` 里释放目录占用；重启前会确认旧 worker 已死亡，不再用「join 8 秒后无条件放行」制造新旧两路并发。

> 维护提示：新增任何会写产出目录的后台动作，启动时必须 `acquire_run(output_dir, jid, label)`，并在 worker 的 `finally` 里 `release_run(output_dir, jid)`。同一 jid 的内部动作可重入（引用计数），不同 jid 一律拒绝。

> **本次改动需要重启 8765 服务才生效**（旧进程加载的是修复前的代码）。重启前确认任务列表里没有 running 任务；若启动日志出现「已有一个 Web 服务实例在运行」，说明旧进程还没退出，先停干净再启动。

自检还顺带修掉几处历史错位（详见 `INTEGRATION.md` 续修 11）：`character-refs` 细节图曾把裁剪参考登记成不存在的 `hair-cropped` 伪视图，导致 `check` 永远报「已过期」；ComfyUI 参考图上传同名覆盖会让两个任务串脸；`character-refs` 自测里 9 处断言停留在旧设计，现已全部对齐（242 项全过）。

### 一致性工程：锚点串 / 四层验收 / 点名制（2026-11-15）

借鉴《你的 AI 短剧主角为什么第 9 镜就换了张脸》的工程化做法，按 P0 → P1 → P2 落地。**默认零扰动**：不改旧 run、不追加 VLM 请求、不改 ⑩ 原有 fail/pass 判定；新能力由配置开关显式打开。

#### P0 锚点串（唯一来源，全片只写一次）

- `webapp/anchor_spec.py`：40–80 字、四槽位（年龄体型 / 恰好三处面部特征 / 发型 / 服装标志物）、禁「浓眉 / 大眼 / 高鼻 / 瓜子脸」四个高频无效词。结构化唯一来源是 `anchorSlots`，`anchor` 字符串由它确定性生成。

- **中英文冲突的处理**：角色卡 `*.en` 是出图提示词（出图模型吃英文最稳），中文锚点串**绝不注入出图提示词**；只存 `intake.anchor` / `asset.json` 顶层 `anchor`，并把三处面部特征作为线索注入 ⑩ 漂移检测的 L2（VLM 提示词本来就是中文）。
  
  |     |     |
  | --- | --- |

- ③ 生成链在写 intake 前调用幂等修复端 `repair_anchor()`；CLI：`python webapp/anchor_spec.py check|fix <intake.json> [--write]`（`fix` 加 `--write` 才落盘），`selftest` 跑 12 项断言。

- `assetFromIntake()` 把 `anchor / anchorSlots / anchorVersion` 挂在 asset 顶层而非 `layers`，所以不会让已生成视图被判「过期」。

#### P1 四层验收（30 / 30 / 20 / 20，60 分只是及格线）

- 顺序不可颠倒：L1 硬伤（任一项整镜作废）→ L2 一致性 → L3 连续性 → L4 情绪。评分唯一来源 `webapp/qc_layers.py`；L2 直接复用 ⑧/⑩ 已有的 8 维漂移分数，不额外烧 VLM；没有观测的层如实标「未检」。

- ⑩ 在 QC 结论前落 `qc-layers.json`（分层报告 + 抽卡预算）与 `qc-l3-pairs.json`（同段相邻帧 c1-c2、c2-c3… 的成对计划），附在「⑩QC四层验收」步骤里。

- L3 必须两镜并排：确定性预检（人数 / 场景 / 光源变化）在 `qc_layers.py`；VLM 成对检查走 `node skills/character-qc/scripts/character-qc.mjs pair-scan <pairs.json> --frames <帧目录> [--out qc-l3-pairs.result.json]`，结果由 `score --l3` 回吃。默认不跑，`qc_l3_pair_scan=true` 才启用。

- 可选硬门禁 `qc_layer_min_score`（默认 0=关，且需 `qc_fail_action=block`）；`qc_fail_action=report`（默认）永不阻断。
  
  |     |     |     |     |     |
  | --- | --- | --- | --- | --- |

- CLI：`python scripts/qc_layers_cli.py score|pairs|budget|diagnose|selftest`。

#### P2 点名制硬门禁（A10 / A11 / 人物段与点名段分离）

- 三门挂在 `novel-storyboard` 的 `gateReport`，**可选挂载**：`--roll-call` 真检、未挂载标「未检」不假绿；webapp ⑦ 的 `validate` 默认挂 `--roll-call`（`roll_call_assign=0` 或 `SHUOHAO_ROLL_CALL_ASSIGN=0` 可关，关时传 `--no-roll-call`）。
  - **CLI 优先级**（`rollCallEnabledOf()`，纯函数有回归锁）：显式 `--no-roll-call` > `--roll-call` / `--fix` > env `SHUOHAO_ROLL_CALL_ASSIGN` > **默认关**。`--fix` 打开是为了自愈后必须复检三门，否则「修完仍标未检」等于没验证。
  - 默认关是硬约定：手动 `checkup` 只读体检旧 run 时零扰动，新门不得把历史分镜判红（旧 run 不追溯修改）。生成链靠 `board.py::_validate_board` 显式挂 `--roll-call`，不受 CLI 默认值影响。
- `no-vague-crowd`：动作描述不含指向人的模糊量词，词表在 `skills/novel-storyboard/scripts/vague-quantifiers.mjs`（加一个词就多一条拦截；只管人，不管「许多卷宗」这类物件）。
- `cast-roll-call`：含人镜头必须写 `cut.rollCall`（谁 + 画面位置 + 朝向 + `人数：N 人`）。`extras-counted`：群演写明 `×N`，且每类至少 2 个不同变体（mob-sheet 下限由 `min_mob_variants` 控制，默认 2）。
- **每个门都有确定性修复端** `fixRollCall()`：`node skills/novel-storyboard/scripts/novel-storyboard.mjs fix-roll-call <board.json> [--cast cast.json]`；webapp 在 `validate` 之前常驻调用，`checkup --fix` 也可手动自愈。已有合格的人工点名不被覆盖，二次运行零变更。
- 模糊量词没写数量时显式补 `extrasCount=3`（默认值，可人工改）并在变更日志里点名，不静默猜人数。
- ⑧ 关键帧提示词把【人物】段（只写长相/年龄/发型/服装）与【出场点名】段（只写谁 / 位置 / 朝向 / 人数）分开，换机位只改点名段；`frames/E*/manifest.json` 另存 `rollCall` 供 L3 预检。
- `board.py::_fix_cut` 白名单已透传 `rollCall / extrasCount / extrasVariants / extras*` —— 单集重切不会把点名抹掉（历史上 `recipe` 被抹是同一个坑）。

##### 站位派生与相邻镜头连贯（2026-11-25）

解决「⑤ 摆的站位和 ⑧ 关键帧点名各说各话、H3 多图对齐时同一个人在相邻帧换位置」：

- **rollCall 从 blocking 派生**：`roll-call.mjs` 新增 `blockingLayout()`，把走位句里的「甲居左 / 乙居右 / 相向而立」解析成 `角色 → [画面位置, 朝向]`，供 `positionsFor()` / `makeRollCall()` 使用；`fixRollCall()` 透传 `seg.blocking`。只认**屏幕相对词**，世界方位（面朝东 / 北）在无相机朝向时无法换算，不臆造、回落 `POS_CYCLE`。优先级：`blocking` 相对站位 > `cut.frame` 显式方位（首人）> `POS_CYCLE` 兜底。**合格的人工点名仍原样保留**，修复端保持幂等。
- **三套视频 prompt 同步加连贯约束**：`convert-to-agnes.py`（agnesPrompt 源 markdown）、`novel-storyboard.mjs::seedancePrompt`、`board.py::_build_h3_zh` 都在同段**第 2 镜起**注入一行【镜头连续性】——只约束「人物彼此的相对方位、面向与空间位置不变」，画面左右/前后/正侧随新机位重排，不与「换机位只改点名段」冲突。四处常量逐字一致，由 `selftest_video_staging_continuity.py` 锁定。
- **H3 首次读 blocking**：此前 `_build_h3_zh` 完全不消费 blocking，多图对齐只有切点秒数、没有站位文字约束；现在把段走位句并入 H3 提示词的【人物关系与构图逻辑】。
- **⑧ 关键帧同样加独立连贯行**：写在【出场点名】段之外的独立一行，点名段逐字不变、门禁不受影响。
- 回归：`python tests/video/selftest_video_staging_continuity.py`（29 项）+ `node skills/novel-storyboard/scripts/selftest.mjs`（454 项）。旧 run 的已有点名与已生成 prompt 不追溯修改；重跑 ⑦/⑧ 才应用新文案。

#### 抽卡预算与诊断信号

`qc_layers.py` 内置预算表：普通单人 3 / 双人 5 / 群像 3–8 人 12 / 大场面 8 人以上 20 / 特写 4；`diagnose` 自动报三类信号（连续 5 次崩同一处＝那一处写错了、每次崩点不同＝提示词太糊、脸每次不同＝参考图没生效）与超预算提醒（别边抽边改）。CLI：`python scripts/qc_layers_cli.py budget <board.json>` / `diagnose <attempts.json>`。

#### 配置落点、当前门数与生效方式

四个新旋钮写在 `webapp/config.json`（模板 `webapp/config.example.json`）：`qc_layer_min_score`（默认 0=关，且需 `qc_fail_action=block`）、`qc_l3_pair_scan`（默认 false）、`min_mob_variants`（默认 2）、`roll_call_assign`（默认 1=开，另支持 env `SHUOHAO_ROLL_CALL_ASSIGN` 覆盖）。**配置页暂未为这四个键加控件**，需要修改时直接编辑 `config.json`；`/api/config` 是 `cfg.update(data)` 合并写，在配置页保存其他设置不会抹掉手改的键。若要补 UI 开关，按约定需同步 bump `core.js::APP_BUILD` 与 `app-build.json`。

当前 `novel-storyboard` 共 **22 道门**（新增点名制三门位于第 14–16 位）。上文「质量门 17 / 17」「质量门 19 报错」以及「开第 18 / 19 道门」等，都是各自章节记录当时版本的数字，不是当前口径；两份 README 与 `SKILL.md` 已同步为 22 道，且 CLI 注释不再硬编码单门编号（每加一道门编号都会漂移）。

**生效**：本轮改了 `webapp/*.py`（`anchor_spec.py` / `qc_layers.py` / `pipeline_steps.py` / `board.py` / `creative.py`），需重开桌面应用或重启 8765 才在长驻后端生效；`skills/` 下的 `.py` / `.mjs` 与 `scripts/qc_layers_cli.py` 由子进程现读，下次新跑即生效。前端静态文件未改动，`APP_BUILD` 与 `app-build.json` 均为 `20261114-6`，**无需 bump 构建号**。

> 本次改了 `webapp/*.py`，**需重启 8765 服务**才在长驻后端生效；skill 目录的 `.py` / `.mjs` 由子进程现读，下次新跑即生效。前端静态文件未改动，构建号无需 bump。
