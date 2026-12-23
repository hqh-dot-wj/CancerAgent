"""工具节点：参数、输出、失败码、确认与恢复、事件和详情、超时（agent-v1.md 第 3.3、7、26 节）。"""

from __future__ import annotations

import time
from dataclasses import replace
from typing import Any

import pytest

from app.agent.dsl import NodeType
from app.runtime.engine.context import (
    NodeOutcome,
    PlannedNode,
    Resolution,
    ResumeInput,
    tool_call_context,
)
from app.runtime.engine.events import (
    PendingTool,
    RunEventName,
    ToolCallData,
    ToolConfirmationItem,
    ToolResultData,
)
from app.runtime.enums import RunErrorCode
from app.runtime.nodes.tool import ToolExecutor
from app.toolhub.service import ToolCallResult
from tests.helpers.runtime_fakes import FakeNodeContext, run_meta
from tests.helpers.runtime_harness_fakes import node
from tests.helpers.runtime_tool_fakes import StaleToolhub, failed_result, recorded, round_trip
from tests.helpers.toolhub_fakes import DEFAULT_TIMEOUT_MS, FakeToolhub, operation, tool_result

pytestmark = pytest.mark.unit

BINDING = "bind_crm"
SEARCH = "search_orders"
CREATE = "create_order"
ORDER = {"total": 2, "firstId": "o_1", "items": [{"id": "o_1"}, {"id": "o_2"}]}
FIELDS = [
    {"name": "total", "key": "total", "type": "number"},
    {"name": "first_id", "key": "firstId", "type": "string"},
    {"name": "items", "key": "items", "type": "array[object]"},
    {"name": "cursor", "key": "cursor", "type": "string"},
]


def _toolhub(**results: ToolCallResult) -> FakeToolhub:
    ops = (operation(BINDING, SEARCH), operation(BINDING, CREATE, side_effect=True))
    return FakeToolhub(
        bindings={BINDING: ops},
        results={(BINDING, name): result for name, result in results.items()},
    )


def _ctx(toolhub: FakeToolhub, *, confirm: tuple[str, ...] = (), **extra: Any) -> FakeNodeContext:
    meta = run_meta(bindings=recorded(BINDING, (SEARCH, CREATE), confirm=confirm))
    ctx = FakeNodeContext(meta=meta, toolhub=toolhub, node_id="tool", node_path="tool", **extra)
    return ctx.set("start", "keyword", "台灯").set("start", "count", 2)


def _node(op: str = SEARCH, **config: Any) -> PlannedNode:
    arguments = {"keyword": {"ref": ["start", "keyword"]}, "limit": {"value": 5}}
    base = {"binding_id": BINDING, "operation": op, "arguments": arguments}
    return node(NodeType.TOOL, {**base, **config})


async def _run(ctx: FakeNodeContext, planned: PlannedNode | None = None) -> NodeOutcome:
    return await ToolExecutor().run(planned or _node(), ctx)


def _tool_events(ctx: FakeNodeContext) -> list[tuple[RunEventName, Any]]:
    tool_events = {RunEventName.TOOL_CALL, RunEventName.TOOL_RESULT}
    return [(name, data) for name, data in ctx.events if name in tool_events]


async def test_success_outputs_text_json_and_the_configured_fields() -> None:
    toolhub = _toolhub(**{SEARCH: tool_result("找到 2 条订单", data=ORDER)})
    ctx = _ctx(toolhub)
    planned = _node(output_fields=FIELDS)
    outcome = await _run(ctx, planned)
    assert outcome.status == "succeeded"
    assert outcome.outputs == {
        "text": "找到 2 条订单",
        "json": ORDER,
        "total": 2,
        "first_id": "o_1",
        "items": ORDER["items"],
        "cursor": None,
    }
    assert set(outcome.outputs) == {decl.name for decl in planned.outputs}
    (binding_id, op, arguments, call_ctx) = toolhub.calls[0]
    assert (binding_id, op, arguments) == (BINDING, SEARCH, {"keyword": "台灯", "limit": 5})
    expected = tool_call_context(
        ctx.meta, step_id="step_test", node_path="tool", call_id="node", deadline=call_ctx.deadline
    )
    assert call_ctx == expected
    assert outcome.usage is None


