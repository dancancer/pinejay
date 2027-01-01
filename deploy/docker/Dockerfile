# 在仓库根目录构建：docker build -f deploy/docker/Dockerfile -t pinejay .
FROM node:24-trixie-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json web/.npmrc ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# 已发布的 RawLab 要 glibc 2.39，Debian 12 里打不开，所以用 Debian 13
FROM python:3.12-slim-trixie

# exiftool 认得的相机和格式最全；ffmpeg 用于读取视频信息和抽取封面；
# RawLab 的命令行程序没有这两个图形库就打不开，它的发布包里也不带
RUN apt-get update \
 && apt-get install -y --no-install-recommends libimage-exiftool-perl ffmpeg libegl1 libgles2 \
 && rm -rf /var/lib/apt/lists/*

# Intel / AMD 核显转码版用 compose.vaapi.yaml 构建，它会把 VAAPI 设为 1；平时留空，不增大默认镜像
ARG VAAPI=
RUN if [ -n "$VAAPI" ]; then \
      apt-get update \
      && apt-get install -y --no-install-recommends va-driver-all \
      && rm -rf /var/lib/apt/lists/*; \
    fi

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
ENV UV_LINK_MODE=copy UV_NO_CACHE=1 UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/opt/pinejay

WORKDIR /src/server
COPY server/pyproject.toml server/uv.lock ./
# 显卡版用 compose.gpu.yaml 构建，它会把 GPU 设为 1；平时留空
ARG GPU=
RUN uv sync --frozen --no-dev --no-install-project ${GPU:+--extra gpu --no-install-package onnxruntime}
COPY server/pinejay ./pinejay
RUN uv sync --frozen --no-dev --no-editable ${GPU:+--extra gpu --no-install-package onnxruntime}
COPY --from=web /web/dist /usr/share/pinejay/web
COPY LICENSE THIRD_PARTY.md /usr/share/doc/pinejay/

# 容器里只能监听全部地址，没设密码时服务会拒绝启动
ENV PATH=/opt/pinejay/bin:$PATH PYTHONUNBUFFERED=1 PINEJAY_DATA_DIR=/data PINEJAY_WEB_DIR=/usr/share/pinejay/web PINEJAY_HOST=0.0.0.0 PINEJAY_PORT=8686 HOME=/tmp
RUN mkdir /data && chown 1000:1000 /data
WORKDIR /
USER 1000:1000
EXPOSE 8686
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8686/api/v1/health', timeout=4)"]
ENTRYPOINT ["pinejay"]
CMD ["serve"]
