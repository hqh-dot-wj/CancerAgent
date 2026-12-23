"""包和审核的写操作共用的上下文与审计（docs/design/store-v1.md 4.10）。

做成了，审计和业务写在同一个事务里；抛 StoreError 就是被拒绝，另开事务记下来，再原样抛出。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.accounts.deps import CurrentAccount
from app.audit import AuditEvent, record, record_detached
from app.enums import AuditOutcome
from app.errors import StoreError


@dataclass(slots=True)
class AuditDraft:
    """目标和摘要可以边做边填：如上传要读出清单，才知道是哪个包的哪个版本。"""

    target: tuple[str, str | None]
    summary: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class WriteContext:
    """session 是请求的事务；factory 只用来另开事务记被拒绝的操作。"""

    session: AsyncSession
    factory: async_sessionmaker[AsyncSession]
    account: CurrentAccount

    @asynccontextmanager
    async def auditing_refusals(
        self, action: str, target: tuple[str, str | None]
    ) -> AsyncIterator[AuditDraft]:
        """只管被拒绝的；做成了，由调用方写审计。"""
        draft = AuditDraft(target)
        try:
            yield draft
        except StoreError as exc:
            # 先放开行锁、还掉连接：一个请求占着两个连接的话，并发的拒绝会把连接池耗光
            await self.session.rollback()
            event = AuditEvent(action, self.account.actor(), draft.target, draft.summary)
            await record_detached(
                self.factory, event, outcome=AuditOutcome.DENIED, error_code=exc.code
            )
            raise

    @asynccontextmanager
    async def audited(
        self, action: str, target: tuple[str, str | None]
    ) -> AsyncIterator[AuditDraft]:
        async with self.auditing_refusals(action, target) as draft:
            yield draft
        event = AuditEvent(action, self.account.actor(), draft.target, draft.summary)
        record(self.session, event)
