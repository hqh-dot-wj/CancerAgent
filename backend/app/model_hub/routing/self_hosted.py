"""自建集群治理：受控内网白名单校验、分布式租约并发槽位控制与前缀一致性哈希亲和选点。"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any, Protocol
from urllib.parse import urlparse

from app.core.http_safety import (
    HostResolver,
    IPNetwork,
    validate_configured_endpoint_url,
)
from app.model_hub.domain.enums import HostingType, ResourceStatus
from app.model_hub.domain.exceptions import ModelUpstreamUnavailableError
from app.model_hub.domain.snapshots import EndpointSnapshot, ProviderSnapshot

logger = logging.getLogger("app.model_hub.self_hosted")

# 基于 Redis ZSET 的带租约并发槽位获取 Lua 脚本：
# 1) 清除过期僵尸租约；2) 未超限则登记新租约并刷新键 TTL；返回 1=成功，0=槽位已满
_ACQUIRE_SLOT_LUA = """
local key = KEYS[1]
local max_conc = tonumber(ARGV[1])
local now_ms = tonumber(ARGV[2])
local expire_ms = tonumber(ARGV[3])
local lease_id = ARGV[4]
local key_ttl_ms = tonumber(ARGV[5])

redis.call('ZREMRANGEBYSCORE', key, '-inf', now_ms)
local active = tonumber(redis.call('ZCARD', key))
if active >= max_conc then
  return 0
