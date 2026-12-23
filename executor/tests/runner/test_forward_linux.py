"""运行器里的转发（6.1）：127.0.0.1 上的 TCP 连接原样接到出口代理的 Unix socket。

只连测试自己起的东西：一个临时的 Unix socket 服务当代理，用户代码只访问 .test 结尾的保留域名。
前半是转发本身（同一个事件循环里），后半在测试进程里调 runner.execute，起真的子进程。
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import socket
import socketserver
import tempfile
import threading
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from runner import forward, runner
from runner.channel import SetupError
from runner.redact import MARKER
from runner.request import parse_request
from tests.redaction_support import FRAGMENT_MAX_CHARS, LONG_SECRET, SECRET, longest_fragment
from tests.runner.helpers import make_request

pytestmark = pytest.mark.linux

WAIT_S = 5.0
HEAD_END = b"\r\n\r\n"
ESTABLISHED = b"HTTP/1.1 200 Connection established\r\n\r\n"
TOKEN = "test-egress-token-0123456789abcdefghijklmnopq"


@pytest.fixture
def short_dir() -> Iterator[str]:
    """Unix socket 的路径有长度上限，不用 pytest 的长目录名。"""
    with tempfile.TemporaryDirectory(prefix="x4-") as path:
        yield path


# ---------------------------------------------------------------- 转发本身


@dataclass
class EchoServer:
    """异步的 Unix socket 服务：先发 greeting，再把收到的原样发回去。"""

    path: str
    greeting: bytes = b""
    received: bytearray = field(default_factory=bytearray)
    closed: asyncio.Event = field(default_factory=asyncio.Event)
    server: asyncio.Server | None = None

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.greeting:
            writer.write(self.greeting)
        try:
            while chunk := await reader.read(65536):
                self.received += chunk
                writer.write(chunk)
                await writer.drain()
        except ConnectionError:
            pass
        finally:
            writer.close()
            self.closed.set()


@contextlib.asynccontextmanager
async def _echo(path: str, greeting: bytes = b"") -> AsyncIterator[EchoServer]:
    echo = EchoServer(path=path, greeting=greeting)
    echo.server = await asyncio.start_unix_server(echo._handle, path=path)
    try:
        yield echo
    finally:
        echo.server.close()
        await echo.server.wait_closed()


def _listener() -> tuple[socket.socket, int]:
    listener = forward.listen(forward.Endpoints(socket_path="", host="127.0.0.1", port=0))
    return listener, listener.getsockname()[1]


async def _connect(port: int) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    return await asyncio.open_connection("127.0.0.1", port)


async def _closed(reader: asyncio.StreamReader) -> bool:
    """对端关了连接：读到 EOF，或者被重置（直接断开时）。"""
    try:
        return await asyncio.wait_for(reader.read(), WAIT_S) == b""
    except ConnectionResetError:
        return True


async def test_bytes_go_both_ways_unchanged(short_dir: str) -> None:
    path = f"{short_dir}/egress.sock"
    payload = bytes(range(256)) * 1024
    async with _echo(path, greeting=b"hello\n") as echo:
        listener, port = _listener()
        async with forward.forwarding(listener, path):
            reader, writer = await _connect(port)
            assert await asyncio.wait_for(reader.readexactly(6), WAIT_S) == b"hello\n"

            async def send() -> None:
                writer.write(payload)
                await writer.drain()

            echoed, _ = await asyncio.wait_for(
                asyncio.gather(reader.readexactly(len(payload)), send()), WAIT_S
            )
            assert echoed == payload
            writer.close()
            await asyncio.wait_for(echo.closed.wait(), WAIT_S)
    assert bytes(echo.received) == payload


async def test_upstream_closing_closes_the_client(short_dir: str) -> None:
    path = f"{short_dir}/egress.sock"

    async def hang_up(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"bye")
        writer.close()

    server = await asyncio.start_unix_server(hang_up, path=path)
    listener, port = _listener()
    async with forward.forwarding(listener, path):
        reader, writer = await _connect(port)
        assert await asyncio.wait_for(reader.read(), WAIT_S) == b"bye"
        writer.close()
    server.close()
    await server.wait_closed()


async def test_missing_proxy_socket_drops_the_connection(short_dir: str) -> None:
    listener, port = _listener()
    async with forward.forwarding(listener, f"{short_dir}/missing.sock"):
        reader, writer = await _connect(port)
        assert await _closed(reader)
        writer.close()


async def test_closing_the_forwarder_cuts_open_tunnels(short_dir: str) -> None:
    path = f"{short_dir}/egress.sock"
    async with _echo(path) as echo:
        listener, port = _listener()
        forwarder = forward.Forwarder(listener, path)
        await forwarder.start()
        reader, writer = await _connect(port)
        writer.write(b"x")
        assert await asyncio.wait_for(reader.readexactly(1), WAIT_S) == b"x"
        assert forwarder.tunnels == 1
        await asyncio.wait_for(forwarder.close(), WAIT_S)
        assert forwarder.tunnels == 0
        assert await _closed(reader)
        await asyncio.wait_for(echo.closed.wait(), WAIT_S)
        writer.close()
        with pytest.raises(OSError):
            await _connect(port)


async def test_connections_over_the_cap_are_closed(short_dir: str) -> None:
    path = f"{short_dir}/egress.sock"
    async with _echo(path):
        listener, port = _listener()
        forwarder = forward.Forwarder(listener, path, max_tunnels=1)
        await forwarder.start()
        first_reader, first_writer = await _connect(port)
        first_writer.write(b"a")
        assert await asyncio.wait_for(first_reader.readexactly(1), WAIT_S) == b"a"
        second_reader, second_writer = await _connect(port)
        assert await _closed(second_reader)
        for writer in (first_writer, second_writer):
            writer.close()
        await forwarder.close()


def test_listen_on_a_busy_port_is_a_setup_error() -> None:
    first, port = _listener()
    try:
        with pytest.raises(SetupError, match="转发监听不了"):
            forward.listen(forward.Endpoints(socket_path="", host="127.0.0.1", port=port))
    finally:
        first.close()


async def test_no_listener_means_no_forwarding() -> None:
    async with forward.forwarding(None, "/nonexistent"):
        pass


# ---------------------------------------------------------------- 在运行器里（真的子进程）


class _ProxyHandler(socketserver.StreamRequestHandler):
    """假的出口代理：记下请求头，回 200，然后把收到的原样发回去。"""

    heads: list[str]  # 由 _proxy 在子类上设

    def handle(self) -> None:
        head = b""
        while HEAD_END not in head:
            chunk = self.request.recv(4096)
            if not chunk:
                return
            head += chunk
        request_head, rest = head.split(HEAD_END, 1)
        self.heads.append(request_head.decode("latin-1"))
        self.request.sendall(ESTABLISHED + rest)  # 和请求头一起到的数据也回显
        with contextlib.suppress(OSError):
            while chunk := self.request.recv(4096):
                self.request.sendall(chunk)


@dataclass
class FakeProxy:
    heads: list[str] = field(default_factory=list)


@contextlib.contextmanager
def _proxy(path: str) -> Iterator[FakeProxy]:
    """在线程里起假代理。Unix socket 的服务类只在 Linux 上有，用到时才取。"""
    proxy = FakeProxy()
    handler = type("Handler", (_ProxyHandler,), {"heads": proxy.heads})
    server = socketserver.ThreadingUnixStreamServer(path, handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield proxy
    finally:
        server.shutdown()
        server.server_close()
        thread.join(WAIT_S)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _run(
    child_python: Path, tmp_path: Path, source: str, endpoints: forward.Endpoints, **fields: Any
) -> dict[str, Any]:
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    parsed = parse_request(json.dumps(make_request(source, **fields)).encode())
    return dict(runner.execute(parsed, str(workspace), str(child_python), endpoints=endpoints))


ECHO_PROBE = """\
import socket


