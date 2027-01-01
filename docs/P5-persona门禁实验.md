# P5 · persona 单句门禁实验报告

> 目的：在写任何 persona 流水线之前，先用**一张脸 + 一句话**跑通本地 MuseTalk，用真实帧量化
> "嘴到底动没动"。能对上口型才立项；跑不动、对不上，就明确不立项，别先造流水线再发现机器带不动。
>
> 日期：2026-12-20　机器：GTX 1060 Max-Q 6GB（torch 2.5.1+cu121 / CUDA True）
> 脚本：`scripts/persona_gate.py`　判定阈值：帧间均差 > 0.6、最大帧差 > 2.0、时长差 < 0.35s、差异重心在下半脸中间

## 1. 结论先说

**不通过（FAIL），persona 暂不立项。**

两版输入、两种精度都试了，都跑得出 mp4、时长也对得上，但**嘴唇始终不张合**：下脸是一块会呼吸的"糊块"，
口型不跟音频走。速度上更没法用——4.18 秒的音频要跑 **17–20 分钟**（242–281 倍实时）。

| 轮次 | 输入 | 精度 | 音频 | 推理 | 帧间均差 | 最大帧差 | 重心 (x, y) | 判定 |
|---|---|---|---|---|---|---|---|---|
| A | MuseTalk demo `man.png`（1024×1536 半身） | fp32 | 4.18s | 1176s | **0.147** | 62.0 | (0.47, 0.49) | FAIL |
| B | 同图紧裁成 512×512 方脸 | fp16 | 4.18s | 1013s | **0.296** | 63.0 | (0.49, 0.68) | FAIL |

阈值是 0.6。B 比 A 翻了一倍、重心也从画面正中（0.49，像整帧在动）挪到了下半脸（0.68，位置对了），
说明"裁对了脸"确实有改善，但离"嘴在动"还差一截，**视觉上一眼就能否掉**：四个差异最大的帧并排看，嘴唇全程闭合。

**根因不是对齐**（详见 §4）：把 unet+vae 的 256 原始帧单独留出来量，口鼻区逐对均差 1.338（合成后 0.580），
说明模型输出本身就只是"微张"，而当前 `pytorch_model.bin` 是 MuseTalk **v1.0 的 L1 loss 开源权重**——
仓库 README 自己就说论文那版（GAN + perceptual + sync loss）更好。换句话说：这台机器 + 这套权重，
就算把对齐做到完美，嘴也张不开。

## 2. 数字是怎么来的（不看感觉）

1. `persona_gate.py` 出片后按 5fps 抽帧，只比相邻帧（静态底图 + 只重绘嘴部时，差异只可能来自嘴）。
2. 差异重心用"差异加权坐标"算：落在画面下半部中间才像嘴；落在正中说明可能是整帧抖动或亮度漂移。
3. 判定不通过时把原因写进 `gate.json` 的 `reasons`，退出码 1，不给"假通过"留口子。

补充诊断（`diag_motion.py` / `diag_mouth.py`，25fps 全 106 帧）：

| 指标 | 轮次 A | 轮次 B |
|---|---|---|
| 全帧逐对均差 | ≈ 0.05 | ≈ 0.30 |
| 末帧 vs 首帧 | 0.279（px>8 共 15581） | — |
| 脸区（中段 vs 首帧） | 0.36 | — |
| **口鼻区逐对均差** | **0.008**（等于不动） | **0.424**，最大 1.274（帧 35） |

A 的口鼻区 0.008 是最扎眼的一条：模型确实重绘了下脸（脸区 0.36），但嘴部本身几乎零变化。

## 3. "卡住"的真相（排障记录）

第一轮跑满 15 分钟没有任何输出，GPU 利用率 2%、显存 0 MiB，看着像死锁。实测下来是**三重慢**，不是死锁：

| 阶段 | 实测 | 说明 |
|---|---|---|
| `import librosa` | **≈ 100s** | 本机 `scipy.signal → scipy.stats` 导入链异常慢；`numpy+torch` 8.7s、`cv2` 3.0s 都正常 |
| 加载权重 | 数分钟 | `models\musetalk\pytorch_model.bin` 3.4GB 在机械盘上，且显存被吃到 **6019 / 6144 MiB** |
| 推理 | 27 batch × ≈ 30s | `fp16` 没有提速（30.4s/it vs fp32 30.1s/it），瓶颈不在精度，在 6G 显存 + WDDM 共享内存 |

两处脚本改动（已提交进 `scripts/persona_gate.py`）：

1. `muse_infer()` 从"跑完再收输出"改成**逐行 tee 到 `<out>/muse.log`**，并每 30s 打一行心跳。
   这是这次排障的关键——不然只能看日志空转。
2. 新增 `--float16` 透传 MuseTalk 的 `--use_float16`（6G 机器应该开，但同时暴露了它不是瓶颈）。

## 4. 三层拆开查过：**不是对齐的锅**（本节推翻 §4 旧结论）

第一版报告把原因归给"fork 用 Haar 替掉了 landmark 对齐"。为了验证这条，做了三项独立测量，
结论是**推翻它**——对齐没问题，是模型本身张不开嘴：

| 检查 | 做法 | 结果 |
|---|---|---|
| ① 裁剪尺度 | 打印真实 bbox | 512×512 输入 → bbox `(67,56,446,475)`，即 379×419 的框里 512 图的 74% 是人脸；再按 fork 的外扩规则进 256，**人脸约占 220/256px**，已是 MuseTalk 的标准尺度，不是"把大半身塞进 256" |
| ② 音频特征 | 直接跑 `audio2feat/feature2chunks/get_sliced_feature` | `transcribe` 出 1 段 `start=0 end=417`，特征 **208×5×384**，106 帧拿到 **106 组互不相同**的索引（`[0..9]→[196..205]` 单调推进），**没有被 clamp 成同一帧**；特征本身没问题 |
| ③ 合成 vs 原始 | `pilot/inference_dump.py` 保留 unet+vae 的 256 原始帧，再用原版 `get_image()` 合成回去，两边各量一次 | 见下表 |

