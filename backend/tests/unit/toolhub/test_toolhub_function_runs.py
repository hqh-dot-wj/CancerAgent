"""FunctionRunner：函数工具的一次执行（docs/design/executor-v1.md 10.3、10.5、10.6、第 7 节）。

executor 换成 FakeExecutor：查发出去的请求、回复的映射、output_schema 的校验、第二道脱敏、取消。
"""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

import pytest

from app.core.config import Settings
from app.core.transport.generated.executor.v1.executor_pb2 import (
    EXECUTION_KIND_ANALYZE,
    EXECUTION_KIND_FUNCTION,
    EXECUTION_STATUS_SUCCEEDED,
    ISOLATION_SANDBOX,
    Analysis,
    ExecuteRequest,
    ExecuteResponse,
    Parameter,
)
from app.toolhub.execution.code_calls import REQUEST_MAX_BYTES
from app.toolhub.execution.function_runs import (
    ANALYZE_MEMORY_MB,
    FUNCTION_ENTRY,
    FunctionCode,
    FunctionInvocation,
    FunctionRunner,
    OutputIssue,
)
from app.toolhub.executor.errors import ExecutorCode, ExecutorFailure
from app.toolhub.executor.redact import MARKER
from tests.helpers.toolhub_function_fakes import (
    SECRET_VALUE,
    FakeExecutor,
    FunctionHarness,
    Reply,
    build_function_harness,
    failed_reply,
    ok_reply,
    stream,
)

pytestmark = pytest.mark.unit

SOURCE = "def main(text: str, ctx) -> dict:\n    return {'echo': text}\n"
CODE = FunctionCode(source=SOURCE, memory_mb=512, allowed_domains=("api.example.com",))


def _runner(settings: Settings, *replies: Reply) -> tuple[FunctionRunner, FakeExecutor]:
    built: FunctionHarness = build_function_harness(settings, None, *replies)
    return built.harness.service.functions, built.executor


def _invocation(**overrides: Any) -> FunctionInvocation:
    values: dict[str, Any] = {
        "arguments": {"text": "你好"},
        "timeout_ms": 5_000,
        "request_id": "idem-key-0123456789",
        "run_id": "run_1",
    }
    return FunctionInvocation(**(values | overrides))


def _sent(executor: FakeExecutor) -> ExecuteRequest:
    assert len(executor.requests) == 1
    return executor.requests[0]


# ---------------------------------------------------------------- run：请求


async def test_the_request_carries_the_function_and_its_limits(test_settings: Settings) -> None:
    runner, executor = _runner(test_settings)
    invocation = _invocation(config={"region": "cn"}, secrets={"api_key": SECRET_VALUE})
    await runner.run(CODE, invocation)
    request = _sent(executor)
    assert request.request_id == "idem-key-0123456789"
    assert request.run_id == "run_1"
    assert request.kind == EXECUTION_KIND_FUNCTION
    assert request.isolation == ISOLATION_SANDBOX
    assert (request.source, request.entry) == (SOURCE, FUNCTION_ENTRY)
    assert json.loads(request.arguments_json) == {"text": "你好"}
    assert json.loads(request.config_json) == {"region": "cn"}
    assert dict(request.secrets) == {"API_KEY": SECRET_VALUE}
    assert list(request.allowed_domains) == ["api.example.com"]
    assert (request.limits.timeout_ms, request.limits.memory_mb) == (5_000, 512)


async def test_no_config_and_no_secrets_are_still_sent_as_empty(test_settings: Settings) -> None:
    runner, executor = _runner(test_settings)
    await runner.run(FunctionCode(source=SOURCE, memory_mb=256), _invocation(arguments={}))
    request = _sent(executor)
    assert request.config_json == b"{}"
    assert request.arguments_json == b"{}"
    assert dict(request.secrets) == {}
    assert list(request.allowed_domains) == []


