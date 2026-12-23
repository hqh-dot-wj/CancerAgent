"""executor 的进程入口：python -m app.serve（docs/design/executor-v1.md 第 3 节）。

- 开 mTLS 时 uvicorn 自己终结 TLS：ssl_cert_reqs=CERT_REQUIRED，ssl_ca_certs 只放签发平台
  客户端证书的 CA；开发环境关掉 mTLS 时走明文 HTTP，生产和预发不允许关。
- 生产和预发的安全基线不满足就拒绝启动；开了 mTLS 却缺证书，任何环境都起不来。
- 平台直连 executor，不经代理，所以不采信 X-Forwarded-*；访问日志由 RequestContextMiddleware 记。
"""

from __future__ import annotations

import logging
import ssl
import sys

import uvicorn

from app.config import ExecutorSettings, baseline_problems, get_settings
from app.main import create_app
from app.middleware import configure_logging

logger = logging.getLogger(__name__)

GRACEFUL_SHUTDOWN_S = 30  # 停机时等在途请求这么久，之后取消，容器在关闭池时强删


def build_config(settings: ExecutorSettings) -> uvicorn.Config:
    mtls = settings.require_mtls
    return uvicorn.Config(
        create_app(settings=settings),
        host=settings.host,
        port=settings.port,
        lifespan="on",
        proxy_headers=False,
        server_header=False,
        access_log=False,
        log_config=None,
        timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S,
        ssl_certfile=settings.tls_cert_file if mtls else None,
        ssl_keyfile=settings.tls_key_file if mtls else None,
        ssl_ca_certs=settings.tls_client_ca_file if mtls else None,
        ssl_cert_reqs=ssl.CERT_REQUIRED if mtls else ssl.CERT_NONE,
    )


def startup_problems(settings: ExecutorSettings) -> list[str]:
    """进程起来之前就要拦下的：生产和预发的基线；开了 mTLS 却缺证书。"""
    problems = baseline_problems(settings)
    certs = (settings.tls_cert_file, settings.tls_key_file, settings.tls_client_ca_file)
    if settings.is_production or (settings.require_mtls and not all(certs)):
        return problems
    return []


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level, json_output=settings.log_json or settings.is_production)
    problems = startup_problems(settings)
    if problems:
        logger.error("executor 拒绝启动：%s", "；".join(problems))
        return 1
    if not settings.require_mtls:
        logger.warning("没有开 mTLS，走明文 HTTP：只能在开发环境用")
    uvicorn.Server(build_config(settings)).run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