async def test_without_structured_content_fields_are_null() -> None:
    ctx = _ctx(_toolhub(**{SEARCH: tool_result("没有结构化内容")}))
    outcome = await _run(ctx, _node(output_fields=FIELDS))
    assert outcome.outputs["json"] is None
    assert [outcome.outputs[item["name"]] for item in FIELDS] == [None, None, None, None]


async def test_fields_named_like_the_fixed_outputs_do_not_override_them() -> None:
    data = {"text": "结构化里的 text", "total": 1}
    ctx = _ctx(_toolhub(**{SEARCH: tool_result("原文", data=data)}))
    fields = [{"name": "text", "key": "text", "type": "string"}, FIELDS[0], FIELDS[0]]
    outcome = await _run(ctx, _node(output_fields=fields))
    assert outcome.outputs == {"text": "原文", "json": data, "total": 1}


async def test_null_references_are_left_out_but_null_constants_are_passed() -> None:
    toolhub = _toolhub()
    ctx = _ctx(toolhub).set("up", "tag", None)
    arguments = {
        "keyword": {"ref": ["start", "keyword"]},
        "tag": {"ref": ["up", "tag"]},
        "parent": {"value": None},
        "count": {"ref": ["start", "count"]},
    }
    await _run(ctx, _node(arguments=arguments))
    assert toolhub.calls[0][2] == {"keyword": "台灯", "parent": None, "count": 2}


async def test_events_pair_by_call_id_and_the_detail_records_the_call() -> None:
    ctx = _ctx(_toolhub(**{SEARCH: tool_result("找到 2 条订单", data=ORDER)}))
    outcome = await _run(ctx)
    assert _tool_events(ctx) == [
        (
            RunEventName.TOOL_CALL,
            ToolCallData(
                node_id="tool",
                call_id="node",
                binding_id=BINDING,
                operation=SEARCH,
                arguments_preview={"keyword": "台灯", "limit": 5},
            ),
        ),
        (
            RunEventName.TOOL_RESULT,
            ToolResultData(
                node_id="tool",
                call_id="node",
                status="succeeded",
                elapsed_ms=1,
                result_preview="找到 2 条订单",
            ),
        ),
    ]
    assert outcome.detail == {
        "tool_call": {
            "call_id": "node",
            "function_name": None,
            "binding_id": BINDING,
            "operation": SEARCH,
            "arguments": {"keyword": "台灯", "limit": 5},
            "status": "succeeded",
            "elapsed_ms": 1,
            "result_preview": "找到 2 条订单",
            "error": None,
        }
    }


async def test_long_results_and_arguments_are_cut_in_previews() -> None:
    long_text = "长" * 5000
    ctx = _ctx(_toolhub(**{SEARCH: tool_result(long_text)})).set("start", "keyword", "词" * 3000)
    outcome = await _run(ctx)
    assert outcome.outputs["text"] == long_text
    assert outcome.detail is not None
    item = outcome.detail["tool_call"]
    assert item["result_preview"] == "长" * 2000
    assert isinstance(item["arguments"], str)
    assert len(item["arguments"].encode()) <= 4096


async def test_structured_only_results_preview_the_json() -> None:
    ctx = _ctx(_toolhub(**{SEARCH: tool_result("", data={"total": 0})}))
    outcome = await _run(ctx)
    assert outcome.detail is not None
    assert outcome.detail["tool_call"]["result_preview"] == '{"total":0}'


