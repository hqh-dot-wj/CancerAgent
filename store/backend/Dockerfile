# syntax=docker/dockerfile:1.7
# 工具与技能仓库后端服务 store-api（独立部署）

FROM python:3.13-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /uvx /bin/

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

# 在线签名器的客户端库（docs/design/store-v1.md 5.6）：awskms、gcpkms、azurekms、vault、hsm，
# 用哪一家就装哪一组；空着时只能用本地密钥文件，生产环境会拒绝启动
ARG SIGNER_EXTRA=""

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project ${SIGNER_EXTRA:+--extra "$SIGNER_EXTRA"}

COPY app ./app
COPY migrations ./migrations

FROM python:3.13-slim AS runtime

RUN groupadd --system store && useradd --system --gid store --home-dir /app store
WORKDIR /app

COPY --from=builder --chown=store:store /app /app

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER store
EXPOSE 8002

HEALTHCHECK --interval=15s --timeout=3s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8002/store/api/v1/healthz', timeout=2)"

# 访问日志由 store-api 自己写：uvicorn 的会把链接里的一次性令牌也记下来
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8002", "--no-access-log"]
