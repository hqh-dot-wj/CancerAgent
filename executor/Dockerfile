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

# executor 和沙箱出口代理共用这个镜像，各用各的用户（docs/design/executor-v1.md 第 3 节、6.2）：
# - executor：接平台的请求、起停沙箱容器；
# - egress：沙箱出口代理，换成这个用户跑 python -m app.egress_proxy。不在 docker 组，也不在 executor 组。
# /run/agent-egress 放代理的两个 socket：属主 egress、属组 executor、2750（setgid，新建的 socket
# 归 executor 组）。compose 里在这里挂命名卷，新卷按这个目录初始化属主和权限
RUN groupadd --system executor \
    && useradd --system --gid executor --home-dir /app executor \
    && groupadd --system egress \
    && useradd --system --gid egress --home-dir /nonexistent --no-create-home \
        --shell /usr/sbin/nologin egress \
    && install -d -o egress -g executor -m 2750 /run/agent-egress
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
