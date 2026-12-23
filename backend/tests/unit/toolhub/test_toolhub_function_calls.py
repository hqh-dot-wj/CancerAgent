"""函数工具经 call_operation 的调用（docs/design/executor-v1.md 10.4、10.5、10.8）。

走 ToolhubServiceImpl，executor 换成 FakeExecutor（ExecutionOverrides.executor）：shared 和
per_binding 两种归属下配置、密钥的合成和传递，超时取较小值，10.5 映射表的每一行，熔断只计哪些，
第二道脱敏，last_call_error、审计和指标。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from app.core.audit import AuditOutcome
from app.core.config import Settings
from app.core.telemetry import TelemetryManager
from app.core.transport.generated.executor.v1.executor_pb2 import (
    EXECUTION_KIND_FUNCTION,
    ExecuteRequest,
)
from app.iam.permissions import Level
from app.toolhub.enums import CredentialMode
from app.toolhub.execution.limits import BREAKER_FAILURES
from app.toolhub.execution.secrets import SecretColumn, encrypt_secret
from app.toolhub.executor.errors import ExecutorCode, ExecutorFailure
from app.toolhub.executor.redact import MARKER
from app.toolhub.tables import InstalledToolTable, ToolBindingTable
from tests.helpers.toolhub_execution_fakes import AGENT_A, CIPHER, PUBLISHER
from tests.helpers.toolhub_function_fakes import (
    DOMAINS,
    OPERATION,
    OTHER_SECRET_VALUE,
    SECRET_VALUE,
    SOURCE,
    FunctionHarness,
    FunctionWorld,
    Reply,
    build_function_harness,
    failed_reply,
    ok_reply,
)

pytestmark = pytest.mark.unit

ARGUMENTS = {"text": "你好"}
NOT_RUN = "执行服务暂时不可用，函数没有运行"
NO_RESULT = "执行服务没有返回结果，函数可能已经运行过"


def _built(settings: Settings, *replies: Reply, **kwargs: Any) -> FunctionHarness:
    return build_function_harness(settings, FunctionWorld(), *replies, **kwargs)


def _setup(
    built: FunctionHarness, *, mode: CredentialMode = CredentialMode.SHARED, **tool: Any
) -> tuple[InstalledToolTable, ToolBindingTable]:
    world = built.world
    created, _, _ = world.add_function_tool(mode=mode, **tool)
    return created, world.add_function_binding(created)


async def _call(
    built: FunctionHarness,
    binding: ToolBindingTable,
    arguments: dict[str, Any] | None = None,
    *,
    seconds: float = 120.0,
    confirmed: bool = False,
) -> Any:
    ctx = built.harness.ctx(seconds=seconds, confirmed=confirmed)
    args = ARGUMENTS if arguments is None else arguments
    return await built.harness.service.call_operation(binding.id, OPERATION, args, ctx)


def _sent(built: FunctionHarness) -> ExecuteRequest:
    (request,) = built.executor.requests
    return request


# ---------------------------------------------------------------- 请求：配置、密钥、超时


async def test_shared_config_and_secrets_come_from_the_tool(test_settings: Settings) -> None:
    built = _built(test_settings)
    tool, binding = _setup(built)
    ctx = built.harness.ctx(seconds=120)

    result = await built.harness.service.call_operation(binding.id, OPERATION, ARGUMENTS, ctx)

    assert result.status == "succeeded"
    request = _sent(built)
    assert request.kind == EXECUTION_KIND_FUNCTION
    assert request.source == SOURCE
    assert request.request_id == ctx.idempotency_key
    assert request.run_id == ctx.run_id
    assert json.loads(request.arguments_json) == ARGUMENTS
    # region 没填，用 schema 的 default；limit 取工具上的值；密钥项不进 config
    assert json.loads(request.config_json) == {"region": "cn", "limit": 5}
    assert dict(request.secrets) == {"API_KEY": SECRET_VALUE}
    assert tuple(request.allowed_domains) == DOMAINS
    assert request.limits.memory_mb == 512
    assert request.limits.timeout_ms == tool.timeout_ms


async def test_per_binding_config_and_secrets_come_from_the_binding(
    test_settings: Settings,
) -> None:
    built = _built(test_settings)
    _, binding = _setup(built, mode=CredentialMode.PER_BINDING)

    result = await _call(built, binding)

    assert result.status == "succeeded"
    request = _sent(built)
    assert json.loads(request.config_json) == {"region": "cn", "limit": 7}
    assert dict(request.secrets) == {"API_KEY": OTHER_SECRET_VALUE}


async def test_only_items_of_the_current_schema_are_sent(test_settings: Settings) -> None:
    built = _built(test_settings)
    config = {"limit": 3, "stale": "old", "api_key": "misplaced"}
    secrets = {"api_key": SECRET_VALUE, "removed": "test-secret-value-03"}
    _, binding = _setup(built, config=config, secrets=secrets)

    await _call(built, binding)

    request = _sent(built)
    assert json.loads(request.config_json) == {"region": "cn", "limit": 3}
    assert dict(request.secrets) == {"API_KEY": SECRET_VALUE}


async def test_a_schema_without_secrets_never_decrypts(test_settings: Settings) -> None:
    built = _built(test_settings)
    schema = {"type": "object", "properties": {"limit": {"type": "integer"}}}
    tool, binding = _setup(built, config_schema=schema)
    tool.secret_enc = "v1:not-a-real-ciphertext"

    result = await _call(built, binding)

    assert result.status == "succeeded"
    request = _sent(built)
    assert dict(request.secrets) == {}
    assert json.loads(request.config_json) == {"limit": 5}


async def test_the_version_is_loaded_on_every_call(test_settings: Settings) -> None:
    built = _built(test_settings)
    tool, binding = _setup(built)
    first_version = tool.current_version_id

    await _call(built, binding)
    newer = built.world.add_version(tool, memory_mb=1024)
    await _call(built, binding)

    assert built.world.version_loads == [(tool.id, first_version), (tool.id, newer.id)]
    assert [request.limits.memory_mb for request in built.executor.requests] == [512, 1024]


@pytest.mark.parametrize(("seconds", "expected"), [(2.0, 2_000), (120.0, 30_000)])
async def test_the_timeout_is_the_smaller_of_tool_and_time_left(
    test_settings: Settings, seconds: float, expected: int
) -> None:
    built = _built(test_settings)
    _, binding = _setup(built, timeout_ms=30_000)

    await _call(built, binding, seconds=seconds)

    assert _sent(built).limits.timeout_ms == expected


async def test_less_than_a_millisecond_left_is_a_timeout_without_a_request(
    test_settings: Settings,
) -> None:
    built = _built(test_settings)
    _, binding = _setup(built)

    result = await _call(built, binding, seconds=0.0005)

    assert (result.status, result.error_code) == ("timeout", "TOOL_TIMEOUT")
    assert built.executor.requests == []
    assert built.world.call_errors == []


# ---------------------------------------------------------------- 没调到 executor


async def _unavailable(built: FunctionHarness, binding: ToolBindingTable) -> str:
    result = await _call(built, binding)
    assert (result.status, result.error_code) == ("failed", "TOOL_UNAVAILABLE")
    assert built.executor.requests == []
    return result.error_message or ""


async def test_a_missing_version_is_unavailable(test_settings: Settings) -> None:
    built = _built(test_settings)
    tool, binding = _setup(built)
    tool.current_version_id = "fnv_missing"

    message = await _unavailable(built, binding)

    assert "重新发布" in message
    ((tool_id, note, _),) = built.world.call_errors
    assert (tool_id, note) == (tool.id, message)


async def test_a_version_of_another_tool_is_unavailable(test_settings: Settings) -> None:
    built = _built(test_settings)
    tool, binding = _setup(built)
    _, _, other_version = built.world.add_function_tool()
    tool.current_version_id = other_version.id

    await _unavailable(built, binding)


async def test_secrets_encrypted_for_another_row_are_unavailable(test_settings: Settings) -> None:
    built = _built(test_settings)
    tool, binding = _setup(built)
    plaintext = json.dumps({"api_key": SECRET_VALUE})
    tool.secret_enc = encrypt_secret(CIPHER, SecretColumn.TOOL_CREDENTIAL, "tol_other", plaintext)

    message = await _unavailable(built, binding)

    assert "无法解密" in message
    assert SECRET_VALUE not in str(built.world.call_errors)


async def test_per_binding_secrets_use_the_binding_aad(test_settings: Settings) -> None:
    built = _built(test_settings)
    tool, binding = _setup(built, mode=CredentialMode.PER_BINDING)
    plaintext = json.dumps({"api_key": SECRET_VALUE})
    # 用工具的 AAD 加密，放到绑定上：解不开
    binding.secret_enc = encrypt_secret(CIPHER, SecretColumn.TOOL_CREDENTIAL, tool.id, plaintext)

    assert "无法解密" in await _unavailable(built, binding)


@pytest.mark.parametrize("plaintext", ["not json", "[1, 2]", '{"api_key": 1}'])
async def test_secrets_of_the_wrong_shape_are_unavailable(
    test_settings: Settings, plaintext: str
) -> None:
    built = _built(test_settings)
    tool, binding = _setup(built)
    tool.secret_enc = encrypt_secret(CIPHER, SecretColumn.TOOL_CREDENTIAL, tool.id, plaintext)

    assert "格式不对" in await _unavailable(built, binding)


async def test_missing_required_config_is_unavailable(test_settings: Settings) -> None:
    built = _built(test_settings)
    _, binding = _setup(built, secrets={})

    await _unavailable(built, binding)


async def test_arguments_that_are_not_json_go_back_to_the_model(test_settings: Settings) -> None:
    built = _built(test_settings)
    _, binding = _setup(built)

    result = await _call(built, binding, {"text": "a", "extra": float("nan")})

    assert (result.status, result.error_code) == ("failed", "TOOL_ARGUMENTS_INVALID")
    assert built.executor.requests == []


# ---------------------------------------------------------------- 结果：10.5 的表


async def test_a_success_is_the_output_and_its_json(test_settings: Settings) -> None:
    built = _built(test_settings, ok_reply({"echo": "你好", "n": 1}))
    _, binding = _setup(built)

    result = await _call(built, binding)

    assert result.status == "succeeded"
    assert result.data == {"echo": "你好", "n": 1}
    assert result.text == '{"echo":"你好","n":1}'
    assert (result.error_code, result.error_message, result.truncated) == (None, None, False)
    assert built.world.call_errors == []


async def test_a_long_output_is_truncated_like_mcp(test_settings: Settings) -> None:
    settings = test_settings.model_copy(
        update={"toolhub_result_max_text_chars": 1000, "toolhub_result_max_data_bytes": 4096}
    )
    built = _built(settings, ok_reply({"echo": "x" * 2000}))
    _, binding = _setup(built)

    result = await _call(built, binding)

    assert result.status == "succeeded"
    assert len(result.text) == 1000
    assert result.data == {"echo": "x" * 2000}
    assert result.truncated is True


async def test_an_output_over_the_data_limit_drops_the_data(test_settings: Settings) -> None:
    settings = test_settings.model_copy(update={"toolhub_result_max_data_bytes": 1024})
    built = _built(settings, ok_reply({"echo": "字" * 1000}))
    _, binding = _setup(built)

    result = await _call(built, binding)

    assert result.status == "succeeded"
    assert result.data is None
    assert result.text == json.dumps({"echo": "字" * 1000}, ensure_ascii=False).replace(" ", "")
    assert result.truncated is True


async def test_an_output_against_the_schema_is_tool_failed(test_settings: Settings) -> None:
    schema = {"type": "object", "properties": {"echo": {"type": "string"}}, "required": ["echo"]}
    built = _built(test_settings, ok_reply({"echo": 1}))
    _, binding = _setup(built, output_schema=schema)

    result = await _call(built, binding)

    assert (result.status, result.error_code) == ("failed", "TOOL_FAILED")
    assert (result.error_message or "").startswith("函数的返回值不符合输出 schema：/echo：")
    assert result.data is None


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (
            failed_reply("CODE_ERROR", "division by zero", error_type="ZeroDivisionError"),
            "函数出错：ZeroDivisionError：division by zero",
        ),
        (failed_reply("CODE_ERROR", "boom"), "函数出错：boom"),
        (failed_reply("CODE_ERROR", "", error_type="KeyError"), "函数出错：KeyError"),
        (failed_reply("MEMORY_LIMIT", "函数用了超过 512 MB 内存"), "函数用了超过 512 MB 内存"),
        (failed_reply("MEMORY_LIMIT"), "函数的内存用量超过上限"),
        (failed_reply("RESOURCE_LIMIT"), "函数的资源用量超过上限"),
        (failed_reply("OUTPUT_TOO_LARGE"), "函数的输出超过上限"),
        (failed_reply("OUTPUT_INVALID", "返回值不是对象"), "返回值不是对象"),
        (failed_reply("SOMETHING_NEW"), "函数执行失败"),
        (failed_reply("SOMETHING_NEW", "新的说明"), "新的说明"),
    ],
)
async def test_failures_are_tool_failed_with_a_message(
    test_settings: Settings, reply: Reply, message: str
) -> None:
    built = _built(test_settings, reply)
    _, binding = _setup(built)

    result = await _call(built, binding)

    assert (result.status, result.error_code) == ("failed", "TOOL_FAILED")
    assert result.error_message == message
    ((_, note, _),) = built.world.call_errors
    assert note == message


@pytest.mark.parametrize(
    ("reply", "message"),
    [
        (failed_reply("SANDBOX_BUSY", "沙箱都在忙"), NOT_RUN),
        (failed_reply("SANDBOX_ERROR", "沙箱起不来"), NOT_RUN),
        (failed_reply("ISOLATION_UNAVAILABLE", "隔离不可用"), NOT_RUN),
        (ExecutorFailure(ExecutorCode.SANDBOX_ERROR, "连不上工具执行服务"), NOT_RUN),
        (failed_reply("RUNNER_ERROR", "运行器出错"), NO_RESULT),
        (failed_reply(""), NO_RESULT),
        (ExecutorFailure(ExecutorCode.EXECUTOR_ERROR, "工具执行服务返回了 500"), NO_RESULT),
    ],
)
async def test_executor_side_failures_say_whether_the_function_ran(
    test_settings: Settings, reply: Reply, message: str
) -> None:
    built = _built(test_settings, reply)
    tool, binding = _setup(built)

    result = await _call(built, binding)

    assert (result.status, result.error_code) == ("failed", "TOOL_FAILED")
    assert result.error_message == message
    # 写给管理员看的说明另带 executor 的错误码
    ((tool_id, note, _),) = built.world.call_errors
    assert tool_id == tool.id
    assert note.startswith(f"{message}（")
    assert note.endswith("）")


@pytest.mark.parametrize(
    "reply",
    [
        failed_reply("TIMEOUT", "函数运行超过 30 秒"),
        ExecutorFailure(ExecutorCode.TIMEOUT, "工具执行服务没有按时返回"),
    ],
)
async def test_timeouts_are_timeouts_like_mcp(test_settings: Settings, reply: Reply) -> None:
    built = _built(test_settings, reply)
    _, binding = _setup(built)

    result = await _call(built, binding)

    assert (result.status, result.error_code, result.error_message) == (
        "timeout",
        "TOOL_TIMEOUT",
        "调用超时，函数可能已经运行过",
    )


async def test_elapsed_is_the_whole_call(test_settings: Settings) -> None:
    built = _built(test_settings, ok_reply(duration_ms=5))
    built.executor.takes = 0.4
    _, binding = _setup(built)

    result = await _call(built, binding)

    # 整次调用的耗时，不是 executor 给的 5 ms；浮点取整可能差 1 ms
    assert 399 <= result.elapsed_ms <= 400


# ---------------------------------------------------------------- 第二道脱敏


async def test_secrets_echoed_by_the_function_are_redacted(test_settings: Settings) -> None:
    reply = failed_reply("CODE_ERROR", f"bad key {SECRET_VALUE}", error_type="ValueError")
    built = _built(test_settings, reply)
    _, binding = _setup(built)

    result = await _call(built, binding)

    assert result.error_message == f"函数出错：ValueError：bad key {MARKER}"
    assert SECRET_VALUE not in str(built.world.call_errors)


async def test_secrets_in_the_output_are_redacted(test_settings: Settings) -> None:
    built = _built(test_settings, ok_reply({"echo": SECRET_VALUE, SECRET_VALUE: 1}))
    _, binding = _setup(built)

    result = await _call(built, binding)

    assert result.data == {"echo": MARKER, MARKER: 1}
    assert SECRET_VALUE not in result.text


# ---------------------------------------------------------------- 熔断


async def _fail_until_open(built: FunctionHarness, binding: ToolBindingTable) -> Any:
    for _ in range(BREAKER_FAILURES):
        await _call(built, binding)
    return await _call(built, binding)


@pytest.mark.parametrize(
    "reply",
    [
        failed_reply("SANDBOX_BUSY"),
        failed_reply("SANDBOX_ERROR"),
        ExecutorFailure(ExecutorCode.SANDBOX_ERROR, "连不上工具执行服务"),
        failed_reply("TIMEOUT"),
    ],
)
async def test_sandbox_failures_and_timeouts_open_the_breaker(
    test_settings: Settings, reply: Reply
) -> None:
    built = _built(test_settings, reply)
    _, binding = _setup(built)

    last = await _fail_until_open(built, binding)

    assert last.error_code == "TOOL_FAILED"
    assert "连续失败" in (last.error_message or "")
    assert len(built.executor.requests) == BREAKER_FAILURES


@pytest.mark.parametrize(
    ("reply", "schema"),
    [
        (failed_reply("CODE_ERROR", "boom", error_type="RuntimeError"), None),
        (failed_reply("MEMORY_LIMIT"), None),
        (failed_reply("RUNNER_ERROR"), None),
        (failed_reply("EXECUTOR_ERROR"), None),
        (ok_reply({"echo": 1}), {"type": "object", "properties": {"echo": {"type": "string"}}}),
    ],
)
async def test_user_errors_and_bad_output_do_not_open_the_breaker(
    test_settings: Settings, reply: Reply, schema: dict[str, Any] | None
) -> None:
    built = _built(test_settings, reply)
    _, binding = _setup(built, output_schema=schema)

    await _fail_until_open(built, binding)

    assert len(built.executor.requests) == BREAKER_FAILURES + 1


async def test_a_success_resets_the_breaker_count(test_settings: Settings) -> None:
    sandbox = failed_reply("SANDBOX_ERROR")
    replies: list[Reply] = [*[sandbox] * (BREAKER_FAILURES - 1), ok_reply(), sandbox]
    built = _built(test_settings, *replies)
    _, binding = _setup(built)

    for _ in range(BREAKER_FAILURES + 1):
        await _call(built, binding)

    assert len(built.executor.requests) == BREAKER_FAILURES + 1


# ---------------------------------------------------------------- 审计、指标、取消


async def test_side_effect_calls_are_audited_without_values(test_settings: Settings) -> None:
    built = _built(test_settings, failed_reply("CODE_ERROR", SECRET_VALUE))
    tool, binding = _setup(built)
    for row in built.world.operations:
        row.side_effect = True

    await _call(built, binding, {"text": "机密值"}, confirmed=True)

    (row,) = built.harness.audit.detached_rows
    assert row.action == "toolhub.operation.call"
    assert row.outcome == AuditOutcome.FAILURE
    assert row.resource_id == tool.id
    assert row.error_code == "TOOL_FAILED"
    assert row.summary["argument_keys"] == ["text"]
    assert "机密值" not in str(row.summary)
    assert SECRET_VALUE not in str(row.summary)


async def test_metrics_record_the_type_and_the_executor(test_settings: Settings) -> None:
    telemetry = TelemetryManager(test_settings)
    replies = [ok_reply(duration_ms=20), failed_reply("CODE_ERROR"), failed_reply("NEW_CODE")]
    built = _built(test_settings, *replies, telemetry=telemetry)
    tool, binding = _setup(built)

    for _ in replies:
        await _call(built, binding)

    registry = telemetry.registry
    executions = {"tool_type": "function", "status": "failed"}
    assert registry.get_sample_value("ap_tool_executions_total", executions) == 2
    duration = {"tool_id": tool.id, "status": "succeeded"}
    assert registry.get_sample_value("ap_toolhub_executor_duration_seconds_count", duration) == 1
    assert registry.get_sample_value("ap_toolhub_executor_duration_seconds_sum", duration) == 0.02
    for code in ("CODE_ERROR", "OTHER"):
        labels = {"tool_id": tool.id, "error_code": code}
        assert registry.get_sample_value("ap_toolhub_executor_errors_total", labels) == 1


async def test_cancellation_is_raised_and_the_slot_released(test_settings: Settings) -> None:
    telemetry = TelemetryManager(test_settings)
    built = _built(test_settings, asyncio.CancelledError(), ok_reply(), telemetry=telemetry)
    _, binding = _setup(built, max_concurrency=1)

    with pytest.raises(asyncio.CancelledError):
        await _call(built, binding)
    second = await _call(built, binding)

    assert second.status == "succeeded"
    labels = {"tool_type": "function", "status": "cancelled"}
    assert telemetry.registry.get_sample_value("ap_tool_executions_total", labels) == 1


# ---------------------------------------------------------------- 描述与检查（bindings_view.py）


async def test_a_published_function_is_described_like_mcp(test_settings: Settings) -> None:
    built = _built(test_settings)
    tool, binding = _setup(built, timeout_ms=12_000)

    found = await built.harness.service.describe_bindings(str(AGENT_A), [binding.id])

    (item,) = found[binding.id]
    assert (item.operation, item.timeout_ms, item.tool_name) == (OPERATION, 12_000, tool.name)
    assert item.input_schema["properties"] == {"text": {"type": "string"}}


@pytest.mark.parametrize(
    ("change", "code"),
    [("missing_config", "FUNCTION_CONFIG_MISSING"), ("unpublished", "TOOL_OPERATION_NOT_FOUND")],
)
async def test_function_conditions_hide_it_and_are_reported(
    test_settings: Settings, change: str, code: str
) -> None:
    built = _built(test_settings)
    tool, binding = _setup(built)
    if change == "missing_config":
        tool.secret_enc, tool.secret_hints = None, {}
    else:
        tool.current_version_id, tool.required_config = None, []
    built.harness.grants.levels[tool.id] = Level.USE
    service = built.harness.service

    described = await service.describe_bindings(str(AGENT_A), [binding.id])
    issues = await service.check_bindings(str(AGENT_A), [(binding.id, OPERATION)], PUBLISHER)

    assert described[binding.id] == ()
    assert [(issue.binding_id, issue.code) for issue in issues] == [(binding.id, code)]