@pytest.mark.parametrize(
    ("result", "code", "status"),
    [
        (failed_result("TOOL_ARGUMENTS_INVALID"), RunErrorCode.TOOL_ARGUMENTS_INVALID, "failed"),
        (failed_result("TOOL_FAILED", text="服务说：库存不足"), RunErrorCode.TOOL_FAILED, "failed"),
        (failed_result(None), RunErrorCode.TOOL_FAILED, "failed"),
        (failed_result("SOMETHING_NEW"), RunErrorCode.TOOL_FAILED, "failed"),
        (failed_result("TOOL_UNAVAILABLE"), RunErrorCode.TOOL_UNAVAILABLE, "failed"),
        (failed_result("REPUBLISH_REQUIRED"), RunErrorCode.REPUBLISH_REQUIRED, "failed"),
        (failed_result("HTTP_TARGET_NOT_ALLOWED"), RunErrorCode.HTTP_TARGET_NOT_ALLOWED, "failed"),
        (failed_result("TOOL_TIMEOUT", status="timeout"), RunErrorCode.TOOL_TIMEOUT, "timeout"),
        (failed_result(None, status="timeout"), RunErrorCode.TOOL_TIMEOUT, "timeout"),
        (failed_result("TOOL_TIMEOUT"), RunErrorCode.TOOL_TIMEOUT, "failed"),
    ],
)
async def test_failures_map_toolhub_codes(
    result: ToolCallResult, code: RunErrorCode, status: str
) -> None:
    ctx = _ctx(_toolhub(**{SEARCH: result}))
    outcome = await _run(ctx)
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code is code
    assert outcome.error.message
    assert outcome.detail is not None
    item = outcome.detail["tool_call"]
    assert (item["status"], item["elapsed_ms"]) == (status, 7)
    assert item["error"] == {"code": code.value, "message": outcome.error.message}
    assert item["result_preview"].startswith(f"调用失败（{code.value}）")
    (_, last) = _tool_events(ctx)[-1]
    assert isinstance(last, ToolResultData)
    assert (last.call_id, last.status) == ("node", status)


async def test_failure_message_comes_from_toolhub() -> None:
    result = failed_result("TOOL_FAILED", text="服务说：库存不足", message="工具返回了错误")
    outcome = await _run(_ctx(_toolhub(**{SEARCH: result})))
    assert outcome.error is not None
    assert outcome.error.message == "工具返回了错误"
    assert outcome.detail is not None
    preview = outcome.detail["tool_call"]["result_preview"]
    assert preview == "调用失败（TOOL_FAILED）：工具返回了错误\n服务说：库存不足"


@pytest.mark.parametrize(
    ("bindings", "described"),
    [
        ({}, True),  # 快照里没有这个绑定
        (recorded(BINDING, (CREATE,)), True),  # 快照里的绑定没有这项操作
        (recorded(BINDING, (SEARCH,)), False),  # 现在的描述里没有（停用、待复核、被移除）
    ],
    ids=["binding-not-in-snapshot", "operation-not-in-snapshot", "operation-not-described"],
)
async def test_missing_operations_fail_with_tool_unavailable(
    bindings: dict[str, Any], described: bool
) -> None:
    toolhub = _toolhub() if described else FakeToolhub(bindings={BINDING: ()})
    ctx = FakeNodeContext(meta=run_meta(bindings=bindings), toolhub=toolhub)
    ctx.set("start", "keyword", "台灯")
    outcome = await _run(ctx)
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code is RunErrorCode.TOOL_UNAVAILABLE
    assert toolhub.calls == []
    assert ctx.events == []


async def test_confirmation_pauses_with_the_pending_item_and_resume_data() -> None:
    toolhub = _toolhub()
    ctx = _ctx(toolhub)
    outcome = await _run(ctx, _node(CREATE, timeout_ms=5000))
    assert outcome.status == "paused"
    assert toolhub.calls == []
    (item,) = outcome.pending
    assert isinstance(item, ToolConfirmationItem)
    assert item.tool == PendingTool(
        binding_id=BINDING,
        operation=CREATE,
        title=CREATE,
        arguments={"keyword": "台灯", "limit": 5},
        side_effect=True,
    )
    assert (item.node_id, item.step_id) == ("tool", "step_test")
    assert round_trip(outcome.resume_data) == {
        "call": {
            "call_id": "node",
            "binding_id": BINDING,
            "operation": CREATE,
            "arguments": {"keyword": "台灯", "limit": 5},
            "function_name": None,
        },
        "item_id": item.item_id,
        "timeout_ms": 5000,
    }
    assert outcome.detail is not None
    pending = outcome.detail["tool_call"]
    assert (pending["status"], pending["result_preview"], pending["error"]) == (
        "pending",
        None,
        None,
    )
    assert [name for name, _ in _tool_events(ctx)] == [RunEventName.TOOL_CALL]


