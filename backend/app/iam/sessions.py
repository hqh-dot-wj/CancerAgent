"""Redis 会话存储（设计 3.2），实现 app.iam.ports.SessionStore。

- 令牌只出现在 Cookie 里，服务端只存它的 SHA-256 摘要（session_id）：
  Redis 内容泄露也拿不到可用令牌。
- iam:sess:{session_id} 存 JSON，TTL = min(闲置超时, 绝对有效期剩余)，键到期即会话失效；
  读出后仍按记录里的时间再校验一次，不只依赖 TTL。
- iam:sess:user:{user_id} 是该用户的 session_id 集合，用于列出和吊销；
  键自然过期后留下的成员在新建会话时顺手清理。
- 新建会话的 SET 会话键与 SADD 索引放在同一个 MULTI/EXEC 里：任何时刻，有效的会话一定在索引里。
  「全部下线」先 SMEMBERS 取快照再删，快照之前建好的会话必在快照里、必被删掉；快照之后才建好的
  属于新登录，留在索引里，下一次「全部下线」照样找得到。分两步写的话，「全部下线」插在两步之间
  会先把索引成员删了，随后写入的会话就再也吊销不到。
- 续期节流：距 last_seen_at 达到 touch_interval_seconds 才写回并续期，避免每个请求都写 Redis。
- 只用批量命令（MGET、多键 DEL、多成员 SREM），不在循环里逐条访问 Redis。
- Redis 异常不吞掉，由上层按 500 失败处理（不放行）。
"""

from __future__ import annotations

import dataclasses
import hashlib
import math
import re
import secrets
from collections.abc import Awaitable, Callable, Sequence, Set
from datetime import UTC, datetime
from typing import Any, Protocol

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from app.core.config import Settings
from app.iam.ports import SessionRecord

SESSION_KEY_PREFIX = "iam:sess:"
USER_INDEX_KEY_PREFIX = "iam:sess:user:"
TOKEN_BYTES = 32
DEFAULT_TOUCH_INTERVAL_SECONDS = 60

# token_urlsafe 输出无填充的 base64url：每 3 字节 4 个字符，32 字节为 43 个字符
_TOKEN_LENGTH = math.ceil(TOKEN_BYTES * 4 / 3)
_TOKEN_RE = re.compile(rf"[A-Za-z0-9_-]{{{_TOKEN_LENGTH}}}")
_SESSION_ID_RE = re.compile(r"[0-9a-f]{64}")


class SessionPipelineLike(Protocol):
    """MULTI/EXEC 事务：命令只排队（返回值不用），execute() 时一次提交、原子执行。"""

    def set(self, name: str, value: str, *, ex: int | None = None) -> object: ...

    def sadd(self, name: str, *values: str) -> object: ...

    def expire(self, name: str, time: int) -> object: ...

    def execute(self) -> Awaitable[list[Any]]: ...


class SessionRedisLike(Protocol):
    """会话存储用到的 Redis 命令。

    方法声明为返回 Awaitable 的普通方法：redis.asyncio.Redis 与测试里的 FakeAsyncRedis
    都能直接满足，装配时不需要 type: ignore。
    """

    def pipeline(self, transaction: bool = True) -> SessionPipelineLike: ...

    def get(self, name: str) -> Awaitable[str | bytes | None]: ...

    def mget(self, keys: Sequence[str]) -> Awaitable[Sequence[str | bytes | None]]: ...

    def set(
        self, name: str, value: str, *, ex: int | None = None, xx: bool = False
    ) -> Awaitable[Any]: ...

    def delete(self, *names: str) -> Awaitable[int]: ...

    def sadd(self, name: str, *values: str) -> Awaitable[int]: ...

    def srem(self, name: str, *values: str) -> Awaitable[int]: ...

    def smembers(self, name: str) -> Awaitable[Set[str | bytes]]: ...

    def expire(self, name: str, time: int) -> Awaitable[Any]: ...


class _StoredSession(BaseModel):
    """Redis 里的会话 JSON；字段缺失、类型不对、时间不带时区都按损坏处理。"""

    model_config = ConfigDict(extra="ignore", frozen=True)

    user_id: str = Field(min_length=1)
    created_at: AwareDatetime
    last_seen_at: AwareDatetime
    ip: str | None = None
    user_agent: str | None = None


