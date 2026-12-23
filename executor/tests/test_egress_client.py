"""出网授权的客户端（6.2、6.3）：经 control.sock 一个连接一条命令，探活决定出网可不可用。

经 Unix socket 的用例只在 Linux 上跑：测试自己起一个假的控制端，记下收到的每一行，按脚本回复。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import tempfile
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field

import pytest

from app.egress_client import (
    EgressError,
    SocketEgress,
    UnavailableEgress,
    build_egress,
    new_grant,
)
from tests.support import make_settings

DOMAINS = ("api.example.test", "*.files.example.test")
OK = b'{"ok":true}\n'


@dataclass
class ControlServer:
    """假的控制端：每个连接读一行，记下来，回 reply（None 就一直不回）。"""

    path: str
    reply: bytes | None = OK
    lines: list[dict[str, object]] = field(default_factory=list)
    server: asyncio.Server | None = None
    released: asyncio.Event = field(default_factory=asyncio.Event)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        line = await reader.readline()
        self.lines.append(json.loads(line))
        if self.reply is None:
            await self.released.wait()  # 不回复，直到 stop
        else:
            writer.write(self.reply)
            await writer.drain()
        writer.close()

    async def start(self) -> None:
        self.server = await asyncio.start_unix_server(self._handle, path=self.path)

    async def stop(self) -> None:
        self.released.set()
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()  # 关掉时 asyncio 顺带删掉 socket 文件（3.13）


@pytest.fixture
def short_dir() -> Iterator[str]:
    """Unix socket 的路径有长度上限，不用 pytest 的长目录名。"""
    with tempfile.TemporaryDirectory(prefix="x4-") as path:
        yield path


@pytest.fixture
async def control(short_dir: str) -> AsyncIterator[ControlServer]:
    server = ControlServer(path=f"{short_dir}/control.sock")
    await server.start()
    yield server
    await server.stop()


def test_build_egress_falls_back_without_a_proxy() -> None:
    assert isinstance(build_egress(make_settings(egress_enabled=False)), UnavailableEgress)
    assert isinstance(build_egress(make_settings(sandbox_driver="fake")), UnavailableEgress)
    real = build_egress(make_settings(sandbox_driver="docker"))
    expected = SocketEgress if hasattr(socket, "AF_UNIX") else UnavailableEgress
    assert isinstance(real, expected)


def test_build_egress_without_unix_sockets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delattr(socket, "AF_UNIX", raising=False)
    assert isinstance(build_egress(make_settings(sandbox_driver="docker")), UnavailableEgress)


async def test_unavailable_egress_refuses_every_grant() -> None:
    egress = UnavailableEgress()
    assert egress.available is False
    assert egress.generation == 0
    assert await egress.ping() is False
    with pytest.raises(EgressError):
        await egress.register(new_grant("exec-1", DOMAINS, 0.0))
    await egress.revoke("exec-1")


def test_grant_repr_hides_the_token() -> None:
    grant = new_grant("exec-1", DOMAINS, 1.0)
    assert grant.token not in repr(grant)
    assert len(grant.token_sha256) == 64


@pytest.mark.linux
async def test_register_sends_the_hash_never_the_token(control: ControlServer) -> None:
    grant = new_grant("exec-1", DOMAINS, 1_900_000_000.5)
    await SocketEgress(control.path).register(grant)
    assert control.lines == [
        {
            "op": "register",
            "token_sha256": grant.token_sha256,
            "execution_id": "exec-1",
            "domains": list(DOMAINS),
            "expires_at": 1_900_000_000.5,
        }
    ]
    assert grant.token not in json.dumps(control.lines)


@pytest.mark.linux
async def test_revoke_sends_the_execution_id(control: ControlServer) -> None:
    await SocketEgress(control.path).revoke("exec-2")
    assert control.lines == [{"op": "revoke", "execution_id": "exec-2"}]


@pytest.mark.linux
async def test_ping_tracks_availability(
    control: ControlServer, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app")
    egress = SocketEgress(control.path)
    assert egress.available is False
    assert await egress.ping() is True
    assert egress.available is True
    assert control.lines == [{"op": "ping"}]
    await control.stop()
    assert await egress.ping() is False
    assert await egress.ping() is False
    assert egress.available is False
    assert caplog.text.count("沙箱出口代理不可用") == 1


@pytest.mark.linux
@pytest.mark.parametrize(
    ("reply", "fragment"),
    [
        (b'{"ok":false,"error":"expires_at \\u5df2\\u8fc7"}\n', "expires_at 已过"),
        (b'{"ok":false}\n', "没有说明原因"),
        (b'{"ok":true}', "完整的一行"),
        (b"not json\n", "不是 JSON"),
        (b'{"ok":"yes"}\n', "不合约定"),
        (b"[true]\n", "不合约定"),
    ],
)
async def test_bad_or_negative_replies_raise(
    control: ControlServer, reply: bytes, fragment: str
) -> None:
    control.reply = reply
    grant = new_grant("exec-3", DOMAINS, 1.0)
    with pytest.raises(EgressError, match=fragment) as caught:
        await SocketEgress(control.path).register(grant)
    assert grant.token not in str(caught.value)
    assert grant.token_sha256 not in str(caught.value)


@pytest.mark.linux
async def test_silent_proxy_times_out(control: ControlServer) -> None:
    control.reply = None
    egress = SocketEgress(control.path, timeout_s=0.2)
    with pytest.raises(EgressError, match="没有回复"):
        await egress.register(new_grant("exec-4", DOMAINS, 1.0))
    assert await egress.ping() is False


@pytest.mark.linux
async def test_missing_socket_is_an_error(short_dir: str) -> None:
    egress = SocketEgress(f"{short_dir}/missing.sock")
    with pytest.raises(EgressError, match="控制连接出错"):
        await egress.revoke("exec-5")
    assert await egress.ping() is False


@pytest.mark.linux
async def test_rebuilt_control_socket_bumps_the_generation(
    control: ControlServer, short_dir: str
) -> None:
    """代理重启会重建 socket：同一个路径换成了另一个文件，探活成功后 generation 加一。"""
    egress = SocketEgress(control.path)
    assert await egress.ping() is True
    assert await egress.ping() is True
    assert egress.generation == 0
    # 旧文件挪开、留着，新文件就不会复用旧的 inode 号
    os.rename(control.path, f"{short_dir}/old.sock")
    rebuilt = ControlServer(path=control.path)
    await rebuilt.start()
    try:
        assert await egress.ping() is True
        assert egress.generation == 1
        assert await egress.ping() is True
        assert egress.generation == 1
    finally:
        await rebuilt.stop()


@pytest.mark.linux
async def test_failed_ping_does_not_count_as_a_restart(control: ControlServer) -> None:
    egress = SocketEgress(control.path)
    assert await egress.ping() is True
    control.reply = b'{"ok":false,"error":"busy"}\n'
    assert await egress.ping() is False
    control.reply = OK
    assert await egress.ping() is True
    assert egress.generation == 0
