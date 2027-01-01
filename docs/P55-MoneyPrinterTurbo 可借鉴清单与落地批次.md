# P55 · MoneyPrinterTurbo 可借鉴清单与落地批次

> 一句话：它有 7 条做法值得抄（其中 1 条条件触发），5 条不值得抄；值得抄的部分加起来约 **7.2 人日**，按 P56–P60 五批落地。
> 它真正厉害的地方不是功能多，而是**每条设计旁边都挂着一次实测或一次事故**——这一点和我们 P51–P54 的对账方式同源。

---

## 一、这份方案的证据边界

读的是源码，不是 README 的转述。已读全文或大半的文件：

| 文件 | 体量 | 读到的层面 |
|---|---|---|
| `README.md` | 11356 字符 | 全文（功能面、部署、配置优先级、常见坑） |
| `app/services/utils/video_effects.py` | 9.1 KB | 全文（合成裁剪、亚像素缩放、显式位转移除） |
| `app/services/task_artifacts.py` | 3.7 KB | 全文（原子写、分片锁、patch 降级） |
| `app/services/video_orientation.py` | 5.6 KB | 全文（模型固定版本 + SHA256 + 失败降级） |
| `app/services/subtitle.py` | 24.9 KB | 大半（`correct`/`_align`/`_cut_cues`/守卫条件） |
| `app/services/material.py` | 24.2 KB | 前半（发布契约、付费重试、来源白名单、下载心跳） |
| `app/services/video.py` | 97.6 KB | 片段（`_fit_clip_to_canvas`、`combine_videos`、变速与转场顺序、concat 交 ffmpeg） |
| `config.example.toml` | 13.2 KB | 前 1/3（provider 参数族、越界夹取、扣费确认） |

**没读**：`app/services/task.py`（91 KB 流水线主体）、`voice.py`（167 KB，11 家 TTS）、`video_project.py`（37 KB，场景级产物复用）、`cli.py`、`docs/video-projects.md`。

这些只在「待核」里提一句，**不作为任何结论的依据**。方案里出现的每个判断，都能顺着函数名回到上面已读的文件。

---

## 二、七条要借

### B1 · 画幅适配双模：cover 填满 / contain 留边（P56，0.5 人日）

**它的做法**
`video.py::_fit_clip_to_canvas` 把「把任意片段塞进目标画布」拆成两种模式：

- `cover`：取 `max(宽比, 高比)` 缩放，并对结果 **`ceil`**——先保证一定盖满画布（浮点误差也不能留缝），再把多出来的部分上下/左右**对称**裁掉；
- `contain`：取 `min` 等比缩小、居中，剩下的交给黑底。

黑底也不白给：`video_effects.py::OpaqueCompositeVideoClip` 用不透明底色帧直接铺（「填一行再复制到每一行」，1080×1920 单帧底色开销压到 1 ms 以内），**不生成整帧透明遮罩**。

**我们的现状**
`webapp/lanes/cut.py:626` 只有一种：

```
scale=w:h:force_original_aspect_ratio=decrease,pad=w:h:(ow-iw)/2:(oh-ih)/2,setsar=1
```

这是 `contain`。所以横屏素材进 9:16 成片，必然上下两条黑边——短视频平台上这是最刺眼的一种「不专业」。更隐蔽的是 `_c2_needs_filter`（`cut.py:572`）的判据只含尺寸 / SAR / 帧率 / 旋转，**没有 fit 维度**：同尺寸但 fit 不同时，它不会认为需要重编码。

**怎么落**
- 新参数 `cut_fit`：`contain`（默认，保行为）/ `cover`；
- cover 串：`scale=w:h:force_original_aspect_ratio=increase,crop=w:h:(iw-ow)/2:(ih-oh)/2,setsar=1`，宽高先取偶数（`yuv420p` 奇数裁剪会出问题）；
- `_c2_needs_filter(..., fit)` 增一个入参：cover 且有裁切时必须套滤镜；
- `precheck` 里把 fit 写进文案，提交前就能看见。

