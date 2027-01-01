# Chromium 场景渲染 POC（talk 美术升级的技术验证）

> 目的：证明"用 HTML/Canvas 场景替掉 PIL 静态图板"这条线在本机**能跑、还能跑得快**——
> 不依赖 github、不下载浏览器内核，用本机已有的 Chrome + playwright + ffmpeg + edge-tts。
>
> 日期：2026-12-20　脚本：`scripts/scene_render.py` + `scripts/scene_render_pw.js`
> 产物：`output/_tests/chrome-scene-pw/`（推荐口径）、`output/_tests/chrome-scene/`（兜底口径）

## 1. 本机底子（实测）

| 项 | 结果 |
|---|---|
| **playwright** | **装在 `<本机路径>\node_modules\playwright`，v1.64.1**，可直接 `require`，且能驱动系统 Chrome（`executablePath` 指过去即可，不用 `ms-playwright` 内核缓存） |
| Chrome | `<本机路径>\Application\chrome.exe` |
| Edge | `<本机路径>\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`（备选） |
| node / npm | v22.23.2 / 10.9.8 |
| python playwright | 两套解释器都没装（不需要，走 node） |
| github.com:443 | **不通**（`git ls-remote` 21s 超时）→ `npx github:doorlessai/...` 这条路走不了 |
| api.github.com | 通（可读元数据，拉不了代码） |

## 2. 三条渲染通道（同一条 HTML 场景，三种驱动方式）

场景约定：`scene.html` 暴露 `window.drawAt(t)`，**时间是入参、不是动画进度**，
所以同一 t 永远同一张图——帧不会因为机器卡顿而漂，也不会有"截到半帧动画"的问题。

| 通道 | 做法 | 实测速度 | 60 秒片子（1800 帧）预计 |
|---|---|---|---|
| `chrome`（兜底） | 每帧一次 `chrome --headless --screenshot`，`?t=` 传时间 | **≈11.5 s/帧** | **≈5.7 小时**（不可用） |
| `playwright` + PNG | 常驻一个 Chrome，`page.evaluate(drawAt)` + 截图 | **344 ms/帧** | ≈10 分钟 |
| **`playwright` + JPEG(q94)** | 同上，截图格式换 JPEG | **197 ms/帧** | **≈6 分钟** |

单帧开销拆解：PNG 编码 + CDP 传 ~2.5MB 位图是主要成本；换 JPEG 后 247ms→76ms（同分辨率基准测试），
整条流水线含写盘约 197ms/帧。q94 在深色底 + 中文大标题上目视无可见色块，可以接受（成片还要再经 h264 编码）。

```
python scripts\scene_render.py --audio <wav> --out <dir> --fps 30 --size 1080x1920 \
       --renderer playwright --shot jpg
```

## 3. 验证结果

| 指标 | 实测 |
|---|---|
| 画幅 / 帧率 | 1080×1920 / 30fps |
| 帧数 | 125（4.176s 音频） |
| 渲染耗时 | **24.7s**（197ms/帧，首帧含 3.6s 冷启动） |
| 成片 | `scene.mp4` 0.36MB，h264+aac，4.167s，与音频对齐 |
| 画面 | 宋体大标题 + 金色 kicker + 时间码 + 底部进度线 + 暗角；**波形条按真实音频包络绘制**（句中的静音段能看出来） |

即：**同一套场景代码，速度从 5.7 小时压到 6 分钟**，中间没装任何新东西。

## 4. 结论

1. **能力到位**：排版、运动图形、音频驱动、逐帧确定性全都验证过了，替掉 PIL 图板没有技术障碍。
2. **速度到位**：197ms/帧意味着一条 60 秒口播 ≈6 分钟渲染，和现在 talk 整条流水线（几十秒到两分钟）比是慢，
   但属于"可以挂着跑"的量级，而且这一步能并行（多条片子同时渲）。
3. **依赖干净**：Chrome 是系统自带的，playwright 是隔壁 VoiceStudio 项目已经装好的——我们只是引用，
   没有往项目里塞 node_modules。若哪天那个目录被清理，`--renderer chrome` 仍能兜底（慢但能出）。

## 5. 下一步

- [x] 接进 talk 的 T4/T5：已加 `talk_render=pil|html` 开关，九类板全部场景化
      （见 `docs/P6-talk美术升级.md`；T5 按 `frames.json` 的 `mode` 在 concat 与 image sequence 之间切换）
- [ ] 把场景抽成"版式 + 数据"的模板：`scenes/*.html` + `json` 数据，参考 explainer-video 的 132 模板分类
      （Vox 式地图、3B1B 式公式、Kurzgesagt 式图标阵列），抄结构不抄代码
- [ ] 字幕继续沿用现有 ASS 口径（`build_ass` 的比例式字号），场景层不做字幕，避免两套排版打架
- [ ] 若要做 3D（Three.js），需要本地已有 three 的副本或自己内联——github 不通，CDN 也不通，
      现阶段先用 Canvas 2D 把版式吃下来

## 6. 接进流水线后的实测（比 POC 更快）

| 场景 | 帧数 | 耗时 | 每帧 |
|---|---|---|---|
| 16:9 1920×1080 / 37.1s | 1113 | 102.3s | **92ms** |
| 9:16 1080×1920 / 37.1s | 1113 | 105.8s | **95ms** |

比 POC 的 197ms/帧又快一倍，原因是场景换成 talk 的图板后每帧绘制指令更少
（POC 每帧要画 56 根波形条 + 逐字打字机）。launch 冷启动约 3–4s 一次性摊掉。

`--shot jpg` 仍是默认：PNG 只适合"封面帧"这种单帧要零压缩痕迹的场合（约 3 倍耗时）。

## 7. 通道可用性：`--probe` 与 `find_chrome()`

后面把 `talk_render` 的默认值从 `pil` 改成 `auto`（本机能起 Chrome 就用 html，否则回落
Pillow），为此补了两块：

- **`scene_render_pw.js --probe`**：只做「playwright 能加载 + Chrome 能起来」，不渲任何帧，
  成功打印 `probe ok: <chrome 路径>`。比"检查文件在不在"可靠——playwright 可能装在别的项目里
  （本机是 `<本机路径>\VoiceStudio\node_modules`），Chrome 也可能只装了 Edge。
  注意 probe 分支必须在解析 `--html/--out` **之前**，否则 `path.resolve(undefined)` 直接抛。
- **`scene_render.find_chrome()`**：替换掉写死的 `<本机路径>\...\chrome.exe`。
  查找顺序 `SHUOHAO_CHROME` / `CHROME_PATH` → Windows（LOCALAPPDATA、Program Files、
  Program Files (x86)）→ macOS `/Applications/...` → Linux `/usr/bin/google-chrome*`、
  `/usr/bin/chromium*` → PATH。换机器/换用户不用改代码，便携版用环境变量指定。
  `scene_render_pw.js` 的 `--chrome` 默认值也读同一组环境变量。

T4 的实际决策逻辑：`auto` → probe → `html` 或 `pil`，回落时在任务 warnings 里写明原因
（"html 通道不可用（缺 node / 找不到 Chrome / playwright 加载失败），已回落 Pillow 静帧；
版式齐全但镜头内没有生长/数数动画"）。pil 通道的 12 类板都有专属静态版式，
流程/动线/指标三块也已在 `talk_render.py` 里实现，回落不再"退化成大字板"。


