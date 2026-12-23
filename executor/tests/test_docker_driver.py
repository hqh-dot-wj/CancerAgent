"""aiodocker 驱动里不要 Docker 的部分：异常映射、超时、docker info 的解析。

真连 Docker 的在 test_sandbox_docker.py。
"""

from __future__ import annotations

import asyncio

import aiodocker
import aiohttp
import pytest

from app.sandbox.docker import _call, _client_timeout, _runtimes
from app.sandbox.driver import DriverError, NotFound


async def test_404_becomes_not_found() -> None:
    with pytest.raises(NotFound) as caught:
        async with _call("inspect", 1.0):
            raise aiodocker.DockerError(404, "No such container: abc")
    assert caught.value.status == 404
    assert caught.value.operation == "inspect"


async def test_other_docker_errors_keep_their_status() -> None:
    with pytest.raises(DriverError) as caught:
        async with _call("create", 1.0):
            raise aiodocker.DockerError(500, "unknown runtime")
    assert type(caught.value) is DriverError
    assert caught.value.status == 500
    assert caught.value.detail == "unknown runtime"


async def test_timeouts_and_connection_errors_become_driver_errors() -> None:
    with pytest.raises(DriverError):
        async with _call("info", 0.01):
            await asyncio.sleep(1)
    with pytest.raises(DriverError) as caught:
        async with _call("list", 1.0):
            raise aiohttp.ClientConnectionError("refused")
    assert caught.value.detail == "ClientConnectionError"


def test_client_timeout_is_an_aiohttp_timeout() -> None:
    timeout = _client_timeout(10.0)
    assert isinstance(timeout, aiohttp.ClientTimeout)
    assert timeout.total == 10.0


def test_runtimes_are_parsed_from_docker_info() -> None:
    data = {
        "Runtimes": {
            "runc": {"path": "runc"},
            "runsc": {"path": "/usr/local/bin/runsc", "runtimeArgs": ["--network=none"]},
        }
    }
    runtimes = _runtimes(data)
    assert runtimes["runc"].path == "runc"
    assert runtimes["runc"].args == ()
    assert runtimes["runsc"].args == ("--network=none",)
    assert _runtimes({}) == {}
