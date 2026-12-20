"""多 API Key 凭证池选择器（优先级 + 加权轮询 + 本地/Redis 多实例共享冷却摘除）。"""

from __future__ import annotations

import itertools
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from app.model_hub.domain.enums import AuthType, CredentialStatus, HostingType
from app.model_hub.domain.exceptions import ModelCredentialError, ModelGatewayError
from app.model_hub.domain.snapshots import CredentialSnapshot, ProviderSnapshot

logger = logging.getLogger("app.model_hub.key_pool")


class AsyncKeyPoolRedisLike(Protocol):
    """凭证冷却状态共享所需的最小异步 Redis 协议。"""

    async def get(self, name: str) -> Any: ...
    async def set(self, name: str, value: str, *, ex: int | None = None) -> Any: ...
    async def delete(self, *names: str) -> Any: ...


class CredentialPoolManager:
    """管理供应商多 Key 轮询游标、进程内毫秒级冷却与跨实例 Redis 共享冷却状态。"""

    def __init__(
        self,
        *,
        redis_client: AsyncKeyPoolRedisLike | None = None,
        key_prefix: str = "mh:cred:cd",
    ) -> None:
        self._rr_counter = itertools.count()
        # credential_id -> monotonic 解冻时刻
        self._local_cooldown_until: dict[str, float] = {}
        # 401/402 等严重失效凭证的本地长隔离期限（credential_id -> monotonic 截止时间）
        self._local_invalid: dict[str, float] = {}
        self._redis = redis_client
        self._key_prefix = key_prefix.strip(":")

    def _cooldown_redis_key(self, credential_id: str) -> str:
        return f"{self._key_prefix}:{credential_id}"

    def is_available(self, cred: CredentialSnapshot, *, now_utc: datetime) -> bool:
        now_mono = time.monotonic()
        invalid_until = self._local_invalid.get(cred.id)
        if invalid_until is not None:
            if invalid_until > now_mono:
                return False
            self._local_invalid.pop(cred.id, None)

        if cred.status in {
            CredentialStatus.DISABLED,
            CredentialStatus.INVALID,
            CredentialStatus.EXHAUSTED,
        }:
            return False
        if cred.cooldown_until is not None:
            cd_utc = (
                cred.cooldown_until.replace(tzinfo=UTC)
                if cred.cooldown_until.tzinfo is None
                else cred.cooldown_until.astimezone(UTC)
            )
            if cd_utc > now_utc:
                return False
        local_until = self._local_cooldown_until.get(cred.id)
        return not (local_until is not None and local_until > now_mono)

    def _order_healthy_credentials(
        self,
        provider: ProviderSnapshot,
        healthy: list[CredentialSnapshot],
    ) -> list[CredentialSnapshot | None]:
        if not healthy:
            if provider.auth_type in {AuthType.NONE, AuthType.MTLS}:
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

    def select_ordered_credentials(
        self,
        provider: ProviderSnapshot,
    ) -> list[CredentialSnapshot | None]:
        """按本地健康状态、priority 分组及加权轮询返回可依次尝试的 Key 列表。"""
        if not provider.credentials and (
            provider.auth_type in {AuthType.NONE, AuthType.MTLS}
            or provider.hosting_type == HostingType.SELF_HOSTED
        ):
            return [None]

        now_utc = datetime.now(tz=UTC)
        healthy = [c for c in provider.credentials if self.is_available(c, now_utc=now_utc)]
        return self._order_healthy_credentials(provider, healthy)

    async def select_ordered_credentials_async(
        self,
        provider: ProviderSnapshot,
    ) -> list[CredentialSnapshot | None]:
        """结合本地与 Redis 共享冷却键筛选并排序健康 Key（多实例实时感知冷却状态）。"""
        if not provider.credentials and (
            provider.auth_type in {AuthType.NONE, AuthType.MTLS}
            or provider.hosting_type == HostingType.SELF_HOSTED
        ):
            return [None]

        now_utc = datetime.now(tz=UTC)
        local_healthy = [c for c in provider.credentials if self.is_available(c, now_utc=now_utc)]
        if self._redis is None or not local_healthy:
            return self._order_healthy_credentials(provider, local_healthy)

        shared_healthy: list[CredentialSnapshot] = []
        for cred in local_healthy:
            try:
                cd_state = await self._redis.get(self._cooldown_redis_key(cred.id))
            except Exception as exc:
                logger.warning("Failed to read Redis credential cooldown key=%s: %s", cred.id, exc)
                shared_healthy.append(cred)
                continue
            if cd_state is not None:
                # 其他实例已打坏并冷却该 Key，在本地短暂同步摘除避免本轮重复命中
                self._local_cooldown_until[cred.id] = time.monotonic() + 5.0
                continue
            shared_healthy.append(cred)

        return self._order_healthy_credentials(provider, shared_healthy)

    def mark_failure(
        self,
        credential_id: str,
        exc: ModelGatewayError,
    ) -> tuple[CredentialStatus, datetime]:
        """根据异常类型计算冷却状态与恢复时刻，并同步写入本地短期/长期隔离状态。"""
        cooldown_sec = max(5.0, exc.cooldown_seconds or 15.0)
        mono_until = time.monotonic() + cooldown_sec
        self._local_cooldown_until[credential_id] = mono_until
        until_utc = datetime.now(tz=UTC) + timedelta(seconds=cooldown_sec)

        if exc.mark_key_invalid:
            status = (
                CredentialStatus.EXHAUSTED
                if exc.code == "MODEL_CREDENTIAL_EXHAUSTED"
                else CredentialStatus.INVALID
            )
            # 长冷却期内在本地明确标记隔离，防止目录缓存未刷新期间继续命中失效 Key
            self._local_invalid[credential_id] = mono_until
            return status, until_utc
        return CredentialStatus.COOLDOWN, until_utc

    async def mark_failure_async(
        self,
        credential_id: str,
        exc: ModelGatewayError,
    ) -> tuple[CredentialStatus, datetime]:
        """更新本地冷却并将状态带 TTL 写入 Redis，确保多实例/Worker 秒级感知。"""
        status, until_utc = self.mark_failure(credential_id, exc)
        if self._redis is not None:
            ttl_sec = max(5, int(exc.cooldown_seconds or 15.0))
            try:
                await self._redis.set(
                    self._cooldown_redis_key(credential_id),
                    status.value,
                    ex=ttl_sec,
                )
            except Exception as redis_exc:
                logger.warning(
                    "Failed to publish Redis cooldown for credential=%s: %s",
                    credential_id,
                    redis_exc,
                )
        return status, until_utc

    def clear_local_state(self, credential_id: str) -> None:
        self._local_cooldown_until.pop(credential_id, None)
        self._local_invalid.pop(credential_id, None)

    async def clear_state_async(self, credential_id: str) -> None:
        self.clear_local_state(credential_id)
        if self._redis is not None:
            try:
                await self._redis.delete(self._cooldown_redis_key(credential_id))
            except Exception as exc:
                logger.warning("Failed to clear Redis cooldown for %s: %s", credential_id, exc)