async def test_invalid_arguments_fail_before_asking_for_confirmation() -> None:
    """要确认的先按输入结构校验（架构文档 9.4）：不合法的不请用户确认，也不发出调用。"""
    schema = {"type": "object", "properties": {"sku": {"type": "string"}}, "required": ["sku"]}
    toolhub = FakeToolhub(
        bindings={BINDING: (operation(BINDING, CREATE, side_effect=True, input_schema=schema),)}
    )
    ctx = _ctx(toolhub)
    outcome = await _run(ctx, _node(CREATE))
    assert outcome.status == "failed"
    assert outcome.pending == ()
    assert outcome.error is not None
    assert outcome.error.code == RunErrorCode.TOOL_ARGUMENTS_INVALID
    assert "sku" in outcome.error.message
    assert toolhub.calls == []
    events = [(name, getattr(data, "status", None)) for name, data in _tool_events(ctx)]
    assert events == [(RunEventName.TOOL_CALL, None), (RunEventName.TOOL_RESULT, "failed")]
    assert outcome.detail is not None
    assert outcome.detail["tool_call"]["status"] == "failed"


@pytest.mark.parametrize(
    ("keyword", "problem"),
    [
        ("台\x00灯", r"参数 keyword 里有 NUL 字符（\u0000），不能调用"),
        ({"k": ["\ud83d"]}, r"参数 keyword 里有孤立的代理字符（\ud83d），不能调用"),
    ],
)
async def test_a_card_that_cannot_be_stored_is_not_shown(keyword: Any, problem: str) -> None:
    """参数来自变量池，没有解析这一步：确认卡片存不进库的，不请用户确认。"""
    toolhub = _toolhub()
    outcome = await _run(_ctx(toolhub).set("start", "keyword", keyword), _node(CREATE))
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert (outcome.error.code, outcome.error.message) == (
        RunErrorCode.TOOL_ARGUMENTS_INVALID,
        problem,
    )
    assert (outcome.pending, toolhub.calls) == ((), [])
    assert round_trip(outcome.detail)


async def test_results_that_cannot_be_stored_are_replaced() -> None:
    """节点输出进变量池，跟着运行存库。"""
    result = tool_result("找到\x00", data={"total": 1, "firstId": "o\ud83d"})
    outcome = await _run(_ctx(_toolhub(**{SEARCH: result})), _node(output_fields=FIELDS[:2]))
    assert outcome.outputs == {
        "text": "找到\ufffd",
        "json": {"total": 1, "firstId": "o\ufffd"},
        "total": 1,
        "first_id": "o\ufffd",
    }
    assert round_trip(outcome.outputs)
    assert round_trip(outcome.detail)


async def test_snapshot_policy_alone_requires_confirmation() -> None:
    toolhub = _toolhub()
    outcome = await _run(_ctx(toolhub, confirm=(SEARCH,)))
    assert outcome.status == "paused"
    assert toolhub.calls == []


async def _paused(ctx: FakeNodeContext) -> tuple[NodeOutcome, ToolConfirmationItem]:
    outcome = await _run(ctx, _node(CREATE))
    (item,) = outcome.pending
    assert isinstance(item, ToolConfirmationItem)
    return outcome, item


async def test_approved_resume_calls_with_the_confirmed_arguments() -> None:
    toolhub = _toolhub(**{CREATE: tool_result("已下单", data={"order_id": "o_9"})})
    first = _ctx(toolhub)
    paused, item = await _paused(first)
    # 恢复时在另一个进程：新的上下文，变量池里的值即使变了，也按用户确认过的参数调用
    second = _ctx(toolhub).set("start", "keyword", "改过的词")
    resumed = ResumeInput(
        data=round_trip(paused.resume_data),
        resolutions=(Resolution(item_id=item.item_id, approved=True),),
    )
    outcome = await ToolExecutor().resume(_node(CREATE), second, resumed)
    assert outcome.status == "succeeded"
    assert outcome.outputs == {"text": "已下单", "json": {"order_id": "o_9"}}
    (binding_id, op, arguments, call_ctx) = toolhub.calls[0]
    assert (binding_id, op, arguments) == (BINDING, CREATE, {"keyword": "台灯", "limit": 5})
    assert (call_ctx.call_id, call_ctx.confirmed) == ("node", True)
    call_event, result_event = (data for _, data in _tool_events(first) + _tool_events(second))
    assert isinstance(call_event, ToolCallData)
    assert isinstance(result_event, ToolResultData)
    assert call_event.call_id == result_event.call_id == "node"
    assert result_event.status == "succeeded"
    assert outcome.detail is not None
    assert outcome.detail["tool_call"]["status"] == "succeeded"


