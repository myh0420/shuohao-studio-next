# 口型同步与对话式 TTS 方案

日期：2026-12-09
适用项目：`E:\mayuh\AI\shuohao-studio-next`

## 0. 先给结论

- **forced alignment 单独不能解决口型**。它只告诉你每个字/音素在音频里的时间，不会改变画面里人物的嘴；它适合做逐字字幕、精确切音，不是口型方案。
- **要改嘴，只有两条路**：对现有视频做 lip-sync（Wav2Lip / MuseTalk / LatentSync 等），或者按台词重新生成视频/用云端对口型。
- **本机是 GTX 1060 Max-Q 6GB + 16GB 内存 + E 盘约 97GB 空闲**。这条配置下：
  - **MuseTalk 1.0 已实测可跑**，FP32、batch_size=1，约 0.48 秒/帧（2.4 fps），6GB 显存占用约 5.8–6.0GB；模型加载约 7 分钟（E 盘机械盘读 3.17GB 权重），加载后单进程连续跑才划算；
  - Wav2Lip + GFPGAN 更稳，但官方许可证仅限个人/研究/非商用，商业短剧不应采用；
  - LatentSync、VideoReTalking 这类 512/高显存方案不建议在本机硬上；
  - SadTalker 本机已经有一套（`E:\mayuh\AI\sadtalker-env`），但它生成的是“说话头”，不适合保留原全景/半身镜头，只适合特写。
- **TTS 商用不要用 ChatTTS**：它是 CC BY-NC 4.0，非商用。你要做可变现短剧，直接排除。
- **本地对话式 TTS 首选 GPT-SoVITS 零样本**：3–10 秒参考音就能克隆音色，推理 6GB 可跑，代码 MIT；但参考音必须是“口语说话”，拿 Edge 播音当参考，克隆出来还是播音腔。
- **最省事的商用路线是云端 TTS + 云端对口型**：不用装模型，按量付费，质量稳定；缺点是持续成本和数据出境/合规要确认。

推荐先做 **1 集、2 个有正脸镜头** 的试点，不要一上来全量 10 集。

## 1. 本机实测约束

| 项目 | 实测 |
|---|---|
| GPU | NVIDIA GTX 1060 with Max-Q Design，6GB 显存 |
| CPU/内存 | 16GB RAM |
| E 盘空闲 | 约 97.5GB |
| 当前 Python | 3.13（项目运行环境）；SadTalker 已有独立 Python 3.10 |
| 现有可复用 | `E:\mayuh\AI\sadtalker-env\SadTalker`、`py310`、torch 2.5.1+cu121 |
| 不适合 | 512×512 高显存 lip-sync、需要 12GB+ 的模型、全量训练 9 个音色 |

结论：**推理可以，训练要克制**。GPT-SoVITS 用零样本推理，不要为 9 个角色逐个微调；Wav2Lip 用现成权重，不要自己训练。

## 2. 口型三条路线

### 2.1 对现有视频改嘴（推荐先试）

| 方案 | 原理 | 6GB 可行性 | 画质/观感 | 工期 | 适用 |
|---|---|---|---|---|---|
| Wav2Lip + GFPGAN | 检测人脸，把嘴部区域改成 96×96 再贴回，GFPGAN 修复 | 最稳 | 中等，嘴部偏软，快速动作/侧脸容易糊 | 1–2 天接进 ⑫ | 先跑通、成本最低 |
| MuseTalk 1.5 | 256×256 人脸区域 latent 修复，保留原片 | 可能 OOM，需降分辨率/半精度 | 比 Wav2Lip 自然，牙齿/口型更好 | 3–5 天 | 质量优先，可接受调试 |
| LatentSync | 512×512 扩散式 lip-sync | 不建议，显存不够 | 最好一档 | — | 换 12GB+ 显卡再考虑 |
| VideoReTalking | 3DMM + 人脸重建 + 重渲染 | 6GB 很紧 | 较好，但流程重 | 5 天+ | 研究/高要求 |
| SadTalker | 音频驱动一张图生成说话头 | 已有环境，能跑 | 只适合特写，会改变构图 | 1 天 | 只做“人物特写口播”镜头 |

**关键限制**：以上都要求镜头里有清晰正脸。侧脸、背影、遮挡、多人同框、脸小于约 96px 的镜头，效果会明显下降；这类镜头应直接跳过，保留原画面，不要硬改。

### 2.2 重新生成视频 / 云端对口型

