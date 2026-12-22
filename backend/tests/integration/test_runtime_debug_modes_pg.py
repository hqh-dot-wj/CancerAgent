"""单节点试跑、从这里往下跑、变量池（docs/design/agent-v1.md 第 17 节）。

真引擎、假模型，PostgreSQL。

环境同验收测试（tests/helpers/acceptance.py）。图是 start → t（模板）→ llm → answer，
模型回「答：」加上它收到的最后一条消息，看回答就知道 llm 收到的提示词。

- 节点用到的变量（refs）；单节点试跑只跑这一个节点，node_inputs 不对时
  400 RUN_INPUT_INVALID 带 field；
- 从这里往下跑：沿用的节点不重跑、不写步骤行，选中的节点和下游按当前草稿重跑；能接着以它为基准；
  基准运行失败了也能沿用；基准不合要求时 400 BASE_RUN_INCOMPATIBLE；
- 调试会话的历史只取成功的完整运行；
- 成功、失败的运行都存下变量池，类型按这次运行的快照推导。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.dsl import SYS_VARIABLES, Graph
from app.agent.enums import AgentKind
from app.agent.router import AGENT_API_PREFIX
from app.agent.tables import AgentTable
from app.core.config import Settings
from app.iam.ports import UserRecord
from app.model_hub.domain import ChatRequest, ChatResponse, ModelGatewayError
from app.runtime.engine.events import RunEventName
from app.runtime.enums import RunStatus
from app.runtime.router import RUNTIME_API_PREFIX
from tests.helpers.acceptance import AcceptanceStack, RunTrace, build_acceptance_stack, echoing
from tests.helpers.agent_app import CHAT_MODEL
from tests.helpers.agent_seed import seed_run
from tests.helpers.runtime_fakes import graph_of

pytestmark = pytest.mark.integration

PREFIX = "答："
NOT_FOUND_DETAIL = "基准运行不存在，或不是你在这个智能体上的调试运行"


@pytest.fixture
async def stack(
    pg_session_factory: async_sessionmaker[AsyncSession],
    test_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[AcceptanceStack]:
    built = build_acceptance_stack(
        pg_session_factory, settings=test_settings, monkeypatch=monkeypatch
    )
    built.model.chat_handler = echoing(PREFIX)
    try:
        yield built
    finally:
        await built.app.aclose()


def chat_graph(prompt: str = "{{#t.output#}}") -> Graph:
    llm = {"model": {"model_or_route": CHAT_MODEL}, "prompt": prompt, "history_turns": 6}
    return graph_of(
        AgentKind.CHAT,
        [
            {"id": "start", "type": "start", "config": {"inputs": []}},
            {"id": "t", "type": "template", "config": {"template": "问：{{#start.query#}}"}},
            {"id": "llm", "type": "llm", "config": llm},
            {"id": "answer", "type": "answer", "config": {"text": "{{#llm.text#}}"}},
        ],
        [("start", "t"), ("t", "llm"), ("llm", "answer")],
    )


class Session:
    """一个人调试一个智能体：发起运行、等它跑完、改草稿。"""

    def __init__(self, stack: AcceptanceStack, client: httpx.AsyncClient, agent: AgentTable):
        self.stack = stack
        self.client = client
        self.agent = agent
        self.revision = agent.draft_revision

    async def post(self, **body: Any) -> httpx.Response:
        path = f"{RUNTIME_API_PREFIX}/agents/{self.agent.id}/debug-runs"
        return await self.client.post(path, json={"draft_revision": self.revision, **body})

    async def run(self, **body: Any) -> RunTrace:
        response = await self.post(**body)
        assert response.status_code == HTTPStatus.ACCEPTED, response.text
        return await self.stack.trace(self.client, response.json()["run_id"])

    async def rejected(self, **body: Any) -> dict[str, Any]:
        response = await self.post(**body)
        assert response.status_code == HTTPStatus.BAD_REQUEST, response.text
        return dict(response.json())

    async def save(self, graph: Graph) -> None:
        path = f"{AGENT_API_PREFIX}/{self.agent.id}/draft"
        etag = (await self.client.get(path)).headers["ETag"]
        body = {"graph": graph.model_dump(mode="json")}
        response = await self.client.put(path, json=body, headers={"If-Match": etag})
        assert response.status_code == HTTPStatus.OK, response.text
        self.revision = response.json()["revision"]

    async def variables(self, run_id: str) -> dict[str, Any]:
        response = await self.client.get(f"{RUNTIME_API_PREFIX}/runs/{run_id}/variables")
        assert response.status_code == HTTPStatus.OK, response.text
        return dict(response.json())

    async def refs(self, node_id: str) -> httpx.Response:
        path = f"{AGENT_API_PREFIX}/{self.agent.id}/draft/nodes/{node_id}/refs"
        return await self.client.get(path)


async def open_session(
    stack: AcceptanceStack, username: str = "builder"
) -> tuple[Session, UserRecord]:
    user = await stack.debugger(username)
    agent = await stack.agent(user, chat_graph(), name=f"{username} 的智能体")
    return Session(stack, await stack.login(user), agent), user


def values_of(group: list[dict[str, Any]]) -> dict[str, tuple[Any, Any]]:
    return {item["name"]: (item["type"], item["value"]) for item in group}


# ---------------------------------------------------------------- 单节点试跑


async def test_single_node_runs_only_that_node(stack: AcceptanceStack) -> None:
    session, _ = await open_session(stack)
    refs = await session.refs("llm")
    assert refs.status_code == HTTPStatus.OK
    assert refs.json() == {
        "revision": session.revision,
        "refs": [{"ref": "t.output", "type": "string", "source": "node"}],
    }
    missing = await session.refs("gone")
    assert (missing.status_code, missing.json()["code"]) == (404, "AGENT_NODE_NOT_FOUND")

    trace = await session.run(mode="single_node", node_id="llm", node_inputs={"t.output": "试试"})
    assert trace.run["status"] == "succeeded"
    assert (trace.run["mode"], trace.run["node_id"], trace.run["base_run_id"]) == (
        "single_node",
        "llm",
        None,
    )
    assert set(trace.steps) == {"llm"}
    assert trace.steps["llm"]["output"]["text"] == PREFIX + "试试"
    # 试的不是回复节点：没有回答
    assert trace.run["answer"] is None
    assert trace.end["answer"] is None
    variables = await session.variables(trace.run["id"])
    assert values_of(variables["nodes"]["t"]) == {"output": ("string", "试试")}
    assert values_of(variables["nodes"]["llm"])["text"] == ("string", PREFIX + "试试")
    assert "start" not in variables["nodes"]
    assert [item["name"] for item in variables["sys"]] == list(SYS_VARIABLES)


async def test_single_node_inputs_are_checked(stack: AcceptanceStack) -> None:
    session, _ = await open_session(stack)
    cases = (
        ({"t.output": 1}, "t.output"),
        ({"start.query": "不是 llm 用到的"}, "start.query"),
        ({"sys.user_id": "冒充"}, "sys.user_id"),
    )
    for node_inputs, field in cases:
        problem = await session.rejected(mode="single_node", node_id="llm", node_inputs=node_inputs)
        assert (problem["code"], problem["field"]) == ("RUN_INPUT_INVALID", field)
    # 单节点试跑没有整张图的结果，不能当从这里往下跑的基准
    trace = await session.run(mode="single_node", node_id="llm", node_inputs={"t.output": "x"})
    problem = await session.rejected(mode="from_node", node_id="llm", base_run_id=trace.run["id"])
    assert problem["code"] == "BASE_RUN_INCOMPATIBLE"
    assert "单节点" in problem["detail"]


# ---------------------------------------------------------------- 从这里往下跑


async def test_from_node_reuses_upstream_and_reruns_downstream(stack: AcceptanceStack) -> None:
    session, _ = await open_session(stack)
    base = await session.run(inputs={"query": "报销"})
    assert base.run["answer"] == PREFIX + "问：报销"
    base_id, session_id = base.run["id"], base.run["debug_session_id"]

    # 改了 llm 的提示词：llm 和它的下游重跑，start、t 沿用
    await session.save(chat_graph(prompt="再{{#t.output#}}"))
    rerun = await session.run(mode="from_node", node_id="llm", base_run_id=base_id)
    assert rerun.run["status"] == "succeeded"
    assert (rerun.run["mode"], rerun.run["node_id"], rerun.run["base_run_id"]) == (
        "from_node",
        "llm",
        base_id,
    )
    assert rerun.run["debug_session_id"] == session_id
    assert rerun.run["inputs"] == base.run["inputs"]
    assert set(rerun.steps) == {"llm", "answer"}
    assert rerun.run["answer"] == PREFIX + "再问：报销"
    # 重跑的是基准那一轮：历史里没有基准运行自己
    assert PREFIX + "问：报销" not in rerun.prompt()
    variables = await session.variables(rerun.run["id"])
    assert values_of(variables["nodes"]["t"]) == {"output": ("string", "问：报销")}
    assert values_of(variables["nodes"]["start"])["query"] == ("string", "报销")

    # 以从这里往下跑的运行为基准接着跑：start、t 来自最早的基准，llm 来自上一次
    chained = await session.run(mode="from_node", node_id="answer", base_run_id=rerun.run["id"])
    assert set(chained.steps) == {"answer"}
    assert chained.run["answer"] == PREFIX + "再问：报销"
    assert chained.requests == []

    # 调试会话的历史只取成功的完整运行：只有第一轮，没有后面两次重跑
    after = await session.run(inputs={"query": "第二问"}, debug_session_id=session_id)
    assert after.run["debug_session_id"] == session_id
    history = after.prompt()
    assert PREFIX + "问：报销" in history
    assert PREFIX + "再问：报销" not in history


async def test_failed_runs_keep_their_pool_and_can_be_a_base(stack: AcceptanceStack) -> None:
    session, _ = await open_session(stack)

    def refuse(_request: ChatRequest) -> ChatResponse:
        raise ModelGatewayError(status_code=400, code="MODEL_BAD_REQUEST", title="参数被拒")

    stack.model.chat_handler = refuse
    failed = await session.run(inputs={"query": "报销"})
    assert failed.run["status"] == "failed"
    variables = await session.variables(failed.run["id"])
    assert values_of(variables["nodes"]["t"]) == {"output": ("string", "问：报销")}
    assert "llm" not in variables["nodes"]
    assert values_of(variables["sys"])["run_id"] == ("string", failed.run["id"])

    stack.model.chat_handler = echoing(PREFIX)
    rerun = await session.run(mode="from_node", node_id="llm", base_run_id=failed.run["id"])
    assert rerun.run["status"] == "succeeded"
    assert set(rerun.steps) == {"llm", "answer"}
    assert rerun.run["answer"] == PREFIX + "问：报销"


async def test_incompatible_base_runs_are_rejected(stack: AcceptanceStack) -> None:
    session, user = await open_session(stack)
    stranger_session, stranger = await open_session(stack, "stranger")
    async with stack.factory() as db:
        running = await seed_run(db, session.agent, created_by=user.id, status=RunStatus.RUNNING)
        interrupted = await seed_run(
            db, session.agent, created_by=user.id, status=RunStatus.INTERRUPTED
        )
        no_pool = await seed_run(db, session.agent, created_by=user.id, status=RunStatus.SUCCEEDED)
        snapshot = dict(no_pool.state)
        # M2.1 结束的运行只存了变量池，没有各节点选中的出口
        old_style = await seed_run(
            db,
            session.agent,
            created_by=user.id,
            status=RunStatus.SUCCEEDED,
            state={**snapshot, "pool": {"start": {"query": "旧"}}},
        )
        foreign = await seed_run(
            db, stranger_session.agent, created_by=stranger.id, status=RunStatus.SUCCEEDED
        )
        await db.commit()
    cases = (
        (None, "缺少 base_run_id"),
        ("not-a-uuid", NOT_FOUND_DETAIL),
        (str(foreign.id), NOT_FOUND_DETAIL),
        (str(running.id), "还没有结束"),
        (str(interrupted.id), "被中断"),
        (str(no_pool.id), "没有存下变量池"),
        (str(old_style.id), "先完整运行一次"),
    )
    for base_run_id, hint in cases:
        problem = await session.rejected(mode="from_node", node_id="llm", base_run_id=base_run_id)
        assert problem["code"] == "BASE_RUN_INCOMPATIBLE", base_run_id
        assert hint in problem["detail"], (base_run_id, problem["detail"])

    base = await session.run(inputs={"query": "报销"})
    # 沿用的节点换了类型：t 改成大模型节点，llm 改引用 t.text
    changed = chat_graph(prompt="{{#t.text#}}").model_dump(mode="json")
    for node in changed["nodes"]:
        if node["id"] == "t":
            node.update(
                type="llm",
                config={"model": {"model_or_route": CHAT_MODEL}, "prompt": "{{#start.query#}}"},
            )
    await session.save(Graph.model_validate(changed))
    problem = await session.rejected(mode="from_node", node_id="llm", base_run_id=base.run["id"])
    assert problem["code"] == "BASE_RUN_INCOMPATIBLE"
    assert "节点 t" in problem["detail"]
    # 沿用的节点输出改了：开始节点多了一个输入
    declared = chat_graph().model_dump(mode="json")
    declared["nodes"][0]["config"]["inputs"] = [
        {"name": "topic", "type": "string", "label": "主题"}
    ]
    await session.save(Graph.model_validate(declared))
    problem = await session.rejected(mode="from_node", node_id="llm", base_run_id=base.run["id"])
    assert "节点 start 的输出" in problem["detail"]


# ---------------------------------------------------------------- 容器（M2.4）


def loop_graph() -> Graph:
    """循环两轮，每轮把 query 接在上一轮的结果后面。"""
    loop = {
        "id": "loop",
        "type": "loop",
        "config": {
            "max_iterations": 2,
            "variables": [{"name": "last", "type": "string", "initial": {"value": ""}}],
            "updates": [{"variable": "last", "value": {"ref": ["inner", "output"]}}],
        },
    }
    inner = {
        "id": "inner",
        "type": "template",
        "parent_id": "loop",
        "config": {"template": "{{#loop.last#}}{{#start.query#}}"},
    }
    return graph_of(
        AgentKind.CHAT,
        [
            {"id": "start", "type": "start", "config": {"inputs": []}},
            loop,
            inner,
            {"id": "answer", "type": "answer", "config": {"text": "{{#loop.last#}}"}},
        ],
        [("start", "loop"), ("loop", "body", "inner"), ("loop", "out", "answer")],
    )


async def test_a_container_is_tried_with_its_body(stack: AcceptanceStack) -> None:
    session, _ = await open_session(stack)
    await session.save(loop_graph())
    full = await session.run(inputs={"query": "问"})
    assert full.run["status"] == "succeeded", full.run
    assert full.run["answer"] == "问问"

    refs = await session.refs("loop")
    assert [item["ref"] for item in refs.json()["refs"]] == ["start.query"]
    trace = await session.run(mode="single_node", node_id="loop", node_inputs={"start.query": "试"})
    assert trace.run["status"] == "succeeded", trace.run
    assert set(trace.steps) == {"loop", "inner"}
    assert trace.steps["loop"]["output"] == {"last": "试试", "iterations": 2}
    starts = [data for data in trace.events(RunEventName.NODE_START) if data["node_id"] == "inner"]
    assert [data["iteration_index"] for data in starts] == [0, 1]

    # 容器内的节点不能单独试，也不能从它往下跑：按草稿里没有它处理
    problem = await session.rejected(mode="single_node", node_id="inner", node_inputs={})
    assert (problem["code"], problem["detail"]) == ("DEBUG_NODE_INVALID", "草稿里没有节点 inner")
    problem = await session.rejected(mode="from_node", node_id="inner", base_run_id=full.run["id"])
    assert (problem["code"], problem["detail"]) == ("DEBUG_NODE_INVALID", "草稿里没有节点 inner")
