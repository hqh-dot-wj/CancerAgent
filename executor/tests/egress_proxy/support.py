"""linux 测试的公共件：本机的测试上游、注入的解析器和连接器、沙箱和控制两头的客户端、日志。

代理注入三样，测试不碰真实网络：
- 解析器 FakeDns：只认 DNS_TABLE 里的测试域名，解析成文档地址；
- 地址策略：只把 PUBLIC、UNREACHABLE 这两个文档地址当作公网；
- 连接器 FakeNet：把 PUBLIC 接到本机的测试上游，别的地址一律连不上。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import ipaddress
import json
import logging
import socket
import time
from dataclasses import dataclass, field
from typing import Any

from app.egress_proxy.logs import FIELDS_ATTR, JsonFormatter, TextFormatter
from app.egress_proxy.policy import IPAddress
from app.egress_proxy.protocol import ALLOWED_PORT
from app.egress_proxy.registry import Registry
from app.egress_proxy.relay import Streams
from app.egress_proxy.server import EgressProxy

WAIT_SECONDS = 5.0
CHUNK = 64 * 1024
HTTP_OK = 200
TOKEN = "sandbox-test-token-0123456789abcdefghijklm"
OTHER_TOKEN = "sandbox-test-token-zyxwvutsrqponmlkjihgfed"

PUBLIC = ipaddress.ip_address("203.0.113.10")
UNREACHABLE = ipaddress.ip_address("203.0.113.12")
DNS_TABLE: dict[str, list[IPAddress]] = {
    "api.example.test": [PUBLIC],
    "a.example.test": [PUBLIC],
    "two.example.test": [UNREACHABLE, PUBLIC],
    "down.example.test": [UNREACHABLE],
    "mixed.example.test": [PUBLIC, ipaddress.ip_address("10.0.0.1")],
    "doc.example.test": [ipaddress.ip_address("198.51.100.7")],
    "empty.example.test": [],
}


def is_test_public(address: IPAddress) -> bool:
    """注入的「是不是公网」：只认这两个文档地址。"""
    return address in (PUBLIC, UNREACHABLE)


def digest(token: str) -> str:
    return hashlib.sha256(token.encode("ascii")).hexdigest()


def credentials(token: str, user: str = "exec") -> str:
    return base64.b64encode(f"{user}:{token}".encode()).decode()


def secrets_of(*tokens: str) -> list[str]:
    """日志和响应里都不能出现的：令牌、哈希、Basic 凭据。"""
    found: list[str] = []
    for token in tokens:
        found += [token, digest(token), credentials(token)]
    return found


class FakeDns:
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def __call__(self, host: str, port: int) -> list[IPAddress]:
        self.calls.append(host)
        assert port == ALLOWED_PORT
        if host not in DNS_TABLE:
            raise socket.gaierror(socket.EAI_NONAME, "测试表里没有这个域名")
        return list(DNS_TABLE[host])


class FakeNet:
    def __init__(self, upstream_port: int) -> None:
        self.calls: list[IPAddress] = []
        self._port = upstream_port

    async def __call__(self, address: IPAddress, port: int) -> Streams:
        self.calls.append(address)
        assert port == ALLOWED_PORT
        if address != PUBLIC:
            raise ConnectionRefusedError("测试里连不上这个地址")
        return await asyncio.open_connection("127.0.0.1", self._port)


class Echo:
    """本机的 TCP 测试上游：原样回显；每个连接结束时记下收到的字节数。"""

    def __init__(self) -> None:
        self.received: list[int] = []
        self.port = 0
        self._server: asyncio.Server | None = None
        self._changed = asyncio.Event()

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            self._server.close_clients()

    async def finished(self, count: int) -> list[int]:
        """等到有 count 个上游连接结束，返回各自收到的字节数。"""
        async with asyncio.timeout(WAIT_SECONDS):
            while len(self.received) < count:
                self._changed.clear()
                await self._changed.wait()
        return self.received

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        total = 0
        try:
            while data := await reader.read(CHUNK):
                total += len(data)
                writer.write(data)
                await writer.drain()
        except OSError:
            pass
        finally:
            self.received.append(total)
            self._changed.set()
            writer.close()


class LogWatch(logging.Handler):
    """收下代理的日志；等某种结果的隧道日志时不轮询，靠新记录到来时的事件。"""

    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.records: list[logging.LogRecord] = []
        self._changed = asyncio.Event()

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)
        self._changed.set()

    def tunnels(self, result: str | None = None) -> list[dict[str, Any]]:
        found = [getattr(r, FIELDS_ATTR) for r in self.records if hasattr(r, FIELDS_ATTR)]
        return [item for item in found if result is None or item["result"] == result]

    async def tunnel(self, result: str, count: int = 1) -> dict[str, Any]:
        """等到第 count 条结果是 result 的隧道日志。"""
        async with asyncio.timeout(WAIT_SECONDS):
            while len(self.tunnels(result)) < count:
                self._changed.clear()
                await self._changed.wait()
        return self.tunnels(result)[count - 1]

    def formatted(self) -> str:
        """用文本和 JSON 两种格式把全部记录格式化。"""
        formatters = (TextFormatter(), JsonFormatter())
        return "\n".join(f.format(record) for record in self.records for f in formatters)


@dataclass
class Reply:
    status: int
    head: bytes
    body: bytes
    reader: asyncio.StreamReader
    writer: asyncio.StreamWriter

    async def echo(self, data: bytes) -> bytes:
        self.writer.write(data)
        await self.writer.drain()
        return await asyncio.wait_for(self.reader.readexactly(len(data)), WAIT_SECONDS)

    async def closed(self) -> bytes:
        """等代理关掉连接，返回关之前还没读的数据。"""
        return await asyncio.wait_for(self.reader.read(), WAIT_SECONDS)


@dataclass
class Harness:
    proxy: EgressProxy
    registry: Registry
    dns: FakeDns
    net: FakeNet
    echo: Echo
    logs: LogWatch
    replies: list[Reply] = field(default_factory=list)

    @property
    def sandbox_path(self) -> str:
        return self.proxy.config.sandbox_socket

    @property
    def control_path(self) -> str:
        return self.proxy.config.control_socket

    async def control(self, command: object) -> dict[str, Any]:
        raw = command if isinstance(command, bytes) else json.dumps(command).encode() + b"\n"
        reply = await control_raw(self.control_path, raw)
        value: dict[str, Any] = json.loads(reply)
        return value

    async def register(
        self,
        token: str = TOKEN,
        execution_id: str = "exec-1",
        *,
        domains: tuple[str, ...] = ("api.example.test",),
        expires_in: float = 60.0,
    ) -> None:
        command = {
            "op": "register",
            "token_sha256": digest(token),
            "execution_id": execution_id,
            "domains": list(domains),
            "expires_at": time.time() + expires_in,
        }
        assert await self.control(command) == {"ok": True}

    async def revoke(self, execution_id: str = "exec-1") -> None:
        assert await self.control({"op": "revoke", "execution_id": execution_id}) == {"ok": True}

    async def connect(
        self,
        target: str = "api.example.test:443",
        *,
        token: str | None = TOKEN,
        method: str = "CONNECT",
        user: str = "exec",
        early: bytes = b"",
    ) -> Reply:
        lines = [f"{method} {target} HTTP/1.1", f"Host: {target}"]
        if token is not None:
            lines.append(f"Proxy-Authorization: Basic {credentials(token, user)}")
        raw = ("\r\n".join(lines) + "\r\n\r\n").encode() + early
        return await self.send(raw)

    async def send(self, raw: bytes) -> Reply:
        """发一段原始字节当请求头，读回状态行；不是 200 的再读完说明。"""
        reader, writer = await asyncio.open_unix_connection(self.sandbox_path)
        writer.write(raw)
        await writer.drain()
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), WAIT_SECONDS)
        except asyncio.IncompleteReadError:
            head = b""
        status = int(head.split(b" ", 2)[1]) if head else 0
        body = b"" if status == HTTP_OK else await asyncio.wait_for(reader.read(), WAIT_SECONDS)
        reply = Reply(status=status, head=head, body=body, reader=reader, writer=writer)
        self.replies.append(reply)
        return reply

    def close_all(self) -> None:
        for reply in self.replies:
            reply.writer.close()


async def control_raw(path: str, raw: bytes, *, half_close: bool = False) -> bytes:
    """往 control.sock 写一段原始字节，读回一行。"""
    reader, writer = await asyncio.open_unix_connection(path)
    try:
        writer.write(raw)
        if half_close:
            writer.write_eof()
        await writer.drain()
        return await asyncio.wait_for(reader.readline(), WAIT_SECONDS)
    finally:
        writer.close()
