"""登录与改密的限流（设计 3.1 第 2 步、3.6）：Redis 令牌桶，登录按来源 IP、改密按用户。

- 登录只计失败：请求开头 login_budget_left 只查看来源 IP 的失败桶还有没有余量、不扣；
  只有「账号或密码错误」才由 count_login_failure 扣一个令牌。整个办公室共用一个出口 IP 时，
  大家正常登录不会把桶耗光。成功、停用（密码是对的）不扣；锁定期内的请求不校验密码、
  不算一次猜测，也不扣，否则被锁的同事反复点登录就能把整个出口 IP 的桶耗光。
- 查看和扣减不是一个原子操作：并发请求可能同时通过检查，短时间内失败次数会略超上限。
  这可以接受：按账号锁定（先占名额再校验，存储里原子完成）才是主防线，
  这个桶只限制单个来源跨账号撒网的速度。
- 改密每次尝试先扣再校验当前密码：当前密码填错不计入账号锁定，这个桶是唯一的防线，
  必须严格；先查看后扣的话，并发请求能一次校验远超上限的猜测。
"""

from __future__ import annotations

import logging
from typing import Protocol

from app.core.redis import RateLimitDecision

logger = logging.getLogger(__name__)

# 登录失败按来源 IP 计数：容量 20，每 15 秒回 1 个
LOGIN_BUCKET_PREFIX = "login:ip:"
LOGIN_BUCKET_CAPACITY = 20
LOGIN_REFILL_SECONDS = 15
# 改密按用户限流（挡住拿到会话的人反复猜当前密码）：容量 10，每 60 秒回 1 个
CHANGE_BUCKET_PREFIX = "password:user:"
CHANGE_BUCKET_CAPACITY = 10
CHANGE_REFILL_SECONDS = 60


class RateLimiter(Protocol):
    """app.core.redis.TokenBucketLimiter 满足这个协议。"""

    async def consume(
        self, bucket_id: str, *, capacity: int, refill_rate_per_sec: float
    ) -> RateLimitDecision: ...

    async def peek(
        self, bucket_id: str, *, capacity: int, refill_rate_per_sec: float
    ) -> RateLimitDecision: ...


async def login_budget_left(limiter: RateLimiter, ip: str) -> bool:
    """只查看这个 IP 的登录失败桶还有没有余量，不扣令牌。Redis 不可用时异常照常抛出：不放行。"""
    decision = await limiter.peek(
        _login_bucket(ip),
        capacity=LOGIN_BUCKET_CAPACITY,
        refill_rate_per_sec=1 / LOGIN_REFILL_SECONDS,
    )
    return decision.allowed


async def count_login_failure(limiter: RateLimiter, ip: str) -> None:
    """账号或密码错误：从这个 IP 的失败桶里扣一个令牌。

    调用时失败次数和审计已写进请求事务。Redis 出错只记日志、不抛出：抛出会让事务回滚，
    这次失败就不计入账号锁定了，而锁定才是主防线。
    """
    try:
        await limiter.consume(
            _login_bucket(ip),
            capacity=LOGIN_BUCKET_CAPACITY,
            refill_rate_per_sec=1 / LOGIN_REFILL_SECONDS,
        )
    except Exception:
        logger.warning("登录失败没能计入来源 IP 的限流桶", exc_info=True)


async def consume_change_attempt(limiter: RateLimiter, user_id: str) -> bool:
    """改密的一次尝试：扣一个令牌，桶空返回 False。Redis 不可用时异常照常抛出：不放行。"""
    decision = await limiter.consume(
        f"{CHANGE_BUCKET_PREFIX}{user_id}",
        capacity=CHANGE_BUCKET_CAPACITY,
        refill_rate_per_sec=1 / CHANGE_REFILL_SECONDS,
    )
    return decision.allowed


def _login_bucket(ip: str) -> str:
    return f"{LOGIN_BUCKET_PREFIX}{ip}"
