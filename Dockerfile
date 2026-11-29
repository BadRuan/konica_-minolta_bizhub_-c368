# 局域网打印服务镜像：Python 3.13-slim + LibreOffice（doc/xls→PDF）+ CJK 字体
# 基础镜像：1ms.run 是国内的 Docker Hub 加速域名，保持不变
FROM docker.1ms.run/library/python:3.13-slim

# ===== 构建参数：切换镜像源（默认全部走国内源）=====
ARG APT_MIRROR=mirrors.tuna.tsinghua.edu.cn
ARG UV_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

# ===== 替换 apt 源为清华镜像 =====
RUN sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources \
 || sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list

# 转换与字体依赖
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

# 应用代码（界面由 Vue 前端容器提供，后端纯 API）
COPY app ./app

EXPOSE 8088
CMD ["/app/.venv/bin/uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8088"]

