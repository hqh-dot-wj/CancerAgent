"""M2.4 四种节点的配置和规格（docs/design/agent-v1.md 第 3.4、28.1 节）。

出口、输出的对照表在 docs/api/dsl-fixtures/node-specs.json（test_agent_dsl_fixtures.py）；
这里测样例覆盖不到的：推导类型、容器变量、每轮跑完时取值的引用、智能体工具的字段。
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from app.agent.dsl import (
    NODE_SPECS,
    AgentConfig,
    AggregatorConfig,
    AnyNode,
    EndConfig,
    IterationConfig,
    LoopConfig,
    NodeType,
    OutputDecl,
    Ref,
    SubflowConfig,
    VarType,
)
from app.agent.enums import AgentKind

pytestmark = pytest.mark.unit

NODE: TypeAdapter[Any] = TypeAdapter(AnyNode)

TYPES: dict[tuple[str, str], VarType] = {
    ("start", "orders"): VarType.ARRAY_OBJECT,
    ("start", "tags"): VarType.ARRAY_STRING,
    ("llm_1", "text"): VarType.STRING,
    ("llm_1", "json"): VarType.OBJECT,
    ("tool_1", "items"): VarType.ARRAY_STRING,
}


def type_of(ref: Ref) -> VarType | None:
    return TYPES.get((ref.namespace, ref.name))


def ref(namespace: str, name: str) -> dict[str, Any]:
    return {"ref": [namespace, name]}


def test_new_nodes_parse_with_their_defaults() -> None:
    for node_type in ("iteration", "loop", "aggregator", "subflow"):
        node = NODE.validate_python({"id": f"{node_type}_1", "type": node_type})
        assert node.type == NodeType(node_type)


@pytest.mark.parametrize(
    ("node_type", "config"),
    [
        ("iteration", {"parallelism": 0}),
        ("iteration", {"parallelism": 11}),
        ("iteration", {"on_item_error": "retry"}),
        ("loop", {"max_iterations": 0}),
        ("loop", {"max_iterations": 101}),
        ("aggregator", {"groups": [{"name": "x", "mode": "last"}]}),
    ],
)
def test_ranges_are_in_the_schema(node_type: str, config: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        NODE.validate_python({"id": "n_1", "type": node_type, "config": config})


def test_iteration_collects_an_array_of_the_inner_output() -> None:
    spec = NODE_SPECS[NodeType.ITERATION]
    config = IterationConfig.model_validate(
        {"items": ref("start", "orders"), "output": ref("llm_1", "text")}
    )
    assert spec.derived_outputs is not None
    assert spec.derived_outputs(config, type_of) == (OutputDecl("output", VarType.ARRAY_STRING),)
    assert spec.container_variables is not None
    assert spec.container_variables(config, type_of) == (
        OutputDecl("item", VarType.OBJECT),
        OutputDecl("index", VarType.NUMBER),
    )
    assert [site.path for site in spec.ref_sites(config)] == ["/config/items"]
    assert spec.body_ref_sites is not None
    assert [site.path for site in spec.body_ref_sites(config)] == ["/config/output"]


def test_iteration_cannot_collect_arrays() -> None:
    spec = NODE_SPECS[NodeType.ITERATION]
    config = IterationConfig.model_validate({"output": ref("tool_1", "items")})
    assert spec.derived_outputs is not None
    assert spec.derived_outputs(config, type_of) == (OutputDecl("output", None),)


def test_iteration_item_is_unknown_until_items_is_an_array() -> None:
    spec = NODE_SPECS[NodeType.ITERATION]
    assert spec.container_variables is not None
    unset = spec.container_variables(IterationConfig(), type_of)
    scalar = IterationConfig.model_validate({"items": ref("llm_1", "text")})
    assert unset[0] == OutputDecl("item", None)
    assert spec.container_variables(scalar, type_of)[0] == OutputDecl("item", None)


def test_loop_variables_and_round_end_refs() -> None:
    spec = NODE_SPECS[NodeType.LOOP]
    config = LoopConfig.model_validate(
        {
            "variables": [
                {"name": "count", "type": "number", "initial": {"value": 0}},
                {"name": "topic", "type": "string", "initial": ref("start", "topic")},
            ],
            "break_condition": {
                "items": [{"left": ref("loop_1", "count"), "op": "ge", "right": {"value": 3}}]
            },
            "updates": [{"variable": "count", "value": ref("llm_1", "score")}],
        }
    )
    assert spec.container_variables is not None
    assert spec.container_variables(config, type_of) == (
        OutputDecl("index", VarType.NUMBER),
        OutputDecl("count", VarType.NUMBER),
        OutputDecl("topic", VarType.STRING),
    )
    assert [site.path for site in spec.ref_sites(config)] == ["/config/variables/1/initial"]
    assert spec.body_ref_sites is not None
    assert [site.path for site in spec.body_ref_sites(config)] == [
        "/config/updates/0/value",
        "/config/break_condition/items/0/left",
    ]
    assert spec.derived_outputs is None


def test_aggregator_types_follow_the_first_ref() -> None:
    spec = NODE_SPECS[NodeType.AGGREGATOR]
    config = AggregatorConfig.model_validate(
        {
            "groups": [
                {"name": "first", "refs": [ref("llm_1", "text"), ref("tool_1", "items")]},
                {"name": "all", "mode": "all", "refs": [ref("llm_1", "json")]},
                {"name": "arrays", "mode": "all", "refs": [ref("tool_1", "items")]},
                {"name": "empty", "refs": []},
            ]
        }
    )
    assert spec.derived_outputs is not None
    assert spec.derived_outputs(config, type_of) == (
        OutputDecl("first", VarType.STRING),
        OutputDecl("all", VarType.ARRAY_OBJECT),
        OutputDecl("arrays", None),
        OutputDecl("empty", None),
    )
    assert [site.path for site in spec.ref_sites(config)][:2] == [
        "/config/groups/0/refs/0",
        "/config/groups/0/refs/1",
    ]


def test_end_outputs_are_derived_from_their_refs() -> None:
    spec = NODE_SPECS[NodeType.END]
    config = EndConfig.model_validate(
        {"outputs": [{"name": "text", "value": ref("llm_1", "text")}, {"name": "later"}]}
    )
    assert spec.derived_outputs is not None
    assert spec.derived_outputs(config, type_of) == (
        OutputDecl("text", VarType.STRING),
        OutputDecl("later", None),
    )


def test_subflow_outputs_and_input_paths() -> None:
    spec = NODE_SPECS[NodeType.SUBFLOW]
    config = SubflowConfig.model_validate(
        {
            "agent_id": "agt_1",
            "inputs": {"a/b": ref("start", "doc"), "lang": {"value": "zh"}},
            "output_fields": [{"name": "summary", "type": "string"}],
        }
    )
    assert spec.outputs(config, AgentKind.TASK) == (OutputDecl("summary", VarType.STRING),)
    assert [site.path for site in spec.ref_sites(config)] == ["/config/inputs/a~1b"]
    assert spec.supports_error_policy


def test_agent_tools_default_to_none() -> None:
    assert AgentConfig().agent_tools == []
    config = AgentConfig.model_validate(
        {"agent_tools": [{"agent_id": "agt_1", "name": "summarize", "description": "写摘要"}]}
    )
    assert config.agent_tools[0].name == "summarize"
    with pytest.raises(ValidationError):
        AgentConfig.model_validate({"agent_tools": [{"description": "长" * 501}]})