async def test_non_ascii_arguments_are_sent_as_utf8(test_settings: Settings) -> None:
    runner, executor = _runner(test_settings)
    await runner.run(CODE, _invocation(arguments={"text": "北京"}))
    assert "北京".encode() in _sent(executor).arguments_json


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"arguments": {"x": float("nan")}}, ExecutorCode.EXECUTOR_ERROR),
        ({"arguments": {"x": "\ud800"}}, ExecutorCode.EXECUTOR_ERROR),
        ({"arguments": {"x": object()}}, ExecutorCode.EXECUTOR_ERROR),
        ({"config": {"x": float("inf")}}, ExecutorCode.EXECUTOR_ERROR),
        ({"timeout_ms": 0}, ExecutorCode.TIMEOUT),
    ],
)
async def test_what_cannot_be_sent_fails_without_a_request(
    test_settings: Settings, overrides: dict[str, Any], code: ExecutorCode
) -> None:
    runner, executor = _runner(test_settings)
    result = await runner.run(CODE, _invocation(**overrides))
    assert executor.requests == []
    assert result.error_code == code.value
    assert result.status == ("timeout" if code == ExecutorCode.TIMEOUT else "failed")
    assert result.output is None


async def test_a_request_over_the_body_limit_is_not_sent(test_settings: Settings) -> None:
    runner, executor = _runner(test_settings)
    big = FunctionCode(source="x" * REQUEST_MAX_BYTES, memory_mb=256)
    result = await runner.run(big, _invocation())
    assert executor.requests == []
    assert (result.status, result.error_code) == ("failed", ExecutorCode.RESOURCE_LIMIT.value)


# ---------------------------------------------------------------- run：回复


async def test_a_success_returns_the_output_and_the_executor_duration(
    test_settings: Settings,
) -> None:
    reply = ok_reply({"echo": "你好"}, duration_ms=42, stdout=stream("hello\n"))
    runner, _ = _runner(test_settings, reply)
    result = await runner.run(CODE, _invocation())
    assert result.status == "succeeded"
    assert result.output == {"echo": "你好"}
    assert result.output_issues == ()
    assert (result.error_code, result.error_type, result.error_message) == (None, None, None)
    assert result.stdout.text == "hello\n"
    assert result.elapsed_ms == 42


async def test_without_a_duration_the_measured_time_is_used(test_settings: Settings) -> None:
    built = build_function_harness(test_settings, None, ok_reply())
    built.executor.takes = 0.25
    result = await built.harness.service.functions.run(CODE, _invocation())
    assert result.elapsed_ms == 250


@pytest.mark.parametrize("raw", [b"[1, 2]", b'"text"', b"{not json", b"", b'{"x": NaN}'])
async def test_a_success_that_is_not_an_object_is_an_executor_error(
    test_settings: Settings, raw: bytes
) -> None:
    reply = ExecuteResponse(
        status=EXECUTION_STATUS_SUCCEEDED, output_json=raw, stderr=stream("warn\n")
    )
    runner, _ = _runner(test_settings, reply)
    result = await runner.run(CODE, _invocation())
    assert (result.status, result.error_code) == ("failed", ExecutorCode.EXECUTOR_ERROR.value)
    assert result.output is None
    assert result.stderr.text == "warn\n"


async def test_a_code_error_keeps_the_type_message_traceback_and_streams(
    test_settings: Settings,
) -> None:
    reply = failed_reply(
        ExecutorCode.CODE_ERROR.value,
        "division by zero",
        error_type="ZeroDivisionError",
        error_traceback='  File "main.py", line 2, in main\n',
        stdout=stream("before\n", truncated=True),
        duration_ms=7,
    )
    runner, _ = _runner(test_settings, reply)
    result = await runner.run(CODE, _invocation())
    assert (result.status, result.error_code) == ("failed", "CODE_ERROR")
    assert (result.error_type, result.error_message) == ("ZeroDivisionError", "division by zero")
    assert result.traceback == '  File "main.py", line 2, in main\n'
    assert result.stdout.truncated is True
    assert result.stdout.total_bytes == len(b"before\n")
    assert result.elapsed_ms == 7


async def test_empty_fields_of_a_failure_become_none(test_settings: Settings) -> None:
    runner, _ = _runner(test_settings, failed_reply(""))
    result = await runner.run(CODE, _invocation())
    assert result.error_code == ExecutorCode.RUNNER_ERROR.value
    assert (result.error_type, result.error_message, result.traceback) == (None, None, None)


