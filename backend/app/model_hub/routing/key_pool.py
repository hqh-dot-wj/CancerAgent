"""多 API Key 凭证池选择器（优先级 + 加权轮询 + 本地/Redis 多实例共享冷却摘除）。

冷却分两类，由异常的 cooldown_scope 决定（docs/design/knowledge-v1.md 第 4.5 节）：
- 凭据级：整把凭据不能用。记在进程内、Redis 键 mh:cred:cd:{凭据 id}，并由调用方写凭据行；
- 模型级：只挡这把凭据调这个模型。记在进程内和 Redis 键 mh:cred:cd:{凭据 id}:m:{模型 id}，
  TTL 为冷却秒数，不写凭据行（写了会经目录快照挡住所有模型）。

选 Key 时两类都查；调用方不给模型 id 时只按凭据级判断。

凭据行状态：invalid（鉴权失败）一直挡住，等管理员处理；cooldown、exhausted 只在
cooldown_until 之前挡住，过了允许再试。调用成功后由执行内核把行复位成 enabled。
"""

from __future__ import annotations

import itertools
import logging
import math
import time
from collections.abc import Callable, Hashable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from app.model_hub.domain.enums import AuthType, CredentialStatus, HostingType
from app.model_hub.domain.exceptions import CooldownScope, ModelCredentialError, ModelGatewayError
from app.model_hub.domain.snapshots import CredentialSnapshot, ProviderSnapshot

logger = logging.getLogger("app.model_hub.key_pool")

_MIN_COOLDOWN_SECONDS = 5.0
_DEFAULT_COOLDOWN_SECONDS = 15.0
# 读到其他实例写的冷却键后，本地同步摘除的时长，避免本轮重复命中
_SHARED_SYNC_SECONDS = 5.0
# exhausted 不在这里：额度会恢复，按 cooldown_until 冷却，过后再试
_BLOCKING_STATUSES = frozenset({CredentialStatus.DISABLED, CredentialStatus.INVALID})
# 冷却过期后视同 enabled 的状态（读接口显示、选 Key 都按这个口径）
_EXPIRING_STATUSES = frozenset({CredentialStatus.COOLDOWN, CredentialStatus.EXHAUSTED})
# 自定义请求头鉴权的密钥就在请求头里，不需要 API Key
_KEYLESS_AUTH = frozenset({AuthType.NONE, AuthType.MTLS, AuthType.CUSTOM_HEADERS})


class AsyncKeyPoolRedisLike(Protocol):
    """凭证冷却状态共享所需的最小异步 Redis 协议。"""

    async def get(self, name: str) -> Any: ...
    async def mget(self, keys: list[str]) -> Any: ...
    async def set(self, name: str, value: str, *, ex: int | None = None) -> Any: ...
    async def delete(self, *names: str) -> Any: ...


@dataclass(slots=True)
class _LocalCooldowns[K: Hashable]:
    """一类冷却在本进程的解冻时刻（monotonic 秒）。

    短冷却与长隔离分开记：长隔离期内再来一次短冷却，不会把解冻时刻提前。
    """

    cooldown_until: dict[K, float] = field(default_factory=dict)
    invalid_until: dict[K, float] = field(default_factory=dict)

    def mark(self, key: K, until: float, *, invalid: bool) -> None:
        self.cooldown_until[key] = until
        if invalid:
            self.invalid_until[key] = until

    def blocks(self, key: K, now: float) -> bool:
        tables = (self.invalid_until, self.cooldown_until)
        return any(table.get(key, -math.inf) > now for table in tables)

    def discard(self, keys: Iterable[K]) -> None:
        for key in list(keys):
            self.cooldown_until.pop(key, None)
            self.invalid_until.pop(key, None)


def scoped_model_id(exc: ModelGatewayError, model_id: str | None) -> str | None:
    """模型级冷却要记在哪个模型上；凭据级（或没给模型 id）返回 None。"""
    return model_id if exc.cooldown_scope == CooldownScope.MODEL else None


def _cooldown_seconds(exc: ModelGatewayError) -> float:
    return max(_MIN_COOLDOWN_SECONDS, exc.cooldown_seconds or _DEFAULT_COOLDOWN_SECONDS)


def _failure_status(exc: ModelGatewayError) -> CredentialStatus:
    if not exc.mark_key_invalid:
        return CredentialStatus.COOLDOWN
    if exc.code == "MODEL_CREDENTIAL_EXHAUSTED":
        return CredentialStatus.EXHAUSTED
    return CredentialStatus.INVALID


def _cooldown_passed(cred: CredentialSnapshot, now_utc: datetime) -> bool:
    until = cred.cooldown_until
    if until is None:
        return True
    until_utc = until.replace(tzinfo=UTC) if until.tzinfo is None else until.astimezone(UTC)
    return until_utc <= now_utc


