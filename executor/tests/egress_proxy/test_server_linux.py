"""代理进程（6.2）：两个 socket 的权限、已存在的文件、属组、停机收尾，以及真的进程收 SIGTERM。

要 Unix socket，标 linux。测试里不真的 chown：配了属组的那一条把 os.chown 换成记录调用。
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import stat
import sys
from pathlib import Path

import pytest

from app.egress_proxy import server
from app.egress_proxy.config import ProxyConfig
from app.egress_proxy.server import StartupError, build_proxy, control_gid
from tests.egress_proxy.support import WAIT_SECONDS, Harness, control_raw

pytestmark = pytest.mark.linux

EXECUTOR_DIR = Path(__file__).resolve().parents[2]
EXIT_CONFIG_INVALID = 2


def mode_of(path: str) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


async def exists(path: str | Path) -> bool:
    return await asyncio.to_thread(os.path.exists, path)


def make_config(tmp_path: Path, **overrides: str) -> ProxyConfig:
    values = {
        "sandbox_socket": str(tmp_path / "sandbox.sock"),
        "control_socket": str(tmp_path / "control.sock"),
    }
    values.update(overrides)
    return ProxyConfig(**values)


async def test_socket_modes(harness: Harness) -> None:
    assert mode_of(harness.sandbox_path) == 0o666
    assert mode_of(harness.control_path) == 0o660
    assert stat.S_ISSOCK(os.stat(harness.control_path).st_mode)


async def test_stale_socket_file_is_replaced(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stale.bind(config.control_socket)
    stale.close()  # 文件留着，没人在听
    proxy = build_proxy(config)
    await proxy.start()
    try:
        assert await control_raw(config.control_socket, b'{"op": "ping"}\n') == b'{"ok": true}\n'
    finally:
        await proxy.stop()


async def test_other_files_are_left_alone(tmp_path: Path) -> None:
    config = make_config(tmp_path)
    regular = Path(config.control_socket)
    await asyncio.to_thread(regular.write_text, "not a socket", encoding="utf-8")
    proxy = build_proxy(config)
    with pytest.raises(StartupError):
        await proxy.start()
    assert await asyncio.to_thread(regular.read_text, encoding="utf-8") == "not a socket"
    assert not await exists(config.sandbox_socket)


@pytest.mark.parametrize(("group", "expected"), [("", []), ("12345", [12345])])
async def test_chown_only_when_a_group_is_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, group: str, expected: list[int]
) -> None:
    calls: list[tuple[str, int, int]] = []
    monkeypatch.setattr(server.os, "chown", lambda path, uid, gid: calls.append((path, uid, gid)))
    config = make_config(tmp_path, control_group=group)
    proxy = build_proxy(config)
    await proxy.start()
    await proxy.stop()
    assert calls == [(config.control_socket, -1, gid) for gid in expected]


def test_group_lookup() -> None:
    assert control_gid("") is None
    assert control_gid("4242") == 4242
    assert control_gid("root") == 0
    with pytest.raises(StartupError):
        control_gid("no-such-group-x3")


async def test_stop_closes_tunnels_and_removes_sockets(harness: Harness) -> None:
    await harness.register()
    tunnel = await harness.connect()
    assert tunnel.status == 200
    reader, writer = await asyncio.open_unix_connection(harness.sandbox_path)
    writer.write(b"CONNECT api.example.test:443 HTTP/1.1\r\n")  # 请求头还没写完
    await writer.drain()
    # 后连上的请求都有了回应，前面这个连接肯定已经被代理接手（asyncio 按顺序建传输）
    assert (await harness.connect(token="wrong-token")).status == 407
    await harness.proxy.stop()
    assert await tunnel.closed() == b""
    assert await asyncio.wait_for(reader.read(), WAIT_SECONDS) == b""
    writer.close()
    await harness.logs.tunnel("shutdown")
    assert not await exists(harness.sandbox_path)
    assert not await exists(harness.control_path)
    with pytest.raises(OSError):
        await asyncio.open_unix_connection(harness.sandbox_path)


# ---------------------------------------------------------------- 真的进程


def proxy_env(tmp_path: Path, **extra: str) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items() if not key.startswith("EGRESS_")}
    env.update(
        {
            "EGRESS_SANDBOX_SOCKET": str(tmp_path / "sandbox.sock"),
            "EGRESS_CONTROL_SOCKET": str(tmp_path / "control.sock"),
            **extra,
        }
    )
    return env


async def start_process(env: dict[str, str]) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "app.egress_proxy",
        env=env,
        cwd=EXECUTOR_DIR,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )


async def read_until(process: asyncio.subprocess.Process, marker: str) -> str:
    assert process.stdout is not None
    seen: list[str] = []
    async with asyncio.timeout(WAIT_SECONDS):
        while marker not in "".join(seen):
            line = await process.stdout.readline()
            assert line, "代理提前退出：" + "".join(seen)
            seen.append(line.decode())
    return "".join(seen)


async def read_to_close(reader: asyncio.StreamReader) -> bytes:
    """读到连接关掉为止。代理停下时还有没读走的请求，内核给的是复位而不是 EOF，也算关掉了。"""
    try:
        return await asyncio.wait_for(reader.read(), WAIT_SECONDS)
    except ConnectionResetError:
        return b""


async def test_process_stops_on_sigterm(tmp_path: Path) -> None:
    env = proxy_env(tmp_path, EGRESS_LOG_JSON="true")
    process = await start_process(env)
    try:
        started = await read_until(process, "沙箱出口代理已启动")
        assert json.loads(started.splitlines()[-1])["level"] == "INFO"
        ping = await control_raw(env["EGRESS_CONTROL_SOCKET"], b'{"op": "ping"}\n')
        assert ping == b'{"ok": true}\n'
        reader, writer = await asyncio.open_unix_connection(env["EGRESS_SANDBOX_SOCKET"])
        writer.write(b"CONNECT api.example.test:443 HTTP/1.1\r\n")
        await writer.drain()
        process.send_signal(signal.SIGTERM)
        await read_until(process, "沙箱出口代理已停止")
        async with asyncio.timeout(WAIT_SECONDS):
            assert await process.wait() == 0
        assert await read_to_close(reader) == b""
        writer.close()
        assert not await exists(tmp_path / "sandbox.sock")
        assert not await exists(tmp_path / "control.sock")
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()


async def test_process_refuses_bad_config(tmp_path: Path) -> None:
    process = await start_process(proxy_env(tmp_path, EGRESS_TUNNELS_TOTAL="0"))
    try:
        async with asyncio.timeout(WAIT_SECONDS):
            assert await process.wait() == EXIT_CONFIG_INVALID
        assert not await exists(tmp_path / "control.sock")
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