@pytest.mark.parametrize(
    ("resolution", "message"),
    [
        ({"approved": False}, "用户拒绝了这次调用，没有执行"),
        ({"timed_out": True}, "等待确认超时，没有执行"),
        ({"approved": True, "timed_out": True}, "等待确认超时，没有执行"),
        ({}, "用户拒绝了这次调用，没有执行"),
    ],
)
async def test_unapproved_confirmations_fail_with_tool_rejected(
    resolution: dict[str, Any], message: str
) -> None:
    toolhub = _toolhub()
    paused, item = await _paused(_ctx(toolhub))
    ctx = _ctx(toolhub)
    resumed = ResumeInput(
        data=round_trip(paused.resume_data),
        resolutions=(Resolution(item_id=item.item_id, **resolution),),
    )
    outcome = await ToolExecutor().resume(_node(CREATE), ctx, resumed)
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert (outcome.error.code, outcome.error.message) == (RunErrorCode.TOOL_REJECTED, message)
    assert toolhub.calls == []
    assert outcome.detail is not None
    item_detail = outcome.detail["tool_call"]
    assert item_detail["status"] == "rejected"
    assert item_detail["error"] == {"code": "TOOL_REJECTED", "message": message}
    (_, event) = _tool_events(ctx)[0]
    assert isinstance(event, ToolResultData)
    assert (event.call_id, event.status, event.elapsed_ms) == ("node", "rejected", 0)


async def test_resolutions_that_do_not_match_are_an_engine_error() -> None:
    paused, _ = await _paused(_ctx(_toolhub()))
    resumed = ResumeInput(
        data=round_trip(paused.resume_data),
        resolutions=(Resolution(item_id="item_other", approved=True),),
    )
    with pytest.raises(RuntimeError, match="对不上"):
        await ToolExecutor().resume(_node(CREATE), _ctx(_toolhub()), resumed)
    with pytest.raises(RuntimeError, match="个数"):
        empty = ResumeInput(data=round_trip(paused.resume_data), resolutions=())
        await ToolExecutor().resume(_node(CREATE), _ctx(_toolhub()), empty)


@pytest.mark.parametrize(
    ("configured", "expected_seconds"),
    [(5000, 5.0), (None, DEFAULT_TIMEOUT_MS / 1000), (60000, DEFAULT_TIMEOUT_MS / 1000)],
)
async def test_timeout_takes_the_smaller_of_config_and_operation(
    configured: int | None, expected_seconds: float
) -> None:
    toolhub = _toolhub()
    ctx = _ctx(toolhub, remaining=time.monotonic() + 3600)
    before = time.monotonic()
    await _run(ctx, _node(timeout_ms=configured))
    after = time.monotonic()
    deadline = toolhub.calls[0][3].deadline
    assert before + expected_seconds <= deadline <= after + expected_seconds


async def test_run_deadline_wins_when_it_is_earlier() -> None:
    toolhub = _toolhub()
    run_deadline = time.monotonic() + 1
    await _run(_ctx(toolhub, remaining=run_deadline), _node(timeout_ms=5000))
    assert toolhub.calls[0][3].deadline == run_deadline


async def test_resumed_call_keeps_the_timeout() -> None:
    toolhub = _toolhub()
    paused, item = await _paused(_ctx(toolhub))
    ctx = _ctx(toolhub, remaining=time.monotonic() + 3600)
    resumed = ResumeInput(
        data=round_trip(paused.resume_data),
        resolutions=(Resolution(item_id=item.item_id, approved=True),),
    )
    before = time.monotonic()
    await ToolExecutor().resume(_node(CREATE), ctx, resumed)
    deadline = toolhub.calls[0][3].deadline
    assert before + DEFAULT_TIMEOUT_MS / 1000 <= deadline <= time.monotonic() + 30


# ---------------------------------------------------------------- 取完描述以后，定义变了