| 方案 | 是否需要本地装 | 说明 |
|---|---|---|
| 即梦/可灵“对口型” | 不需要 | 上传视频 + 音频，云端改嘴；按量付费，质量通常高于本地 Wav2Lip |
| Hedra / Runway Act-One / HeyGen | 不需要 | 海外服务，效果好，价格/网络/合规要确认 |
| 重新跑图生视频 | 不需要新模型 | 当前 Seedance/即梦链路没有“音频驱动嘴型”的输入，重生成也不会自动对口型；除非换成支持音频驱动的视频模型 |

这条路线适合“成片要直接发布、不想折腾本地环境”的场景；缺点是每个镜头都要传云端，成本和批量效率要算。

### 2.3 forced alignment（只做时间，不改嘴）

- 工具：WhisperX、stable-ts、Montreal Forced Aligner。
- 能做什么：逐字/逐词时间戳，做逐字字幕、精确切音、把长句拆成更细的语音段。
- 不能做什么：不会改变人物嘴型。
- 建议：如果要做“逐字字幕/卡拉 OK 字幕”，加 stable-ts；如果只是口型，跳过它，直接上 lip-sync。

## 3. 对话式 TTS 选型

| 方案 | 本地/云 | 6GB 可行性 | 音色一致性 | 语气自然度 | 授权注意 |
|---|---|---|---|---|---|
| Edge-TTS（当前） | 本地包/微软端点 | 可 | 多音色，但偏播音 | 中低 | 非官方端点，商用条款需自行确认 |
| GPT-SoVITS | 本地 | 推理可，训练紧 | 零样本克隆，9 个角色可做 | 高，取决于参考音 | 代码 MIT；预训练模型/参考音授权要确认 |
| CosyVoice 2 | 本地 | 6–8GB，偏紧 | 零样本克隆 + instruct 情绪 | 高 | 代码 Apache-2.0；模型卡以发布页为准 |
| ChatTTS | 本地 | 可 | 随机音色，不适合固定角色 | 高（口语感强） | **CC BY-NC，非商用**，直接排除 |
| MiniMax / Azure / 火山 | 云 | 不需要 | 多 voice_id，稳定 | 高 | 按量付费；商用授权清晰 |

### 3.1 为什么本地推荐 GPT-SoVITS

- 你的核心诉求是“9 个角色、各有固定音色、说话别像播音”。GPT-SoVITS 的零样本克隆正好解决“固定音色”，不需要为每个角色训练。
- 6GB 显存做推理可以；训练 9 个音色会非常慢，不建议。
- 需要准备：每个角色 3–10 秒干净参考音 + 对应文本。参考音必须是**口语化表演**，不能拿 Edge 播音当参考，否则克隆出来还是播音腔。
- 如果没有真人参考音，可以用 CosyVoice2 的 instruct（“用随意、口语、略带疲惫的语气”）+ 一个中性参考音；但 Windows 依赖更麻烦。

### 3.2 为什么云端更省事

- 不用装 CUDA/PyTorch/模型，不用处理 6GB OOM。
- 多角色 voice_id 直接配，情绪/语速参数成熟。
- 缺点是持续付费、网络依赖、数据合规；如果成片要商用，选有商用条款的官方 TTS，不要用来路不明的免费端点。

## 4. 推荐组合

### 方案 A：本地零边际成本（推荐先试点）

- TTS：GPT-SoVITS 零样本，9 个角色各 3–10 秒参考音。
- 口型：Wav2Lip + GFPGAN，先全片跑，再按镜头跳过无脸/侧脸。
- 对齐：不加 forced alignment，现有 `finalize.py` 的 cue 时间轴已经够用。
- 成本：0 元/集，主要是调试时间；90 秒 720p 在 1060 上预计数分钟级（以实测为准）。
- 风险：Wav2Lip 嘴部清晰度有限；参考音质量决定 TTS 像不像真人。

### 方案 B：商用省事（推荐给要快速发布的版本）

- TTS：MiniMax/Azure/火山官方 TTS，按角色配 voice_id。
- 口型：即梦/可灵/ Hedra 云端对口型，或直接买带口型的视频生成。
- 成本：按分钟/字符计费；不用本地显卡。
- 风险：持续成本、网络、数据合规；批量 10 集要算清单价。

### 方案 C：质量优先的混合

- TTS 本地 GPT-SoVITS（音色可控、零边际成本）。
- 口型云端（补本地 Wav2Lip 的画质短板）。
- 适合“长期做短剧、音色要固定、口型要能发”的情况。

## 5. 接进现有流水线的方式

不改 16 个 Step 的顺序，不加新的大步骤；在 ⑫ 成片内部加一个可选子阶段。

### 5.1 配置

