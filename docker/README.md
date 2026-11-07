# Docker 部署（可选，本机未安装也不影响使用）

**这台机器上没有 Docker，也没有自动安装。** 本目录外的 `Dockerfile`、`docker-compose.yml`、
`.dockerignore`、`requirements.txt` 只是**定义文件**，放着不占运行开销；日常照旧用
`webapp\start-webapp.bat` 双击启动即可。

一句话区分：

| 场景 | 用什么 |
| --- | --- |
| 自己这台 Windows 上用 | `webapp\start-webapp.bat`（浏览器）或 `start-desktop.bat`（桌面窗口） |
| 搬到服务器 / NAS / 另一台机器 | 本目录的 Docker 定义 |
| 只想免装 ffmpeg | 把 ffmpeg 可执行文件丢进 `<项目根>/vendor/ffmpeg/`，无需 Docker |

---

## 为什么值得留一份 Docker 定义

不是因为本机需要，而是因为它把「运行这套流水线到底依赖什么」写成了可执行的事实：

- `ffmpeg`：`apt install ffmpeg` → 落在 `/usr/bin/ffmpeg`，被 `scripts/runtime_deps.py` 的 PATH 层自动命中；
- `Node.js 22`：从官方镜像整份搬进主镜像（不依赖 nodesource 源，弱网也能构建）；
- 中文字体：`fonts-noto-cjk`，让 PIL 打标签 / 封面在容器里也能正常显示中文；
- `Pillow`：`requirements.txt` 里唯一一条（流水线其余部分纯标准库）；
- 监听 `0.0.0.0`：裸机默认只听 `127.0.0.1`，容器里不放开宿主机就访问不到。

## 构建与运行

```bash
# 1) 准备密钥（该文件已被 .dockerignore 排除，不会进镜像）
cp .env.docker.example .env.docker
#    编辑 .env.docker：填 AGNES_API_KEY、需要时填 CQ_API_KEY / 代理

# 2) 构建 + 启动
docker compose up -d --build

# 3) 打开 http://127.0.0.1:8765
```

不想用 compose 时：

```bash
docker build -t shuohao-studio .
docker run -d --name shuohao-studio -p 127.0.0.1:8765:8765 \
  --env-file .env.docker \
  -v "$PWD/output:/app/output" \
  -v "$PWD/webapp/config.json:/app/webapp/config.json" \
  -v "$PWD/webapp/credentials.json:/app/webapp/credentials.json" \
  -v "$PWD/webapp/master_key.json:/app/webapp/master_key.json" \
  shuohao-studio
```

## 数据落在哪

| 容器内路径 | 宿主机 | 说明 |
| --- | --- | --- |
| `/app/output` | `./output`（绑定挂载） | 所有产物（帧、视频、报告）。**必须挂**，否则删容器即丢片 |
| `/app/webapp/.jobs` | 命名卷 `studio-jobs` | SQLite 任务库。用卷而非绑定挂载：Windows 上绑定挂载 SQLite 易锁表 |
| `/app/webapp/config.json` | 同名文件 | 模型/代理等配置 |
| `/app/webapp/credentials.json`、`master_key.json` | 同名文件 | 加密凭据。**这两个文件必须先在宿主机存在**，否则 Docker 会在该路径建同名目录，启动即报错 |

## 进容器后先自检

```bash
docker compose exec studio python scripts/runtime_deps.py check
```

应当看到 ffmpeg / ffprobe / node / Pillow / 输出目录全部 ✓，且 `容器内运行：是`。
Web 界面的「🧩 运行环境」卡片是同一份数据，点「🔄 复检」即可刷新。

## 常见问题

- **`/app/output` 写不进去**：Linux 宿主上容器以 root 运行，产物属主为 root；改 `chown -R $USER output`，或在 compose 里加 `user: "${UID}:${GID}"`。
- **构建卡在 `pip install`**：国内网络可在 `Dockerfile` 的 pip 行追加 `-i https://pypi.tuna.tsinghua.edu.cn/simple`。
- **容器内出不了网**：`HTTPS_PROXY` 填 `http://host.docker.internal:7890`（Windows/macOS 宿主）或宿主局域网 IP（Linux）。
- **端口被占**：改 compose 里 `127.0.0.1:8765:8765` 左侧端口即可，容器内始终 8765。
- **`ffmpeg 未找到`**：容器里不该出现；若出现了，说明镜像构建时 apt 那步被缓存破坏，`docker compose build --no-cache`。

## 刻意不放进容器的东西

- **Electron 桌面壳**（`webapp/electron/`）：容器没有 GUI，且 `node_modules` 有 300MB+，已在 `.dockerignore` 排除。
- **`scripts/` 下的历史一次性脚本**（`gen_frames_v3.py`、`gen_episode_frames.py`、`gen_props.py`、`gen_scenes.py`、`check_progress.py`）：它们把某个具体 run 的绝对路径写死了，属于早期手工产物，不参与流水线。容器里的关键帧/场景/道具/视频全部由 `webapp/server.py` 直接生成。
