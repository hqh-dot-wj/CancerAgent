"""请求来源：X-Forwarded-For 没被 uvicorn 采信时提醒一次。"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any

import pytest

from app.core import request_context
from app.core.request_context import warn_if_forwarded_ignored

PROXY = "172.28.0.5"
CLIENT = "203.0.113.7"
PORT = 41234


def _scope(client_host: str, forwarded: str | None) -> dict[str, Any]:
    headers = [(b"host", b"example.com")]
    if forwarded is not None:
        headers.append((b"x-forwarded-for", forwarded.encode("latin-1")))
    return {"type": "http", "headers": headers, "client": (client_host, PORT)}


@pytest.fixture(autouse=True)
def fresh_flag(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(request_context, "_FORWARDED_IGNORED", request_context._Once())
    yield


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]


@pytest.mark.unit
def test_warns_once_when_forwarded_header_is_not_trusted(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger=request_context.__name__)
    warn_if_forwarded_ignored(_scope(PROXY, CLIENT))
    warn_if_forwarded_ignored(_scope(PROXY, CLIENT))
    messages = _warnings(caplog)
    assert len(messages) == 1
    assert CLIENT in messages[0] and PROXY in messages[0]
    assert "FORWARDED_ALLOW_IPS" in messages[0]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("client_host", "forwarded"),
    [
        pytest.param(CLIENT, CLIENT, id="trusted-proxy-rewrote-client"),
        pytest.param(CLIENT, f"{CLIENT}, {PROXY}", id="trusted-chain"),
        pytest.param(CLIENT, None, id="direct-without-header"),
    ],
)
def test_silent_when_client_matches_or_no_header(
    caplog: pytest.LogCaptureFixture, client_host: str, forwarded: str | None
) -> None:
    caplog.set_level(logging.WARNING, logger=request_context.__name__)
    warn_if_forwarded_ignored(_scope(client_host, forwarded))
    assert _warnings(caplog) == []
