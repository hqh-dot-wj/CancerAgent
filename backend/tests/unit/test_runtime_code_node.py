"""代码节点的执行器（docs/design/executor-v1.md 9.3、9.4、8.4）。

交给 toolhub 的调用、按声明校验输出、错误码映射、步骤详情；在引擎里按错误策略重试、走失败分支。
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from app.agent.dsl import NodeType
from app.agent.enums import AgentKind
from app.runtime.engine.context import (
    NonPausingExecutor,
    PlannedNode,
    RunCancelledError,
    tool_call_context,
)
from app.runtime.enums import RETRYABLE_NODE_ERRORS, RunErrorCode, RunStatus
from app.runtime.nodes import executor_for
from app.runtime.nodes.code import DETAIL_TEXT_MAX_BYTES, ERROR_MESSAGE_MAX_CHARS, CodeExecutor
from app.toolhub.service import CodeCallResult
from tests.helpers.runtime_fakes import FakeNodeContext, engine_harness, graph_of
from tests.helpers.runtime_harness_fakes import node
from tests.helpers.toolhub_fakes import FakeToolhub, code_result, stream_text

pytestmark = pytest.mark.unit

SOURCE = 'def main(text: str, top: int) -> dict:\n    return {"count": top}\n'
OUTPUTS = [
    {"name": "count", "type": "number"},
    {"name": "words", "type": "array[string]"},
    {"name": "meta", "type": "object"},
]
GOOD = {"count": 3, "words": ["a", "b", "c"], "meta": {"lang": "zh"}}
INPUTS = [
    {"name": "text", "value": {"ref": ["start", "query"]}},
    {"name": "top", "value": {"value": 3}},
]


def _node(**config: Any) -> PlannedNode:
    base = {"code": SOURCE, "inputs": INPUTS, "outputs": OUTPUTS, "timeout_ms": 5000}
    return node(NodeType.CODE, {**base, **config}, node_id="code")


def _ctx(*results: CodeCallResult) -> tuple[FakeNodeContext, FakeToolhub]:
    toolhub = FakeToolhub(code_results=list(results))
    ctx = FakeNodeContext(toolhub=toolhub, node_id="code", node_path="code")
    ctx.set("start", "query", "a b c")
    return ctx, toolhub


def _failure(code: str | None, message: str | None = None, **extra: Any) -> CodeCallResult:
    return code_result(status="failed", error_code=code, error_message=message, **extra)


async def test_the_inputs_go_to_toolhub_by_name() -> None:
    ctx, toolhub = _ctx(code_result(GOOD))
    await CodeExecutor().run(_node(), ctx)
    ((call, call_ctx),) = toolhub.code_calls
    assert call.source == SOURCE
    assert call.arguments == {"text": "a b c", "top": 3}
    assert (call.timeout_ms, call.memory_mb) == (5000, 256)
    expected = tool_call_context(
        ctx.meta, step_id="step_test", node_path="code", call_id="node", deadline=ctx.remaining
    )
    assert call_ctx == expected


async def test_skipped_upstream_outputs_are_passed_as_none() -> None:
    ctx, toolhub = _ctx(code_result(GOOD))
    ctx.set("start", "query", None)
    await CodeExecutor().run(_node(), ctx)
    assert toolhub.code_calls[0][0].arguments == {"text": None, "top": 3}


async def test_declared_outputs_are_kept_and_extra_keys_dropped() -> None:
    ctx, _ = _ctx(code_result({**GOOD, "extra": 1, "count": 2.5}))
    outcome = await CodeExecutor().run(_node(), ctx)
    assert outcome.status == "succeeded"
    assert outcome.outputs == {**GOOD, "count": 2.5}
    assert outcome.handles == ("out",)
    assert outcome.usage is None


async def test_null_outputs_match_any_declared_type() -> None:
    ctx, _ = _ctx(code_result({"count": None, "words": None, "meta": None}))
    outcome = await CodeExecutor().run(_node(), ctx)
    assert outcome.outputs == {"count": None, "words": None, "meta": None}


@pytest.mark.parametrize(
    ("output", "message"),
    [
        ({"count": 3, "words": []}, "返回值里没有 meta（应为 object）"),
        ({**GOOD, "count": True}, "返回值里的 count 应为 number"),
        ({**GOOD, "count": "3"}, "返回值里的 count 应为 number"),
        ({**GOOD, "words": ["a", 1]}, "返回值里的 words 应为 array[string]"),
        ({**GOOD, "words": ["a", None]}, "返回值里的 words 应为 array[string]"),
        ({**GOOD, "words": "a b"}, "返回值里的 words 应为 array[string]"),
        ({**GOOD, "meta": ["x"]}, "返回值里的 meta 应为 object"),
        ({"count": "3", "words": [], "meta": "x"}, "返回值里的 count 应为 number"),
    ],
    ids=[
        "missing",
        "bool-is-not-number",
        "string-is-not-number",
        "array-item",
        "array-null-item",
        "not-array",
        "not-object",
        "first-mismatch",
    ],
)
async def test_outputs_must_match_the_declaration(output: dict[str, Any], message: str) -> None:
    ctx, _ = _ctx(code_result(output, stdout="done"))
    outcome = await CodeExecutor().run(_node(), ctx)
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert (outcome.error.code, outcome.error.message) == (
        RunErrorCode.CODE_OUTPUT_INVALID,
        message,
    )
    assert outcome.outputs == {}
    assert outcome.detail is not None
    assert outcome.detail["code"]["stdout"] == "done"


@pytest.mark.parametrize("var_type", ["file", "array[file]"])
async def test_file_outputs_are_never_accepted(var_type: str) -> None:
    forged = {"id": "file_other", "name": "a.txt", "mime_type": "text/plain", "size": 1}
    value = forged if var_type == "file" else [forged]
    ctx, _ = _ctx(code_result({"report": value}))
    outcome = await CodeExecutor().run(_node(outputs=[{"name": "report", "type": var_type}]), ctx)
    assert outcome.error is not None
    assert outcome.error.code is RunErrorCode.CODE_OUTPUT_INVALID
    assert outcome.error.message == f"返回值里的 report 应为 {var_type}"


async def test_a_node_without_outputs_succeeds_with_nothing() -> None:
    ctx, _ = _ctx(code_result({"anything": 1}))
    outcome = await CodeExecutor().run(_node(outputs=[]), ctx)
    assert (outcome.status, outcome.outputs) == ("succeeded", {})


@pytest.mark.parametrize(
    ("result", "code"),
    [
        (_failure("CODE_ERROR", "ZeroDivisionError: division by zero"), RunErrorCode.CODE_FAILED),
        (code_result(status="timeout", error_code="TIMEOUT"), RunErrorCode.CODE_TIMEOUT),
        (code_result(status="timeout"), RunErrorCode.CODE_TIMEOUT),
        (_failure("MEMORY_LIMIT"), RunErrorCode.CODE_RESOURCE_LIMIT),
        (_failure("RESOURCE_LIMIT"), RunErrorCode.CODE_RESOURCE_LIMIT),
        (_failure("OUTPUT_TOO_LARGE"), RunErrorCode.CODE_RESOURCE_LIMIT),
        (_failure("OUTPUT_INVALID", "返回值不是对象"), RunErrorCode.CODE_OUTPUT_INVALID),
        (_failure("SANDBOX_BUSY"), RunErrorCode.SANDBOX_UNAVAILABLE),
        (_failure("SANDBOX_ERROR", "连不上工具执行服务"), RunErrorCode.SANDBOX_UNAVAILABLE),
        (_failure("RUNNER_ERROR"), RunErrorCode.INTERNAL_ERROR),
        (_failure("ISOLATION_UNAVAILABLE"), RunErrorCode.INTERNAL_ERROR),
        (_failure("EXECUTOR_ERROR", "工具执行服务返回了 HTTP 500"), RunErrorCode.INTERNAL_ERROR),
        (_failure("SOMETHING_NEW"), RunErrorCode.INTERNAL_ERROR),
        (_failure(None), RunErrorCode.INTERNAL_ERROR),
    ],
)
async def test_failures_map_executor_codes(result: CodeCallResult, code: RunErrorCode) -> None:
    ctx, _ = _ctx(result)
    outcome = await CodeExecutor().run(_node(), ctx)
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code is code
    assert outcome.error.message == (result.error_message or outcome.error.message)
    assert outcome.error.message
    assert outcome.detail is not None
    assert outcome.detail["code"]["elapsed_ms"] == 1


def test_only_an_unavailable_sandbox_is_worth_retrying() -> None:
    code_errors = {
        RunErrorCode.CODE_FAILED,
        RunErrorCode.CODE_TIMEOUT,
        RunErrorCode.CODE_RESOURCE_LIMIT,
        RunErrorCode.CODE_OUTPUT_INVALID,
    }
    assert RunErrorCode.SANDBOX_UNAVAILABLE in RETRYABLE_NODE_ERRORS
    assert code_errors.isdisjoint(RETRYABLE_NODE_ERRORS)


async def test_long_messages_are_cut() -> None:
    ctx, _ = _ctx(_failure("CODE_ERROR", "错" * (ERROR_MESSAGE_MAX_CHARS + 500)))
    outcome = await CodeExecutor().run(_node(), ctx)
    assert outcome.error is not None
    assert outcome.error.message == "错" * ERROR_MESSAGE_MAX_CHARS


async def test_detail_records_streams_traceback_and_elapsed() -> None:
    ctx, _ = _ctx(code_result(GOOD, stdout="hello\n", stderr="warn"))
    outcome = await CodeExecutor().run(_node(), ctx)
    assert outcome.detail == {
        "code": {
            "stdout": "hello\n",
            "stderr": "warn",
            "stdout_truncated": False,
            "stderr_truncated": False,
            "traceback": None,
            "elapsed_ms": 1,
        }
    }


async def test_detail_keeps_the_first_8_kib_of_each_text() -> None:
    long_out = "汉" * 5000  # 15000 字节
    traceback = 'File "main.py", line 2\n' + "x" * DETAIL_TEXT_MAX_BYTES
    result = dataclasses.replace(
        _failure("CODE_ERROR", "boom", traceback=traceback, stdout=long_out),
        stderr=stream_text("前 64 KiB", truncated=True),
    )
    ctx, _ = _ctx(result)
    outcome = await CodeExecutor().run(_node(), ctx)
    assert outcome.detail is not None
    detail = outcome.detail["code"]
    assert detail["stdout"] == "汉" * (DETAIL_TEXT_MAX_BYTES // 3)
    assert detail["stdout_truncated"] is True
    assert (detail["stderr"], detail["stderr_truncated"]) == ("前 64 KiB", True)
    assert detail["traceback"] == traceback[:DETAIL_TEXT_MAX_BYTES]


async def test_replaced_characters_do_not_count_as_a_cut() -> None:
    ctx, _ = _ctx(code_result(GOOD, stdout="a\x00b", stderr="完整"))
    outcome = await CodeExecutor().run(_node(), ctx)
    assert outcome.detail is not None
    detail = outcome.detail["code"]
    assert (detail["stdout"], detail["stdout_truncated"]) == ("a\ufffdb", False)
    assert (detail["stderr"], detail["stderr_truncated"]) == ("完整", False)


async def test_no_tool_events_are_emitted() -> None:
    ctx, _ = _ctx(code_result(GOOD))
    await CodeExecutor().run(_node(), ctx)
    assert ctx.events == []


async def test_cancelled_runs_stop_before_the_call() -> None:
    ctx, toolhub = _ctx()
    ctx.cancelled = True
    with pytest.raises(RunCancelledError):
        await CodeExecutor().run(_node(), ctx)
    assert toolhub.code_calls == []


def test_the_code_node_is_registered_and_never_pauses() -> None:
    assert isinstance(executor_for(NodeType.CODE), CodeExecutor)
    assert isinstance(CodeExecutor(), NonPausingExecutor)


# ---------------------------------------------------------------- 在引擎里：错误策略


def _chat(policy: dict[str, Any], answer: str) -> Any:
    code = {
        "id": "code",
        "type": "code",
        "config": {
            "code": SOURCE,
            "inputs": [{"name": "top", "value": {"value": 2}}],
            "outputs": [{"name": "count", "type": "number"}],
        },
        "error_policy": policy,
    }
    nodes = [
        {"id": "start", "type": "start"},
        code,
        {"id": "ok", "type": "answer", "config": {"text": answer}},
    ]
    edges: list[Any] = [("start", "code"), ("code", "ok")]
    if policy.get("on_error") == "fail_branch":
        oops = {"id": "oops", "type": "answer", "config": {"text": "出错了：{{#code.error_code#}}"}}
        nodes.append(oops)
        edges.append(("code", "error", "oops"))
    return graph_of(AgentKind.CHAT, nodes, edges)


RETRY = {"retry": {"max_retries": 2, "interval_ms": 0}}


async def test_an_unavailable_sandbox_is_retried_with_the_same_key() -> None:
    toolhub = FakeToolhub(code_results=[_failure("SANDBOX_ERROR"), code_result({"count": 2})])
    harness = engine_harness(
        _chat(RETRY, "共 {{#code.count#}} 个"),
        scripts={"code": CodeExecutor().run},
        toolhub=toolhub,
    )
    result = await harness.run()
    assert (result.status, result.answer) == (RunStatus.SUCCEEDED, "共 2 个")
    first, second = (call_ctx for _, call_ctx in toolhub.code_calls)
    assert first.idempotency_key == second.idempotency_key
    assert harness.steps.of("code").attempt == 2


async def test_code_errors_are_not_retried() -> None:
    toolhub = FakeToolhub(code_results=[_failure("CODE_ERROR", "NameError: x")])
    harness = engine_harness(
        _chat(RETRY, "{{#code.count#}}"), scripts={"code": CodeExecutor().run}, toolhub=toolhub
    )
    result = await harness.run()
    assert result.status == RunStatus.FAILED
    assert result.error is not None
    assert (result.error.code, result.error.message) == (RunErrorCode.CODE_FAILED, "NameError: x")
    assert len(toolhub.code_calls) == 1


async def test_the_fail_branch_gets_the_error_code() -> None:
    toolhub = FakeToolhub(code_results=[code_result({"count": "two"})])
    harness = engine_harness(
        _chat({"on_error": "fail_branch"}, "{{#code.count#}}"),
        scripts={"code": CodeExecutor().run},
        toolhub=toolhub,
    )
    result = await harness.run()
    assert (result.status, result.answer) == (RunStatus.SUCCEEDED, "出错了：CODE_OUTPUT_INVALID")
    assert result.pool["code"] == {
        "count": None,
        "error_code": "CODE_OUTPUT_INVALID",
        "error_message": "返回值里的 count 应为 number",
    }