`config.json` 增加（默认关闭，不影响现有任务）：

```json
{
  "lip_sync": {
    "enabled": false,
    "engine": "wav2lip",
    "face_mode": "largest",
    "fallback": "original"
  },
  "tts_engine": "edge-tts",
  "tts_fallback": "edge-tts"
}
```

### 5.2 新增 `scripts/lipsync.py`

统一 CLI，不引入框架：

```bash
python scripts/lipsync.py \
  --video <静音分镜/合集> \
  --audio <audio.wav> \
  --out <lipsync.mp4> \
  --engine wav2lip \
  --face-mode largest
```

- 成功：输出同分辨率、同时长的视频；
- 失败/无脸：原样复制输入，返回 `skipped`，不阻断成片；
- 多脸：默认最大脸；后续可按 `board.json` 的 speaker 指定人脸。

### 5.3 `finalize.py` 的挂载点

当前顺序是：

1. `build_audio()` 合成每句；
2. `plan_clip_timings()` 量实际配音长度；
3. `build_ass()` 生成字幕；
4. `mix_audio()` 混成 `audio.wav`；
5. ffmpeg 烧字幕 + 混音。

口型要插在 **4 之后、5 之前**：

```text
静音视频 + audio.wav
  → lipsync.py（可选）
  → 得到 lip_sync.mp4
  → 再烧字幕 + 混音
```

这样不会把字幕也拿去做口型，避免字幕被模型扭曲；失败时直接用原视频，成片不断。

### 5.4 TTS 适配

`synth_line()` 已经有引擎分支，新增 `gpt-sovits` 分支即可：

- 本地启动 GPT-SoVITS API（默认 9880）；
- `cast.json` 每个角色增加 `ref_audio` / `prompt_text`；
- 请求 `/tts`，返回 wav；
- 失败自动回落 `edge-tts`，不让整集静音。

### 5.5 报告

在「成片」面板每条加一列：`口型：已同步 / 跳过（无正脸）/ 失败回落`。不新增面板，不改变现有 API。

## 6. 试点与验收

先拿当前 run 的 **E01 两个有正脸镜头** 做 A/B：

1. 原片；
2. Wav2Lip + GFPGAN；
3. 云端对口型（如果愿意花一次钱）。

验收只看四项：

- 口型同步：说话时嘴部开合是否跟音节对得上，静态帧是否明显糊；
- 身份保持：脸是否还是原来的人，牙齿/边缘是否崩；
- 字幕：是否仍然只显示台词、时间不漂；
- 耗时：90 秒一集在 1060 上实际跑多久，是否 OOM。

通过标准建议：**主观上“不跳戏”优先于“逐帧精确”**。Wav2Lip 很难做到影视级，但在手机竖屏短剧尺寸下通常可用；如果试点明显糊，直接转云端，不要在 6GB 上硬调 LatentSync。

## 7. 风险与边界

- **多人同框**：lip-sync 默认最大脸，可能改错人；需要按 speaker 绑定人脸，或直接跳过。
- **侧脸/遮挡/快速运动**：检测不到稳定人脸，改出来会抖；应跳过。
- **画质**：Wav2Lip 的 96×96 嘴部在 720p 全屏下会软；GFPGAN 能补，但会增加耗时。
- **授权**：ChatTTS 非商用；Wav2Lip 商用条款按仓库 LICENSE 核实；Edge 非官方端点商用需确认；云端 TTS 选有商用条款的官方服务。
- **参考音版权**：GPT-SoVITS 克隆真人音色，必须有本人授权；不要用影视剧台词做参考音。
- **环境隔离**：GPT-SoVITS / lip-sync 都用独立 Python 3.10 venv，不要污染项目当前 3.13 运行环境；模型和输出放 E 盘，不写 C 盘。
- **不改初衷**：不引入 Web 框架/ORM/DI/React，不拆 `server.py`，不新增可见 Step，不改变 16 Step 顺序和 API 契约；口型是 ⑫ 内部可选子阶段，默认关闭。

## 8. 建议的下一步

1. 先确认这条短剧是否商用、是否接受云端按量付费。
2. 如果接受本地：先装 Wav2Lip + GFPGAN，拿 E01 两个镜头试点；同时准备 1 个角色的 5 秒口语参考音，试 GPT-SoVITS 零样本。
3. 如果试点 Wav2Lip 画质不够：保留本地 TTS，口型转云端；不要在 1060 上继续堆 LatentSync。
4. 试点通过后再改 `finalize.py` 挂载，默认 `lip_sync.enabled=false`，按任务开启。

