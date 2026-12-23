"""进程入口（第 3 节）：uvicorn 的 mTLS 参数、启动前拦下的配置。"""

from __future__ import annotations

import ssl

import pytest

from app import serve
from tests.support import make_settings

CERTS = {
    "tls_cert_file": "/etc/executor/tls.crt",
    "tls_key_file": "/etc/executor/tls.key",
    "tls_client_ca_file": "/etc/executor/client-ca.crt",
}


def test_mtls_requires_client_certificates_signed_by_the_platform_ca() -> None:
    settings = make_settings(require_mtls=True, host="10.0.0.5", port=9443, **CERTS)
    config = serve.build_config(settings)
    assert config.ssl_certfile == CERTS["tls_cert_file"]
    assert config.ssl_keyfile == CERTS["tls_key_file"]
    assert config.ssl_ca_certs == CERTS["tls_client_ca_file"]
    assert config.ssl_cert_reqs == ssl.CERT_REQUIRED
    assert (config.host, config.port) == ("10.0.0.5", 9443)
    assert config.proxy_headers is False
    assert config.server_header is False
    assert config.access_log is False
    assert config.lifespan == "on"


def test_without_mtls_is_plain_http() -> None:
    config = serve.build_config(make_settings())
    assert config.ssl_certfile is None
    assert config.ssl_ca_certs is None
    assert (config.host, config.port) == ("127.0.0.1", 8001)


def test_startup_problems() -> None:
    assert serve.startup_problems(make_settings()) == []
    missing = serve.startup_problems(make_settings(require_mtls=True))
    assert missing == ["开了 mTLS，证书、私钥、客户端 CA 三项都要填"]
    production = serve.startup_problems(make_settings(app_env="staging"))
    assert "生产和预发不能关掉 mTLS" in production


def test_main_refuses_bad_production_config(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[object] = []
    monkeypatch.setattr(serve, "get_settings", lambda: make_settings(app_env="prod"))
    monkeypatch.setattr(serve.uvicorn.Server, "run", lambda self, sockets=None: ran.append(self))
    assert serve.main() == 1
    assert ran == []


def test_main_runs_uvicorn(monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[object] = []
    monkeypatch.setattr(serve, "get_settings", make_settings)
    monkeypatch.setattr(serve.uvicorn.Server, "run", lambda self, sockets=None: ran.append(self))
    assert serve.main() == 0
    assert len(ran) == 1