async def test_a_timeout_reply_is_a_timeout(test_settings: Settings) -> None:
    runner, _ = _runner(test_settings, failed_reply("TIMEOUT", "函数运行超过 5 秒"))
    result = await runner.run(CODE, _invocation())
    assert (result.status, result.error_code) == ("timeout", "TIMEOUT")


@pytest.mark.parametrize(
    ("code", "status"),
    [
        (ExecutorCode.SANDBOX_ERROR, "failed"),
        (ExecutorCode.EXECUTOR_ERROR, "failed"),
        (ExecutorCode.RESOURCE_LIMIT, "failed"),
        (ExecutorCode.TIMEOUT, "timeout"),
    ],
)
async def test_failures_of_the_transport_are_returned_not_raised(
    test_settings: Settings, code: ExecutorCode, status: str
) -> None:
    runner, _ = _runner(test_settings, ExecutorFailure(code, "连不上工具执行服务"))
    result = await runner.run(CODE, _invocation())
    assert (result.status, result.error_code) == (status, code.value)
    assert result.error_message == "连不上工具执行服务"
    assert (result.stdout.text, result.stderr.text) == ("", "")


async def test_cancellation_is_raised(test_settings: Settings) -> None:
    runner, executor = _runner(test_settings, asyncio.CancelledError())
    with pytest.raises(asyncio.CancelledError):
        await runner.run(CODE, _invocation())
    assert len(executor.requests) == 1


# ---------------------------------------------------------------- run：output_schema


OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"echo": {"type": "string"}, "count": {"type": "integer"}},
    "required": ["echo"],
    "additionalProperties": False,
}


async def test_an_output_against_the_schema_is_reported_but_still_succeeded(
    test_settings: Settings,
) -> None:
    runner, _ = _runner(test_settings, ok_reply({"echo": 1, "count": "two"}))
    code = FunctionCode(source=SOURCE, memory_mb=256, output_schema=OUTPUT_SCHEMA)
    result = await runner.run(code, _invocation())
    assert result.status == "succeeded"
    assert result.output == {"echo": 1, "count": "two"}
    assert sorted(issue.path for issue in result.output_issues) == ["/count", "/echo"]
    assert all(isinstance(issue, OutputIssue) and issue.message for issue in result.output_issues)


async def test_a_missing_required_field_is_reported_at_the_root(test_settings: Settings) -> None:
    runner, _ = _runner(test_settings, ok_reply({}))
    code = FunctionCode(source=SOURCE, memory_mb=256, output_schema=OUTPUT_SCHEMA)
    result = await runner.run(code, _invocation())
    assert [issue.path for issue in result.output_issues] == [""]


async def test_an_output_that_fits_the_schema_has_no_issues(test_settings: Settings) -> None:
    runner, _ = _runner(test_settings, ok_reply({"echo": "hi", "count": 2}))
    code = FunctionCode(source=SOURCE, memory_mb=256, output_schema=OUTPUT_SCHEMA)
    result = await runner.run(code, _invocation())
    assert result.output_issues == ()


# ---------------------------------------------------------------- run：第二道脱敏


def _leaky(secret: str) -> ExecuteResponse:
    encoded = base64.b64encode(secret.encode()).decode()
    return failed_reply(
        ExecutorCode.CODE_ERROR.value,
        f"bad key {secret}",
        error_type=f"Error{secret}",
        error_traceback=f'  File "main.py", line 3\n    key = "{secret}"\n',
        stdout=stream(f"token={encoded}\n", truncated=True),
        stderr=stream(f"{secret}\n{secret}"),
    )


async def test_every_text_field_of_a_failure_is_redacted(test_settings: Settings) -> None:
    runner, _ = _runner(test_settings, _leaky(SECRET_VALUE))
    result = await runner.run(CODE, _invocation(secrets={"api_key": SECRET_VALUE}))
    fields = (
        result.error_message,
        result.error_type,
        result.traceback,
        result.stdout.text,
        result.stderr.text,
    )
    encoded = base64.b64encode(SECRET_VALUE.encode()).decode()
    for text in fields:
        assert text is not None
        assert MARKER in text
        assert SECRET_VALUE not in text
        assert encoded not in text
    # 只替换，不再截；截断标记和字节数照 executor 给的
    assert result.stdout.truncated is True
    assert result.stderr.total_bytes == len(f"{SECRET_VALUE}\n{SECRET_VALUE}".encode())


