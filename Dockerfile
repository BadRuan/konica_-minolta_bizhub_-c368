# 局域网打印服务镜像：Python 3.13-slim + LibreOffice（doc/xls→PDF）+ 中文字体
# 基础镜像：1ms.run 是国内的 Docker Hub 加速域名；digest 钉死，避免上游标签漂移
FROM docker.1ms.run/library/python:3.13-slim@sha256:e123d49d13f666b842ae2b925bf30703910481c67c89edc0a6b42e09d2b2168d

# ===== 构建参数：切换镜像源（默认全部走国内源）=====
ARG APT_MIRROR=mirrors.tuna.tsinghua.edu.cn
ARG UV_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple

# ===== 替换 apt 源为清华镜像 =====
RUN sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources \
 || sed -i "s|deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list

# 转换与字体依赖（fonts-noto-cjk 提供 Noto Sans CJK SC 兜底）
RUN apt-get update && apt-get install -y --no-install-recommends \
    libreoffice-writer \
    libreoffice-calc \
    fonts-noto-cjk \
    curl \
    ca-certificates \
 && rm -rf /var/lib/apt/lists/*

# ===== 内置 Fandol 0.4（GPLv3+FE）+ 公文族名别名 =====
# 字体随仓库内置并钉死 SHA256，构建期不依赖 CTAN 在线可用性
COPY assets/fonts /usr/share/fonts/opentype/fandol
# 原版公文字体（单位授权、仅本地注入，不入 git；公开仓库为空目录时自动跳过）
COPY assets/fonts-licensed /usr/share/fonts/truetype/licensed
# 单位字体在宿主上可能是 0400；COPY 会原样保留模式，运行用户 app(uid1000) 将无法
# 打开字形，LibreOffice 会静默丢字（PDF 无 /Font、文本为空）。在镜像内统一为 o+r，
# 保证换机/克隆后仍可读；只改权限，不改字体二进制。
RUN chmod -R a+rX /usr/share/fonts/truetype/licensed
COPY assets/fontconfig /etc/fonts/conf.d
RUN fc-cache -f

# uv：ghcr.io 直连在国内拉不动，改走南大 ghcr 加速镜像
COPY --from=ghcr.nju.edu.cn/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PYTHONUNBUFFERED=1 \
    UV_DEFAULT_INDEX=${UV_INDEX_URL} \
    HOME=/home/app

# 先只拷依赖清单，利用层缓存
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev

# 应用代码（界面由 Vue 前端容器提供，后端纯 API）
COPY app ./app

# ===== 非 root 运行：uid/gid 1000，HOME 必须可写（LibreOffice 需要）=====
RUN groupadd --gid 1000 app \
 && useradd --uid 1000 --gid 1000 --create-home --home-dir /home/app --shell /bin/bash app \
 && mkdir -p /home/app/.cache /home/app/.config \
 && chown -R app:app /app /home/app

USER app

EXPOSE 8088
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD curl -fsS http://127.0.0.1:8088/api/health || exit 1
CMD ["/app/.venv/bin/uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8088"]
