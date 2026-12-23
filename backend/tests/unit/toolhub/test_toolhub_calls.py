"""call_operation（docs/design/toolhub-v1.md 8.4、4.3–4.5）。

取数和能不能调用、参数校验、截止时刻、限流、并发、熔断、凭据和地址、调用参数（超时取最小值、
幂等键、复核过的 outputSchema）、结果再脱敏、last_call_error 去重、排同步、副作用操作的审计、取消。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.core.audit import AuditOutcome
from app.core.config import Settings
from app.core.crypto import REDACTED
from app.core.redis import TokenBucketLimiter
from app.core.telemetry import TelemetryManager
from app.toolhub.admin.operation_views import input_schema_of
from app.toolhub.enums import AuthKind, CredentialMode, ReviewStatus, ToolStatus
from app.toolhub.execution import calls
from app.toolhub.execution.call_effects import AUDIT_ACTION
from app.toolhub.execution.egress import REASON_IP, TargetNotAllowedError
from app.toolhub.execution.limits import BREAKER_FAILURES
from app.toolhub.execution.schemas import validate_arguments
from app.toolhub.execution.secrets import (
    SecretColumn,
    credential_fingerprint,
    encrypt_secret,
    header_values_secret,
)
from tests.conftest import FakeAsyncRedis
from tests.helpers.toolhub_execution_fakes import (
    AGENT_A,
    AGENT_B,
    CIPHER,
    SERVER_URL,
    TOKEN,
    FakeCaller,
    Harness,
    build_harness,
    failed,
    succeeded,
)

pytestmark = pytest.mark.unit

SCHEMA = {
    "type": "object",
    "properties": {"name": {"type": "string", "maxLength": 8}, "count": {"type": "integer"}},
    "required": ["name"],
}
OUTPUT = {"type": "object", "properties": {"id": {"type": "string"}}}


def _setup(
    harness: Harness,
    *,
    side_effect: bool = False,
    tool: dict[str, Any] | None = None,
    binding: dict[str, Any] | None = None,
) -> tuple[Any, Any]:
    world = harness.world
    row = world.add_tool(**(tool or {}))
    world.add_operation(
        row, "create", input_schema=SCHEMA, output_schema=OUTPUT, side_effect=side_effect
    )
    bound = world.add_binding(row, operations=["create"], **(binding or {}))
    return row, bound


@pytest.fixture
def harness(test_settings: Settings) -> Harness:
    return build_harness(test_settings)


# ---------------------------------------------------------------- 成功


async def test_success_passes_endpoint_and_call(harness: Harness) -> None:
    tool, binding = _setup(harness)
    ctx = harness.ctx(seconds=120)

    result = await harness.service.call_operation(binding.id, "create", {"name": "张三"}, ctx)

    assert result.status == "succeeded"
    assert result.text == "ok"
    ((endpoint, call),) = harness.caller.calls
    assert endpoint.server_url == SERVER_URL
    assert endpoint.auth_headers == (("Authorization", f"Bearer {TOKEN}"),)
    assert endpoint.credential_fingerprint == credential_fingerprint(TOKEN, binding.id)
    assert endpoint.tool_id == tool.id
    assert endpoint.tool_version == tool.version
    assert endpoint.target.host == "mcp.example.com"
    assert TOKEN in endpoint.secrets
    assert "server-url-secret-123" in endpoint.secrets
    assert call.name == "create"
    assert call.arguments == {"name": "张三"}
    assert call.idempotency_key == ctx.idempotency_key
    assert call.read_timeout_seconds == tool.timeout_ms / 1000
    assert call.output_schema == OUTPUT
    assert call.side_effect is False
    assert harness.world.call_errors == []
    assert harness.audit.actions() == []


async def test_read_timeout_is_capped_by_deadline(harness: Harness) -> None:
    _, binding = _setup(harness)

    await harness.service.call_operation(
        binding.id, "create", {"name": "a"}, harness.ctx(seconds=3)
    )

    ((_, call),) = harness.caller.calls
    assert call.read_timeout_seconds == pytest.approx(3.0)


async def test_per_binding_credential_is_used(harness: Harness) -> None:
    secret = header_values_secret({"X-Api-Key": "binding-key-123456"})
    tool, binding = _setup(
        harness,
        tool={
            "credential_mode": CredentialMode.PER_BINDING.value,
            "auth_kind": AuthKind.HEADERS.value,
            "auth_header_names": ["X-Api-Key"],
            "secret": None,
        },
        binding={"secret": secret},
    )

    result = await harness.service.call_operation(
        binding.id, "create", {"name": "a"}, harness.ctx()
    )

    assert result.status == "succeeded"
    ((endpoint, _),) = harness.caller.calls
    assert endpoint.auth_headers == (("X-Api-Key", "binding-key-123456"),)
    assert endpoint.credential_fingerprint == credential_fingerprint(secret, binding.id)
    assert "binding-key-123456" in endpoint.secrets
    assert tool.secret_enc is None


async def test_side_effect_success_is_audited_without_values(harness: Harness) -> None:
    tool, binding = _setup(harness, side_effect=True)
    ctx = harness.ctx(confirmed=True)

    await harness.service.call_operation(binding.id, "create", {"name": "机密值", "count": 1}, ctx)

    (row,) = harness.audit.detached_rows
    assert row.action == AUDIT_ACTION
    assert row.outcome == AuditOutcome.SUCCESS
    assert row.resource_id == tool.id
    assert row.actor_id == ctx.user_id
    summary = row.summary
    assert summary["argument_keys"] == ["count", "name"]
    assert summary["binding_id"] == binding.id
    assert summary["idempotency_key"] == ctx.idempotency_key[:8]
    assert "机密值" not in str(summary)
    assert TOKEN not in str(summary)


# ---------------------------------------------------------------- 不可调用


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"tool": {"status": ToolStatus.DISABLED.value}}, "TOOL_UNAVAILABLE"),
        ({"tool": {"status": ToolStatus.REVOKED.value}}, "REPUBLISH_REQUIRED"),
        ({"tool": {"credential_mode": CredentialMode.PER_BINDING.value}}, "TOOL_UNAVAILABLE"),
        ({"op": {"status": ReviewStatus.PENDING}}, "TOOL_UNAVAILABLE"),
        ({"op": {"status": ReviewStatus.CHANGED}}, "TOOL_UNAVAILABLE"),
        ({"op": {"status": ReviewStatus.REMOVED}}, "REPUBLISH_REQUIRED"),
        ({"op": {"enabled": False}}, "TOOL_UNAVAILABLE"),
        ({"link": False}, "REPUBLISH_REQUIRED"),
        ({"agent": AGENT_B}, "REPUBLISH_REQUIRED"),
    ],
)
async def test_unavailable_is_refused_before_anything(
    harness: Harness, change: dict[str, Any], code: str
) -> None:
    world = harness.world
    tool = world.add_tool(**change.get("tool", {}))
    world.add_operation(tool, "create", side_effect=True, **change.get("op", {}))
    operations = ["create"] if change.get("link", True) else []
    binding = world.add_binding(tool, agent_id=change.get("agent", AGENT_A), operations=operations)

    result = await harness.service.call_operation(binding.id, "create", {}, harness.ctx())

    assert (result.status, result.error_code) == ("failed", code)
    assert result.error_message
    assert harness.caller.calls == []
    assert harness.world.call_errors == []
    assert harness.audit.actions() == []


async def test_unknown_binding_and_bad_agent_id(harness: Harness) -> None:
    _, binding = _setup(harness)

    missing = await harness.service.call_operation("bnd_missing", "create", {}, harness.ctx())
    bad = await harness.service.call_operation(
        binding.id, "create", {}, harness.ctx(agent_id="not-a-uuid")
    )

    assert missing.error_code == "REPUBLISH_REQUIRED"
    assert bad.error_code == "REPUBLISH_REQUIRED"
    assert harness.caller.calls == []


async def test_status_change_takes_effect_on_next_call(harness: Harness) -> None:
    tool, binding = _setup(harness)
    first = await harness.service.call_operation(binding.id, "create", {"name": "a"}, harness.ctx())
    tool.status = ToolStatus.DISABLED.value

    second = await harness.service.call_operation(
        binding.id, "create", {"name": "a"}, harness.ctx()
    )

    assert first.status == "succeeded"
    assert second.error_code == "TOOL_UNAVAILABLE"
    assert harness.sessions.log.count("readonly") == 2


# ---------------------------------------------------------------- 参数、截止时刻


async def test_invalid_arguments_use_validate_arguments_message(harness: Harness) -> None:
    tool, binding = _setup(harness, side_effect=True)
    arguments = {"name": "太长的名字超过八个字", "count": "x"}

    result = await harness.service.call_operation(binding.id, "create", arguments, harness.ctx())

    assert result.error_code == "TOOL_ARGUMENTS_INVALID"
    approved = harness.world.operations[0].approved_definition
    assert approved is not None
    assert result.error_message == validate_arguments(input_schema_of(approved), arguments)
    assert "太长的名字" not in (result.error_message or "")
    assert harness.caller.calls == []
    ((tool_id, note, _),) = harness.world.call_errors
    assert tool_id == tool.id and note == result.error_message
    (row,) = harness.audit.detached_rows
    assert row.outcome == AuditOutcome.FAILURE
    assert row.error_code == "TOOL_ARGUMENTS_INVALID"


async def test_deadline_already_passed(harness: Harness) -> None:
    _, binding = _setup(harness)

    result = await harness.service.call_operation(
        binding.id, "create", {"name": "a"}, harness.ctx(seconds=0)
    )

    assert (result.status, result.error_code) == ("timeout", "TOOL_TIMEOUT")
    assert harness.caller.calls == []
    assert harness.world.call_errors == []


# ---------------------------------------------------------------- 限流、并发、熔断


async def test_tool_rate_limit(harness: Harness) -> None:
    _, binding = _setup(harness, tool={"rate_limit_per_minute": 1})

    first = await harness.service.call_operation(binding.id, "create", {"name": "a"}, harness.ctx())
    second = await harness.service.call_operation(
        binding.id, "create", {"name": "a"}, harness.ctx()
    )

    assert first.status == "succeeded"
    assert second.error_code == "TOOL_FAILED"
    assert "这个工具" in (second.error_message or "")
    assert len(harness.caller.calls) == 1
    assert harness.clock.slept == []


async def test_binding_rate_limit_is_checked_first(test_settings: Settings) -> None:
    telemetry = TelemetryManager(test_settings)
    harness = build_harness(test_settings, telemetry=telemetry)
    _, binding = _setup(harness, binding={"rate_limit_per_minute": 1})

    await harness.service.call_operation(binding.id, "create", {"name": "a"}, harness.ctx())
    second = await harness.service.call_operation(
        binding.id, "create", {"name": "a"}, harness.ctx()
    )

    assert "这个绑定" in (second.error_message or "")
    sample = telemetry.registry.get_sample_value(
        "ap_toolhub_rate_limited_total", {"scope": "binding"}
    )
    assert sample == 1


async def test_rate_limit_waits_once_when_refill_is_close(test_settings: Settings) -> None:
    harness = build_harness(test_settings)
    _, binding = _setup(harness, tool={"rate_limit_per_minute": 120})
    for _ in range(120):
        await harness.service.call_operation(binding.id, "create", {"name": "a"}, harness.ctx())

    result = await harness.service.call_operation(
        binding.id, "create", {"name": "a"}, harness.ctx()
    )

    assert result.status == "succeeded"
    assert harness.clock.slept and harness.clock.slept[0] <= 1.0


async def test_rate_limit_through_redis_bucket(test_settings: Settings) -> None:
    redis = FakeAsyncRedis()
    harness = build_harness(test_settings, limiter=TokenBucketLimiter(redis))
    _, binding = _setup(harness, tool={"rate_limit_per_minute": 1})

    await harness.service.call_operation(binding.id, "create", {"name": "a"}, harness.ctx())
    second = await harness.service.call_operation(
        binding.id, "create", {"name": "a"}, harness.ctx()
    )

    assert second.error_code == "TOOL_FAILED"
    assert any("toolhub:tool:" in key for key in redis._buckets)


class _BrokenLimiter:
    async def consume(self, *_args: Any, **_kwargs: Any) -> Any:
        raise ConnectionError("redis down")


async def test_rate_limit_falls_back_to_process_bucket(test_settings: Settings) -> None:
    harness = build_harness(test_settings, limiter=_BrokenLimiter())
    _, binding = _setup(harness, tool={"rate_limit_per_minute": 1})

    first = await harness.service.call_operation(binding.id, "create", {"name": "a"}, harness.ctx())
    second = await harness.service.call_operation(
        binding.id, "create", {"name": "a"}, harness.ctx()
    )

    assert first.status == "succeeded"
    assert second.error_code == "TOOL_FAILED"


async def test_concurrency_full(test_settings: Settings) -> None:
    caller = FakeCaller(delay=0.3)
    harness = build_harness(test_settings, caller=caller)
    _, binding = _setup(harness, tool={"max_concurrency": 1})

    slow = asyncio.create_task(
        harness.service.call_operation(binding.id, "create", {"name": "a"}, harness.ctx())
    )
    await asyncio.sleep(0.05)
    blocked = await harness.service.call_operation(
        binding.id, "create", {"name": "a"}, harness.ctx(seconds=0.05)
    )
    done = await slow

    assert done.status == "succeeded"
    assert blocked.error_code == "TOOL_FAILED"
    assert "并发" in (blocked.error_message or "")
    assert len(caller.calls) == 1


async def test_breaker_opens_after_connection_failures(harness: Harness) -> None:
    _, binding = _setup(harness)
    harness.caller.outcomes.extend(failed("connection") for _ in range(BREAKER_FAILURES))

    for _ in range(BREAKER_FAILURES):
        await harness.service.call_operation(binding.id, "create", {"name": "a"}, harness.ctx())
    blocked = await harness.service.call_operation(
        binding.id, "create", {"name": "a"}, harness.ctx()
    )

    assert blocked.error_code == "TOOL_FAILED"
    assert "暂停" in (blocked.error_message or "")
    assert len(harness.caller.calls) == BREAKER_FAILURES

    harness.clock.advance(31)
    recovered = await harness.service.call_operation(
        binding.id, "create", {"name": "a"}, harness.ctx()
    )
    assert recovered.status == "succeeded"


async def test_tool_errors_do_not_open_breaker(harness: Harness) -> None:
    _, binding = _setup(harness)
    harness.caller.outcomes.extend(failed("tool") for _ in range(BREAKER_FAILURES + 1))

    for _ in range(BREAKER_FAILURES + 1):
        await harness.service.call_operation(binding.id, "create", {"name": "a"}, harness.ctx())

    assert len(harness.caller.calls) == BREAKER_FAILURES + 1


# ---------------------------------------------------------------- 凭据、地址


async def test_undecryptable_url_is_unavailable(harness: Harness) -> None:
    tool, binding = _setup(harness)
    tool.server_url_enc = encrypt_secret(CIPHER, SecretColumn.TOOL_URL, "itl_other", SERVER_URL)

    result = await harness.service.call_operation(
        binding.id, "create", {"name": "a"}, harness.ctx()
    )

    assert result.error_code == "TOOL_UNAVAILABLE"
    assert harness.caller.calls == []


async def test_server_origin_must_match(harness: Harness) -> None:
    _, binding = _setup(harness, tool={"server_origin": "https://other.example.com:443"})

    result = await harness.service.call_operation(
        binding.id, "create", {"name": "a"}, harness.ctx()
    )

    assert result.error_code == "HTTP_TARGET_NOT_ALLOWED"
    assert harness.caller.calls == []


async def test_target_check_refusal(test_settings: Settings) -> None:
    async def refuse(url: str, settings: Settings) -> Any:
        raise TargetNotAllowedError("地址解析到受限的 IP", reason=REASON_IP)

    telemetry = TelemetryManager(test_settings)
    harness = build_harness(test_settings, target_check=refuse, telemetry=telemetry)
    _, binding = _setup(harness)

    result = await harness.service.call_operation(
        binding.id, "create", {"name": "a"}, harness.ctx()
    )

    assert result.error_code == "HTTP_TARGET_NOT_ALLOWED"
    assert "受限的 IP" in (result.error_message or "")
    sample = telemetry.registry.get_sample_value(
        "ap_toolhub_egress_blocked_total", {"reason": REASON_IP}
    )
    assert sample == 1


async def test_module_check_target_url_is_looked_up_per_call(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    async def fake_check(url: str, settings: Settings) -> Any:
        seen.append(url)
        raise TargetNotAllowedError("拦下", reason=REASON_IP)

    harness = build_harness(test_settings, module_check=True)
    _, binding = _setup(harness)
    monkeypatch.setattr("app.toolhub.execution.egress.check_target_url", fake_check)

    result = await harness.service.call_operation(
        binding.id, "create", {"name": "a"}, harness.ctx()
    )

    assert result.error_code == "HTTP_TARGET_NOT_ALLOWED"
    assert seen == [SERVER_URL]


# ---------------------------------------------------------------- 结果、附带动作


async def test_results_are_redacted_again(harness: Harness) -> None:
    _, binding = _setup(harness)
    echo = f"token={TOKEN} url-key=server-url-secret-123"
    harness.caller.outcomes.append(succeeded(echo, {"echo": TOKEN, "list": [TOKEN, 1]}))

    result = await harness.service.call_operation(
        binding.id, "create", {"name": "a"}, harness.ctx()
    )

    assert TOKEN not in result.text
    assert "server-url-secret-123" not in result.text
    assert result.data == {"echo": REDACTED, "list": [REDACTED, 1]}


async def test_failure_note_is_redacted_and_deduped(test_settings: Settings) -> None:
    harness = build_harness(test_settings, claims=FakeAsyncRedis())
    tool, binding = _setup(harness)
    harness.caller.outcomes.extend(
        [failed("auth", message=f"401 Bearer {TOKEN}"), failed("auth", message="401 again")]
    )

    first = await harness.service.call_operation(binding.id, "create", {"name": "a"}, harness.ctx())
    await harness.service.call_operation(binding.id, "create", {"name": "a"}, harness.ctx())

    assert TOKEN not in (first.error_message or "")
    ((tool_id, note, _),) = harness.world.call_errors
    assert tool_id == tool.id
    assert TOKEN not in note and REDACTED in note
    assert harness.sessions.log.count("commit") == 1


async def test_resync_is_requested_once_per_cooldown(harness: Harness) -> None:
    tool, binding = _setup(harness)
    harness.caller.outcomes.extend(
        [failed("protocol", resync=True), failed("protocol", resync=True)]
    )

    await harness.service.call_operation(binding.id, "create", {"name": "a"}, harness.ctx())
    await harness.service.call_operation(binding.id, "create", {"name": "a"}, harness.ctx())

    assert [entry[0] for entry in harness.world.resyncs] == [tool.id]


async def test_guard_timeout_when_caller_hangs(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(calls, "GUARD_SECONDS", 0.05)
    harness = build_harness(test_settings, caller=FakeCaller(delay=5))
    _, binding = _setup(harness, tool={"timeout_ms": 50})

    result = await harness.service.call_operation(
        binding.id, "create", {"name": "a"}, harness.ctx()
    )

    assert (result.status, result.error_code) == ("timeout", "TOOL_TIMEOUT")


async def test_cancelled_side_effect_call_is_audited(test_settings: Settings) -> None:
    harness = build_harness(test_settings, caller=FakeCaller(delay=5))
    _, binding = _setup(harness, side_effect=True)

    ctx = harness.ctx(confirmed=True)
    task = asyncio.create_task(
        harness.service.call_operation(binding.id, "create", {"name": "a"}, ctx)
    )
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    for _ in range(3):
        await asyncio.sleep(0)

    (row,) = harness.audit.detached_rows
    assert row.summary["status"] == "cancelled"
    assert row.outcome == AuditOutcome.FAILURE


async def test_other_agent_id_formats_are_canonicalised(harness: Harness) -> None:
    _, binding = _setup(harness)

    result = await harness.service.call_operation(
        binding.id, "create", {"name": "a"}, harness.ctx(agent_id=str(AGENT_A).upper())
    )

    assert result.status == "succeeded"
