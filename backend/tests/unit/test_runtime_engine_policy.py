"""引擎里的错误策略（docs/design/agent-v1.md 第 2.8、28.5 节），不连库，用假的执行器。

重试在同一个步骤里、再发一次 node.start；默认值、失败分支兜底以后运行接着跑；
运行级的错误不归节点处理；重试的等待照样响应取消和截止时间；回复节点流式转发时的文本。
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

import pytest

from app.agent.enums import AgentKind
from app.runtime.engine.context import (
    NodeContext,
    NodeError,
    NodeExecutionError,
    NodeOutcome,
    PlannedNode,
    StepUsage,
    failed,
)
from app.runtime.engine.events import RunEventName
from app.runtime.engine.execution import ExecutionLimits
from app.runtime.enums import RunErrorCode, RunStatus, StepStatus
from tests.helpers.runtime_fakes import (
    Script,
    confirm_script,
    engine_harness,
    graph_of,
    pause_harness,
)

pytestmark = pytest.mark.unit

START = {"id": "start", "type": "start"}
RETRY = {"max_retries": 2, "interval_ms": 0}
TIMEOUT = (RunErrorCode.NODE_TIMEOUT, "模型超时")


def _llm(node_id: str, policy: dict[str, Any] | None = None) -> dict[str, Any]:
    node: dict[str, Any] = {"id": node_id, "type": "llm"}
    if policy is not None:
        node["error_policy"] = policy
    return node


def _answer(node_id: str, text: str) -> dict[str, Any]:
    return {"id": node_id, "type": "answer", "config": {"text": text}}


def _chat(policy: dict[str, Any] | None, answer: str = "{{#llm.text#}}") -> Any:
    return graph_of(
        AgentKind.CHAT,
        [START, _llm("llm", policy), _answer("ans", answer)],
        [("start", "llm"), ("llm", "ans")],
    )


def _outcomes(*outcomes: NodeOutcome | NodeError) -> Script:
    """第 n 次调用给第 n 个结果，用完了重复最后一个；NodeError 按失败给。"""
    calls = 0

    async def run(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        nonlocal calls
        given = outcomes[min(calls, len(outcomes) - 1)]
        calls += 1
        if isinstance(given, NodeError):
            return failed(given.code, given.message, usage=StepUsage(input_tokens=1))
        return given

    return run


def _ok(text: str) -> NodeOutcome:
    return NodeOutcome(
        status="succeeded", outputs={"text": text}, usage=StepUsage(input_tokens=2, output_tokens=3)
    )


async def _starts(harness: Any, node_id: str) -> Sequence[dict[str, Any]]:
    return [
        data for data in await harness.named(RunEventName.NODE_START) if data["node_id"] == node_id
    ]


# ---------------------------------------------------------------- 重试


async def test_retry_reuses_the_step_and_starts_it_again() -> None:
    async def script(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        if ctx.attempt == 1:
            return failed(*TIMEOUT, usage=StepUsage(input_tokens=1))
        # 回复节点在转发它：文本要写进分接口
        ctx.stream_text("好")
        return _ok("好")

    harness = engine_harness(_chat({"retry": RETRY}), scripts={"llm": script})
    result = await harness.run()
    assert result.status == RunStatus.SUCCEEDED
    assert result.answer == "好"
    assert harness.executor.calls == ["llm", "llm"]
    step = harness.steps.of("llm")
    assert (step.status, step.attempt, step.error_code) == (StepStatus.SUCCEEDED, 2, None)
    # 用量是两次尝试的合计
    assert step.usage == StepUsage(input_tokens=3, output_tokens=3)
    starts = await _starts(harness, "llm")
    assert [(data["step_id"], data["attempt"]) for data in starts] == [
        (str(step.id), 1),
        (str(step.id), 2),
    ]
    ends = [data for data in await harness.named(RunEventName.NODE_END) if data["node_id"] == "llm"]
    assert [data["status"] for data in ends] == ["succeeded"]
    # 重试不算多执行一个节点
    assert result.usage["node_executions"] == 3


async def test_retry_gives_up_after_max_retries() -> None:
    harness = engine_harness(
        _chat({"retry": RETRY}), scripts={"llm": _outcomes(NodeError(*TIMEOUT))}
    )
    result = await harness.run()
    assert result.status == RunStatus.FAILED
    assert result.error == NodeError(*TIMEOUT)
    assert harness.executor.calls == ["llm"] * 3
    assert harness.steps.of("llm").attempt == 3


async def test_errors_that_are_not_retryable_fail_at_once() -> None:
    script = _outcomes(NodeError(RunErrorCode.MODEL_ERROR, "参数被拒"))
    harness = engine_harness(_chat({"retry": RETRY}), scripts={"llm": script})
    result = await harness.run()
    assert result.error == NodeError(RunErrorCode.MODEL_ERROR, "参数被拒")
    assert harness.executor.calls == ["llm"]


async def test_the_retry_wait_stops_for_a_cancel() -> None:
    tried = asyncio.Event()

    async def time_out(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        tried.set()
        return failed(*TIMEOUT)

    harness = engine_harness(
        _chat({"retry": {"max_retries": 3, "interval_ms": 5000}}), scripts={"llm": time_out}
    )
    task = asyncio.create_task(harness.run())
    await tried.wait()
    # 失败以后在等 5 秒再重试
    await asyncio.sleep(0)
    harness.execution.cancel()
    result = await asyncio.wait_for(task, timeout=2)
    assert result.status == RunStatus.CANCELLED
    step = harness.steps.of("llm")
    assert (step.status, step.attempt) == (StepStatus.CANCELLED, 1)


async def test_the_retry_wait_stops_at_the_deadline() -> None:
    limits = ExecutionLimits(
        max_parallel=4, max_node_executions=100, timeout_seconds=0.2, max_run_tokens=100_000
    )
    harness = engine_harness(
        _chat({"retry": {"max_retries": 3, "interval_ms": 5000}}),
        scripts={"llm": _outcomes(NodeError(*TIMEOUT))},
        limits=limits,
    )
    result = await asyncio.wait_for(harness.run(), timeout=2)
    assert result.status == RunStatus.FAILED
    assert result.error is not None
    assert result.error.code == RunErrorCode.RUN_TIMEOUT


# ---------------------------------------------------------------- 兜底


async def test_default_output_lets_the_run_go_on() -> None:
    policy = {"on_error": "default", "default_output": {"text": "暂时答不了"}}
    script = _outcomes(NodeError(*TIMEOUT))
    harness = engine_harness(_chat(policy, "答：{{#llm.text#}}"), scripts={"llm": script})
    result = await harness.run()
    assert result.status == RunStatus.SUCCEEDED
    assert result.answer == "答：暂时答不了"
    step = harness.steps.of("llm")
    assert step.status == StepStatus.FAILED
    assert (step.error_code, step.error_message) == ("NODE_TIMEOUT", "模型超时")
    assert step.output == {"text": "暂时答不了"}
    assert step.detail == {"error_handling": "default"}
    end = (await harness.node_ends())["llm"]
    assert end["status"] == "failed"
    assert end["error"] == {"code": "NODE_TIMEOUT", "message": "模型超时"}
    assert end["output_preview"] == {"text": "暂时答不了"}
    assert result.pool["llm"] == {"text": "暂时答不了"}


async def test_fail_branch_routes_to_the_error_handle() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [
            START,
            _llm("llm", {"on_error": "fail_branch"}),
            _answer("ok", "{{#llm.text#}}"),
            _answer("oops", "出错了：{{#llm.error_code#}} {{#llm.error_message#}}"),
        ],
        [("start", "llm"), ("llm", "ok"), ("llm", "error", "oops")],
    )
    harness = engine_harness(graph, scripts={"llm": _outcomes(NodeError(*TIMEOUT))})
    result = await harness.run()
    assert result.status == RunStatus.SUCCEEDED
    assert result.answer == "出错了：NODE_TIMEOUT 模型超时"
    assert harness.steps.statuses() == {
        "start": "succeeded",
        "llm": "failed",
        "ok": "skipped",
        "oops": "succeeded",
    }
    step = harness.steps.of("llm")
    assert step.detail == {"error_handling": "fail_branch"}
    assert result.pool["llm"] == {
        "text": None,
        "error_code": "NODE_TIMEOUT",
        "error_message": "模型超时",
    }


async def test_a_successful_node_with_a_fail_branch_goes_out() -> None:
    graph = graph_of(
        AgentKind.CHAT,
        [
            START,
            _llm("llm", {"on_error": "fail_branch"}),
            _answer("ok", "{{#llm.text#}}"),
            _answer("oops", "出错了"),
        ],
        [("start", "llm"), ("llm", "ok"), ("llm", "error", "oops")],
    )
    harness = engine_harness(graph, scripts={"llm": _outcomes(_ok("好"))})
    result = await harness.run()
    assert result.answer == "好"
    assert harness.steps.statuses()["oops"] == "skipped"


async def test_classifier_default_follows_the_class_in_the_default() -> None:
    classifier = {
        "id": "classify",
        "type": "question_classifier",
        "config": {
            "model": {"model_or_route": "route_small"},
            "classes": [{"id": "refund", "name": "退款"}, {"id": "other", "name": "其他"}],
        },
        "error_policy": {
            "on_error": "default",
            "default_output": {"class_id": "other", "class_name": "其他"},
        },
    }
    graph = graph_of(
        AgentKind.CHAT,
        [START, classifier, _answer("refund", "退款"), _answer("other", "其他问题")],
        [("start", "classify"), ("classify", "refund", "refund"), ("classify", "other", "other")],
    )
    script = _outcomes(NodeError(RunErrorCode.CLASSIFIER_NO_MATCH, "没有匹配的类别"))
    harness = engine_harness(graph, scripts={"classify": script})
    result = await harness.run()
    assert result.answer == "其他问题"
    assert harness.steps.statuses()["refund"] == "skipped"


async def test_run_level_errors_are_not_handled_by_the_node() -> None:
    async def over_budget(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        raise NodeExecutionError(RunErrorCode.TOKEN_LIMIT_EXCEEDED, "token 超过上限")

    policy = {"retry": RETRY, "on_error": "default", "default_output": {"text": "兜底"}}
    harness = engine_harness(_chat(policy), scripts={"llm": over_budget})
    result = await harness.run()
    assert result.status == RunStatus.FAILED
    assert result.error == NodeError(RunErrorCode.TOKEN_LIMIT_EXCEEDED, "token 超过上限")
    assert harness.executor.calls == ["llm"]


# ---------------------------------------------------------------- 流式转发


def _streaming_failure(chunks: Sequence[str]) -> Script:
    """一段段写进分接口，每段之间让出事件循环，最后超时失败。"""

    async def run(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        for chunk in chunks:
            if ctx.streams_text():
                ctx.stream_text(chunk)
            await asyncio.sleep(0)
        return failed(*TIMEOUT)

    return run


async def test_no_retry_once_text_reached_the_answer_and_the_default_follows_it() -> None:
    policy = {"retry": RETRY, "on_error": "default", "default_output": {"text": "（中断）"}}
    harness = engine_harness(
        _chat(policy, "{{#llm.text#}}！"), scripts={"llm": _streaming_failure(["你", "好"])}
    )
    result = await harness.run()
    assert result.status == RunStatus.SUCCEEDED
    assert harness.executor.calls == ["llm"]
    assert result.answer == "你好（中断）！"
    assert "".join(text for _node, text in await harness.deltas()) == "你好（中断）！"
    assert result.pool["llm"] == {"text": "（中断）"}


async def test_text_of_a_failed_attempt_nobody_read_is_not_relayed() -> None:
    second = asyncio.Event()

    async def wait_for_second(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        await second.wait()
        return NodeOutcome(status="succeeded", outputs={"output": "!"})

    async def llm(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        if ctx.attempt == 1:
            ctx.stream_text("错的")
            return failed(*TIMEOUT)
        # 放 slow 结束：回复节点只剩 llm 这一条入线没定，跟着它提前开始，读的是新的分接口
        second.set()
        for chunk in ("对", "的"):
            ctx.stream_text(chunk)
            for _ in range(10):
                await asyncio.sleep(0)
        return NodeOutcome(status="succeeded", outputs={"text": "对的"})

    graph = graph_of(
        AgentKind.CHAT,
        [
            START,
            _llm("llm", {"retry": RETRY}),
            {"id": "slow", "type": "template", "config": {"template": "!"}},
            _answer("ans", "{{#llm.text#}}{{#slow.output#}}"),
        ],
        [("start", "llm"), ("start", "slow"), ("llm", "ans"), ("slow", "ans")],
    )
    harness = engine_harness(graph, scripts={"llm": llm, "slow": wait_for_second})
    result = await harness.run()
    assert result.status == RunStatus.SUCCEEDED
    assert result.answer == "对的!"
    # 一段段推出去的：回复节点是跟着 llm 转发的，失败那次写的「错的」没有推出去
    assert await harness.deltas() == [("ans", "对"), ("ans", "的"), ("ans", "!")]


# ---------------------------------------------------------------- 暂停以后


async def test_a_retried_step_keeps_its_attempt_across_a_pause_and_is_not_retried() -> None:
    confirm = confirm_script("create")

    async def time_out_then_confirm(node: PlannedNode, ctx: NodeContext) -> NodeOutcome:
        if ctx.attempt == 1:
            return failed(*TIMEOUT)
        return await confirm(node, ctx)

    async def time_out(node: PlannedNode, ctx: NodeContext, resumed: Any) -> NodeOutcome:
        return failed(*TIMEOUT)

    graph = graph_of(
        AgentKind.TASK,
        [
            START,
            _llm("ask", {"retry": RETRY}),
            {
                "id": "end",
                "type": "end",
                "config": {"outputs": [{"name": "text", "value": {"ref": ["ask", "text"]}}]},
            },
        ],
        [("start", "ask"), ("ask", "end")],
    )
    h = pause_harness(graph, scripts={"ask": time_out_then_confirm}, resumes={"ask": time_out})
    first = await h.start()
    assert first.status == RunStatus.PAUSED
    assert h.state["paused"]["nodes"][0]["attempt"] == 2
    (item,) = h.pending()
    h.decide((item.item_id, True))
    result = await h.resume()
    # 暂停过的步骤恢复以后失败，不再重试
    assert result.status == RunStatus.FAILED
    assert result.error == NodeError(*TIMEOUT)
    step = h.steps.of("ask")
    assert (step.status, step.attempt) == (StepStatus.FAILED, 2)
    starts = [
        data["attempt"]
        for name, data in await h.events()
        if name == "node.start" and data["node_id"] == "ask"
    ]
    assert starts == [1, 2, 2]
