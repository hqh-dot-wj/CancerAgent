"""后端工具箱、韧性 HTTP 客户端、ETag/幂等/分布式锁/缓存/协程托管与 CLI 单元测试。"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import httpx
import pytest

import cli as platform_cli
from app.core.cache import CacheClient
from app.core.errors import AppError
from app.core.etag import assert_if_match, compute_etag, is_not_modified
from app.core.http_client import (
    CircuitBreaker,
    CircuitOpenError,
    ResilientHttpClient,
    RetryPolicy,
    UpstreamServiceError,
)
from app.core.idempotency import IdempotencyStore
from app.core.lifecycle import BackgroundTaskRegistry
from app.core.locking import DistributedLockManager, LockAcquireError
from app.core.logging import request_id_var
from app.core.schemas import BaseSchema
from app.core.utils import (
    Timer,
    dumps_str,
    gather_bounded,
    loads,
    new_prefixed_id,
    normalize_text,
    sha256_hex,
    sha256_stream,
    truncate_text,
    uuid7,
)
from tests.conftest import FakeAsyncRedis
from tests.helpers.http_recorder import RecordedExchange, ReplayTransport


class _DemoSchema(BaseSchema):
    name: str
    created_at: datetime


@pytest.mark.unit
def test_uuid7_monotonic_orjson_schema_and_text_utils() -> None:
    generated = [uuid7() for _ in range(50)]
    assert all(u.version == 7 for u in generated)
    assert generated == sorted(generated)
    assert len(set(generated)) == 50

    prefixed = new_prefixed_id("agt")
    assert prefixed.startswith("agt_") and len(prefixed) == 36

    schema = _DemoSchema(name="  售前助手  ", created_at=datetime(2026, 12, 19, 12, 0, tzinfo=UTC))
    assert schema.name == "售前助手"
    dumped = loads(schema.model_dump_json())
    assert dumped["created_at"] == "2026-12-19T12:00:00Z"

    raw_json = dumps_str({"id": generated[0], "ok": True})
    assert loads(raw_json)["id"] == str(generated[0])

    cleaned = normalize_text("ＡＢＣ　１２３  \r\n\r\n\r\n第二行\t\n")
    assert cleaned == "ABC 123\n\n第二行"

    truncated = truncate_text("中文测试内容很长很长", max_bytes=20, suffix="...")
    assert truncated.endswith("...")
    assert len(truncated.encode("utf-8")) <= 20

    stream_hash, total = sha256_stream([b"hello ", b"world"])
    assert total == 11
    assert stream_hash == sha256_hex("hello world")


@pytest.mark.unit
async def test_gather_bounded_respects_concurrency_and_order() -> None:
    active = 0
    peak = 0

    async def work(n: int) -> int:
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.01)
        active -= 1
        return n * 2

    with Timer() as timer:
        out = await gather_bounded(range(10), work, concurrency=3)

    assert out == [n * 2 for n in range(10)]
    assert peak <= 3
    assert timer.elapsed_ms > 0


@pytest.mark.unit
async def test_resilient_http_client_retry_circuit_breaker_sse_and_limit() -> None:
    calls = 0
    delays: list[float] = []

    async def fake_sleep(sec: float) -> None:
        delays.append(sec)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if request.url.path == "/flaky":
            if calls == 1:
                return httpx.Response(429, headers={"Retry-After": "2"}, text="rate limited")
            return httpx.Response(
                200,
                json={"ok": True, "req_id": request.headers.get("x-request-id")},
            )
        if request.url.path == "/always-503":
            return httpx.Response(503, text="down")
        if request.url.path == "/huge":
            return httpx.Response(200, content=b"x" * 2048)
        if request.url.path == "/stream":
            sse_body = (
                ": keepalive\n\n"
                "id: 1-0\n"
                "event: delta\n"
                'data: {"text":"你"}\n\n'
                "id: 2-0\n"
                "event: delta\n"
                'data: {"text":"好"}\n\n'
            )
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=sse_body.encode("utf-8"),
            )
        return httpx.Response(404)

    now = 100.0
    breaker = CircuitBreaker(
        "llm", failure_threshold=2, recovery_timeout_seconds=10.0, clock=lambda: now
    )
    public_resolver = lambda _h, _p: ["93.184.216.34"]  # noqa: E731

    token = request_id_var.set("req-trace-77")
    try:
        async with ResilientHttpClient(
            service_name="llm",
            base_url="https://api.example.com",
            max_response_bytes=1024,
            retry_policy=RetryPolicy(max_attempts=2, base_delay_seconds=0.1, jitter_ratio=0.0),
            circuit_breaker=breaker,
            resolver=public_resolver,
            transport=httpx.MockTransport(handler),
            sleep_fn=fake_sleep,
        ) as client:
            res = await client.get_json("/flaky")
            assert res == {"ok": True, "req_id": "req-trace-77"}
            assert delays == [2.0]

            events = [
                ev async for ev in client.stream_sse("POST", "/stream", json_body={"q": "hi"})
            ]
            assert len(events) == 2
            assert events[0].id == "1-0" and events[0].event == "delta"
            assert loads(events[1].data)["text"] == "好"

            with pytest.raises(UpstreamServiceError) as too_big:
                await client.request("GET", "/huge")
            assert too_big.value.code == "UPSTREAM_RESPONSE_TOO_LARGE"

            # 连续 503 触发熔断器开启
            resp_503 = await client.request("GET", "/always-503")
            assert resp_503.status_code == 503
            assert breaker.state == "open"
            with pytest.raises(CircuitOpenError):
                await client.request("GET", "/flaky")

            # 冷却时间过后进入 half_open 恢复
            now += 11.0
            assert breaker.state == "half_open"
    finally:
        request_id_var.reset(token)


@pytest.mark.unit
def test_etag_if_match_and_if_none_match() -> None:
    etag = compute_etag({"name": "agent-a", "version": 3})
    assert etag.startswith('"') and etag.endswith('"')
    assert_if_match(etag, etag)
    assert_if_match("*", etag)
    assert is_not_modified(f"W/{etag}", etag) is True

    with pytest.raises(AppError) as missing:
        assert_if_match(None, etag, required=True)
    assert missing.value.status_code == 428

    with pytest.raises(AppError) as mismatch:
        assert_if_match('"stale-etag"', etag)
    assert mismatch.value.status_code == 412


@pytest.mark.unit
async def test_distributed_lock_idempotency_cache_singleflight_and_lifecycle(
    fake_redis: FakeAsyncRedis,
) -> None:
    locks = DistributedLockManager(fake_redis)
    async with locks.acquire("kb:rebuild:1", ttl_seconds=30):
        with pytest.raises(LockAcquireError):
            async with locks.acquire("kb:rebuild:1", ttl_seconds=30):
                pass
    # 锁释放后可再次获取
    async with locks.acquire("kb:rebuild:1", ttl_seconds=30):
        pass

    idem = IdempotencyStore(fake_redis)
    executions = 0

    async def create_agent() -> dict[str, str]:
        nonlocal executions
        executions += 1
        return {"id": "agt_001"}

    first = await idem.execute(
        scope="create_agent",
        idempotency_key="idem-k1",
        request_payload={"name": "客服助手"},
        handler=create_agent,
    )
    second = await idem.execute(
        scope="create_agent",
        idempotency_key="idem-k1",
        request_payload={"name": "客服助手"},
        handler=create_agent,
    )
    assert first.replayed is False and second.replayed is True
    assert second.value == {"id": "agt_001"}
    assert executions == 1

    with pytest.raises(AppError) as conflict:
        await idem.execute(
            scope="create_agent",
            idempotency_key="idem-k1",
            request_payload={"name": "不同载荷"},
            handler=create_agent,
        )
    assert conflict.value.code == "IDEMPOTENCY_KEY_CONFLICT"

    # 缓存 + singleflight 防击穿：10 个并发 miss 仅触发 1 次回源
    cache = CacheClient(fake_redis, namespace="embed")
    load_count = 0

    async def slow_loader() -> list[float]:
        nonlocal load_count
        load_count += 1
        await asyncio.sleep(0.02)
        return [0.1, 0.2, 0.3]

    concurrent_results = await asyncio.gather(
        *(cache.get_or_set("q:hello", slow_loader, ttl_seconds=60) for _ in range(10))
    )
    assert load_count == 1
    assert all(r == [0.1, 0.2, 0.3] for r in concurrent_results)

    # 后台协程优雅停机托管器
    registry = BackgroundTaskRegistry()

    async def quick_job() -> str:
        await asyncio.sleep(0.01)
        return "done"

    async def hanging_job() -> None:
        await asyncio.sleep(10.0)

    registry.spawn(quick_job(), name="quick")
    registry.spawn(hanging_job(), name="hanging")
    assert registry.active_count == 2
    cancelled_count = await registry.drain(timeout_seconds=0.05)
    assert cancelled_count == 1
    assert registry.active_count == 0


@pytest.mark.unit
async def test_replay_transport_and_cli_gen_key(capsys: pytest.CaptureFixture[str]) -> None:
    transport = ReplayTransport(
        [
            RecordedExchange(
                method="POST",
                url="https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings",
                status_code=200,
                headers={"content-type": "application/json"},
                body=b'{"data":[{"embedding":[0.5,0.5]}]}',
            )
        ]
    )
    async with ResilientHttpClient(
        service_name="dashscope",
        resolver=lambda _h, _p: ["47.96.1.1"],
        transport=transport,
    ) as client:
        data = await client.post_json(
            "https://dashscope.aliyuncs.com/compatible-mode/v1/embeddings",
            {"input": "hello"},
        )
    assert data["data"][0]["embedding"] == [0.5, 0.5]
    assert transport.remaining == 0

    rc = platform_cli.main(["gen-key", "--count", "2"])
    assert rc == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 2 and all(len(line.split("=", 1)[1]) >= 32 for line in lines)