| 位置 | 口鼻区逐对均差 | 最大 |
|---|---|---|
| **原始生成帧（256×256）** | **1.338** | 3.008 |
| 合成回原图后（512） | 0.580 | 1.519 |

原始帧的运动量是合成后的 **2.3 倍**——合成（mask 高斯模糊 + 256 上采样到 379）确实又吃掉一半多，但
**关键在原始帧就只有 1.34**：把 256 原始帧的嘴部并排看，嘴唇只是"微张 / 发虚"，不是正常说话的张合幅度。
所以链条是：**模型输出本身就弱 → 合成再衰减 → 成片看起来"嘴不动"**。

### 那为什么模型会弱？

`models\musetalk\pytorch_model.bin` 是 **3.2GB 的 v1.0 开源权重**（没有 `musetalkV15/unet.pth`）。这个仓库自己的
README 就写着：论文里那版用了 GAN + perceptual + sync loss 的模型效果更好，**开源放出的只是 L1 loss 版本**。
L1 版本训练目标偏向"重建得像"，对嘴部幅度本来就保守——表现在画面上正是"嘴几乎不张、边缘发虚"。

顺带一条硬约束：**fp32 已经跑不动了**。`inference_dump.py` 首次用 fp32 + batch 4 在 `vae.decode` 直接
`torch.OutOfMemoryError: ... 0 bytes is free. Of the allocated memory 11.44 GiB`（6G 卡 + 共享内存换页）。
改成 fp16 + batch 2 才跑通（106 帧 / 约 20 分钟）。这也是 A 轮"看着卡住、GPU 只有 2%"的真身：显存打满后在走共享内存。

## 5. 复测路线（按性价比排序）

1. **换权重版本（最该做）**：现在用的 v1.0 L1 权重在原仓库就已注明"不如论文那版"。先确认能不能拿到
   MuseTalk 1.5 的 `musetalkV15/unet.pth`（官方 1.5 发布件，口型幅度明显更好），再跑同一句复测。
   只改权重路径，不动代码，一轮 20 分钟。
2. **换机器（大概率必须一起做）**：≥12GB 显存才敢开 fp32 + batch 8；本机 fp32 已 OOM、fp16 也只能 batch 2，
   速度 20 分钟 / 4.18 秒音频，做成产品不可能。
3. **降低合成衰减**：合成阶段 mask 高斯核现在按 `0.1*边宽` 取（379 宽 → 39px），可以试把核减半、
   或把 256 生成帧用 Lanczos 而不是默认双线性放大，能捞回一部分（原始 1.34 → 合成 0.58 的衰减）。
4. **换方案**：口型交给外部服务，或换更轻的 Wav2Lip 系；代价是形象质量/可控性下降。
5. 修对齐层**不必做**（§4 已验证当前框已到标准尺度，修了也不会让 v1.0 权重张得开嘴）。

在 1 + 2 完成并复测通过之前，`registry` 里 persona 保持 `enabled=False`，工作台不出现该支路。

## 6. 产物

| 文件 | 内容 |
|---|---|
| `output/_tests/persona-gate-demo/result/man_in.mp4` | 轮次 A 成片（4.24s） |
| `output/_tests/persona-gate-demo/gate.json` | 轮次 A 判定（FAIL，均差 0.147） |
| `output/_tests/persona-gate-demo/muse.log` | 轮次 A 完整推理日志（含导入/加载/逐 batch） |
| `output/_tests/persona-gate-crop/result/face_square_in.mp4` | 轮次 B 成片（4.24s，紧裁方脸 + fp16） |
| `output/_tests/persona-gate-crop/gate.json` | 轮次 B 判定（FAIL，均差 0.296） |
| `output/_tests/persona-gate-crop/diag_mouth_strip.png` | 合成后口鼻区四帧并排（35/40/53/72）：嘴唇全程闭合 |
| `output/_tests/persona-gate-crop/diag_raw_mouth_strip.png` | **原始 256 生成帧**口鼻区四帧并排（35/40/46/72）：只是微张，幅度不够 |
| `output/_tests/persona-gate-crop/dump/raw/*.png` | 106 张 unet+vae 原始生成帧（未合成），可复核模型层 |
| `output/_tests/persona-gate-crop/dump/blend/*.png` | 同 106 帧走原版 `get_image()` 合成后的结果 |
| `<本机路径>\pilot\inference_dump.py` | 本次定位用的脚本：留原始帧 + 两边各量一次运动 |
| `<本机路径>\pilot\probe_audio_feat.py` | 音频特征探针：分段、特征形状、每帧索引是否在变 |
| `output/_tests/persona-gate-demo/diag_face_compare.png` | 轮次 A 首帧 vs 中段帧：下脸糊块 |
| `output/_tests/persona-gate-demo/diag_face_diff.png` | 差异热区：集中在下脸一块，形状不随音素变化 |

复现命令：

```powershell
# 轮次 A（默认 demo 脸）
python scripts\persona_gate.py --out output\_tests\persona-gate-demo

# 轮次 B（紧裁方脸 + fp16）
python scripts\persona_gate.py --face output\_tests\persona-gate-crop\face_square.png `
    --float16 --out output\_tests\persona-gate-crop
```
