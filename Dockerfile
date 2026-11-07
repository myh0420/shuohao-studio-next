# syntax=docker/dockerfile:1
#
# Shuohao Studio —— 可选容器镜像定义
#
# ⚠️ 重要：本文件只是「定义」，构建/运行需要 Docker，本机并未安装也不会自动安装。
#    日常在 Windows 上直接用 webapp\start-webapp.bat（或 start-desktop.bat）即可，
#    完全不需要 Docker。只有想把整套流水线搬到服务器/NAS/另一台机器时才用它：
#
#      docker build -t shuohao-studio .
#      docker run --rm -p 8765:8765 --env-file .env.docker \
#                 -v "%CD%/output:/app/output" shuohao-studio
#
# 设计要点：
#   - ffmpeg 由 apt 安装到 /usr/bin，配合 scripts/runtime_deps.py 的 PATH 层自动命中；
#   - Node 从官方镜像整份搬进来，避免 nodesource 源在部分网络下不可达；
#   - 中文字体（Noto CJK）预装，PIL 打标签/封面在容器里也能正常显示中文；
#   - 监听 0.0.0.0（裸机默认只听 127.0.0.1，容器里必须放开，否则宿主机访问不到）。

# ── 取 Node 二进制（体积小，不额外装 npm 源） ─────────────
FROM node:22-bookworm-slim AS nodebin

# ── 主镜像 ─────────────────────────────────────────────
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    TZ=Asia/Shanghai

RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        ca-certificates \
        curl \
        tzdata \
        fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

COPY --from=nodebin /usr/local/bin/node /usr/local/bin/node
COPY --from=nodebin /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
 && ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
 && node -v && npm -v

WORKDIR /app

# 先装 Python 依赖，利用层缓存：只改代码时不必重装 Pillow
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY . /app

# 运行时目录（output 建议挂卷，.jobs 是 SQLite 任务库）
RUN mkdir -p /app/output /app/webapp/.jobs /app/logs

EXPOSE 8765

# 健康检查直接打只读接口，不触发任何生成
HEALTHCHECK --interval=30s --timeout=6s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8765/api/jobs', timeout=5).status == 200 else 1)"

# 容器内必须绑 0.0.0.0
CMD ["python", "webapp/server.py", "--host", "0.0.0.0", "--port", "8765"]
