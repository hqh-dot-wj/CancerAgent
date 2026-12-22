"""子流程节点的执行器：输入、输出、用量、子运行失败（docs/design/agent-v1.md 第 3.4、28.5 节）。"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.dsl import NodeType
from app.agent.enums import AgentKind
from app.runtime.engine.context import (
    AgentCall,
    AgentCallResult,
    NodeError,
    NodeExecutionError,
    NodeOutcome,
    RunCancelledError,
    StepUsage,
)
from app.runtime.enums import RunErrorCode
from app.runtime.nodes import executor_for
from app.runtime.nodes.subflow import SubflowExecutor
from tests.helpers.runtime_fakes import FakeNodeContext
from tests.helpers.runtime_harness_fakes import node

pytestmark = pytest.mark.unit

CHILD = "01940000-0000-7000-8000-0000000000c1"
USAGE = StepUsage(input_tokens=120, output_tokens=30, cost_cny=0.02)
TASK_CONFIG: dict[str, Any] = {
    "agent_id": "agt_report",
    "inputs": {
        "topic": {"ref": ["start", "topic"]},
        "skipped": {"ref": ["n0", "text"]},
        "count": {"value": 3},
        "note": {"value": None},
    },
    "output_fields": [
        {"name": "summary", "type": "string"},
        {"name": "score", "type": "number"},
    ],
}


def _result(**overrides: Any) -> AgentCallResult:
    values: dict[str, Any] = {
        "run_id": CHILD,
        "status": "succeeded",
        "kind": AgentKind.TASK,
        "outputs": {"summary": "写好了", "extra": 1},
        "usage": USAGE,
    }
    values.update(overrides)
    return AgentCallResult(**values)


def _ctx(result: AgentCallResult | Exception, **extra: Any) -> FakeNodeContext:
    async def agents(call: AgentCall) -> AgentCallResult:
        if isinstance(result, Exception):
            raise result
        return result

    ctx = FakeNodeContext(agents=agents, **extra)
    return ctx.set("start", "topic", "季度总结").set("n0", "text", None)


async def _run(ctx: FakeNodeContext, config: dict[str, Any] | None = None) -> NodeOutcome:
    planned = node(NodeType.SUBFLOW, config or TASK_CONFIG, node_id="sub", kind=AgentKind.TASK)
    return await SubflowExecutor().run(planned, ctx)


def test_the_registry_uses_the_subflow_executor() -> None:
    assert isinstance(executor_for(NodeType.SUBFLOW), SubflowExecutor)


async def test_inputs_skip_null_refs_and_outputs_follow_the_fields() -> None:
    ctx = _ctx(_result())
    outcome = await _run(ctx)
    (call,) = ctx.agent_calls
    # 调用点就是节点 id；引用取到 null 的不传，常量 null 照传
    assert call.call_site == "sub"
    assert call.inputs == {"topic": "季度总结", "count": 3, "note": None}
    assert outcome.status == "succeeded"
    # 按 output_fields 取，没有的为 null，多出来的不要
    assert outcome.outputs == {"summary": "写好了", "score": None}
    assert outcome.detail == {"child_run_id": CHILD}
    assert outcome.usage is None
    assert ctx.charged == [USAGE]


async def test_chat_targets_get_the_query_and_give_text() -> None:
    config = {
        "agent_id": "agt_hr",
        "inputs": {"query": {"ref": ["start", "topic"]}},
        "output_fields": [{"name": "text", "type": "string"}],
    }
    ctx = _ctx(_result(kind=AgentKind.CHAT, outputs={"text": "年假 5 天"}))
    outcome = await _run(ctx, config)
    assert ctx.agent_calls[0].inputs == {"query": "季度总结"}
    assert outcome.outputs == {"text": "年假 5 天"}


async def test_a_failed_child_fails_the_node_with_its_code() -> None:
    error = NodeError(RunErrorCode.MODEL_UNAVAILABLE, "模型现在不可用")
    ctx = _ctx(_result(status="failed", outputs={}, error=error))
    outcome = await _run(ctx)
    assert outcome.status == "failed"
    assert outcome.error == NodeError(
        RunErrorCode.SUBFLOW_FAILED, "子运行失败（MODEL_UNAVAILABLE）：模型现在不可用"
    )
    assert outcome.detail == {"child_run_id": CHILD}
    # 失败的子运行也有用量：照样记账
    assert ctx.charged == [USAGE]


async def test_a_cancelled_child_fails_the_node() -> None:
    ctx = _ctx(_result(status="cancelled", outputs={}))
    outcome = await _run(ctx)
    assert outcome.error == NodeError(RunErrorCode.SUBFLOW_FAILED, "子运行已取消")
    assert outcome.detail == {"child_run_id": CHILD}


async def test_the_child_usage_counts_against_the_run_limit() -> None:
    ctx = _ctx(_result(), max_run_tokens=100)
    outcome = await _run(ctx)
    assert outcome.status == "failed"
    assert outcome.error is not None
    assert outcome.error.code == RunErrorCode.TOKEN_LIMIT_EXCEEDED
    assert outcome.detail == {"child_run_id": CHILD}


async def test_failures_before_the_child_is_created_propagate() -> None:
    """调用点、目标、输入不对：没有子运行，由引擎按 SUBFLOW_FAILED 记下。"""
    ctx = _ctx(NodeExecutionError(RunErrorCode.SUBFLOW_FAILED, "子流程的调用链超过 2 层"))
    with pytest.raises(NodeExecutionError) as caught:
        await _run(ctx)
    assert caught.value.code == RunErrorCode.SUBFLOW_FAILED
    assert ctx.charged == []


async def test_a_cancelled_run_does_not_start_the_child() -> None:
    ctx = _ctx(_result(), cancelled=True)
    with pytest.raises(RunCancelledError):
        await _run(ctx)
    assert ctx.agent_calls == []
