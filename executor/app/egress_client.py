"""出网授权（docs/design/executor-v1.md 6.2、6.3）：经 control.sock 登记、撤销、探活。

约定在 app/egress_proxy/protocol.py：一个连接一条命令，executor 写一行 JSON（以 \\n 结尾），
代理回一行 {"ok": …} 后关掉连接；连上、写完、读到回复合计不超过 CONTROL_TIMEOUT_SECONDS。
代理只存令牌的哈希，命令里只有哈希，不带令牌本身。

available 取最近一次 ping 的结果：启动时探一次，之后每分钟的维护里再探（service.py）。
不可用时和 M3.1 一样：不预热出网池，声明了域名的执行在起容器之前就返回 SANDBOX_ERROR。
没有接出口代理的环境（关了出网、fake 驱动、平台没有 Unix socket）用 UnavailableEgress。

代理重启会把 control.sock 和 sandbox.sock 一起重建。已经建好的出网沙箱挂的还是旧的
sandbox.sock，连上去被拒。每次探活成功后比一下 control.sock 的 inode 和 ctime，变了就把
generation 加一，维护循环据此换掉空闲的出网沙箱。只 stat control.sock：sandbox.sock 的配置是
Docker 守护进程那边的路径，executor 自己看不到。
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import secrets
import socket
from dataclasses import dataclass, field
from typing import Protocol

from app.config import ExecutorSettings
from app.egress_proxy.protocol import (
    CONTROL_LINE_MAX_BYTES,
    CONTROL_TIMEOUT_SECONDS,
    ControlCommand,
    PingCommand,
    RegisterCommand,
    RevokeCommand,
)

logger = logging.getLogger(__name__)

TOKEN_BYTES = 32
REASON_MAX_CHARS = 200  # 代理回的失败原因，记日志时最多留这么多
PING: PingCommand = {"op": "ping"}

# control.sock 是哪个文件：(st_dev, st_ino, st_ctime_ns)。删掉重建时 inode 号可能被复用，带上 ctime
SocketIdentity = tuple[int, int, int]


class EgressError(Exception):
    """登记、撤销或探活失败。消息里不带令牌和它的哈希。"""


@dataclass(frozen=True, slots=True)
class EgressGrant:
    """一次执行的出网授权。代理只存令牌的哈希。"""

    execution_id: str
    domains: tuple[str, ...]
    expires_at: float  # Unix 时间：执行截止加 KILL_GRACE，再加取容器的余量（execution.py）
    token: str = field(repr=False)

    @property
    def token_sha256(self) -> str:
        return hashlib.sha256(self.token.encode("ascii")).hexdigest()


def new_grant(execution_id: str, domains: tuple[str, ...], expires_at: float) -> EgressGrant:
    """令牌由 executor 生成，一次执行一个（6.3）。"""
    token = secrets.token_urlsafe(TOKEN_BYTES)
    return EgressGrant(
        execution_id=execution_id, domains=domains, expires_at=expires_at, token=token
    )


class EgressClient(Protocol):
    @property
    def available(self) -> bool:
        """最近一次探活的结果；可用时才预热出网池。"""
        ...

    @property
    def generation(self) -> int:
        """探活时看到代理重建 socket 的次数。变了说明代理重启过，之前建好的出网沙箱都不能用了。"""
        ...

    async def ping(self) -> bool:
        """探活，更新并返回 available。不抛异常。"""
        ...

    async def register(self, grant: EgressGrant) -> None:
        """登记授权；失败抛 EgressError。"""
        ...

    async def revoke(self, execution_id: str) -> None:
        """撤销授权，并关掉这次执行的在途隧道；失败抛 EgressError（令牌到期后代理自己作废）。"""
        ...


class UnavailableEgress:
    """没有接出口代理：登记一律失败，探活总是不可用。"""

    @property
    def available(self) -> bool:
        return False

    @property
    def generation(self) -> int:
        return 0

    async def ping(self) -> bool:
        return False

    async def register(self, grant: EgressGrant) -> None:
        raise EgressError("这台 executor 没有接沙箱出口代理，不能出网")

    async def revoke(self, execution_id: str) -> None:
        return None


def _check_reply(raw: bytes) -> None:
    """回复要是一行 JSON 对象，ok 为真；否则抛 EgressError。"""
    if not raw.endswith(b"\n"):
        raise EgressError("出口代理没有回完整的一行")
    try:
        reply = json.loads(raw)
    except ValueError:
        raise EgressError("出口代理的回复不是 JSON") from None
    if not isinstance(reply, dict) or not isinstance(reply.get("ok"), bool):
        raise EgressError("出口代理的回复不合约定")
    if not reply["ok"]:
        reason = reply.get("error")
        text = reason[:REASON_MAX_CHARS] if isinstance(reason, str) else "没有说明原因"
        raise EgressError(f"出口代理拒绝了命令：{text}")


class SocketEgress:
    """经 control.sock 和沙箱出口代理说话。"""

    def __init__(self, control_socket: str, *, timeout_s: float = CONTROL_TIMEOUT_SECONDS) -> None:
        self._path = control_socket
        self._timeout_s = timeout_s
        self._available: bool | None = None  # 还没探过
        self._identity: SocketIdentity | None = None
        self._generation = 0

    @property
    def available(self) -> bool:
        return self._available is True

    @property
    def generation(self) -> int:
        return self._generation

    async def _note_identity(self) -> None:
        """记下 control.sock 是哪个文件；和上次记的不同就是代理重建过 socket。"""
        try:
            info = await asyncio.to_thread(os.stat, self._path)
        except OSError:
            return
        identity = (info.st_dev, info.st_ino, info.st_ctime_ns)
        if self._identity is not None and identity != self._identity:
            self._generation += 1
            logger.warning("沙箱出口代理重建了 socket，之前建好的出网沙箱要换掉")
        self._identity = identity

    async def _exchange(self, line: bytes) -> bytes:
        reader, writer = await asyncio.open_unix_connection(
            self._path, limit=CONTROL_LINE_MAX_BYTES
        )
        try:
            writer.write(line)
            await writer.drain()
            return await reader.readline()
        finally:
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()

    async def _command(self, command: ControlCommand) -> None:
        line = json.dumps(command, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
        try:
            async with asyncio.timeout(self._timeout_s):
                raw = await self._exchange(line)
        except TimeoutError:
            raise EgressError(f"出口代理 {self._timeout_s} 秒内没有回复") from None
        except (OSError, ValueError) as exc:  # 连不上、连接被断开、回复超长
            raise EgressError(f"和出口代理的控制连接出错：{type(exc).__name__}") from None
        _check_reply(raw)

    async def ping(self) -> bool:
        try:
            await self._command(PING)
        except EgressError as exc:
            if self._available is not False:
                logger.warning("沙箱出口代理不可用，暂停出网：%s", exc)
            self._available = False
            return False
        if self._available is not True:
            logger.info("沙箱出口代理可用")
        self._available = True
        await self._note_identity()
        return True

    async def register(self, grant: EgressGrant) -> None:
        command: RegisterCommand = {
            "op": "register",
            "token_sha256": grant.token_sha256,
            "execution_id": grant.execution_id,
            "domains": list(grant.domains),
            "expires_at": grant.expires_at,
        }
        await self._command(command)

    async def revoke(self, execution_id: str) -> None:
        command: RevokeCommand = {"op": "revoke", "execution_id": execution_id}
        await self._command(command)


def build_egress(settings: ExecutorSettings) -> EgressClient:
    """按配置选实现：关了出网、fake 驱动（单元测试）、平台没有 Unix socket 时不连代理。"""
    if not settings.egress_enabled or settings.sandbox_driver == "fake":
        return UnavailableEgress()
    if not hasattr(socket, "AF_UNIX"):
        return UnavailableEgress()
    return SocketEgress(settings.egress_control_socket)