## 9. 2026-12-09 本机实测（MuseTalk 1.0）

### 9.1 做了什么

- 代码：Gitee 镜像 `https://gitee.com/TF-boy/MuseTalk.git`，落在 `E:\mayuh\AI\MuseTalk`；
- 环境：`E:\mayuh\AI\lipsync-env`（Python 3.10.11，torch 2.5.1+cu121，FP32）；
- 权重：`models\musetalk\pytorch_model.bin`（3.17GB）、`sd-vae-ft-mse`、`whisper\tiny.pt`、`face-parse-bisent`；
- 试点素材：`output\run-1795759960-e4fe72ca\frames\E01-02.mp4` 的前 2 秒，配合同段成片音轨；
- 结果：`E:\mayuh\AI\MuseTalk\pilot\E01-02_lipsync_2s.mp4`（1280×720，24fps，2.08s，带原声）。

### 9.2 三个卡点与处理

1. **S3FD 逐帧检测 2.1 秒/帧**：官方 `get_detections_for_batch()` 在 720p 上会遍历大量 anchor，48 帧要 8–10 分钟。
   - 处理：改为 **Haar 级联 + 每 25 帧采样 + 线性插值**，检测从分钟级降到秒级；生成镜头机位和人物位置基本不动，插值框足够稳。
   - 代码位置：`musetalk\utils\preprocessing.py` 的 `_haar_bbox()`、`_detect_face_bboxes()`。
2. **FP16 反而更慢**：GTX 1060（Pascal）FP16 吞吐很低，`--use_float16` 跑了 18 分钟还没出片；改回 FP32 后 50 帧推理 24 秒。
   - 命令不要加 `--use_float16`。
3. **模型加载 7 分钟**：E 盘读 3.17GB 权重是固定成本。必须 **一个进程加载一次，批量跑完所有镜头**，不能每个镜头起一次进程。

### 9.3 实测数字

| 环节 | 耗时 |
|---|---|
| 模型加载（E 盘） | 约 7 分钟 |
| 人脸检测（Haar + 25 帧采样） | < 1 秒 |
| 推理（FP32，batch=1） | 0.48 秒/帧，约 2.4 fps |
| 回贴 + PNG 落盘 + ffmpeg 编码（2 秒片） | 约 2–3 分钟 |

按 0.48 秒/帧估算：一集 90 秒、25fps 约 2250 帧，纯推理约 18 分钟；10 集约 3 小时，加上加载与编码，**一个通宵可以跑完**。前提是单进程批处理，不能逐镜头重启。

### 9.4 质量观察

- 2 秒样片里，0.2 秒张嘴、1.0 秒闭合，嘴部跟音频有动，边缘没有明显崩，身份保持正常；
- 嘴部区域来自 256×256 裁剪再放回 720p，近看仍有一点软；手机竖屏尺寸可接受，大屏特写需要超分/GFPGAN 后处理；
- 当前只验证了 **单人正脸半身镜头**。多人同框、侧脸、遮挡、快速运动尚未验证，接入时应默认跳过。

### 9.5 结论

- **本地 MuseTalk 能出可用嘴型，但它是“后期改嘴”，不解决音色和台词表演问题**；
- **“所有台词像一个人念”根因在 TTS，不在口型**：Edge-TTS 中文男声只有 Yunxi/Yunjian/Yunyang 三个，C01/C06 共用 Yunxi、C03/C07 共用 Yunjian，6 个男角色必然听起来像同一个人；音高偏移只能改调门，改不了音色；
- 下一步优先级应是：**先换多音色 TTS（GPT-SoVITS 零样本或云端多音色）→ 再按需接 MuseTalk 改嘴**；否则嘴对上了，声音还是同一个人，问题依旧。

## 10. GPT-SoVITS 本地搭建与 C01 A/B（2026-12-09）

### 10.1 落地位置

- 代码：Gitee 镜像 `https://gitee.com/mirrors/GPT-SoVITS.git`，落在 `E:\mayuh\AI\GPT-SoVITS`；
- 环境：`E:\mayuh\AI\gptsovits-env`（Python 3.10.11，torch 2.5.1+cu121，FP32）；
- 权重：`GPT_SoVITS\pretrained_models` 下 v2 的 hubert、roberta、s1、s2G 齐全；
- 辅助模型：`GPT_SoVITS\pretrained_models\fast_langdetect\lid.176.bin`、根目录 `G2PWModel`（g2pW.onnx 约 635MB）；
- 推理脚本：`E:\mayuh\AI\GPT-SoVITS\tools\gsv_tts.py`，支持 `--text-file`、`--ref`、`--prompt-text`、`--config`。