async def test_the_output_keys_and_values_are_redacted(test_settings: Settings) -> None:
    output = {
        "echo": f"key is {SECRET_VALUE}",
        SECRET_VALUE: "as a key",
        "nested": [{"deep": SECRET_VALUE}],
    }
    runner, _ = _runner(test_settings, ok_reply(output))
    result = await runner.run(CODE, _invocation(secrets={"api_key": SECRET_VALUE}))
    assert result.output == {
        "echo": f"key is {MARKER}",
        MARKER: "as a key",
        "nested": [{"deep": MARKER}],
    }


async def test_keys_that_collide_after_redaction_keep_the_later_one(
    test_settings: Settings,
) -> None:
    reply = ExecuteResponse(
        status=EXECUTION_STATUS_SUCCEEDED,
        output_json=json.dumps({MARKER: "first", SECRET_VALUE: "second"}).encode(),
    )
    runner, _ = _runner(test_settings, reply)
    result = await runner.run(CODE, _invocation(secrets={"api_key": SECRET_VALUE}))
    assert result.output == {MARKER: "second"}


async def test_schema_issues_are_built_from_the_redacted_output(test_settings: Settings) -> None:
    runner, _ = _runner(test_settings, ok_reply({"echo": "hi", SECRET_VALUE: 1}))
    code = FunctionCode(source=SOURCE, memory_mb=256, output_schema=OUTPUT_SCHEMA)
    result = await runner.run(code, _invocation(secrets={"api_key": SECRET_VALUE}))
    assert result.output_issues
    for issue in result.output_issues:
        assert SECRET_VALUE not in issue.path
        assert SECRET_VALUE not in issue.message


async def test_without_secrets_nothing_is_replaced(test_settings: Settings) -> None:
    runner, _ = _runner(test_settings, ok_reply({"echo": SECRET_VALUE}))
    result = await runner.run(CODE, _invocation())
    assert result.output == {"echo": SECRET_VALUE}


async def test_an_output_nested_too_deep_is_an_executor_error(test_settings: Settings) -> None:
    deep = "[" * 5_000 + "]" * 5_000
    raw = f'{{"x": {deep}}}'.encode()
    runner, _ = _runner(
        test_settings, ExecuteResponse(status=EXECUTION_STATUS_SUCCEEDED, output_json=raw)
    )
    result = await runner.run(CODE, _invocation(secrets={"api_key": SECRET_VALUE}))
    assert (result.status, result.error_code) == ("failed", ExecutorCode.EXECUTOR_ERROR.value)


# ---------------------------------------------------------------- analyze


def _analysis_reply(*parameters: Parameter, **fields: Any) -> ExecuteResponse:
    analysis = Analysis(
        found=True,
        is_async=False,
        parameters=list(parameters),
        takes_ctx=True,
        has_var_args=False,
        has_positional_only=False,
        summary="查一条记录。",
    )
    values: dict[str, Any] = {"status": EXECUTION_STATUS_SUCCEEDED, "analysis": analysis}
    return ExecuteResponse(**(values | fields))


async def test_analyze_sends_no_secrets_config_or_domains(test_settings: Settings) -> None:
    runner, executor = _runner(test_settings, _analysis_reply())
    await runner.analyze(SOURCE, request_id="req-analyze-01", timeout_ms=10_000)
    request = _sent(executor)
    assert request.kind == EXECUTION_KIND_ANALYZE
    assert request.isolation == ISOLATION_SANDBOX
    assert (request.source, request.entry) == (SOURCE, FUNCTION_ENTRY)
    assert request.request_id == "req-analyze-01"
    assert request.arguments_json == b"{}"
    assert request.config_json == b""
    assert dict(request.secrets) == {}
    assert list(request.allowed_domains) == []
    assert (request.limits.timeout_ms, request.limits.memory_mb) == (10_000, ANALYZE_MEMORY_MB)


