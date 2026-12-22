"""HTTP 请求节点：交给 toolhub 的请求、输出、失败码和步骤详情（agent-v1.md 第 3.3、9.2、26 节）。"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.dsl import NodeType
from app.runtime.engine.context import (
    NonPausingExecutor,
    PlannedNode,
    RunCancelledError,
    tool_call_context,
)
from app.runtime.enums import RunErrorCode
from app.runtime.nodes.http_request import HttpRequestExecutor
from app.toolhub.service import HttpCallResult
from tests.helpers.runtime_fakes import FakeNodeContext
from tests.helpers.runtime_harness_fakes import node
from tests.helpers.runtime_tool_fakes import http_failure
from tests.helpers.toolhub_fakes import FakeToolhub, http_result

pytestmark = pytest.mark.unit

TOKEN = "sk_live_0123456789abcdef"


def _node(**config: Any) -> PlannedNode:
    base = {
        "method": "POST",
        "url": "https://api.example.com/v1/{{#start.user#}}/" + TOKEN + "?key={{#start.key#}}",
        "query": [{"name": "page", "value": "{{#start.page#}}"}],
        "headers": [{"name": "X-Trace", "value": "t-{{#start.page#}}"}],
        "body": {"kind": "json", "content": '{"user": {{#start.user#}}}'},
        "timeout_ms": 5000,
    }
    return node(NodeType.HTTP_REQUEST, {**base, **config}, node_id="http")


def _ctx(*results: HttpCallResult) -> tuple[FakeNodeContext, FakeToolhub]:
    toolhub = FakeToolhub(http_results=list(results))
    ctx = FakeNodeContext(toolhub=toolhub, node_id="http", node_path="http")
    ctx.set("start", "user", "u 1").set("start", "key", "s3cret").set("start", "page", 2)
    return ctx, toolhub


async def test_the_rendered_request_goes_to_toolhub() -> None:
    ctx, toolhub = _ctx()
    ctx.set("start", "user", "张 三")
    await HttpRequestExecutor().run(_node(), ctx)
    ((call, call_ctx),) = toolhub.http_calls
    assert call.method == "POST"
    assert call.url == f"https://api.example.com/v1/%E5%BC%A0%20%E4%B8%89/{TOKEN}?key=s3cret"
    assert call.query == (("page", "2"),)
    assert call.headers == (("X-Trace", "t-2"),)
    assert call.body == '{"user": "张 三"}'.encode()
    assert (call.body_kind, call.credential_id, call.timeout_ms) == ("json", None, 5000)
    expected = tool_call_context(
        ctx.meta, step_id="step_test", node_path="http", call_id="node", deadline=ctx.remaining
    )
    assert call_ctx == expected


@pytest.mark.parametrize("status_code", [200, 404, 500])
async def test_any_response_succeeds_with_the_four_outputs(status_code: int) -> None:
    result = http_result(status_code, body='{"ok": false}', json={"ok": False})
    ctx, _ = _ctx(result)
    outcome = await HttpRequestExecutor().run(_node(), ctx)
    assert outcome.status == "succeeded"
    assert outcome.outputs == {
        "status_code": status_code,
        "headers": {"content-type": "application/json"},
        "body": '{"ok": false}',
        "json": {"ok": False},
    }
    assert outcome.handles == ("out",)
    assert outcome.usage is None


async def test_non_object_bodies_have_null_json() -> None:
    ctx, _ = _ctx(http_result(200, body="[1, 2]"))
    outcome = await HttpRequestExecutor().run(_node(), ctx)
    assert (outcome.outputs["body"], outcome.outputs["json"]) == ("[1, 2]", None)


async def test_detail_records_the_url_without_query_or_long_segments() -> None:
    ctx, _ = _ctx(http_result(201))
    outcome = await HttpRequestExecutor().run(_node(), ctx)
    assert outcome.detail == {
        "http": {
            "method": "POST",
            "url": "https://api.example.com/v1/u%201/…",
            "status_code": 201,
            "elapsed_ms": 1,
        }
    }
    assert "s3cret" not in str(outcome.detail)
    assert TOKEN not in str(outcome.detail)


async def test_no_tool_events_are_emitted() -> None:
    ctx, _ = _ctx()
    await HttpRequestExecutor().run(_node(), ctx)
    assert ctx.events == []


@pytest.mark.parametrize(
    ("result", "code"),
    [
        (http_failure("HTTP_FAILED", message="连接被拒绝"), RunErrorCode.HTTP_FAILED),
        (http_failure("HTTP_TARGET_NOT_ALLOWED"), RunErrorCode.HTTP_TARGET_NOT_ALLOWED),
        (http_failure("REPUBLISH_REQUIRED"), RunErrorCode.REPUBLISH_REQUIRED),
        (http_failure(None), RunErrorCode.HTTP_FAILED),
        (http_failure("SOMETHING_NEW"), RunErrorCode.HTTP_FAILED),
        (http_failure(None, status="timeout"), RunErrorCode.HTTP_FAILED),
        (http_failure("HTTP_FAILED", status="timeout"), RunErrorCode.HTTP_FAILED),
    ],
)
async def test_failures_map_toolhub_codes(result: HttpCallResult, code: RunErrorCode) -> None:
    ctx, _ = _ctx(result)
    outcome = await HttpRequestExecutor().run(_node(), ctx)
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code is code
    if result.error_message is not None:
        assert outcome.error.message == result.error_message
    assert outcome.error.message
    assert outcome.detail is not None
    http = outcome.detail["http"]
    assert (http["status_code"], http["elapsed_ms"]) == (None, 9)
    assert http["url"].startswith("https://api.example.com/v1/")


async def test_timeouts_say_so() -> None:
    ctx, _ = _ctx(http_failure(None, status="timeout"))
    outcome = await HttpRequestExecutor().run(_node(), ctx)
    assert outcome.error is not None
    assert "超时" in outcome.error.message


@pytest.mark.parametrize(
    "config",
    [
        {"url": "https://{{#start.user#}}/v1"},
        {"headers": [{"name": "X-A", "value": "{{#start.bad#}}"}]},
        {"body": {"kind": "json", "content": '{"user": {{#start.user#}}'}},
        {"url": "https://api.example.com/v1/{{#start.dots#}}"},
    ],
    ids=["host-placeholder", "header-line-break", "invalid-json", "dot-segment"],
)
async def test_render_failures_fail_without_calling_toolhub(config: dict[str, Any]) -> None:
    ctx, toolhub = _ctx()
    ctx.set("start", "bad", "a\r\nb").set("start", "dots", "..")
    outcome = await HttpRequestExecutor().run(_node(**config), ctx)
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code is RunErrorCode.HTTP_FAILED
    assert outcome.detail is None
    assert toolhub.http_calls == []


async def test_credentials_are_passed_by_id() -> None:
    ctx, toolhub = _ctx()
    auth = {"kind": "credential", "credential_id": "hcred_1"}
    await HttpRequestExecutor().run(_node(auth=auth), ctx)
    assert toolhub.http_calls[0][0].credential_id == "hcred_1"


async def test_cancelled_runs_stop_before_the_request() -> None:
    ctx, toolhub = _ctx()
    ctx.cancelled = True
    with pytest.raises(RunCancelledError):
        await HttpRequestExecutor().run(_node(), ctx)
    assert toolhub.http_calls == []


def test_the_http_node_never_pauses() -> None:
    assert isinstance(HttpRequestExecutor(), NonPausingExecutor)