def main(port):
    with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
        conn.sendall(b"CONNECT api.example.test:443 HTTP/1.1\\r\\n\\r\\nping")
        data = b""
        while not data.endswith(b"ping"):
            chunk = conn.recv(4096)
            if not chunk:
                break
            data += chunk
    return {"reply": data.decode()}
"""
REFUSED_PROBE = """\
import socket


def main(port):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=2).close()
    except OSError as exc:
        return {"refused": type(exc).__name__}
    return {"refused": ""}
"""
URLLIB_PROBE = """\
import urllib.request


def main():
    try:
        urllib.request.urlopen("https://api.example.test/v1/ping", timeout=5)
    except Exception as exc:
        return {"error": type(exc).__name__}
    return {"error": ""}
"""


def test_user_code_reaches_the_proxy_through_the_forwarder(
    child_python: Path, tmp_path: Path, short_dir: str
) -> None:
    path = f"{short_dir}/egress.sock"
    port = _free_port()
    endpoints = forward.Endpoints(socket_path=path, host="127.0.0.1", port=port)
    with _proxy(path) as proxy:
        frame = _run(
            child_python, tmp_path, ECHO_PROBE, endpoints, egress=True, arguments={"port": port}
        )
    assert frame["status"] == "succeeded", frame
    assert frame["output"] == {"reply": ESTABLISHED.decode() + "ping"}
    assert proxy.heads == ["CONNECT api.example.test:443 HTTP/1.1"]


def test_without_egress_nothing_listens(child_python: Path, tmp_path: Path, short_dir: str) -> None:
    path = f"{short_dir}/egress.sock"
    port = _free_port()
    endpoints = forward.Endpoints(socket_path=path, host="127.0.0.1", port=port)
    with _proxy(path) as proxy:
        frame = _run(child_python, tmp_path, REFUSED_PROBE, endpoints, arguments={"port": port})
    assert frame["output"] == {"refused": "ConnectionRefusedError"}
    assert proxy.heads == []


def test_proxy_variables_carry_the_token_in_proxy_authorization(
    child_python: Path, tmp_path: Path, short_dir: str
) -> None:
    """标准库的 urllib 按代理变量走 CONNECT；代理收到目标和令牌。TLS 握不成，用户代码自己接住。"""
    path = f"{short_dir}/egress.sock"
    port = _free_port()
    url = f"http://exec:{TOKEN}@127.0.0.1:{port}"
    env = {"HTTPS_PROXY": url, "https_proxy": url, "NO_PROXY": "", "no_proxy": ""}
    endpoints = forward.Endpoints(socket_path=path, host="127.0.0.1", port=port)
    with _proxy(path) as proxy:
        frame = _run(
            child_python, tmp_path, URLLIB_PROBE, endpoints, egress=True, env=env, redact=[TOKEN]
        )
    assert frame["status"] == "succeeded", frame
    assert frame["output"]["error"] != ""
    head = proxy.heads[0].split("\r\n")
    assert head[0] == "CONNECT api.example.test:443 HTTP/1.1"
    credentials = base64.b64encode(f"exec:{TOKEN}".encode()).decode()
    assert f"Proxy-Authorization: Basic {credentials}" in head


def test_secrets_in_output_streams_are_redacted(
    child_python: Path, tmp_path: Path, short_dir: str
) -> None:
    source = (
        "import os, sys\n\n\n"
        "def main():\n"
        "    print('key=' + os.environ['API_KEY'])\n"
        "    sys.stderr.write(os.environ['API_KEY'])\n"
        "    return {}\n"
    )
    endpoints = forward.Endpoints(socket_path=f"{short_dir}/egress.sock", port=_free_port())
    frame = _run(
        child_python, tmp_path, source, endpoints, env={"API_KEY": SECRET}, redact=[SECRET]
    )
    assert frame["stdout"]["text"] == f"key={MARKER}\n"
    assert frame["stderr"]["text"] == MARKER


@pytest.mark.parametrize("before", [1, len(LONG_SECRET) // 2, len(LONG_SECRET) - 1])
def test_secret_across_the_preview_cut_is_not_half_shown(
    child_python: Path, tmp_path: Path, short_dir: str, before: int
) -> None:
    """密钥恰好跨过 stdout 预览的 64 KiB 截断处。"""
    source = (
        "import os, sys\n\n\n"
        "def main(padding):\n"
        "    sys.stdout.write('x' * padding + os.environ['API_KEY'] + 'y' * 1000)\n"
        "    return {}\n"
    )
    endpoints = forward.Endpoints(socket_path=f"{short_dir}/egress.sock", port=_free_port())
    padding = 64 * 1024 - before
    frame = _run(
        child_python,
        tmp_path,
        source,
        endpoints,
        env={"API_KEY": LONG_SECRET},
        redact=[LONG_SECRET],
        arguments={"padding": padding},
    )
    stdout = frame["stdout"]
    assert stdout["truncated"] is True
    assert stdout["text"].endswith(MARKER)
    assert longest_fragment(stdout["text"], LONG_SECRET) <= FRAGMENT_MAX_CHARS
