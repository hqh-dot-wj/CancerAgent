"""出网授权与隧道（docs/design/executor-v1.md 6.2、6.3）。

- 授权按令牌的哈希存：执行 ID、域名、截止时间。代理只存哈希，查表用哈希作字典键；
- 同一个执行再登记就整份替换：旧令牌作废，旧令牌的在途隧道关掉；
- 撤销、到截止时间都关掉这次执行的在途隧道，所以隧道最长活到授权的截止时间；
- 限额：每个令牌同时开着的隧道、两个方向合计的流量，全局的隧道数，两个方向都空闲的时长。
  流量超了就关掉这个令牌的全部隧道，之后的新隧道回 403。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

from app.egress_proxy.logs import (
    EXPIRED,
    IDLE,
    LIMIT_BYTES,
    LIMIT_TOTAL,
    LIMIT_TUNNELS,
    REPLACED,
    REVOKED,
)
from app.egress_proxy.protocol import (
    BYTES_PER_TOKEN,
    IDLE_SECONDS,
    TUNNELS_PER_TOKEN,
    TUNNELS_TOTAL_DEFAULT,
    RegisterCommand,
)

GRANTS_MAX = 1024  # 同时有效的授权；executor 的并发上限远小于它，到了说明 executor 出了问题
GRANT_TTL_MAX_SECONDS = 3600.0  # 执行最长 30 分钟加 KILL_GRACE，截止时间不会比这更远


@dataclass(frozen=True, slots=True)
class Limits:
    """限额。测试经构造参数调小，不用等真实时长。"""

    tunnels_per_token: int = TUNNELS_PER_TOKEN
    bytes_per_token: int = BYTES_PER_TOKEN
    idle_seconds: float = IDLE_SECONDS
    tunnels_total: int = TUNNELS_TOTAL_DEFAULT


class Abortable(Protocol):
    def abort(self) -> None: ...


class RegistrationError(ValueError):
    """登记被拒。消息回给 executor，不带令牌和哈希。"""


class LimitReached(Exception):
    def __init__(self, result: str) -> None:
        super().__init__(result)
        self.result = result


@dataclass(eq=False, slots=True)
class Grant:
    """一次执行的授权。eq=False：按对象本身比较，替换以后旧授权和新授权不会混。"""

    execution_id: str
    domains: tuple[str, ...]
    expires_at: float  # Unix 时间
    token_sha256: str = field(repr=False)
    bytes_used: int = 0
    exhausted: bool = False
    tunnels: set[Tunnel] = field(default_factory=set, repr=False)
    timer: asyncio.TimerHandle | None = field(default=None, repr=False)

    def close_tunnels(self, reason: str) -> None:
        for tunnel in list(self.tunnels):
            tunnel.close(reason)


class Tunnel:
    """一个隧道：从占上名额到关掉。关掉的原因只记第一次的。"""

    def __init__(self, grant: Grant, limits: Limits) -> None:
        self.grant = grant
        self.bytes_up = 0
        self.bytes_down = 0
        self.reason: str | None = None
        self._limits = limits
        self._loop = asyncio.get_running_loop()
        self._transports: list[Abortable] = []
        self._last_active = self._loop.time()
        self._idle_timer: asyncio.TimerHandle | None = None

    @property
    def closed(self) -> bool:
        return self.reason is not None

    def attach(self, transport: Abortable) -> None:
        """登记隧道一头的连接，关隧道时一起断开。已经关了就立即断开。"""
        if self.closed:
            transport.abort()
            return
        self._transports.append(transport)

    def close(self, reason: str) -> None:
        """立即断开两头（abort：缓冲里还没发出去的数据也不再发）。"""
        if self.reason is None:
            self.reason = reason
        self.stop_watching()
        transports, self._transports = self._transports, []
        for transport in transports:
            transport.abort()

    def account(self, size: int, *, upstream: bool) -> bool:
        """记一块要转发的数据。令牌的流量超了就关掉它的全部隧道，返回 False，这块不转发。"""
        if self.closed:
            return False
        grant = self.grant
        grant.bytes_used += size
        if grant.bytes_used > self._limits.bytes_per_token:
            grant.exhausted = True
            grant.close_tunnels(LIMIT_BYTES)
            return False
        if upstream:
            self.bytes_up += size
        else:
            self.bytes_down += size
        self._last_active = self._loop.time()
        return True

    def watch_idle(self) -> None:
        """隧道建好以后开始计空闲：两个方向都 idle_seconds 秒没有数据就断开。"""
        self._last_active = self._loop.time()
        self._schedule_idle()

    def stop_watching(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _schedule_idle(self) -> None:
        since = self._last_active
        due = since + self._limits.idle_seconds
        self._idle_timer = self._loop.call_at(due, self._check_idle, since)

    def _check_idle(self, since: float) -> None:
        # 计时器只在到点时看一眼：这段时间里有过数据就从最后一次数据起重新计
        self._idle_timer = None
        if self.closed:
            return
        if self._last_active == since:
            self.close(IDLE)
        else:
            self._schedule_idle()


class Registry:
    """授权表和全部在途隧道。只在事件循环的线程里用。"""

    def __init__(
        self, limits: Limits | None = None, *, clock: Callable[[], float] = time.time
    ) -> None:
        self.limits = limits if limits is not None else Limits()
        self._clock = clock
        self._by_token: dict[str, Grant] = {}
        self._by_execution: dict[str, Grant] = {}
        self._tunnels: set[Tunnel] = set()

    @property
    def grant_count(self) -> int:
        return len(self._by_execution)

    @property
    def tunnel_count(self) -> int:
        return len(self._tunnels)

    def register(self, command: RegisterCommand) -> None:
        """登记一次执行的授权；同一个执行再登记就整份替换。"""
        now = self._clock()
        expires_at = command["expires_at"]
        if expires_at <= now:
            raise RegistrationError("expires_at 已经过了")
        if expires_at - now > GRANT_TTL_MAX_SECONDS:
            raise RegistrationError(f"expires_at 不能晚于 {GRANT_TTL_MAX_SECONDS:.0f} 秒以后")
        execution_id = command["execution_id"]
        holder = self._by_token.get(command["token_sha256"])
        if holder is not None and holder.execution_id != execution_id:
            raise RegistrationError("这个令牌已经登记给了别的执行")
        previous = self._by_execution.get(execution_id)
        if previous is None and len(self._by_execution) >= GRANTS_MAX:
            raise RegistrationError("同时有效的授权太多")
        if previous is not None:
            self._drop(previous, REPLACED)
        grant = Grant(
            execution_id=execution_id,
            domains=tuple(command["domains"]),
            expires_at=expires_at,
            token_sha256=command["token_sha256"],
        )
        loop = asyncio.get_running_loop()
        grant.timer = loop.call_later(expires_at - now, self._drop, grant, EXPIRED)
        self._by_token[grant.token_sha256] = grant
        self._by_execution[execution_id] = grant

    def revoke(self, execution_id: str) -> None:
        """撤销授权，关掉这次执行的全部在途隧道。没登记过的什么都不做。"""
        grant = self._by_execution.get(execution_id)
        if grant is not None:
            self._drop(grant, REVOKED)

    def authenticate(self, token_sha256: str) -> Grant | None:
        """按令牌的哈希查授权：哈希作字典键，查表不逐个比较。已过期的当场作废。"""
        grant = self._by_token.get(token_sha256)
        if grant is not None and grant.expires_at <= self._clock():
            self._drop(grant, EXPIRED)
            return None
        return grant

    def open_tunnel(self, grant: Grant) -> Tunnel:
        """占一个隧道名额；超了限额抛 LimitReached。"""
        if grant.exhausted:
            raise LimitReached(LIMIT_BYTES)
        if len(grant.tunnels) >= self.limits.tunnels_per_token:
            raise LimitReached(LIMIT_TUNNELS)
        if len(self._tunnels) >= self.limits.tunnels_total:
            raise LimitReached(LIMIT_TOTAL)
        tunnel = Tunnel(grant, self.limits)
        grant.tunnels.add(tunnel)
        self._tunnels.add(tunnel)
        return tunnel

    def release(self, tunnel: Tunnel) -> None:
        """隧道结束，让出名额。"""
        tunnel.stop_watching()
        tunnel.grant.tunnels.discard(tunnel)
        self._tunnels.discard(tunnel)

    def close_all(self, reason: str) -> None:
        """停机：作废全部授权，关掉全部隧道。"""
        for grant in list(self._by_execution.values()):
            self._drop(grant, reason)
        for tunnel in list(self._tunnels):
            tunnel.close(reason)

    def _drop(self, grant: Grant, reason: str) -> None:
        if self._by_execution.get(grant.execution_id) is grant:
            del self._by_execution[grant.execution_id]
        if self._by_token.get(grant.token_sha256) is grant:
            del self._by_token[grant.token_sha256]
        if grant.timer is not None:
            grant.timer.cancel()
            grant.timer = None
        grant.close_tunnels(reason)
