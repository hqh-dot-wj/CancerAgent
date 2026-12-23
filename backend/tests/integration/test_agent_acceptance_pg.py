"""M2.1 的验收（docs/design/agent-v1.md 第 22 节）第 1、3 条：真引擎、真检索、假模型。

从调试接口发起，经真引擎、智能体节点、真检索（PostgreSQL + pgvector），
到事件流接口（SSE）走完整条链路；环境见 tests/helpers/acceptance.py。
事件名以 app/runtime/engine/events.py 的 RunEventName 为准。

- 第 1 条：两个智能体各绑一个库，互相检索不到。两个库建在同一个向量空间（同一路向量检索），
  调试人对两个库都有使用权，所以检索不到只能是因为智能体没绑那个库。绑定方式各测一遍：
  智能体节点自带检索（简单模式），知识检索节点的 result 经 context 进智能体节点。前一张是新建的
  默认图，用 agent-loop/2；后一张没写运行框架，同以前的草稿，照旧用 agent-loop/1。
  每个问题再交给绑了对应库的智能体问一次，确认问题本身检索得到。
- 第 3 条：简单模式的对话型调试边生成边推送：模型停在第 2 段之后，客户端已经收到这两段的 delta，
  运行还没结束；放行以后一段一条 delta，拼起来等于 run.end 的 answer。
  任务型调试投递到 runtime 队列，按 worker 的路径执行，run.end.outputs 是结束节点声明的输出。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from http import HTTPStatus
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.dsl import AGENT_HARNESS, SKILL_HARNESS, EndNode, Graph, graph_shape
from app.agent.enums import AgentKind
from app.agent.tables import AgentTable
from app.core.config import Settings
from app.runtime.deps import EXECUTE_RUN_TASK
from app.runtime.engine.events import RunEventName
from tests.helpers.acceptance import (
    LIVE_WAIT_SECONDS,
    AcceptanceStack,
    Corpus,
    RunTrace,
    build_acceptance_stack,
    delta_texts,
    echoing,
    has_ended,
    named,
    replying,
    run_path,
)
from tests.helpers.agent_app import CHAT_MODEL, agent_knowledge, graph_with_model
from tests.helpers.runtime_fakes import graph_of
from worker.celery_app import QUEUE_RUNTIME, TASK_ROUTES

pytestmark = pytest.mark.integration

# 两个库的内容用字基本不重叠（假模型的向量按字的一元、二元组哈希）；
# 问题和段落原文不同，关键词只落在各自库的第一段
MANUAL_DOC = (
    "访问密钥在控制台的凭据页生成",
    "升级之前备份数据库",
    "日志保留三十天后自动清理",
)
TRAVEL_DOC = (
    "出差住宿标准按城市分级执行",
    "报销需要提交发票原件",
    "机票须提前三天申请",
)
MANUAL_QUESTION = "访问密钥在哪里生成"
TRAVEL_QUESTION = "出差住宿标准怎么定"

# 按 4 个字一段流式返回，共 8 段
STREAMED_REPLY = "密钥在控制台的凭据页生成，生成以后只显示一次，请当场复制并妥善保存。"
HOLD_AFTER = 2
MIN_DELTAS = 3
SUMMARY_PREFIX = "摘要："

Binding = Callable[[str], Graph]


@pytest.fixture
async def stack(
    pg_session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[AcceptanceStack]:
    built = build_acceptance_stack(
        pg_session_factory, settings=test_settings, monkeypatch=monkeypatch
    )
    try:
        yield built
    finally:
        await built.app.aclose()


# ---------------------------------------------------------------- 两种绑定方式


def self_retrieving(kb_id: str) -> Graph:
    """简单模式的对话型：智能体节点自带检索。"""
    return graph_with_model(AgentKind.CHAT, knowledge=agent_knowledge([kb_id]))


def retrieval_node(kb_id: str) -> Graph:
    """知识检索节点检索，result 经 context 放进智能体节点的资料区。"""
    query = "{{#start.query#}}"
    agent = {
        "model": {"model_or_route": CHAT_MODEL},
        "query": query,
        "context": {"ref": ["kr", "result"]},
    }
    return graph_of(
        AgentKind.CHAT,
        [
            {"id": "start", "type": "start", "config": {"inputs": []}},
            {
                "id": "kr",
                "type": "knowledge_retrieval",
                "config": {"query": query, "kb_ids": [kb_id]},
            },
            {"id": "agent", "type": "agent", "config": agent},
            {"id": "answer", "type": "answer", "config": {"text": "{{#agent.text#}}"}},
        ],
        [("start", "kr"), ("kr", "agent"), ("agent", "answer")],
    )


# ---------------------------------------------------------------- 检索结果在产物里的位置


def citations_of(trace: RunTrace) -> list[dict[str, Any]]:
    """retrieval.done 里的全部引用。"""
    events = trace.events(RunEventName.RETRIEVAL_DONE)
    return [citation for event in events for citation in event["citations"]]


def retrievals_of(trace: RunTrace) -> list[dict[str, Any]]:
    """步骤详情里的检索记录：智能体节点自带检索、知识检索节点都记在 detail.retrieval。"""
    details = [step["detail"] or {} for step in trace.steps.values()]
    return [detail["retrieval"] for detail in details if "retrieval" in detail]


def found_items(trace: RunTrace) -> list[dict[str, Any]]:
    """节点输出里的资料：知识检索节点的 result、智能体节点的 citations。"""
    items: list[dict[str, Any]] = []
    for step in trace.steps.values():
        output = step["output"] if isinstance(step["output"], dict) else {}
        items.extend(output.get("result", []))
        items.extend(output.get("citations", []))
    return items


def markers_of(corpus: Corpus) -> tuple[str, ...]:
    """能认出这个库的东西：库、文档、段落的 id，文档名，每段正文。"""
    return (
        corpus.kb_id,
        corpus.document_id,
        corpus.document_name,
        *corpus.paragraph_ids,
        *corpus.contents,
    )


def assert_isolated(trace: RunTrace, *, own: Corpus, other: Corpus) -> None:
    """检索到的只有 own 的段落（一段没有也行），other 的 id、文档名、正文在哪里都不出现。"""
    assert trace.end["status"] == "succeeded"
    retrievals = retrievals_of(trace)
    assert retrievals, "绑了知识库，步骤详情里应当有检索记录"
    for retrieval in retrievals:
        assert retrieval["kb_ids"] == [own.kb_id]
        for route in retrieval["trace"]["routes"]:
            assert set(route["kb_ids"]) <= {own.kb_id}, route
    assert trace.events(RunEventName.RETRIEVAL_DONE), "绑了知识库，应当发 retrieval.done"
    for item in [*citations_of(trace), *found_items(trace)]:
        assert item["kb_id"] == own.kb_id, item
        assert item["paragraph_id"] in own.paragraph_ids, item
        assert item.get("content", own.contents[0]) in own.contents, item
    prompt = trace.prompt()
    assert [content for content in other.contents if content in prompt] == []
    leaked = [marker for marker in markers_of(other) if marker in trace.dump()]
    assert leaked == [], f"别的库出现在了运行产物里：{leaked}"


def assert_hit(trace: RunTrace, corpus: Corpus) -> None:
    """问的是这个库第一段的内容：retrieval.done、节点输出、模型收到的资料里都有这一段。"""
    target = corpus.paragraph_ids[0]
    assert target in {citation["paragraph_id"] for citation in citations_of(trace)}
    assert target in {item["paragraph_id"] for item in found_items(trace)}
    assert corpus.contents[0] in trace.prompt()


# ---------------------------------------------------------------- 第 1 条：知识库隔离


@pytest.mark.parametrize(
    ("binding", "harness"),
    [(self_retrieving, SKILL_HARNESS), (retrieval_node, AGENT_HARNESS)],
    ids=["agent-knowledge", "retrieval-node"],
)
async def test_agents_bound_to_different_kbs_cannot_retrieve_each_other(
    stack: AcceptanceStack, binding: Binding, harness: str
) -> None:
    builder = await stack.debugger()
    manual = await stack.knowledge_base(builder, MANUAL_DOC, name="产品手册")
    travel = await stack.knowledge_base(builder, TRAVEL_DOC, name="差旅制度")
    agent_a = await stack.agent(builder, binding(manual.kb_id), name="手册助手")
    agent_b = await stack.agent(builder, binding(travel.kb_id), name="差旅助手")
    client = await stack.login(builder)

    async def ask(agent: AgentTable, question: str) -> RunTrace:
        run_id = await stack.start(client, agent, {"query": question})
        return await stack.trace(client, run_id)

    # A 问乙独有的内容：检索不到乙；同一个问题交给 B 检索得到乙的那一段
    a_asks_travel = await ask(agent_a, TRAVEL_QUESTION)
    assert a_asks_travel.steps["agent"]["detail"]["harness"] == harness
    assert_isolated(a_asks_travel, own=manual, other=travel)
    b_asks_travel = await ask(agent_b, TRAVEL_QUESTION)
    assert_isolated(b_asks_travel, own=travel, other=manual)
    assert_hit(b_asks_travel, travel)

    # 反过来：B 问甲独有的内容
    b_asks_manual = await ask(agent_b, MANUAL_QUESTION)
    assert_isolated(b_asks_manual, own=travel, other=manual)
    a_asks_manual = await ask(agent_a, MANUAL_QUESTION)
    assert_isolated(a_asks_manual, own=manual, other=travel)
    assert_hit(a_asks_manual, manual)


# ---------------------------------------------------------------- 第 3 条：对话型边生成边推送


async def test_simple_chat_debug_run_streams_deltas_while_generating(
    stack: AcceptanceStack,
) -> None:
    builder = await stack.debugger()
    manual = await stack.knowledge_base(builder, MANUAL_DOC, name="产品手册")
    graph = self_retrieving(manual.kb_id)
    assert graph_shape(graph) == "simple"
    agent = await stack.agent(builder, graph, name="手册助手")
    stack.model.chat_handler = replying(STREAMED_REPLY)
    gate = stack.pace_stream(hold_after=HOLD_AFTER)
    client = await stack.login(builder)
    run_id = await stack.start(client, agent, {"query": MANUAL_QUESTION})

    async with stack.live(builder, run_id) as live:
        early = await live.until(
            lambda frames: len(delta_texts(frames)) >= HOLD_AFTER or has_ended(frames)
        )
        assert gate.stalled == []
        assert not has_ended(early), early[-1]
        await asyncio.wait_for(gate.holding.wait(), LIVE_WAIT_SECONDS)
        # 模型停在第 2 段之后：已经生成的两段客户端都收到了，运行还在进行
        assert stack.model.pieces == delta_texts(early)
        assert len(stack.model.pieces) == HOLD_AFTER
        running = await client.get(run_path(run_id))
        assert running.json()["status"] == "running"
        gate.release.set()
        frames = await live.closed()

    assert live.status == HTTPStatus.OK
    assert gate.stalled == []
    names = [frame.event for frame in frames]
    assert names[-1] == RunEventName.RUN_END.value, frames[-1]
    end = frames[-1].data
    assert end["status"] == "succeeded"
    deltas = delta_texts(frames)
    # 一段一条 delta，都在 run.end 之前，拼起来就是 answer
    assert len(deltas) >= MIN_DELTAS
    assert deltas == stack.model.pieces
    assert {data["node_id"] for data in named(frames, RunEventName.DELTA)} == {"answer"}
    assert "".join(deltas) == end["answer"] == STREAMED_REPLY
    # 检索先于生成：retrieval.done 在第一条 delta 之前，引用了甲的那一段
    assert names.index(RunEventName.RETRIEVAL_DONE.value) < names.index(RunEventName.DELTA.value)
    cited = {
        citation["paragraph_id"]
        for citation in named(frames, RunEventName.RETRIEVAL_DONE)[0]["citations"]
    }
    assert manual.paragraph_ids[0] in cited

    trace = await stack.trace(client, run_id)
    assert trace.frames == frames  # 从头重放的事件流和实时收到的一致
    assert trace.run["status"] == "succeeded"
    assert trace.run["answer"] == STREAMED_REPLY
    assert trace.steps["answer"]["detail"]["text"] == STREAMED_REPLY
    assert len(trace.streamed) == 1
    assert trace.requests == trace.streamed
    assert manual.contents[0] in trace.prompt()


# ---------------------------------------------------------------- 第 3 条：任务型的结果


async def test_task_debug_run_returns_end_outputs_in_run_end(stack: AcceptanceStack) -> None:
    builder = await stack.debugger()
    manual = await stack.knowledge_base(builder, MANUAL_DOC, name="产品手册")
    graph = graph_with_model(AgentKind.TASK, knowledge=agent_knowledge([manual.kb_id]))
    assert graph_shape(graph) == "simple"
    declared = {
        output.name
        for node in graph.nodes
        if isinstance(node, EndNode)
        for output in node.config.outputs
    }
    agent = await stack.agent(builder, graph, name="摘要任务")
    stack.model.chat_handler = echoing(SUMMARY_PREFIX)
    client = await stack.login(builder)
    run_id = await stack.start(client, agent, {"input": MANUAL_QUESTION})

    # api 进程只投递到 runtime 队列，不在自己的后台协程里跑
    queued = await client.get(run_path(run_id))
    assert queued.json()["status"] == "queued"
    assert stack.app.tasks.spawned == []
    sent = await stack.run_queued()
    assert [(item.name, item.args) for item in sent] == [(EXECUTE_RUN_TASK, (run_id,))]
    assert TASK_ROUTES[EXECUTE_RUN_TASK] == {"queue": QUEUE_RUNTIME}

    trace = await stack.trace(client, run_id)
    expected = {"text": SUMMARY_PREFIX + MANUAL_QUESTION}
    end = trace.end
    assert end["status"] == "succeeded"
    assert set(end["outputs"]) == declared == {"text"}
    assert end["outputs"] == expected
    assert end["answer"] is None
    assert trace.run["status"] == "succeeded"
    assert trace.run["outputs"] == expected
    assert trace.steps["end"]["output"] == expected
    assert trace.steps["agent"]["output"]["text"] == expected["text"]
    # 任务型没有回复节点：不推送 delta，模型走非流式调用
    assert trace.events(RunEventName.DELTA) == []
    assert trace.streamed == []
    assert len(trace.requests) == 1
    assert trace.requests[0].messages[-1].plain_text() == MANUAL_QUESTION
    # 检索照样是真的：引用了甲的那一段，资料进了提示词
    assert manual.paragraph_ids[0] in {citation["paragraph_id"] for citation in citations_of(trace)}
    assert manual.contents[0] in trace.prompt()
