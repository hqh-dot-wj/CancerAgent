"""创建类接口幂等键（Idempotency-Key）后端控制底座（对齐 docs/architecture.md 附录 B）。

保护逻辑：
1. 相同 key + 相同请求体且已完成 -> 直接回放已缓存结果（replayed=True）；
2. 相同 key + 不同请求体摘要 -> 抛出 409 IDEMPOTENCY_KEY_CONFLICT；
3. 相同 key 正在并发执行中 -> 抛出 409 IDEMPOTENCY_IN_PROGRESS；
4. 业务执行抛异常时自动清除进行中占位锁，允许客户端安全重试。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from app.core.errors import AppError
from app.core.utils.json_util import dumps_bytes, dumps_str, loads
from app.core.utils.text import sha256_hex


class AsyncIdempotencyRedisLike(Protocol):
    async def get(self, name: str) -> Any: ...
    async def set(
        self,
        name: str,
        value: str,
        *,
        ex: int | None = None,
        nx: bool = False,
    ) -> Any: ...
    async def delete(self, *names: str) -> Any: ...


@dataclass(frozen=True, slots=True)
class IdempotencyOutcome[T]:
    """幂等执行返回包装：标明是否命中了历史回放。"""

    value: T
    replayed: bool


class IdempotencyStore:
    """基于 Redis 的幂等执行器。"""

    def __init__(
        self,
        client: AsyncIdempotencyRedisLike,
        *,
        key_prefix: str = "idem",
        in_progress_ttl_seconds: int = 300,
        completed_ttl_seconds: int = 86400,
    ) -> None:
        self._client = client
        self._prefix = key_prefix
        self._in_progress_ttl = in_progress_ttl_seconds
        self._completed_ttl = completed_ttl_seconds

    @staticmethod
    def fingerprint(payload: Any) -> str:
        return sha256_hex(dumps_bytes(payload, sort_keys=True))

    async def execute[T](
        self,
        *,
        scope: str,
        idempotency_key: str,
        request_payload: Any,
        handler: Callable[[], Awaitable[T]],
    ) -> IdempotencyOutcome[T]:
        clean_key = idempotency_key.strip()
        if not clean_key or len(clean_key) > 128:
            raise AppError(
                status_code=400,
                code="INVALID_IDEMPOTENCY_KEY",
                title="幂等键格式非法",
                detail="Idempotency-Key 长度必须在 1 到 128 个字符之间",
            )

        redis_key = f"{self._prefix}:{scope}:{clean_key}"
        req_hash = self.fingerprint(request_payload)
        placeholder = dumps_str({"state": "in_progress", "request_hash": req_hash})

        acquired = await self._client.set(
            redis_key,
            placeholder,
            ex=self._in_progress_ttl,
            nx=True,
        )
        if not acquired:
            raw_existing = await self._client.get(redis_key)
            if raw_existing is None:
                raise AppError(
                    status_code=409,
                    code="IDEMPOTENCY_IN_PROGRESS",
                    title="重复请求正在处理中",
                    detail="请稍后使用相同 Idempotency-Key 重试",
                )
            existing = loads(raw_existing)
            if existing.get("request_hash") != req_hash:
                raise AppError(
                    status_code=409,
                    code="IDEMPOTENCY_KEY_CONFLICT",
                    title="幂等键冲突",
                    detail="相同的 Idempotency-Key 不能用于内容不同的请求载荷",
                )
            if existing.get("state") == "completed":
                return IdempotencyOutcome(value=existing["response"], replayed=True)
            raise AppError(
                status_code=409,
                code="IDEMPOTENCY_IN_PROGRESS",
                title="重复请求正在处理中",
                detail="同一 Idempotency-Key 对应的请求尚未完成，请稍后重试",
            )

        try:
            result = await handler()
        except Exception:
            await self._client.delete(redis_key)
            raise

        completed_record = dumps_str(
            {"state": "completed", "request_hash": req_hash, "response": result}
        )
        await self._client.set(redis_key, completed_record, ex=self._completed_ttl)
        return IdempotencyOutcome(value=result, replayed=False)
