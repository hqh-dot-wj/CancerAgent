"""库里的签名元数据，和串行修改它的锁（docs/design/store-v1.md 5.4）。

published_at 不为空的行才算上线：三个在线角色在 timestamp.json 传完以后的同一个事务里一起写上，所以
各角色最新的上线版本总是互相对得上的一套。没写上的是中途失败留下的，它们的版本号不再用。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, func, literal, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from tuf.api.exceptions import RepositoryError
from tuf.api.metadata import Metadata, Root, Snapshot, Targets, Timestamp

from app.config import StoreSettings
from app.enums import TufRole
from app.ids import utcnow
from app.jobs.context import JobContext
from app.storage import PackageStorage
from app.tuf.errors import MetadataCorruptError, RootMissingError
from app.tuf.signers import SignerProvider
from app.tuf.tables import TufMetadataTable

METADATA_LOCK_KEY = 0x5455_465F_4D45_5441  # "TUF_META"，全库唯一


@dataclass(frozen=True, slots=True)
class SigningContext:
    """改元数据要用的东西：任务从 JobContext 取，root publish 命令自己装配。"""

    settings: StoreSettings
    session_factory: async_sessionmaker[AsyncSession]
    storage: PackageStorage
    signers: SignerProvider
    clock: Callable[[], datetime] = utcnow

    @classmethod
    def of(cls, ctx: JobContext) -> SigningContext:
        return cls(
            settings=ctx.settings,
            session_factory=ctx.session_factory,
            storage=ctx.storage,
            signers=ctx.signers,
            clock=ctx.clock,
        )

    def now(self) -> datetime:
        """元数据、目录里的时间都精确到秒。"""
        return self.clock().replace(microsecond=0)


class MetadataLock:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def ensure_held(self) -> None:
        """锁跟着这条连接走，连接断了锁就放开了，别的进程可能已经在改；这时抛异常，任务重来。"""
        await self._session.execute(select(literal(1)))


@asynccontextmanager
async def metadata_lock(
    factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[MetadataLock]:
    """改元数据全程拿着的锁，拿不到就等。单独占一条连接，事务结束时自动放开。"""
    async with factory() as session, session.begin():
        key = literal(METADATA_LOCK_KEY, BigInteger)
        await session.execute(select(func.pg_advisory_xact_lock(key)))
        yield MetadataLock(session)


@dataclass(frozen=True, slots=True)
class Chain:
    """上线的三份在线元数据：timestamp 指着 snapshot，snapshot 指着 targets。"""

    targets: Metadata[Targets]
    snapshot: Metadata[Snapshot]
    timestamp: Metadata[Timestamp]

    def members(self) -> tuple[tuple[TufRole, Metadata[Any]], ...]:
        return (
            (TufRole.TARGETS, self.targets),
            (TufRole.SNAPSHOT, self.snapshot),
            (TufRole.TIMESTAMP, self.timestamp),
        )


@dataclass(frozen=True, slots=True)
class SigningState:
    """chain 为空：root 有了，在线元数据还没发布过。highest 是各角色用过的最大版本号。"""

    root: Metadata[Root]
    chain: Chain | None
    highest: Mapping[TufRole, int]


def trusts(root: Root, role: TufRole, metadata: Metadata[Any]) -> bool:
    result = root.get_verification_result(role.value, metadata.signed_bytes, metadata.signatures)
    return result.verified


def _read_chain(bodies: Mapping[TufRole, bytes]) -> Chain | None:
    if not {TufRole.TARGETS, TufRole.SNAPSHOT, TufRole.TIMESTAMP} <= bodies.keys():
        return None
    return Chain(
        targets=Metadata[Targets].from_bytes(bodies[TufRole.TARGETS]),
        snapshot=Metadata[Snapshot].from_bytes(bodies[TufRole.SNAPSHOT]),
        timestamp=Metadata[Timestamp].from_bytes(bodies[TufRole.TIMESTAMP]),
    )


async def load_published(session: AsyncSession) -> dict[TufRole, TufMetadataTable]:
    """各角色最新的上线版本。"""
    stmt = (
        select(TufMetadataTable)
        .where(TufMetadataTable.published_at.is_not(None))
        .ext(distinct_on(TufMetadataTable.role))
        .order_by(TufMetadataTable.role, TufMetadataTable.version.desc())
    )
    rows = await session.scalars(stmt)
    return {TufRole(row.role): row for row in rows}


async def _highest_versions(session: AsyncSession) -> dict[TufRole, int]:
    """包括签好了没上线的：它们的版本号也算用过了。"""
    latest = func.max(TufMetadataTable.version)
    rows = await session.execute(
        select(TufMetadataTable.role, latest).group_by(TufMetadataTable.role)
    )
    return {TufRole(role): version for role, version in rows}


def _read_verified(bodies: Mapping[TufRole, bytes]) -> tuple[Metadata[Root], Chain | None]:
    """在线元数据要通过 root 的校验：通不过说明库里的内容被改过，不能接着它往下签。"""
    try:
        root = Metadata[Root].from_bytes(bodies[TufRole.ROOT])
        chain = _read_chain(bodies)
    except RepositoryError as exc:
        raise MetadataCorruptError("库里的元数据读不出来") from exc
    for role, metadata in chain.members() if chain else ():
        if not trusts(root.signed, role, metadata):
            raise MetadataCorruptError(f"库里的 {role.value} 元数据通不过 root 的校验")
    return root, chain


async def find_state(session: AsyncSession) -> SigningState | None:
    """现在上线的一套元数据，还没有 root 时为空。"""
    published = await load_published(session)
    if TufRole.ROOT not in published:
        return None
    bodies = {role: row.body for role, row in published.items()}
    # targets 大了以后，解析和验签要几秒，放到线程里，不挡住续租和另一路任务
    root, chain = await asyncio.to_thread(_read_verified, bodies)
    return SigningState(root=root, chain=chain, highest=await _highest_versions(session))


async def load_state(session: AsyncSession) -> SigningState:
    state = await find_state(session)
    if state is None:
        raise RootMissingError
    return state