def _row_allows(cred: CredentialSnapshot, now_utc: datetime) -> bool:
    """凭据行（经目录快照）上的状态与冷却截止时刻是否允许使用。"""
    return cred.status not in _BLOCKING_STATUSES and _cooldown_passed(cred, now_utc)


def credential_row_usable(cred: CredentialSnapshot, now_utc: datetime | None = None) -> bool:
    """只看凭据行（不看进程内与 Redis 冷却）是否可用，供不经 Key 池的鉴权探针挑凭据。"""
    return _row_allows(cred, now_utc or datetime.now(tz=UTC))


def effective_credential_status(
    cred: CredentialSnapshot, now_utc: datetime | None = None
) -> CredentialStatus:
    """读接口显示的状态：冷却、额度用尽过了截止时刻就显示 enabled，只算不写库。"""
    now = now_utc or datetime.now(tz=UTC)
    if cred.status in _EXPIRING_STATUSES and _cooldown_passed(cred, now):
        return CredentialStatus.ENABLED
    return cred.status


def _needs_no_key(provider: ProviderSnapshot) -> bool:
    keyless = provider.auth_type in _KEYLESS_AUTH
    return not provider.credentials and (
        keyless or provider.hosting_type == HostingType.SELF_HOSTED
    )


class CredentialPoolManager:
    """管理供应商多 Key 轮询游标、进程内冷却与跨实例 Redis 共享冷却状态。"""

    def __init__(
        self,
        *,
        redis_client: AsyncKeyPoolRedisLike | None = None,
        key_prefix: str = "mh:cred:cd",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._rr_counter = itertools.count()
        # 凭据级：credential_id -> 解冻时刻
        self._credential_local: _LocalCooldowns[str] = _LocalCooldowns()
        # 模型级：(credential_id, model_id) -> 解冻时刻
        self._model_local: _LocalCooldowns[tuple[str, str]] = _LocalCooldowns()
        self._redis = redis_client
        self._key_prefix = key_prefix.strip(":")
        self._clock = clock

    def _cooldown_redis_key(self, credential_id: str, model_id: str | None = None) -> str:
        base = f"{self._key_prefix}:{credential_id}"
        return base if model_id is None else f"{base}:m:{model_id}"

    def is_available(
        self,
        cred: CredentialSnapshot,
        *,
        now_utc: datetime,
        model_id: str | None = None,
    ) -> bool:
        """先查凭据级（进程内、凭据行），给了模型 id 再查（凭据，模型）级。"""
        now = self._clock()
        if self._credential_local.blocks(cred.id, now) or not _row_allows(cred, now_utc):
            return False
        return model_id is None or not self._model_local.blocks((cred.id, model_id), now)

    def _order_healthy_credentials(
        self,
        provider: ProviderSnapshot,
        healthy: list[CredentialSnapshot],
    ) -> list[CredentialSnapshot | None]:
        if not healthy:
            if provider.auth_type in _KEYLESS_AUTH:
                return [None]
            raise ModelCredentialError(
                f"供应商 {provider.name} ({provider.id}) 当前无可用 API Key（全部禁用或冷却中）",
                exhausted=True,
            )

        # 按 priority 升序分桶，同优先级内按加权展开起点轮询，兼顾主备 Key 与多账号并发分摊
        by_priority: dict[int, list[CredentialSnapshot]] = {}
        for cred in healthy:
            by_priority.setdefault(cred.priority, []).append(cred)

        ordered: list[CredentialSnapshot | None] = []
        offset = next(self._rr_counter)
        for prio in sorted(by_priority):
            bucket = sorted(by_priority[prio], key=lambda c: (-c.weight, c.id))
            start = offset % len(bucket)
            rotated = bucket[start:] + bucket[:start]
            ordered.extend(rotated)
        return ordered

    def _locally_healthy(
        self, provider: ProviderSnapshot, model_id: str | None
    ) -> list[CredentialSnapshot]:
        now_utc = datetime.now(tz=UTC)
        return [
            c
            for c in provider.credentials
            if self.is_available(c, now_utc=now_utc, model_id=model_id)
        ]

    def select_ordered_credentials(
        self,
        provider: ProviderSnapshot,
        *,
        model_id: str | None = None,
    ) -> list[CredentialSnapshot | None]:
        """按本地健康状态、priority 分组及加权轮询返回可依次尝试的 Key 列表。"""
        if _needs_no_key(provider):
            return [None]
        healthy = self._locally_healthy(provider, model_id)
        return self._order_healthy_credentials(provider, healthy)

    async def select_ordered_credentials_async(
        self,
        provider: ProviderSnapshot,
        *,
        model_id: str | None = None,
    ) -> list[CredentialSnapshot | None]:
        """结合本地与 Redis 共享冷却键筛选并排序健康 Key（多实例实时感知冷却状态）。"""
        if _needs_no_key(provider):
            return [None]
        healthy = self._locally_healthy(provider, model_id)
        if healthy:
            healthy = await self._drop_shared_cooldowns(healthy, model_id)
        return self._order_healthy_credentials(provider, healthy)

    async def _drop_shared_cooldowns(
        self,
        creds: Sequence[CredentialSnapshot],
        model_id: str | None,
    ) -> list[CredentialSnapshot]:
        """一次 MGET 读所有候选凭据的两类冷却键，去掉其他实例已冷却的凭据。"""
        if self._redis is None:
            return list(creds)
        scopes: list[str | None] = [None] if model_id is None else [None, model_id]
        pairs = [(cred, scope) for scope in scopes for cred in creds]
        keys = [self._cooldown_redis_key(cred.id, scope) for cred, scope in pairs]
        try:
            values = await self._redis.mget(keys)
        except Exception as exc:
            logger.warning("Failed to read Redis credential cooldown keys: %s", exc)
            return list(creds)
        sync_until = self._clock() + _SHARED_SYNC_SECONDS
        blocked: set[str] = set()
        for (cred, scope), value in zip(pairs, values, strict=True):
            if value is not None:
                blocked.add(cred.id)
                self._mark_local(cred.id, scope, sync_until, invalid=False)
        return [cred for cred in creds if cred.id not in blocked]

    def _mark_local(
        self, credential_id: str, model_id: str | None, until: float, *, invalid: bool
    ) -> None:
        if model_id is None:
            self._credential_local.mark(credential_id, until, invalid=invalid)
        else:
            self._model_local.mark((credential_id, model_id), until, invalid=invalid)

    def mark_failure(
        self,
        credential_id: str,
        exc: ModelGatewayError,
        *,
        model_id: str | None = None,
    ) -> tuple[CredentialStatus, datetime]:
        """按异常计算冷却状态与恢复时刻，写进程内冷却；需要长隔离的另记一份。

        异常是模型级且给了 model_id 时记在（凭据，模型）上，否则记在凭据上。
        """
        cooldown_sec = _cooldown_seconds(exc)
        scope = scoped_model_id(exc, model_id)
        until = self._clock() + cooldown_sec
        self._mark_local(credential_id, scope, until, invalid=exc.mark_key_invalid)
        if scope is not None:
            # 模型级冷却不写凭据行，后台看不到，留一条日志便于排查
            logger.info(
                "Credential %s cooled down for model %s: %s, %.0fs",
                credential_id,
                scope,
                exc.code,
                cooldown_sec,
            )
        return _failure_status(exc), datetime.now(tz=UTC) + timedelta(seconds=cooldown_sec)

    async def mark_failure_async(
        self,
        credential_id: str,
        exc: ModelGatewayError,
        *,
        model_id: str | None = None,
    ) -> tuple[CredentialStatus, datetime]:
        """更新本地冷却并将状态带 TTL 写入 Redis，确保多实例/Worker 秒级感知。"""
        status, until_utc = self.mark_failure(credential_id, exc, model_id=model_id)
        if self._redis is None:
            return status, until_utc
        key = self._cooldown_redis_key(credential_id, scoped_model_id(exc, model_id))
        try:
            await self._redis.set(key, status.value, ex=math.ceil(_cooldown_seconds(exc)))
        except Exception as redis_exc:
            logger.warning(
                "Failed to publish Redis cooldown for credential=%s: %s",
                credential_id,
                redis_exc,
            )
        return status, until_utc

    def _local_model_keys(self, credential_id: str) -> list[tuple[str, str]]:
        tables = (self._model_local.cooldown_until, self._model_local.invalid_until)
        return sorted({key for table in tables for key in table if key[0] == credential_id})

    def clear_local_state(self, credential_id: str) -> None:
        """清掉这把凭据在本进程的凭据级与全部模型级冷却。"""
        self._credential_local.discard([credential_id])
        self._model_local.discard(self._local_model_keys(credential_id))

    async def clear_credential_cooldown_async(self, credential_id: str) -> None:
        """调用成功后清掉这把凭据的凭据级冷却（本进程与 Redis）。

        模型级冷却不动：上游按接口限流，这把凭据调通了别的模型不代表那个模型也恢复了，等 TTL 过期。
        """
        self._credential_local.discard([credential_id])
        if self._redis is None:
            return
        try:
            await self._redis.delete(self._cooldown_redis_key(credential_id))
        except Exception as exc:
            logger.warning("Failed to clear Redis cooldown for %s: %s", credential_id, exc)

    async def clear_state_async(self, credential_id: str) -> None:
        """清本进程状态并删 Redis 凭据级键；本进程记过的模型级键顺带删掉。

        其他进程写的模型级键不扫描，靠 TTL 过期。
        """
        model_keys = [
            self._cooldown_redis_key(cred_id, model_id)
            for cred_id, model_id in self._local_model_keys(credential_id)
        ]
        self.clear_local_state(credential_id)
        if self._redis is None:
            return
        try:
            await self._redis.delete(self._cooldown_redis_key(credential_id), *model_keys)
        except Exception as exc:
            logger.warning("Failed to clear Redis cooldown for %s: %s", credential_id, exc)
