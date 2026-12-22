"""调用链的环和深度（docs/design/agent-v1.md 第 3.4、13.3、28.4 节）。

自己是深度 0，每经过一个调用点加 1，超过 2 报 CALL_DEPTH_EXCEEDED；路径上再次出现同一个
智能体报 CALL_CYCLE，两个都有时报环。沿各版本快照的 subflows 展开，每层一次批量查询：
第二层取快照（versions），第三层只取版本属于谁（version_agents）。
"""

from __future__ import annotations

import pytest

from app.agent.dsl import default_graph
from app.agent.enums import AgentKind
from app.agent.validation.call_chain import ChainStart, chain_codes
from app.agent.validation.report import IssueCode
from tests.helpers.agent_lookup_fakes import FakeAgentLookup

pytestmark = pytest.mark.unit

GRAPH = default_graph(AgentKind.TASK)
CYCLE = IssueCode.CALL_CYCLE
DEPTH = IssueCode.CALL_DEPTH_EXCEEDED


@pytest.fixture
def lookup() -> FakeAgentLookup:
    return FakeAgentLookup()


def agent(lookup: FakeAgentLookup, *calls: str) -> tuple[str, str]:
    """发布一个智能体，快照里调 calls 这些版本；返回（智能体 id，版本 id）。"""
    agent_id = lookup.add_agent()
    subflows = {f"node_{index}": version for index, version in enumerate(calls)}
    return agent_id, lookup.publish(agent_id, GRAPH, subflows=subflows)


def start(lookup: FakeAgentLookup, site: str, version_id: str) -> ChainStart:
    target = lookup.target(version_id)
    return ChainStart(site, target.io.agent_id, target.snapshot)


async def codes(
    lookup: FakeAgentLookup, *starts: ChainStart, root: str | None
) -> dict[str, IssueCode]:
    lookup.calls.clear()
    return await chain_codes(list(starts), root=root, lookup=lookup)


async def test_two_levels_are_allowed(lookup: FakeAgentLookup) -> None:
    root, _ = agent(lookup)
    _, leaf = agent(lookup)
    _, middle = agent(lookup, leaf)
    assert await codes(lookup, start(lookup, "sub", middle), root=root) == {}
    # 第二层的快照里没有调用，不用再查第三层
    assert lookup.methods() == ["versions"]


async def test_a_target_without_calls_needs_no_query(lookup: FakeAgentLookup) -> None:
    root, _ = agent(lookup)
    _, leaf = agent(lookup)
    assert await codes(lookup, start(lookup, "sub", leaf), root=root) == {}
    assert lookup.calls == []


async def test_a_third_level_is_too_deep(lookup: FakeAgentLookup) -> None:
    root, _ = agent(lookup)
    _, deepest = agent(lookup)
    _, third = agent(lookup, deepest)
    _, second = agent(lookup, third)
    assert await codes(lookup, start(lookup, "sub", second), root=root) == {"sub": DEPTH}
    assert lookup.methods() == ["versions", "version_agents"]


async def test_calling_back_is_a_cycle(lookup: FakeAgentLookup) -> None:
    root, root_version = agent(lookup)
    _, back = agent(lookup, root_version)
    assert await codes(lookup, start(lookup, "sub", back), root=root) == {"sub": CYCLE}


async def test_a_cycle_beyond_the_depth_limit_is_still_a_cycle(lookup: FakeAgentLookup) -> None:
    root, root_version = agent(lookup)
    _, third = agent(lookup, root_version)
    _, second = agent(lookup, third)
    assert await codes(lookup, start(lookup, "sub", second), root=root) == {"sub": CYCLE}


async def test_cycles_below_the_target(lookup: FakeAgentLookup) -> None:
    """目标以下自己成环：B 调 C、C 再调 B；不知道根是谁时也查得出来。"""
    first = lookup.add_agent()
    first_version = lookup.publish(first, GRAPH)
    _, second = agent(lookup, first_version)
    # 再发一个 B 的版本：调 C，C 调的是 B 的旧版本
    loop = lookup.publish(first, GRAPH, subflows={"node_0": second})
    for root in (None, lookup.add_agent()):
        assert await codes(lookup, start(lookup, "sub", loop), root=root) == {"sub": CYCLE}


async def test_one_batch_per_level(lookup: FakeAgentLookup) -> None:
    root, _ = agent(lookup)
    _, deepest = agent(lookup)
    _, third = agent(lookup, deepest)
    _, second = agent(lookup, third, third)
    _, other_leaf = agent(lookup)
    _, other = agent(lookup, other_leaf)
    starts = [start(lookup, "deep", second), start(lookup, "shallow", other)]
    assert await codes(lookup, *starts, root=root) == {"deep": DEPTH}
    assert lookup.calls == [("versions", (third, other_leaf)), ("version_agents", (deepest,))]


async def test_deleted_agents_are_not_expanded(lookup: FakeAgentLookup) -> None:
    """已删除的智能体的版本不往下展开：调它的版本运行时复查就会失败。"""
    root, _ = agent(lookup)
    _, deepest = agent(lookup)
    gone, third = agent(lookup, deepest)
    _, second = agent(lookup, third)
    lookup.delete(gone)
    assert await codes(lookup, start(lookup, "sub", second), root=root) == {}
