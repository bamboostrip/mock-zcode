# zcode-relay Dockerfile
# 纯标准库 Python，无需 pip 安装任何依赖。
# config.json 不打进镜像（含敏感 key），由 docker-compose 以 volume 挂载进 /data。
FROM python:3.13-slim

# 生产环境：不写 .pyc、不缓冲 stdout（日志即时可见）
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RELAY_CONFIG=/data/config.json

WORKDIR /app

# 仅拷贝源码（config.json 被运维独立挂载，镜像里不含任何 key）
# 新增 .py 模块时记得加到这里，否则容器会 ModuleNotFoundError。
COPY relay.py config.py upstream.py sse.py models.py /app/

# 配置挂载点；docker-compose 会把宿主机 ./config.json 挂到这里
RUN mkdir -p /data
VOLUME ["/data"]

EXPOSE 8787

# healthcheck：本地 curl 健康端点。slim 镜像没装 curl，用 python 探测更省。
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8787/healthz', timeout=4); sys.exit(0)" || exit 1

CMD ["python", "relay.py"]