end
redis.call('ZADD', key, expire_ms, lease_id)
redis.call('PEXPIRE', key, key_ttl_ms)
return 1
"""

_RELEASE_SLOT_LUA = """
local key = KEYS[1]
local lease_id = ARGV[1]
return redis.call('ZREM', key, lease_id)
"""


class AsyncSlotRedisLike(Protocol):
    """分布式并发槽位所需的最小 Redis Lua 异步协议。"""

    async def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> Any: ...


def extract_self_hosted_allowed_hosts(
    provider: ProviderSnapshot,
    *,
    allowed_cidrs: Sequence[IPNetwork] | None = None,
    require_explicit_cidr: bool = False,
    resolver: HostResolver | None = None,
) -> tuple[str, ...] | None:
    """为自建集群构造显式登记的内网主机白名单，统一经 http_safety 校验禁环回与云元数据。"""
    if provider.hosting_type != HostingType.SELF_HOSTED:
        return None

    urls = [provider.base_url]
    if provider.rerank_url:
        urls.append(provider.rerank_url)
    for ep in provider.endpoints:
        urls.append(ep.base_url)

    hosts: list[str] = []
    for raw_url in urls:
        cleaned = validate_configured_endpoint_url(
            raw_url,
            is_self_hosted=True,
            allowed_cidrs=allowed_cidrs,
            require_explicit_cidr=require_explicit_cidr,
            resolver=resolver,
        )
        parsed = urlparse(cleaned)
        host = (parsed.hostname or "").strip().lower().rstrip(".")
        if host and host not in hosts:
            hosts.append(host)
    return tuple(hosts)


def _affinity_score(affinity_key: str, endpoint_id: str, weight: int) -> float:
    digest = hashlib.sha256(f"{affinity_key}:{endpoint_id}".encode()).digest()
    unit = int.from_bytes(digest[:8], "big") / float(1 << 64)
    # Rendezvous / Highest Random Weight (HRW) 加权一致性哈希，节点增删时最小化缓存抖动
    safe_unit = min(max(unit, 1e-12), 1.0 - 1e-12)
    return -float(max(1, weight)) / math.log(safe_unit)


class SelfHostedClusterManager:
    """管理自建 vLLM / SGLang / Ollama / TEI 多实例亲和路由与单实例最大在途并发槽位。"""

    def __init__(
        self,
        *,
        slot_wait_timeout_seconds: float = 1.5,
        redis_client: AsyncSlotRedisLike | None = None,
        lease_ttl_seconds: float = 300.0,
        key_prefix: str = "mh:ep:slots",
    ) -> None:
        self._slot_wait_timeout = slot_wait_timeout_seconds
        self._redis = redis_client
        self._lease_ttl_ms = max(5000, int(lease_ttl_seconds * 1000))
        self._key_prefix = key_prefix.strip(":")
        self._semaphores: dict[tuple[str, int], asyncio.Semaphore] = {}

    def select_ordered_endpoints(
        self,
        provider: ProviderSnapshot,
        *,
        affinity_key: str = "",
    ) -> list[EndpointSnapshot]:
        """返回按前缀缓存亲和性（Rendezvous Hashing）排序的健康节点；未配多节点则回退默认 URL。

        没有 enabled 的节点时退而用 unhealthy 的：一次健康检查失败不至于整组不可用。
        disabled 的始终不用。
        """
        healthy = [e for e in provider.endpoints if e.status == ResourceStatus.ENABLED] or [
            e for e in provider.endpoints if e.status == ResourceStatus.UNHEALTHY
        ]
        if not healthy:
            default_max = int(provider.rate_limits.get("concurrency", 32) or 32)
            return [
                EndpointSnapshot(
                    id=f"{provider.id}:default",
                    provider_id=provider.id,
                    name="default",
                    base_url=provider.base_url,
                    max_concurrency=default_max,
                )
            ]

        if len(healthy) == 1 or not affinity_key:
            return sorted(healthy, key=lambda e: (-e.weight, e.id))

        return sorted(
            healthy,
            key=lambda e: _affinity_score(affinity_key, e.id, e.weight),
            reverse=True,
        )

    async def _acquire_distributed_slot(self, endpoint: EndpointSnapshot) -> str:
        redis_client = self._redis
        if redis_client is None:
            raise RuntimeError("Redis client is required for distributed slot acquisition")
        slot_key = f"{self._key_prefix}:{endpoint.id}"
        lease_id = uuid.uuid4().hex
        deadline = time.monotonic() + max(0.0, self._slot_wait_timeout)

        while True:
            now_ms = int(time.time() * 1000)
            expire_ms = now_ms + self._lease_ttl_ms
            acquired = bool(
                int(
                    await redis_client.eval(
                        _ACQUIRE_SLOT_LUA,
                        1,
                        slot_key,
                        endpoint.max_concurrency,
                        now_ms,
                        expire_ms,
                        lease_id,
                        self._lease_ttl_ms + 5000,
                    )
                )
            )
            if acquired:
                return lease_id

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ModelUpstreamUnavailableError(
                    f"自建推理节点 {endpoint.name} ({endpoint.base_url}) 并发槽位已满 "
                    f"(max={endpoint.max_concurrency})，触发溢出切换",
                    code="SELF_HOSTED_CONCURRENCY_FULL",
                    request_possibly_sent=False,
                )
            await asyncio.sleep(min(0.025, remaining))

    async def _release_distributed_slot(self, endpoint: EndpointSnapshot, lease_id: str) -> None:
        if self._redis is None:
            return
        slot_key = f"{self._key_prefix}:{endpoint.id}"
        try:
            await asyncio.shield(self._redis.eval(_RELEASE_SLOT_LUA, 1, slot_key, lease_id))
        except Exception as exc:
            logger.warning(
                "Failed to release distributed slot endpoint=%s lease=%s: %s",
                endpoint.id,
                lease_id,
                exc,
            )

    @asynccontextmanager
    async def acquire_slot(
        self,
        endpoint: EndpointSnapshot,
        *,
        is_self_hosted: bool,
    ) -> AsyncIterator[None]:
        """对自建 GPU 节点强制施加在途并发保护（支持跨实例 Redis 租约，无 Redis 退化信号量）。"""
        if not is_self_hosted or endpoint.max_concurrency <= 0:
            yield
            return

        if self._redis is not None:
            lease_id = await self._acquire_distributed_slot(endpoint)
            try:
                yield
            finally:
                await self._release_distributed_slot(endpoint, lease_id)
            return

        sem_key = (endpoint.id, endpoint.max_concurrency)
        sem = self._semaphores.get(sem_key)
        if sem is None:
            sem = asyncio.Semaphore(endpoint.max_concurrency)
            self._semaphores[sem_key] = sem

        try:
            await asyncio.wait_for(sem.acquire(), timeout=self._slot_wait_timeout)
        except TimeoutError as exc:
            raise ModelUpstreamUnavailableError(
                f"自建推理节点 {endpoint.name} ({endpoint.base_url}) 并发槽位已满 "
                f"(max={endpoint.max_concurrency})，触发溢出切换",
                code="SELF_HOSTED_CONCURRENCY_FULL",
                request_possibly_sent=False,
            ) from exc

        try:
            yield
        finally:
            sem.release()
