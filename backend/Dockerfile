# syntax=docker/dockerfile:1.7
# 企业智能体平台 backend（API / Celery Worker / Beat 共用镜像）

FROM python:3.13-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.11 /uv /uvx /bin/

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY app ./app
COPY worker ./worker
COPY migrations ./migrations
# 运维命令：建账号、store reset-trust 等，见 cli.py 开头的说明
COPY scripts ./scripts
COPY alembic.ini cli.py ./

FROM python:3.13-slim AS runtime

RUN groupadd --system app && useradd --system --gid app --home-dir /app app
WORKDIR /app

COPY --from=builder --chown=app:app /app /app

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER app
EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=2)"

# 只信任 FORWARDED_ALLOW_IPS（环境变量）里的反向代理传来的 X-Forwarded-For；
# staging/prod 必须设成 nginx 所在的地址或网段，后端启动时会校验（见 .env.example）
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
