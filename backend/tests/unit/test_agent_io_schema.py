"""智能体的输入输出推导（docs/design/agent-v1.md 第 28.1、28.4 节）。

任务型：开始节点的 inputs（名字为空的不算），结束节点的输出按引用推导类型；
对话型：一个必填的 query（string），一个 text（string）。名称、说明取智能体现在的。
推不出类型的输出不进 io-schema，也不参与 SUBFLOW_OUTPUTS_CHANGED 的比对。
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from app.agent.dsl import Graph, VarType, default_graph
from app.agent.enums import AgentKind
from app.agent.io_schema import typed_outputs, version_io
from app.agent.repo import AgentHead
from tests.helpers.agent_seed import make_snapshot

pytestmark = pytest.mark.unit

HEAD = AgentHead(
    id=uuid.uuid4(),
    name="写周报",
    description="按本周记录写周报",
    kind="task",
    owner_id="u_owner",
    current_version_id=None,
)
VERSION_ID = str(uuid.uuid4())


def task(outputs: list[dict[str, Any]]) -> Graph:
    inputs = [
        {"name": "topic", "type": "string", "required": True},
        {"name": "", "type": "number"},
        {"name": "count", "type": "number", "default": {"value": 3}},
    ]
    nodes = [
        {"id": "start", "type": "start", "config": {"inputs": inputs}},
        {"id": "end", "type": "end", "config": {"outputs": outputs}},
    ]
    edges = [{"source": "start", "source_handle": "out", "target": "end"}]
    return Graph.model_validate({"dsl_version": 1, "kind": "task", "nodes": nodes, "edges": edges})


def test_task_io_follows_start_and_end() -> None:
    outputs = [
        {"name": "count", "value": {"ref": ["start", "count"]}},
        {"name": "title", "value": {"ref": ["start", "topic"]}},
        {"name": "lost", "value": {"ref": ["gone", "text"]}},
    ]
    io = version_io(HEAD, VERSION_ID, make_snapshot(task(outputs), published_by="u_owner"))
    assert (io.agent_id, io.version_id, io.name, io.description, io.kind) == (
        str(HEAD.id),
        VERSION_ID,
        "写周报",
        "按本周记录写周报",
        AgentKind.TASK,
    )
    assert [(item.name, item.type, item.required) for item in io.inputs] == [
        ("topic", VarType.STRING, True),
        ("count", VarType.NUMBER, False),
    ]
    assert typed_outputs(io) == [("count", VarType.NUMBER), ("title", VarType.STRING)]
    assert [item.name for item in io.outputs] == ["count", "title", "lost"]


def test_chat_io_is_a_query_and_a_text() -> None:
    snapshot = make_snapshot(default_graph(AgentKind.CHAT), published_by="u_owner")
    io = version_io(HEAD, VERSION_ID, snapshot)
    assert io.kind == AgentKind.CHAT
    assert [(item.name, item.type, item.required) for item in io.inputs] == [
        ("query", VarType.STRING, True)
    ]
    assert typed_outputs(io) == [("text", VarType.STRING)]
