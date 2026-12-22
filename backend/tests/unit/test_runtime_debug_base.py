"""从这里往下跑的基准运行能不能沿用（docs/design/agent-v1.md 第 17 节），不连库。

读库、权限、状态的几种拒绝在 tests/integration/test_runtime_debug_modes_pg.py。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from app.agent.dsl import Graph
from app.agent.dsl.scope import nodes_by_id
from app.agent.enums import AgentKind
from app.core.errors import AppError
from app.runtime.debug_base import (
    _history_before,
    _kept_pool,
    _rest_nodes,
    _rest_problem,
    _stored,
)
from app.runtime.engine.progress import GraphProgress, Resume, ResumePoint
from app.runtime.enums import DebugMode, RunStatus
from app.runtime.tables import RunTable
from tests.helpers.agent_seed import make_snapshot
from tests.helpers.runtime_fakes import graph_of

pytestmark = pytest.mark.unit

CREATED = datetime(2026, 12, 22, 10, 0, tzinfo=UTC)


def _check(case_id: str = "yes") -> dict[str, Any]:
    item = {"left": {"ref": ["start", "query"]}, "op": "not_empty"}
    return {
        "id": "check",
        "type": "if_else",
        "config": {"cases": [{"id": case_id, "condition": {"items": [item]}}]},
    }


def _graph(*, case_id: str = "yes", template: str = "A") -> Graph:
    return graph_of(
        AgentKind.CHAT,
        [
            {"id": "start", "type": "start"},
            _check(case_id),
            {"id": "a", "type": "template", "config": {"template": template}},
            {"id": "b", "type": "template", "config": {"template": "B"}},
            {"id": "ans", "type": "answer", "config": {"text": "{{#a.output#}}"}},
        ],
        [("start", "check"), ("check", case_id, "a"), ("check", "else", "b"), ("a", "ans")],
    )


def _progress() -> GraphProgress:
    done = {"start": ("out",), "check": ("yes",), "a": ("out",), "ans": ()}
    return GraphProgress(done, frozenset({"b"}))


def _problems(draft: Graph, base: Graph, node_id: str) -> dict[str, str | None]:
    base_nodes = nodes_by_id(base)
    return {
        node.id: _rest_problem(node, base_nodes.get(node.id), _progress(), AgentKind.CHAT)
        for node in _rest_nodes(draft, node_id)
    }


def test_rest_is_everything_not_downstream_of_the_chosen_node() -> None:
    assert [node.id for node in _rest_nodes(_graph(), "a")] == ["start", "check", "b"]
    assert [node.id for node in _rest_nodes(_graph(), "start")] == []


def test_rest_nodes_that_still_match_can_be_reused() -> None:
    """配置改了但类型、输出没变的照样沿用；跳过的不用记出口。"""
    problems = _problems(_graph(template="改过"), _graph(), "ans")
    assert problems == {"start": None, "check": None, "a": None, "b": None}


def test_rest_nodes_that_changed_cannot_be_reused() -> None:
    base = _graph()
    added = graph_of(
        AgentKind.CHAT,
        [*_graph().model_dump(mode="json")["nodes"], {"id": "new", "type": "template"}],
        [("start", "check"), ("check", "yes", "a"), ("check", "else", "b"), ("a", "ans")],
    )
    assert "新加或换了类型" in str(_problems(added, base, "ans")["new"])
    retyped = _graph().model_dump(mode="json")
    retyped["nodes"][3] = {"id": "b", "type": "answer", "config": {"text": "B"}}
    assert "新加或换了类型" in str(_problems(Graph.model_validate(retyped), base, "ans")["b"])
    # 走过的出口在草稿里没有了
    renamed = _problems(_graph(case_id="other"), base, "ans")
    assert "出口 yes 已经不在了" in str(renamed["check"])


def test_rest_nodes_without_a_result_cannot_be_reused() -> None:
    progress = GraphProgress({"start": ("out",)}, frozenset())
    check = nodes_by_id(_graph())["check"]
    problem = _rest_problem(check, check, progress, AgentKind.CHAT)
    assert problem == "节点 check 在基准运行里没有结果"


def test_outputs_changed_cannot_be_reused() -> None:
    base = _graph().model_dump(mode="json")
    declared = _graph().model_dump(mode="json")
    declared["nodes"][0]["config"] = {"inputs": [{"name": "topic", "type": "string"}]}
    problems = _problems(Graph.model_validate(declared), Graph.model_validate(base), "a")
    assert problems["start"] == "节点 start 的输出在基准运行之后改过"


# ---------------------------------------------------------------- 存下的状态


def _base(**overrides: Any) -> RunTable:
    snapshot = make_snapshot(_graph(), published_by="usr_a").model_dump(mode="json")
    values: dict[str, Any] = {
        "id": uuid.uuid4(),
        "agent_id": uuid.uuid4(),
        "kind": AgentKind.CHAT.value,
        "debug": True,
        "debug_session_id": uuid.uuid4(),
        "debug_mode": DebugMode.FULL.value,
        "created_by": "usr_a",
        "status": RunStatus.SUCCEEDED.value,
        "inputs": {"query": "你好", "files": []},
        "state": {"snapshot": snapshot, "pool": {}, "graph": _progress().to_state()},
        "created_at": CREATED,
    }
    values.update(overrides)
    return RunTable(**values)


def _refused(row: RunTable) -> str:
    with pytest.raises(AppError) as caught:
        _stored(row)
    assert caught.value.code == "BASE_RUN_INCOMPATIBLE"
    return str(caught.value.detail)


def test_stored_state_must_be_complete() -> None:
    assert _stored(_base()).progress == _progress()
    state = _base().state
    assert "单节点" in _refused(_base(debug_mode=DebugMode.SINGLE_NODE.value))
    assert "变量池" in _refused(_base(state={**state, "pool": None}))
    assert "先完整运行一次" in _refused(_base(state={**state, "graph": None}))
    assert "快照" in _refused(_base(state={**state, "snapshot": {"kind": "chat"}}))


def test_kept_pool_drops_sys_and_the_rerun_nodes() -> None:
    pool = {"sys": {"user_id": "u"}, "conv": {"x": 1}, "start": {"query": "q"}, "a": {"output": 1}}
    assert _kept_pool(pool, frozenset({"start", "gone"})) == {
        "conv": {"x": 1},
        "start": {"query": "q"},
    }


def test_history_stops_before_the_first_base_turn() -> None:
    assert _history_before(_base()) == CREATED
    earlier = CREATED - timedelta(minutes=5)
    point = ResumePoint(pool={}, resume=Resume(_progress(), ("a",)), history_before=earlier)
    state = {**_base().state, "resume": point.to_state()}
    chained = _base(debug_mode=DebugMode.FROM_NODE.value, state=state)
    assert _history_before(chained) == earlier
