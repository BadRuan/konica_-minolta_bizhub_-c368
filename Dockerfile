# 局域网打印服务镜像：Python 3.13-slim + LibreOffice（doc/xls→PDF）+ CJK 字体
# 基础镜像：1ms.run 是国内的 Docker Hub 加速域名，保持不变
FROM docker.1ms.run/library/python:3.13-slim

# ===== 构建参数：切换镜像源（默认全部走国内源）=====
ARG APT_MIRROR=mirrors.tuna.tsinghua.edu.cn
ARG UV_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
# pdf.js 下载走 GitHub 加速代理（可按需换成 ghproxy 家族其它域名）
ARG GH_PROXY=https://ghproxy.net

# ===== 替换 apt 源为清华镜像 =====
RUN sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources \
 || sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list

# 转换与字体依赖；curl/ca-certificates 供构建期下载 pdf.js
RUN apt-get update && apt-get install -y --no-install-recommends \
    libreoffice-writer \
    libreoffice-calc \
    fonts-noto-cjk \
    curl \
    ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# uv：ghcr.io 直连在国内拉不动，改走南大 ghcr 加速镜像
COPY --from=ghcr.nju.edu.cn/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    UV_DEFAULT_INDEX=${UV_INDEX_URL}

# 先只拷依赖清单，利用层缓存
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

# 应用代码、前端与脚本
COPY app ./app
COPY static ./static
COPY scripts ./scripts

# 构建期下载 pdf.js：通过 GH_PROXY 走加速代理
# （要求 scripts/fetch_pdfjs.sh 支持读取 GH_PROXY 环境变量，见下方说明）
ENV GH_PROXY=${GH_PROXY}
RUN scripts/fetch_pdfjs.sh

EXPOSE 8088
CMD ["/app/.venv/bin/uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8088"]