**判据**：4 组画幅（16:9→9:16、9:16→9:16、1:1→9:16、4:3→16:9）各出 1 段；cover 四周 2 px 边框不是纯黑（亮度方差 > 0）、主体居中；ffprobe 尺寸精确、`sar=1:1`；同一份 ranges 在两种模式下时长误差 ≤ 1 帧；全量回归 95 项不退化。

---

### B6 · 来源记录白名单：脱敏靠「写的时候只写允许的字段」（P56，0.4 人日）

**它的做法**
`material.py::_material_source_record` 不是拿记录去洗，而是**按白名单重建一条**：`provider / local_file（只留文件名）/ duration / search_term / asset_id / source_page / creator / rendition`。注释写得很直白：「避免用户目录或 Docker 挂载路径进入任务文件」。日志侧同理——只写 `vid-<hash>.mp4`，因为「下载地址可能带签名或密钥」。

**我们的现状**
现在是事后正则：`.tmp/p46_mask_docs.py` 拿规则去洗已经写出去的文档。而 `run-manifest` / `t4.json` / 报告类文件里仍然写着绝对 `output_path`——换台机器、发给别人、贴进 issue，目录结构和用户名就一起出去了。

**怎么落**
和 B2 合并成一个新模块 `webapp/lanes/artifacts.py`：
- `public_record(kind, **fields)` 只放行白名单键；
- 路径统一「相对项目根 + 8 位摘要哈希」；
- `t4.json`、manifest、报告类 JSON 全部过它。

**判据**：产物类 JSON 里 grep 盘符 / 用户名 / 系统用户目录为空；同时信息量不减——相对路径 + 哈希仍能定位到具体帧或片段。

---

### B2 · 产物发布契约：临时文件 → 完整校验 → 原子改名（P57，1.0 人日）

**它的做法**（两条，都是「进程随时会死」的产物）

1. `material.py::save_video`：先写 `.vid-<hash>-*.mp4`，**完整解码校验通过才 `os.replace` 发布**；校验期间不发布，失败只删临时文件——「失败下载不能毒化这个或其它并发任务的缓存」。
2. 删失效缓存前比对 `(st_dev, st_ino, st_size, st_mtime_ns)`——「不要删掉另一个 worker 在本次校验期间刚发布的有效替换」。这一句是并发场景里最容易漏的一手。
3. `task_artifacts.py`：同目录临时文件 + `fsync` + `os.replace`；锁不是一把大锁，而是 **256 个分片 RLock 按 task_id 散列**（锁表不随任务数增长）；`patch` 失败只告警、不阻断主流程。

**我们的现状**
- `webapp/lanes/talk.py:226::_fresh` 只判 `exists / size>0 / mtime 比 deps 新`——**没有内容校验**；
- `talk.py:657::_write_t4` 直接 `write_text`：进程被杀就留半个 JSON，下一次 resume 把它当「已完成」；
- `cut.py:621-623` 每轮先删光 `parts/*.mp4`，续跑语义是「重切」而不是「复用 + 校验」。

**怎么落**
`artifacts.py` 提供三件：`atomic_write_json(path, obj)`、`publish(tmp, final)`、`validate_frames(frames_dir)`（按清单核帧数 / 尺寸 / 可解码）。`_fresh` 升级成 `_fresh(target, deps, validate=fn)`：先过便宜判据，再过 `validate`；**validate 失败按「未完成」处理，不报错**——否则一次磁盘抖动手动修一下就能续跑。

**判据**：三例故障注入——写 `t4.json` 时 kill、把 `frames.json` 改成空对象、删掉 10 张 jpg——resume 必须自己补渲，而不是直接出片；并发两任务写同目录时，先完成者的产物不被后完成者删除；单测 ≥ 40 项。

---

### B3 · 批量清单：先全量预检，再逐条跑，末了统一汇总（P58，1.5 人日）

**它的做法**
`cli.py --batch-file` 接 UTF-8 JSON 数组或 JSONL，**≤100 条、≤1 MiB**；所有条目在**第一条启动前**完成参数与本地文件预检；单条失败不阻塞后续；结束输出统一 JSON 汇总；清单内的相对路径以**清单目录**为基准。配置优先级也明确：命令行显式参数 > 配置里的 UI 保存值 > 内置默认——而且「其余生成设置不沿用 UI」，避免隐式状态。