def _changed(now: tuple[Any, ...], *later: tuple[Any, ...]) -> StaleToolhub:
    """开始时描述说 search 不用确认；调用按 now 把关；之后的描述按 later、最后按 now 给。"""
    stale = [(operation(BINDING, SEARCH),), *later]
    return StaleToolhub(
        bindings={BINDING: now},
        stale_bindings=[{BINDING: operations} for operations in stale],
        results={(BINDING, SEARCH): tool_result("找到 2 条订单")},
    )


async def test_a_call_that_now_needs_confirmation_pauses_instead_of_failing() -> None:
    """没有执行，也没有 tool.result；确认卡片、超时用现在的描述。批准以后照常调。"""
    now = replace(
        operation(BINDING, SEARCH, side_effect=True, tool_name="客户管理"),
        title="查询并锁定订单",
        timeout_ms=4000,
    )
    toolhub = _changed((now,))
    ctx = _ctx(toolhub)
    paused = await _run(ctx)
    assert paused.status == "paused"
    assert (toolhub.unconfirmed, toolhub.calls) == ([(BINDING, SEARCH)], [])
    assert [name for name, _ in _tool_events(ctx)] == [RunEventName.TOOL_CALL]
    (item,) = paused.pending
    assert isinstance(item, ToolConfirmationItem)
    assert item.tool == PendingTool(
        binding_id=BINDING,
        operation=SEARCH,
        title="查询并锁定订单",
        tool_name="客户管理",
        arguments={"keyword": "台灯", "limit": 5},
        side_effect=True,
    )
    assert paused.detail is not None
    assert paused.detail["tool_call"]["status"] == "pending"
    data = round_trip(paused.resume_data)
    assert data["timeout_ms"] == 4000

    second = _ctx(toolhub)
    resumed = ResumeInput(data=data, resolutions=(Resolution(item.item_id, approved=True),))
    outcome = await ToolExecutor().resume(_node(), second, resumed)
    assert outcome.outputs["text"] == "找到 2 条订单"
    assert [call[3].confirmed for call in toolhub.calls] == [True]
    assert [name for name, _ in _tool_events(second)] == [RunEventName.TOOL_RESULT]


async def test_confirmation_is_asked_even_when_the_description_changed_back() -> None:
    needed, plain = operation(BINDING, SEARCH, side_effect=True), operation(BINDING, SEARCH)
    toolhub = _changed((needed,), (plain,))
    assert (await _run(_ctx(toolhub))).status == "paused"
    assert toolhub.calls == []


@pytest.mark.parametrize(
    ("later", "code"),
    [
        ((), RunErrorCode.TOOL_UNAVAILABLE),
        (
            (
                operation(
                    BINDING,
                    SEARCH,
                    side_effect=True,
                    input_schema={"type": "object", "required": ["order_id"]},
                ),
            ),
            RunErrorCode.TOOL_ARGUMENTS_INVALID,
        ),
    ],
    ids=["gone", "new-schema"],
)
async def test_a_call_that_can_no_longer_be_asked_about_fails(
    later: tuple[Any, ...], code: RunErrorCode
) -> None:
    """重新取描述时操作没有了，或者参数不合新的输入结构：不请用户确认，tool.call 照样有结果。"""
    toolhub = _changed((operation(BINDING, SEARCH, side_effect=True),), later)
    ctx = _ctx(toolhub)
    outcome = await _run(ctx)
    assert (outcome.status, outcome.pending, toolhub.calls) == ("failed", (), [])
    assert outcome.error is not None
    assert outcome.error.code is code
    events = [(name, getattr(data, "status", None)) for name, data in _tool_events(ctx)]
    assert events == [(RunEventName.TOOL_CALL, None), (RunEventName.TOOL_RESULT, "failed")]
    assert outcome.detail is not None
    assert outcome.detail["tool_call"]["error"]["code"] == code.value


async def test_confirmation_card_carries_tool_name() -> None:
    """确认卡片上的工具名取自操作描述（toolhub 的 installed_tool.name）。"""
    descriptor = operation(BINDING, CREATE, side_effect=True, tool_name="客户管理")
    toolhub = FakeToolhub(bindings={BINDING: (descriptor,)})
    outcome = await _run(_ctx(toolhub), _node(CREATE, timeout_ms=5000))
    (item,) = outcome.pending
    assert isinstance(item, ToolConfirmationItem)
    assert item.tool.tool_name == "客户管理"
