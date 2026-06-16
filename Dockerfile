# zcode-relay Dockerfile（uv 多阶段构建）
# config.json 不打进镜像（含敏感 key），由 docker-compose 以 volume 挂载进 /data。

# ---- 阶段 1：用 uv 解析并安装依赖到 .venv ---- #
FROM ghcr.io/astral-sh/uv:python3.13-bookworm-slim AS builder

WORKDIR /app

# 先拷依赖清单（利用 docker 层缓存：改代码不重装依赖）
COPY pyproject.toml ./

# uv 同步生产依赖（不含 dev 组），装到 .venv
RUN uv sync --no-dev --frozen 2>/dev/null || uv sync --no-dev

# ---- 阶段 2：运行时镜像（最小） ---- #
FROM python:3.13-slim-bookworm

WORKDIR /app

# 从 builder 拷贝装好依赖的虚拟环境
COPY --from=builder /app/.venv /app/.venv

# 拷贝源码（config.json 不在此列，由 .dockerignore 排除；运行时挂载）
COPY app.py auth.py config.py headers.py models.py proxy.py relay.py retry.py /app/

# 把 .venv 加进 PATH，直接用里面的 python/uvicorn
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RELAY_CONFIG=/data/config.json

RUN mkdir -p /data
VOLUME ["/data"]
EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8787/healthz', timeout=4); sys.exit(0)" || exit 1

CMD ["python", "relay.py"]
