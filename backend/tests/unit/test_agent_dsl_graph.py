"""整张图、默认草稿、简单形状、graph_hash、版本升级与 JSON Schema。

docs/design/agent-v1.md 第 2.1、2.9、11.1、12.3、20 节。
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
from pydantic import ValidationError

from app.agent.dsl import (
    DSL_VERSION,
    LIMIT_MAX_FACTOR,
    MAX_CONVERSATION_VARIABLES,
    MAX_NODES,
    NODE_SPECS,
    AgentNode,
    AnswerNode,
    ConversationVariable,
    Edge,
    EndNode,
    FieldDecl,
    Graph,
    LimitBounds,
    NodePosition,
    NodeType,
    Ref,
    Snapshot,
    StartNode,
    TemplateNode,
    UnsupportedDslVersionError,
    VarType,
    canonical_graph_bytes,
    default_graph,
    graph_hash,
    graph_shape,
    limit_bounds,
    migrate_graph,
)
from app.agent.enums import AgentKind

pytestmark = pytest.mark.unit

HEX64 = re.compile(r"[0-9a-f]{64}")


def chat() -> Graph:
    return default_graph(AgentKind.CHAT)


def task() -> Graph:
    return default_graph(AgentKind.TASK)


def nodes_by_id(graph: Graph) -> dict[str, Any]:
    return {node.id: node for node in graph.nodes}


# ---------------------------------------------------------------- 默认草稿


def test_default_chat_graph() -> None:
    graph = chat()
    assert (graph.dsl_version, graph.kind) == (DSL_VERSION, AgentKind.CHAT)
    nodes = nodes_by_id(graph)
    assert [node.id for node in graph.nodes] == ["start", "agent", "answer"]
    assert isinstance(nodes["start"], StartNode)
    assert nodes["start"].config.inputs == []
    agent = nodes["agent"]
    assert isinstance(agent, AgentNode)
    assert agent.config.query == "{{#start.query#}}"
    assert agent.config.history_turns == 6
    assert agent.config.model.model_or_route is None
    assert isinstance(nodes["answer"], AnswerNode)
    assert nodes["answer"].config.text == "{{#agent.text#}}"
    assert [(e.source, e.source_handle, e.target) for e in graph.edges] == [
        ("start", "out", "agent"),
        ("agent", "out", "answer"),
    ]
    assert (graph.conversation_variables, graph.layout) == ([], {})


def test_default_task_graph() -> None:
    graph = task()
    nodes = nodes_by_id(graph)
    assert [node.id for node in graph.nodes] == ["start", "agent", "end"]
    assert nodes["start"].config.inputs == [
        FieldDecl(name="input", type=VarType.STRING, required=True)
    ]
    assert nodes["agent"].config.query == "{{#start.input#}}"
    assert nodes["agent"].config.history_turns == 0
    end = nodes["end"]
    assert isinstance(end, EndNode)
    assert [(item.name, item.value) for item in end.config.outputs] == [
        ("text", Ref(ref=("agent", "text")))
    ]


@pytest.mark.parametrize("kind", list(AgentKind))
def test_default_graph_round_trips_and_is_simple(kind: AgentKind) -> None:
    graph = default_graph(kind)
    assert Graph.model_validate(graph.model_dump(mode="json")) == graph
    assert Graph.model_validate_json(graph.model_dump_json()) == graph
    assert graph_shape(graph) == "simple"


def test_default_graphs_do_not_share_mutable_parts() -> None:
    first, second = task(), task()
    nodes_by_id(first)["end"].config.outputs[0].name = "changed"
    assert nodes_by_id(second)["end"].config.outputs[0].name == "text"
    assert graph_shape(task()) == "simple"


# ---------------------------------------------------------------- 简单形状


def test_simple_shape_allows_start_inputs_and_agent_config() -> None:
    graph = chat()
    nodes = nodes_by_id(graph)
    nodes["start"].config.inputs.append(FieldDecl(name="city"))
    nodes["agent"].config.system_prompt = "你是客服"
    nodes["agent"].config.history_turns = 0
    graph.layout["agent"] = NodePosition(x=280, y=0)
    graph.edges.reverse()
    assert graph_shape(graph) == "simple"


def _with_extra_node(graph: Graph) -> Graph:
    extra = TemplateNode(id="tpl", type=NodeType.TEMPLATE)
    return graph.model_copy(update={"nodes": [*graph.nodes, extra]})


def _with_conversation_variable(graph: Graph) -> Graph:
    variables = [ConversationVariable(name="level")]
    return graph.model_copy(update={"conversation_variables": variables})


def _with_answer_text(graph: Graph) -> Graph:
    nodes_by_id(graph)["answer"].config.text = "{{#agent.text#}}\n"
    return graph


def _with_extra_edge(graph: Graph) -> Graph:
    return graph.model_copy(update={"edges": [*graph.edges, Edge(source="start", target="answer")]})


def _with_duplicate_edge(graph: Graph) -> Graph:
    return graph.model_copy(update={"edges": [*graph.edges, graph.edges[0]]})


def _with_error_handle(graph: Graph) -> Graph:
    edges = [graph.edges[0], Edge(source="agent", source_handle="error", target="answer")]
    return graph.model_copy(update={"edges": edges})


def _with_renamed_agent(graph: Graph) -> Graph:
    nodes = nodes_by_id(graph)
    agent = nodes["agent"].model_copy(update={"id": "agent_1"})
    answer = AnswerNode(id="answer", type=NodeType.ANSWER)
    answer.config.text = "{{#agent_1.text#}}"
    edges = [Edge(source="start", target="agent_1"), Edge(source="agent_1", target="answer")]
    return graph.model_copy(update={"nodes": [nodes["start"], agent, answer], "edges": edges})


@pytest.mark.parametrize(
    "change",
    [
        _with_extra_node,
        _with_conversation_variable,
        _with_answer_text,
        _with_extra_edge,
        _with_duplicate_edge,
        _with_error_handle,
        _with_renamed_agent,
    ],
)
def test_chat_graph_becomes_custom(change: Any) -> None:
    assert graph_shape(change(chat())) == "custom"


def test_task_graph_becomes_custom_when_end_outputs_change() -> None:
    graph = task()
    nodes_by_id(graph)["end"].config.outputs[0].value = Ref(ref=("start", "input"))
    assert graph_shape(graph) == "custom"
    graph = task()
    nodes_by_id(graph)["end"].config.outputs.append(nodes_by_id(graph)["end"].config.outputs[0])
    assert graph_shape(graph) == "custom"


def test_tail_must_match_kind() -> None:
    graph = chat().model_copy(update={"kind": AgentKind.TASK})
    assert graph_shape(graph) == "custom"
    graph = task().model_copy(update={"kind": AgentKind.CHAT})
    assert graph_shape(graph) == "custom"


# ---------------------------------------------------------------- graph_hash


def test_graph_hash_format() -> None:
    assert HEX64.fullmatch(graph_hash(chat()))
    assert graph_hash(chat()) != graph_hash(task())


def test_graph_hash_ignores_layout_and_order() -> None:
    graph = chat()
    reordered = graph.model_copy(
        update={
            "nodes": list(reversed(graph.nodes)),
            "edges": list(reversed(graph.edges)),
            "layout": {"start": NodePosition(x=0, y=0), "agent": NodePosition(x=280, y=0)},
        }
    )
    assert graph_hash(reordered) == graph_hash(graph)
    assert b"layout" not in canonical_graph_bytes(reordered)


def test_graph_hash_treats_explicit_defaults_as_omitted() -> None:
    graph = chat()
    raw = graph.model_dump(mode="json")  # 每个字段都写出来，包括默认值
    minimal = {
        "dsl_version": 1,
        "kind": "chat",
        "nodes": [
            {"id": "answer", "type": "answer", "config": {"text": "{{#agent.text#}}"}},
            {
                "id": "agent",
                "type": "agent",
                # 新建的草稿明写 agent-loop/2：它不是默认值
                "config": {
                    "harness": "agent-loop/2",
                    "query": "{{#start.query#}}",
                    "history_turns": 6,
                },
            },
            {"id": "start", "type": "start"},
        ],
        "edges": [{"source": "start", "target": "agent"}, {"source": "agent", "target": "answer"}],
    }
    assert graph_hash(Graph.model_validate(raw)) == graph_hash(Graph.model_validate(minimal))


def _with_variables(*variables: ConversationVariable) -> Graph:
    return chat().model_copy(update={"conversation_variables": list(variables)})


def test_graph_hash_ignores_the_order_of_conversation_variables() -> None:
    """会话变量的先后只影响显示：前端的版本对比按名字对齐，哈希也不计先后。"""
    topic = ConversationVariable(name="topic", type=VarType.STRING)
    count = ConversationVariable(name="count", type=VarType.NUMBER, default={"value": 0})
    assert graph_hash(_with_variables(topic, count)) == graph_hash(_with_variables(count, topic))
    decoded = json.loads(canonical_graph_bytes(_with_variables(topic, count)))
    assert [item["name"] for item in decoded["conversation_variables"]] == ["count", "topic"]
    # 草稿里还没起名的变量也一样
    blank_a = ConversationVariable(type=VarType.STRING)
    blank_b = ConversationVariable(type=VarType.NUMBER)
    swapped = (_with_variables(blank_a, blank_b), _with_variables(blank_b, blank_a))
    assert graph_hash(swapped[0]) == graph_hash(swapped[1])


def test_graph_hash_changes_with_a_conversation_variable() -> None:
    base = _with_variables(
        ConversationVariable(name="topic", type=VarType.STRING),
        ConversationVariable(name="count", type=VarType.NUMBER, default={"value": 0}),
    )
    retyped = _with_variables(
        ConversationVariable(name="topic", type=VarType.OBJECT),
        ConversationVariable(name="count", type=VarType.NUMBER, default={"value": 0}),
    )
    redefaulted = _with_variables(
        ConversationVariable(name="topic", type=VarType.STRING),
        ConversationVariable(name="count", type=VarType.NUMBER, default={"value": 1}),
    )
    hashes = {graph_hash(graph) for graph in (base, retyped, redefaulted)}
    assert len(hashes) == len((base, retyped, redefaulted))


def test_graph_hash_changes_with_content() -> None:
    graph = chat()
    nodes_by_id(graph)["agent"].config.system_prompt = "你是客服"
    assert graph_hash(graph) != graph_hash(chat())
    renamed = chat()
    nodes_by_id(renamed)["agent"].title = "售前助手"
    assert graph_hash(renamed) != graph_hash(chat())


def test_canonical_bytes_are_compact_sorted_and_keep_non_ascii() -> None:
    graph = chat()
    nodes_by_id(graph)["agent"].title = "售前助手"
    data = canonical_graph_bytes(graph)
    assert "售前助手".encode() in data
    assert b": " not in data
    assert b", " not in data
    decoded = json.loads(data)
    assert list(decoded) == sorted(decoded)
    assert [node["id"] for node in decoded["nodes"]] == ["agent", "answer", "start"]
    assert [edge["source"] for edge in decoded["edges"]] == ["agent", "start"]


# ---------------------------------------------------------------- 版本与数量上限


def test_migrate_v1_is_identity_copy() -> None:
    raw = chat().model_dump(mode="json")
    migrated = migrate_graph(raw)
    assert migrated == raw
    assert migrated is not raw
    assert Graph.model_validate(migrated) == chat()


@pytest.mark.parametrize("version", ["1", 1.0, True, None, 0, -1, DSL_VERSION + 1])
def test_migrate_rejects_unknown_versions(version: Any) -> None:
    with pytest.raises(UnsupportedDslVersionError) as caught:
        migrate_graph({"dsl_version": version, "kind": "chat"})
    assert caught.value.version == version
    assert isinstance(caught.value, ValueError)


def test_migrate_rejects_missing_version() -> None:
    with pytest.raises(UnsupportedDslVersionError) as caught:
        migrate_graph({"kind": "chat"})
    assert caught.value.version is None


def test_unsupported_dsl_version_parses_for_the_service_to_reject() -> None:
    """不认识的版本要由服务返回 400 DSL_VERSION_UNSUPPORTED，不能在 schema 里变成 422。"""
    raw = chat().model_dump(mode="json")
    assert Graph.model_validate({**raw, "dsl_version": DSL_VERSION + 1}).dsl_version == 2
    for bad in (0, "v1", None):
        with pytest.raises(ValidationError):
            Graph.model_validate({**raw, "dsl_version": bad})
    with pytest.raises(ValidationError):
        Graph.model_validate({**raw, "kind": "workflow"})


def test_graph_level_counts_are_not_in_schema() -> None:
    """节点、会话变量超了由保存草稿的服务返回 400 GRAPH_INVALID。"""
    nodes = [{"id": f"tpl_{i}", "type": "template"} for i in range(MAX_NODES + 1)]
    variables = [{"name": f"v{i}"} for i in range(MAX_CONVERSATION_VARIABLES + 1)]
    graph = Graph.model_validate(
        {"dsl_version": 1, "kind": "chat", "nodes": nodes, "conversation_variables": variables}
    )
    assert len(graph.nodes) == MAX_NODES + 1


def test_graph_rejects_unknown_fields_and_bad_edges() -> None:
    raw = chat().model_dump(mode="json")
    for bad in (
        {**raw, "viewport": {"zoom": 1}},
        {**raw, "edges": [{"source": "start", "target": "agent", "id": "e1"}]},
        {**raw, "edges": [{"source": "start", "source_handle": "Out", "target": "agent"}]},
        {**raw, "limits": {"max_steps": 1}},
        {**raw, "conversation_variables": [{"name": "v", "default": "x"}]},
    ):
        with pytest.raises(ValidationError):
            Graph.model_validate(bad)


def test_limit_bounds_use_platform_defaults() -> None:
    bounds = limit_bounds(max_node_executions=100, timeout_seconds=300, max_run_tokens=200000)
    assert isinstance(bounds, LimitBounds)
    assert LIMIT_MAX_FACTOR == 2
    assert bounds.model_dump() == {
        "max_node_executions": {"default": 100, "max": 200},
        "timeout_seconds": {"default": 300, "max": 600},
        "max_run_tokens": {"default": 200000, "max": 400000},
    }


# ---------------------------------------------------------------- 快照与 JSON Schema


def test_snapshot_parses_section_12_3_example() -> None:
    graph = chat().model_dump(mode="json")
    snapshot = Snapshot.model_validate(
        {
            "dsl_version": 1,
            "kind": "chat",
            "graph": graph,
            "harness": {"agent": "agent-loop/1"},
            "limits": {
                "max_node_executions": 100,
                "timeout_seconds": 300,
                "max_run_tokens": 200000,
            },
            "bindings": {
                "bind_1": {
                    "operations": [
                        {
                            "operation": "create_order",
                            "function_name": "crm__create_order",
                            "requires_confirmation": True,
                        }
                    ]
                }
            },
            "subflows": {"sub_1": "0193a1b2-0000-7000-8000-000000000002"},
            "resources": {"models": ["mdl_1"], "knowledge_bases": ["kb_1"]},
            "published_by": "u_1",
        }
    )
    assert snapshot.graph == chat()
    assert snapshot.resources.routes == []
    assert snapshot.bindings["bind_1"].operations[0].requires_confirmation is True
    minimal = Snapshot.model_validate(
        {
            "dsl_version": 1,
            "kind": "task",
            "graph": task().model_dump(mode="json"),
            "limits": {"max_node_executions": 1, "timeout_seconds": 1, "max_run_tokens": 1},
            "published_by": "u_1",
        }
    )
    assert minimal.harness.agent == "agent-loop/1"
    with pytest.raises(ValidationError):
        Snapshot.model_validate({**minimal.model_dump(mode="json"), "limits": {}})


def test_json_schema_has_every_node_model() -> None:
    schema = Graph.model_json_schema()
    defs = schema["$defs"]
    node_models = {spec.node_model.__name__ for spec in NODE_SPECS.values()}
    config_models = {spec.config_model.__name__ for spec in NODE_SPECS.values()}
    assert node_models | config_models <= set(defs)
    mapping = defs["AnyNode"]["discriminator"]["mapping"]
    assert set(mapping) == {node_type.value for node_type in NodeType}
    assert {"ValueOrRef", "Template", "Ref", "ConstValue", "FieldDecl", "VarType"} <= set(defs)
    assert defs["StartNode"]["properties"]["id"]["const"] == "start"
    assert defs["Template"]["maxLength"] == 20000
    assert schema["required"] == ["dsl_version", "kind"]
    json.dumps(schema)
    for model in (Snapshot, LimitBounds):
        json.dumps(model.model_json_schema())
