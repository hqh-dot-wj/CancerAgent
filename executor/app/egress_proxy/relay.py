"""隧道建好以后的双向转发（docs/design/executor-v1.md 6.2）：原样转发，不看内容，不查 SNI。

每个方向一个任务：读一块、记流量、写过去、等对方收下。一头读到 EOF 就把 EOF 传给另一头，
两个方向都结束才算完。隧道被关掉（撤销、过期、空闲、超流量、停机）时两头都已断开，
读会立即结束。
"""

from __future__ import annotations

import asyncio

from app.egress_proxy.logs import OK
from app.egress_proxy.registry import Tunnel

CHUNK_BYTES = 64 * 1024
CLOSE_TIMEOUT_SECONDS = 2.0

type Streams = tuple[asyncio.StreamReader, asyncio.StreamWriter]


async def relay(downstream: Streams, upstream: Streams, tunnel: Tunnel) -> None:
    """downstream 是沙箱那头，upstream 是目标那头。"""
    down_reader, down_writer = downstream
    up_reader, up_writer = upstream
    async with asyncio.TaskGroup() as group:
        group.create_task(_pump(down_reader, up_writer, tunnel, upstream=True))
        group.create_task(_pump(up_reader, down_writer, tunnel, upstream=False))


async def _pump(
    source: asyncio.StreamReader, sink: asyncio.StreamWriter, tunnel: Tunnel, *, upstream: bool
) -> None:
    try:
        while data := await source.read(CHUNK_BYTES):
            if not tunnel.account(len(data), upstream=upstream):
                return
            sink.write(data)
            await sink.drain()
        if not tunnel.closed and sink.can_write_eof():
            sink.write_eof()
    except OSError:
        # 一头被对方重置：另一头也断开，不是代理拦的，结果仍记 ok
        tunnel.close(OK)


def shut(writer: asyncio.StreamWriter) -> None:
    """关连接：先把缓冲里的数据发完；CLOSE_TIMEOUT_SECONDS 内发不完就直接断开。"""
    writer.close()
    asyncio.get_running_loop().call_later(CLOSE_TIMEOUT_SECONDS, writer.transport.abort)
