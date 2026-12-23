"""出网授权（docs/design/executor-v1.md 6.3）：经 control.sock 登记、撤销。

M3.1 只有接口和一个总是登记失败的实现：声明了域名的执行在起容器之前就返回 SANDBOX_ERROR，
预热池也不预热出网池。M3.2 换成真的客户端（一行 JSON 一条命令，见 6.2）。
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, field
from typing import Protocol

TOKEN_BYTES = 32


class EgressError(Exception):
    """登记或撤销失败。消息里不带令牌。"""


@dataclass(frozen=True, slots=True)
class EgressGrant:
    """一次执行的出网授权。代理只存令牌的哈希。"""

    execution_id: str
    domains: tuple[str, ...]
    expires_at: float  # Unix 时间：执行截止加 KILL_GRACE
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
        """出网可用时才预热出网池。"""
        ...

    async def register(self, grant: EgressGrant) -> None:
        """登记授权；失败抛 EgressError。"""
        ...

    async def revoke(self, execution_id: str) -> None:
        """撤销授权，并关掉这次执行的在途隧道。"""
        ...


class UnavailableEgress:
    """M3.1：沙箱出口代理还没接入，登记一律失败。"""

    @property
    def available(self) -> bool:
        return False

    async def register(self, grant: EgressGrant) -> None:
        raise EgressError("沙箱出口代理在 M3.2 接入，现在不能出网")

    async def revoke(self, execution_id: str) -> None:
        return None