**我们的现状**
只有 `POST /api/run` 单条，同一 `output_dir` 重复提交直接 409。批量只能人肉一条条点。`creative_cast` 里那个「批量」是提示词层面（一次补全 N 个角色档案），不是任务层面。

**怎么落**
`POST /api/run/batch`，两阶段：
- phase-1：逐条复用既有 `precheck`，出 `ok/fail` 明细（fail 带原因码：参数错 / 目录占用 / 渲染失败 / 合成失败）；
- phase-2：按 `cut_workers` 串行或并发跑，每条落 `batch/summary.json`（jid / 状态 / 墙钟 / 失败码）。

**判据**：30 条清单（含 3 条坏参数、2 条重复 `output_dir`）→ 预检阶段就报出 5 条、其余 25 条跑完；汇总 JSON 字段齐全且能直接喂回下一轮——只补失败条目重跑，成功条目不重渲。

---

### B4 · 原稿对齐 ASR：用稿子校正，而不是信 ASR 断句（P59，2.0 人日）

**它的做法**
`subtitle.py::correct` 的思路是「**稿子的每一行**去拿 cue 的时间」，而不是拿 ASR 的分句当字幕：

- 相似度 = `1 - Levenshtein / max_len`，阈值 **0.8**；
- 跨 cue 合并只在「合并后相似度确实变高」时才做；
- 一条 cue 里同时装着本行和下一行开头时，`_cut_cues` **按字符比例**切时间（不是按 cue 中点）；
- 三重守卫：并列相似（tie）不切、每条稿行必须「起头像它的 cue」、切割后不许任何一条的匹配变差——任一不过就**整体回退原始转写**（宁可不切）；
- whisper 侧参数：`word_timestamps=True`、`vad_filter=True`、`min_silence_duration_ms=500`、`initial_prompt`、`beam_size=5`。

**我们的现状**
`scripts/asr_transcribe.py:169-173`：

```python
model.transcribe(audio, language=..., beam_size=a.beam,
                 vad_filter=True, vad_parameters={"min_silence_duration_ms": 300},
                 condition_on_previous_text=False)
```

没有 `word_timestamps`、没有 `initial_prompt`、没有原稿对齐。talk 支路的字幕是「配音句轴直接当字幕轴」（T5 复用 drama 的 `build_ass`），一旦换成自带音频 / 真人配音，就没有可靠时间轴了。断行也只有字数上限（`scripts/finalize.py:899::_wrap_ass_text`，横屏 16–20 字 / 竖屏 10–12 字），没有「数字和单位不许拆、书名号引号不许拆」这类语义规则。

**怎么落**
- **速赢子项（0.2 天）**：先加 `word_timestamps=True` + `initial_prompt`（人名表 / 书名表）。专有名词识别率立刻改善，不动任何既有链路——我们有几百万字的小说人物名，这一项性价比最高。
- 主体：新 `scripts/subtitle_align.py`，中文标点集复用 `talk_core.split_sentences`，相似度用字符级 Levenshtein，输出 SRT / ASS 两种；`reverse` 支路可选挂载「按稿上字幕」。

**判据**：3 段已知文本的音频，故意制造 2–3 处错字与漏标点，对齐后每条稿行时间误差 ≤ 0.25 s（人工标 20 个锚点）；不出现零长度字幕、不出现「一条稿行吃掉后面三条」的错切（把 MPT 那套边界样例改写成中文版做回归）；单测 ≥ 60 项。

---

### B5 · 长阻塞阶段的心跳与阶段化进度（P60，0.8 人日）

**它的做法**
`material.py::_DOWNLOAD_HEARTBEAT_SECONDS = 15.0`：流式下载期间本来一句日志都没有，于是「超过 15 秒还没下完就记一行已下载大小与速度」，而「间隔内完成的小文件不产生额外日志，避免刷屏」。配置侧用「无数据超时 + 总时限」双约束，事件会重置 idle 计时。`combine_videos(progress_callback=...)` 让合成阶段能对外吐百分比。