### 10.2 搭建中实际踩到的坑

1. **`setuptools` 被复制坏**：`gptsovits-env` 从 `lipsync-env` 复制时 `backports.tarfile.compat.py38` 缺失，`pyopenjtalk` 导入失败；强制重装 `setuptools==71.1.0` 修复。
2. **`jieba_fast` 在 Windows 无轮子、源码编译失败**：直接把 `site-packages\jieba` 复制为 `jieba_fast`（API 兼容）绕开编译。
3. **`transformers>=4.56` 拒绝在 torch<2.6 上 `torch.load(.bin)`**：本地权重是 `.bin`，在推理脚本里把 `check_torch_load_is_safe` 置空后再导入 GPT-SoVITS。
4. **`fast_langdetect` 缺模型会直接抛目录不存在**：手动下载 `lid.176.bin` 到 `GPT_SoVITS\pretrained_models\fast_langdetect`。
5. **中文前端缺 `onnxruntime`、`opencc`**：补 `onnxruntime==1.16.3`（1.23 在 Python 3.10 + numpy 1.23 下不稳）和 `opencc-python-reimplemented`；`G2PWModel` 从 ModelScope 预下载解压，避免运行时下载 561MB。
6. **GTX 1060 上 CUDA `torch.stft` 直接访问违例（0xC0000005）**：崩在 `_get_ref_spec()` 的 `spectrogram_torch()`。改为 **参考音频频谱在 CPU 计算，再 `.to(cuda)`**；其余 VITS 推理仍在 GPU。这是本机 cuFFT/驱动组合问题，不是 GPT-SoVITS 逻辑问题。
7. **模型加载慢**：E 盘机械盘读 BERT/HuBERT/G2PW 约 5–7 分钟；必须单进程加载一次、批量合成，不能每句起进程。

### 10.3 C01 A/B 结果

- 台词：E01 中 C01 的 4 句（“最后联系什么时候？”“人怎么发现的？”“这邀请函，林玥没跟我提过。”“……归档经手人，是我？”）；
- A：Edge-TTS `zh-CN-YunxiNeural`，`+8%` 语速、`+4Hz` 音高；归一化前 `mean_volume -26.1 dB`、`max_volume -4.6 dB`；
- B：GPT-SoVITS v2 零样本，参考音用 **中文** 4.73 秒样本 `ab\ref_zh.wav`（文本“别急，先把那天的时间线捋清楚，我们一句一句来。”），参考文本与音频逐字一致；归一化前 `mean_volume -20.6 dB`、`max_volume -1.0 dB`；
- 两条都做 `loudnorm I=-16 LUFS` 后再对比，避免“B 只是更响”造成误判；
- 时长：A 12.02s，B 10.42s；B 每句推理约 26–34 秒（不含加载）；
- 客观指标：A 基频均值 159.9Hz、标准差 47.1Hz；B 基频均值 165.2Hz、标准差 30.3Hz。B 的基频起伏更小、语速更快，**是否更自然必须以人耳试听为准，不能只看指标**。

### 10.4 一个必须记住的坑：参考音语言

第一次 B 用了 `E:\mayuh\AI\MuseTalk\data\audio\yongen.wav`。这条 demo 音被 Whisper 判定为 **英文**（`Before I chased a weward gale...`），配上 `prompt_text=""` 去合成中文，结果出现增字、吞字、音素错乱，A/B 不成立。

结论：**中文合成必须用中文参考音**；跨语种零样本在 v2 上不稳定，不能拿英文 demo 凑数。参考音还必须满足：

- 3–10 秒、单人、干声、无背景音乐、无混响；
- 与参考文本逐字一致；
- 音色是最终要用的角色音色，不能是“临时凑合”的 demo。

### 10.5 结论与边界

- **GPT-SoVITS 本地链路已跑通**，能按参考音合成指定台词，单句 26–34 秒，6GB 显存可承受；
- 当前 B 的参考音仍是 Edge 合成音，只能验证“链路和韵律差异”，**不能证明音色已经解决**；要真正解决“所有角色一个人”，需要 **每个角色一段 5–10 秒真人参考**；
- 参考文本为空时 v2 可用，但音质和稳定性不如“参考音 + 精确参考文本”；正式接入应让参考文本与音频逐字对齐；
- 尚未接入 `finalize.py`：先由用户试听 A/B 决定是否全量替换；接入时应 **一次加载模型、按角色批量合成**，并把输出响度统一到 `-16 LUFS`、峰值 `-1.5 dBTP`。