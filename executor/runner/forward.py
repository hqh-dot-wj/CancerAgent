"""运行器里的转发（docs/design/executor-v1.md 6.1）：127.0.0.1:3128 接到 /run/egress.sock。

只在出网的执行里起（请求里 egress 为真）。沙箱完全断网，只能连挂进来的出口代理的 Unix socket；
用户代码按代理变量连 127.0.0.1:3128，这里每来一个 TCP 连接，就新开一个到 socket 的 Unix 连接，
两个方向原样搬字节，任一边关了两边都关。代理在 socket 那头说 HTTP，只接受 CONNECT host:443，
令牌在 Proxy-Authorization 里；转发不看内容，也不解析任何名字（沙箱里没有 DNS，监听地址是数字）。

在运行器（1 号进程）的事件循环里跑，和看管子进程的是同一个循环，不占线程，也不在用户代码的
子进程里；用户代码结束后关掉，在途的连接一并断开。只用标准库，只在 Linux 上用。
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
from collections.abc import AsyncIterator
from dataclasses import dataclass

from runner.channel import SetupError
from runner.protocol import EGRESS_SOCKET_PATH, PROXY_HOST, PROXY_PORT

CHUNK_BYTES = 64 * 1024
BACKLOG = 64
# 同时开着的连接。代理那边每个令牌最多 8 条隧道，这里多留一些给正在关的；超出的连上就关掉，
# 免得用户代码开很多连接耗尽运行器的文件描述符
MAX_TUNNELS = 32
CLOSE_GRACE_SECONDS = 1.0  # 关连接时等缓冲里的数据写完，到点直接断开

Stream = tuple[asyncio.StreamReader, asyncio.StreamWriter]


@dataclass(frozen=True, slots=True)
class Endpoints:
    """转发的两端。沙箱里用默认值；测试换成临时的 socket 和空闲端口。"""

    socket_path: str = EGRESS_SOCKET_PATH
    host: str = PROXY_HOST
    port: int = PROXY_PORT


SANDBOX = Endpoints()


def listen(endpoints: Endpoints) -> socket.socket:
    """在 host:port 上监听。绑不上（比如端口被占）时抛 SetupError，不跑用户代码。"""
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.bind((endpoints.host, endpoints.port))
        listener.listen(BACKLOG)
    except OSError as exc:
        listener.close()
        raise SetupError(f"转发监听不了 {endpoints.host}:{endpoints.port}：{exc}") from exc
    return listener


async def _pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while chunk := await reader.read(CHUNK_BYTES):
        writer.write(chunk)
        await writer.drain()


async def _wait_closed(writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(OSError):
        await writer.wait_closed()


async def close_all(*writers: asyncio.StreamWriter) -> None:
    """关掉连接：先让缓冲里的数据写完，最多等 CLOSE_GRACE_SECONDS，到点或被取消就直接断开。"""
    for writer in writers:
        writer.close()
    try:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(CLOSE_GRACE_SECONDS):
                await asyncio.gather(*(_wait_closed(writer) for writer in writers))
    finally:
        for writer in writers:
            writer.transport.abort()


async def splice(left: Stream, right: Stream) -> None:
    """两个方向原样搬字节；任一边读到 EOF 或出错，两边都关。"""
    pumps = {
        asyncio.create_task(_pump(left[0], right[1])),
        asyncio.create_task(_pump(right[0], left[1])),
    }
    try:
        await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for pump in pumps:
            pump.cancel()
        try:
            await asyncio.gather(*pumps, return_exceptions=True)
        finally:
            await close_all(left[1], right[1])


class Forwarder:
    """一次执行的转发：监听由调用方建好（listen），这里接连接、开隧道、关的时候全部断开。"""

    def __init__(
        self, listener: socket.socket, socket_path: str, *, max_tunnels: int = MAX_TUNNELS
    ) -> None:
        self._listener = listener
        self._socket_path = socket_path
        self._max_tunnels = max_tunnels
        self._tunnels: set[asyncio.Task[None]] = set()
        self._server: asyncio.Server | None = None
        self._closing = False

    @property
    def tunnels(self) -> int:
        return len(self._tunnels)

    async def start(self) -> None:
        self._server = await asyncio.start_server(
            self._accept, sock=self._listener, limit=CHUNK_BYTES
        )

    async def _accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is None or self._closing or len(self._tunnels) >= self._max_tunnels:
            await close_all(writer)
            return
        self._tunnels.add(task)
        try:
            await self._tunnel((reader, writer))
        finally:
            self._tunnels.discard(task)
            writer.transport.abort()  # 开隧道时被取消也不留下半开的连接；已经关了的不受影响

    async def _tunnel(self, client: Stream) -> None:
        try:
            upstream = await asyncio.open_unix_connection(self._socket_path, limit=CHUNK_BYTES)
        except OSError:  # 代理不在：断开这个连接，用户代码看到的是连接被关
            await close_all(client[1])
            return
        await splice(client, upstream)

    async def close(self) -> None:
        """不再接新连接，断开在途的连接。"""
        self._closing = True
        if self._server is not None:
            self._server.close()
        tunnels = list(self._tunnels)
        for task in tunnels:
            task.cancel()
        await asyncio.gather(*tunnels, return_exceptions=True)
        self._listener.close()


@contextlib.asynccontextmanager
async def forwarding(listener: socket.socket | None, socket_path: str) -> AsyncIterator[None]:
    """在 with 块里转发；listener 为 None（不出网的执行）时什么都不做。"""
    if listener is None:
        yield
        return
    forwarder = Forwarder(listener, socket_path)
    await forwarder.start()
    try:
        yield
    finally:
        await forwarder.close()