**我们的现状**
`webapp/job_runtime.py:342::_publish_progress` 只在子进程输出命中 `[i/N]` 正则时更新。T4 的 69 帧渲染、T5 的 ffmpeg 合成都是黑箱：90 秒长片中间十几秒没有任何进度变化，看起来就像卡死。

**怎么落**
- `scripts/scene_render_pw.js` 每 N 帧输出一行 `PROGRESS i/N`（现在是渲完才吐一行汇总）；
- T5 的 ffmpeg 加 `-progress pipe:1`，解析 `out_time_ms` 折算 percent；
- `_publish_progress` 兼容「帧/秒」两种口径，percent 单调、阶段内不回退，T5 的 percent 不混进 T4 的帧数口径。

**判据**：90 s 长口播，前端 progress ≥ 6 次更新、间隔 ≤ 10 s、percent 单调不回退；心跳日志量可控（小文件不刷屏）。

---

### B7 · 生成类 provider 的付费安全三件套（P60，1.0 人日，条件触发）

**它的做法**
- `_save_generated_video_with_retry`：下载抖动**只在同一个 URL 上**退避重试，注释写明「重新生成一次远端任务的代价是再付一次费」；
- `save_video`：付费素材用稳定标识查本地缓存，**只有缓存缺失才调用会扣费的取链接口**；
- 配置里 MuAPI / useapi / 爱给 都要求显式确认（`confirm_aigei_charge` / `--confirm-aigei-charge` / WebUI 每次确认），各 provider 的 `min/max duration` 越界先 clamp 再提交。

**我们的现状**
`scripts/provider_gen.py` 有 budget / 队列等待与重试，但语义是「等网关」，不是「已付费的结果只重试下载」；`scripts/keypool_ledger.py` 记账，但没有「扣费前必须人工确认」这道门。

**怎么落**（只在真要接一家按次计费的模型时才做）
`paid_job_id` 落盘 + `resolve_url()` 仅缓存缺失时调用；`precheck` 返回 `cost_estimate` 与 `needs_confirm`；未确认的付费请求直接 422 且不出网。

**判据**：mock provider 让「生成成功但下载连续 500」两次 → 断言只发生 1 次生成、2 次下载；未带确认的请求 422，日志里没有出网记录。

---

## 三、五条不借

| 条目 | 它的做法 | 为什么不借 | 可以留下的那一半 |
|---|---|---|---|
| **N1** MoviePy 当合成层 | 转场、缩放、字幕合成全在 MoviePy 里 | 它在**给自己打补丁**：`_ZOOM_MAX_SCALE=1.2` + 浮点 EXTENT 裁剪，是因为整数裁剪边界会按不同步长跳动、画面抖；`OpaqueCompositeVideoClip` 是为了绕开每帧 int64→uint8 与整帧 alpha 合成（1080×1920 单帧省约 8 ms）；`slidein` 弃用内置改显式位移，因为「逻辑上应用了转场，但画面几乎看不出变化」。我们在 canvas + ffmpeg 上已是 33 ms/帧量级（P54：253 帧 8.3 s） | 两条结论：缩放必须走亚像素；转场必须能被**像素判据**验证，不能只看「参数已应用」 |
| **N2** 十几家文生视频 / 文生图 provider 全接 | 一个 `video_source` 开关覆盖十几家 | 配置面爆炸、计费不可控、合规不确定；三条支路缺的不是「更多模型」，是「画面可控」 | 那套「每 provider 一组 min/max duration + poll + run_timeout + 明确计费」的参数族写法，接第一家时照抄 |
| **N3** 跨平台一键发布 | 生成完直接上传 TikTok / IG / YT Shorts | 账号授权、平台 ToS、外发合规，且**不可撤销**——出问题不是重跑一条任务能收回的 | 退一步做「发布包」：标题/文案/标签 + 封面 + 成片落在目录里，人手动发，零授权 |
| **N4** khatt 文字整形 | 阿拉伯字母连写 + 天城文 OpenType | 中文没有连写整形，整层引进来是纯负担 | 「先查字体有没有这些字形，缺了就回退并明确告警」——中文生僻字、emoji 混排同样会静默吞字 |
| **N5** 库存素材库 + 横倒方向检测 | Pexels/Pixabay/爱给 + 24 MB ONNX | 我们画面是自绘图板，不采外部素材；方向检测只为「外部素材可能横拍」这个不存在的场景付费 | `video_orientation.py` 的工程写法：模型固定 revision + 大小与 SHA256 双校验 + `lru_cache` + 加载失败就降级（「只在显示尺寸上检查」），不因辅助模型挂掉而中断主流程 |