def utc_now() -> datetime:
    return datetime.now(UTC)


def session_id_for_token(token: str) -> str:
    """会话令牌 → session_id（SHA-256 十六进制摘要）。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def session_key(session_id: str) -> str:
    return f"{SESSION_KEY_PREFIX}{session_id}"


def user_index_key(user_id: str) -> str:
    return f"{USER_INDEX_KEY_PREFIX}{user_id}"


def _encode(record: SessionRecord) -> str:
    return _StoredSession(
        user_id=record.user_id,
        created_at=record.created_at,
        last_seen_at=record.last_seen_at,
        ip=record.ip,
        user_agent=record.user_agent,
    ).model_dump_json()


def _decode(session_id: str, raw: object) -> SessionRecord | None:
    if not isinstance(raw, str | bytes):
        return None
    try:
        stored = _StoredSession.model_validate_json(raw)
    except ValidationError:
        return None
    return SessionRecord(
        session_id=session_id,
        user_id=stored.user_id,
        created_at=stored.created_at.astimezone(UTC),
        last_seen_at=stored.last_seen_at.astimezone(UTC),
        ip=stored.ip,
        user_agent=stored.user_agent,
    )


def _as_text(value: str | bytes) -> str:
    return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value


def _seconds_since(moment: datetime, now: datetime) -> float:
    # 多实例时钟略有偏差时，未来时间按 0 处理，避免 TTL 超过配置值
    return max(0.0, (now - moment).total_seconds())


class RedisSessionStore:
    """SessionStore 的 Redis 实现。clock 返回带时区的 UTC 时间，测试里可替换。"""

    def __init__(
        self,
        client: SessionRedisLike,
        *,
        idle_seconds: int,
        absolute_seconds: int,
        touch_interval_seconds: int = DEFAULT_TOUCH_INTERVAL_SECONDS,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        if idle_seconds <= 0 or absolute_seconds <= 0:
            raise ValueError("会话闲置超时与绝对有效期必须为正数")
        # 续期间隔不小于闲置超时的话，持续活跃的会话也会在两次续期之间过期
        if not 0 <= touch_interval_seconds < idle_seconds:
            raise ValueError("续期间隔必须小于闲置超时")
        self._client = client
        self._idle = idle_seconds
        self._absolute = absolute_seconds
        self._touch_interval = touch_interval_seconds
        self._clock = clock

    @classmethod
    def from_settings(cls, client: SessionRedisLike, settings: Settings) -> RedisSessionStore:
        return cls(
            client,
            idle_seconds=settings.session_idle_seconds,
            absolute_seconds=settings.session_ttl_seconds,
        )

    # ------------------------------------------------------------ SessionStore

    async def create_session(
        self, user_id: str, *, ip: str | None, user_agent: str | None
    ) -> tuple[str, SessionRecord]:
        token = secrets.token_urlsafe(TOKEN_BYTES)
        now = self._clock()
        record = SessionRecord(
            session_id=session_id_for_token(token),
            user_id=user_id,
            created_at=now,
            last_seen_at=now,
            ip=ip,
            user_agent=user_agent,
        )
        await self._prune_index(user_id, now)
        index_key = user_index_key(user_id)
        # 会话键和索引成员同一个事务写入（见模块说明）；事务失败时异常抛出，令牌不会交出去
        transaction = self._client.pipeline(transaction=True)
        transaction.set(
            session_key(record.session_id), _encode(record), ex=self._ttl_seconds(record, now)
        )
        transaction.sadd(index_key, record.session_id)
        transaction.expire(index_key, self._absolute)
        await transaction.execute()
        return token, record

    async def resolve_session(self, token: str) -> SessionRecord | None:
        if not _TOKEN_RE.fullmatch(token):
            return None
        session_id = session_id_for_token(token)
        raw = await self._client.get(session_key(session_id))
        if raw is None:
            return None
        record = _decode(session_id, raw)
        now = self._clock()
        if record is None or self._is_expired(record, now):
            await self._discard(session_id, record)
            return None
        if _seconds_since(record.last_seen_at, now) < self._touch_interval:
            return record
        return await self._touch(record, now)

    async def revoke_session(self, session_id: str) -> bool:
        # 只接受摘要格式，防止拼出 iam:sess:user:* 之类的键误删用户索引
        if not _SESSION_ID_RE.fullmatch(session_id):
            return False
        key = session_key(session_id)
        record = _decode(session_id, await self._client.get(key))
        deleted = await self._client.delete(key)
        if record is not None:
            await self._client.srem(user_index_key(record.user_id), session_id)
        return bool(deleted)

    async def revoke_user_sessions(
        self, user_id: str, *, except_session_id: str | None = None
    ) -> int:
        index_key = user_index_key(user_id)
        members = await self._index_members(index_key)
        targets = [sid for sid in members if sid != except_session_id]
        if not targets:
            return 0
        deleted = await self._client.delete(*(session_key(sid) for sid in targets))
        await self._client.srem(index_key, *targets)
        return int(deleted)

    async def list_user_sessions(self, user_id: str) -> list[SessionRecord]:
        """只读：过期成员留给下次新建会话时清理。"""
        session_ids = await self._index_members(user_index_key(user_id))
        now = self._clock()
        records = await self._load_records(session_ids)
        alive = [
            record
            for record in records.values()
            if record.user_id == user_id and not self._is_expired(record, now)
        ]
        alive.sort(key=lambda r: (r.last_seen_at, r.created_at, r.session_id), reverse=True)
        return alive

    # ------------------------------------------------------------ 内部

    def _is_expired(self, record: SessionRecord, now: datetime) -> bool:
        return (
            _seconds_since(record.created_at, now) >= self._absolute
            or _seconds_since(record.last_seen_at, now) >= self._idle
        )

    def _ttl_seconds(self, record: SessionRecord, now: datetime) -> int:
        remaining = min(
            self._idle - _seconds_since(record.last_seen_at, now),
            self._absolute - _seconds_since(record.created_at, now),
        )
        # 向上取整：键最多比记录晚不到 1 秒消失，读出时仍按记录里的时间判定
        return max(1, math.ceil(remaining))

    async def _touch(self, record: SessionRecord, now: datetime) -> SessionRecord | None:
        touched = dataclasses.replace(record, last_seen_at=now)
        # XX：键仍存在才写回。若刚被并发吊销，不能把它写活
        written = await self._client.set(
            session_key(record.session_id),
            _encode(touched),
            ex=self._ttl_seconds(touched, now),
            xx=True,
        )
        return touched if written else None

    async def _discard(self, session_id: str, record: SessionRecord | None) -> None:
        await self._client.delete(session_key(session_id))
        if record is not None:
            await self._client.srem(user_index_key(record.user_id), session_id)

    async def _index_members(self, index_key: str) -> list[str]:
        members = await self._client.smembers(index_key)
        # 只认摘要格式的成员，异常成员不会被拼成其他键去读写
        return sorted(sid for sid in map(_as_text, members) if _SESSION_ID_RE.fullmatch(sid))

    async def _load_records(self, session_ids: Sequence[str]) -> dict[str, SessionRecord]:
        """MGET 一次取回；键已不存在或数据损坏的不出现在结果里。"""
        if not session_ids:
            return {}
        raws = await self._client.mget([session_key(sid) for sid in session_ids])
        decoded = (_decode(sid, raw) for sid, raw in zip(session_ids, raws, strict=True))
        return {record.session_id: record for record in decoded if record is not None}

    async def _prune_index(self, user_id: str, now: datetime) -> None:
        """清理用户索引：键已过期、数据损坏或按记录时间已失效的成员。"""
        index_key = user_index_key(user_id)
        session_ids = await self._index_members(index_key)
        if not session_ids:
            return
        records = await self._load_records(session_ids)
        stale = [
            sid for sid in session_ids if sid not in records or self._is_expired(records[sid], now)
        ]
        if not stale:
            return
        await self._client.srem(index_key, *stale)
        # 键已不存在的 DEL 是空操作；损坏或按时间已失效但还没到 TTL 的键一并删掉
        await self._client.delete(*(session_key(sid) for sid in stale))