async def test_analyze_unpacks_parameters(test_settings: Settings) -> None:
    reply = _analysis_reply(
        Parameter(
            name="text",
            schema_json=b'{"type": "string"}',
            description="要查的内容",
        ),
        Parameter(
            name="limit",
            keyword_only=True,
            has_default=True,
            default_json=b"10",
            schema_json=b'{"type": "integer"}',
        ),
        Parameter(name="nothing", has_default=True, default_json=b"null"),
        duration_ms=15,
    )
    runner, _ = _runner(test_settings, reply)
    result = await runner.analyze(SOURCE, request_id="req-analyze-01", timeout_ms=10_000)
    assert result.status == "succeeded"
    assert result.elapsed_ms == 15
    analysis = result.analysis
    assert analysis is not None
    assert (analysis.found, analysis.takes_ctx, analysis.summary) == (True, True, "查一条记录。")
    text, limit, nothing = analysis.parameters
    assert (text.name, text.has_default, text.default_known) == ("text", False, False)
    assert text.schema == {"type": "string"}
    assert text.description == "要查的内容"
    assert (limit.keyword_only, limit.default, limit.default_known) == (True, 10, True)
    assert (nothing.default, nothing.default_known, nothing.schema) == (None, True, None)


@pytest.mark.parametrize(
    "parameter",
    [
        Parameter(name="a", has_default=True, default_json=b"{bad", schema_json=b"{bad"),
        Parameter(name="a", has_default=True, default_json=b"NaN", schema_json=b"[1]"),
        Parameter(name="a", has_default=True, default_json=b"", schema_json=b'"string"'),
        Parameter(name="a", has_default=False, default_json=b"1", schema_json=b""),
    ],
)
async def test_unreadable_defaults_and_schemas_count_as_absent(
    test_settings: Settings, parameter: Parameter
) -> None:
    runner, _ = _runner(test_settings, _analysis_reply(parameter))
    result = await runner.analyze(SOURCE, request_id="req-analyze-01", timeout_ms=10_000)
    assert result.analysis is not None
    (only,) = result.analysis.parameters
    assert (only.default, only.default_known, only.schema) == (None, False, None)


async def test_an_import_error_is_a_failed_analysis(test_settings: Settings) -> None:
    reply = failed_reply(
        ExecutorCode.CODE_ERROR.value,
        "invalid syntax (main.py, line 1)",
        error_type="SyntaxError",
        error_traceback='  File "main.py", line 1\n',
    )
    runner, _ = _runner(test_settings, reply)
    result = await runner.analyze("def main(:\n", request_id="req-analyze-01", timeout_ms=10_000)
    assert (result.status, result.error_code, result.error_type) == (
        "failed",
        "CODE_ERROR",
        "SyntaxError",
    )
    assert result.error_message == "invalid syntax (main.py, line 1)"
    assert result.traceback == '  File "main.py", line 1\n'
    assert result.analysis is None


async def test_a_success_without_analysis_is_an_executor_error(test_settings: Settings) -> None:
    reply = ExecuteResponse(status=EXECUTION_STATUS_SUCCEEDED, output_json=b"{}")
    runner, _ = _runner(test_settings, reply)
    result = await runner.analyze(SOURCE, request_id="req-analyze-01", timeout_ms=10_000)
    assert (result.status, result.error_code) == ("failed", ExecutorCode.EXECUTOR_ERROR.value)


async def test_analyze_returns_transport_failures(test_settings: Settings) -> None:
    failure = ExecutorFailure(ExecutorCode.SANDBOX_ERROR, "连不上工具执行服务")
    runner, _ = _runner(test_settings, failure)
    result = await runner.analyze(SOURCE, request_id="req-analyze-01", timeout_ms=10_000)
    assert (result.status, result.error_code) == ("failed", "SANDBOX_ERROR")
    assert result.error_message == "连不上工具执行服务"


async def test_analyze_without_time_sends_nothing(test_settings: Settings) -> None:
    runner, executor = _runner(test_settings)
    result = await runner.analyze(SOURCE, request_id="req-analyze-01", timeout_ms=0)
    assert executor.requests == []
    assert (result.status, result.error_code) == ("timeout", "TIMEOUT")