**四条不借的共同点**：它们解决的是「素材从哪来、发到哪去、多语言怎么办」；我们缺的是「画面可不可控、产物可不可信」。不是同一层问题。

---

## 四、批次编排

| 批次 | 内容 | 人日 | 为什么排在这 |
|---|---|---|---|
| **P56** | B1 画幅双模 + B6 来源白名单 | 0.9 | 不动数据结构，先拿观感与可分享性——两条都不到 1 天 |
| **P57** | B2 产物发布契约 | 1.0 | 把 resume 从「看 mtime」变成「看内容」；后面批量与长片都依赖它 |
| **P58** | B3 批量清单 | 1.5 | 产能：多集 / 多平台一次投，失败隔离 |
| **P59** | B4 原稿对齐 ASR | 2.0 | 唯一引入新能力的一批（自带音频也能上准字幕），单独放 |
| **P60** | B5 阶段心跳 + B7 付费安全 | 1.8 | 长片可观测 + 接外部付费模型的安全壳 |

**顺序不是按价值排的，是按依赖排的**：B6/B1 独立；B2 是 B3 的地基；B4 自成一批；B5/B7 是「锦上添花 + 有条件才用」。

---

## 五、和现有账本 / 取证体系的接口

这批不改任何既有账本口径，只往里面加字段：

- `submit_timing` 的 11 段不动；B5 加的是**阶段内** percent，不新增段；
- `t4.json` 加 `validate`（帧数/尺寸核对结果）与 `public`（相对路径 + 哈希）；
- `run-warnings.json` 的口径不变：新模块失败一律降级成 warning，不允许把「叠不上 / 校不准」吞成成功（P54 那次 `hud_overlay` 导入失败就是被兜底吞成 warning 的教训，反而说明这个兜底要保留、但要能看见）；
- 新单测沿用 `tests/lanes/selftest_*.py` 的写法，每批一个文件、项数进总账。

---

## 六、未决问题（需要拍板）

1. **cover 要不要成为竖屏默认**？会改变既有成片观感，建议先做一次 A/B 截图对比再定，代码里先默认 contain。
2. **批量清单走 HTTP 还是 CLI 文件**？前者贴合现有 `/api/run`，后者贴合它的 `--batch-file`；两边都做等于两套语义，选一个。
3. **B4 先只做「ASR 参数速赢」还是直接做完整对齐**？前者 0.2 天、当天见效；后者 2 天、要动字幕链路。
4. **B7 的确认门是否复用 `keypool_ledger` 的账本口径**？复用能省一套记账，但会把「配额」和「付费确认」两件事绑在一起。

---

## 附：这个仓库最值得抄的「元做法」

不是某个函数，而是注释的写法——几乎每个非显然的决定旁边都挂着**一次实测或一次事故**：

- 「MoviePy 内置 SlideIn 在这条处理链里不稳定，会出现『逻辑上应用了转场，但画面几乎看不出变化』」；
- 「不能先把裁剪宽高转换为整数：缩放比例连续变化时，整数边界会按不同步长跳动」；
- 「重新生成一次远端任务的代价是再付一次费」；
- 「不要删掉另一个 worker 在本次校验期间刚发布的有效替换」。

这和我们 P51–P54 的对账方式是同一种东西：**结论必须能落成一个数字或一张图**，否则就只是意见。差别只在于他们把这句话写进了代码注释，我们写进了 `docs/Pxx-*.md` 的脚注。

