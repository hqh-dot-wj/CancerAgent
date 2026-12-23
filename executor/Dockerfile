# syntax=docker/dockerfile:1.7
# 工具执行服务 executor（独立主机部署，无业务数据库依赖）
# 生产由 systemd 管（docs/design/executor-v1.md 第 3 节）；这个镜像给开发环境的 compose 用。

FROM python:3.13-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /uvx /bin/

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY app ./app
# executor 要导入运行器的协议常量（runner/protocol.py）
COPY runner ./runner

FROM python:3.13-slim AS runtime

RUN groupadd --system executor && useradd --system --gid executor --home-dir /app executor
WORKDIR /app

# 代码和依赖归 root 所有，executor 用户只读
COPY --from=builder /app /app

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    EXECUTOR_HOST=0.0.0.0

USER executor
EXPOSE 8001

# 不在镜像里写 HEALTHCHECK：开了 mTLS 以后探针要带客户端证书。开发环境的探针写在 compose 里
CMD ["python", "-m", "app.serve"]
