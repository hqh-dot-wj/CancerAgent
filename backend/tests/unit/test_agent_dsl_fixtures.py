"""前后端共用的样例（docs/api/dsl-fixtures/，docs/design/agent-v1.md 第 21 节）。

样例里的期望是手算的；这里断言后端的校验结果、形状、可用变量和几张对照表与它完全一致。
前端读同一个目录，断言本地推导一致。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.agent.dsl import (
    NODE_SPECS,
    OPERATORS_BY_TYPE,
    CompareOp,
    Graph,
    LimitBounds,
    NodeType,
    VarType,
    default_graph,
    graph_shape,
)
from app.agent.dsl.conditions import right_type
from app.agent.dsl.scope import ScopeVariable, available_variables, body_variables
from app.agent.dsl.template import TemplateSegment, TextSegment, parse_template, template_refs
from app.agent.enums import AgentKind
from app.agent.validation import Issue, validate_draft

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).resolve().parents[3] / "docs" / "api" / "dsl-fixtures"
GRAPH_FILES = sorted((FIXTURES / "graphs").glob("*.json"))
MIN_GRAPHS = 10


def load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


SPEC_CASES: list[dict[str, Any]] = load(FIXTURES / "node-specs.json")
DEFAULT_CONFIGS: dict[str, Any] = load(FIXTURES / "default-configs.json")
TEMPLATE_CASES: list[dict[str, Any]] = load(FIXTURES / "templates.json")
OPERATOR_ROWS: list[dict[str, Any]] = load(FIXTURES / "operators.json")


class NoResources:
    """资源校验当作没有问题：样例只管结构和引用。"""

    async def check(self, graph: Graph, *, kind: AgentKind, with_permissions: bool) -> list[Issue]:
        return []


def issue_view(issue: Issue) -> dict[str, Any]:
    return {
        "code": issue.code.value,
        "level": issue.level.value,
        "node_id": issue.node_id,
        "path": issue.path,
    }


def variable_view(variable: ScopeVariable) -> dict[str, Any]:
    return {
        "ref": [variable.namespace, variable.name],
        "type": None if variable.type is None else variable.type.value,
        "source": variable.source,
        "trusted": variable.trusted,
    }


def segment_view(segment: TemplateSegment) -> dict[str, Any]:
    if isinstance(segment, TextSegment):
        return {"kind": "text", "text": segment.text}
    return {"kind": "ref", "ref": [segment.namespace, segment.name], "raw": segment.raw}


# ---------------------------------------------------------------- 图


def test_there_are_enough_graphs() -> None:
    assert len(GRAPH_FILES) >= MIN_GRAPHS


@pytest.mark.parametrize("path", GRAPH_FILES, ids=lambda path: path.stem)
def test_graph_parses_and_is_complete(path: Path) -> None:
    """样例里的图都能被 Graph 解析，而且已经补齐默认值：前端拿到的就是接口会返回的样子。"""
    doc = load(path)
    assert doc["name"] == path.stem
    assert Graph.model_validate(doc["graph"]).model_dump(mode="json") == doc["graph"]


@pytest.mark.parametrize("path", GRAPH_FILES, ids=lambda path: path.stem)
async def test_graph_matches_expectations(path: Path) -> None:
    doc = load(path)
    graph = Graph.model_validate(doc["graph"])
    expected = doc["expected"]
    bounds = LimitBounds.model_validate(doc["limit_bounds"])
    issues = await validate_draft(graph, kind=graph.kind, bounds=bounds, resources=NoResources())
    assert [issue_view(item) for item in issues] == expected["issues"]
    assert graph_shape(graph) == expected["shape"]
    variables = {
        node.id: [variable_view(item) for item in available_variables(graph, graph.kind, node.id)]
        for node in graph.nodes
    }
    assert variables == expected["variables"]
    # 容器每轮跑完时取值的引用能用的变量；只有带容器的样例写了这一项
    body = {
        node_id: [variable_view(item) for item in body_variables(graph, graph.kind, node_id)]
        for node_id in expected.get("body_variables", {})
    }
    assert body == expected.get("body_variables", {})


def test_default_draft_fixture_is_the_default_graph() -> None:
    doc = load(FIXTURES / "graphs" / "chat-simple-default.json")
    assert doc["graph"] == default_graph(AgentKind.CHAT).model_dump(mode="json")


# ---------------------------------------------------------------- 对照表


def test_node_spec_table_covers_every_type() -> None:
    assert {case["type"] for case in SPEC_CASES} == {item.value for item in NodeType}


@pytest.mark.parametrize(
    "case", SPEC_CASES, ids=[f"{index}-{case['type']}" for index, case in enumerate(SPEC_CASES)]
)
def test_node_spec_table(case: dict[str, Any]) -> None:
    spec = NODE_SPECS[NodeType(case["type"])]
    config = spec.config_model.model_validate(case["config"])
    assert config.model_dump(mode="json") == case["config"]
    assert list(spec.handles(config)) == case["handles"]
    outputs = [
        {"name": item.name, "type": None if item.type is None else item.type.value}
        for item in spec.outputs(config, AgentKind(case["kind"]))
    ]
    assert outputs == case["outputs"]


def test_default_configs_cover_every_type_in_order() -> None:
    assert list(DEFAULT_CONFIGS) == [item.value for item in NodeType]


@pytest.mark.parametrize("node_type", list(NodeType), ids=lambda item: item.value)
def test_default_config_is_the_model_default(node_type: NodeType) -> None:
    config = DEFAULT_CONFIGS[node_type.value]
    assert NODE_SPECS[node_type].config_model().model_dump(mode="json") == config
    # 放进一张最小的图能被解析，保存草稿时不会因为结构不对被拒（admin-agent-v1.md 第 11.4 节）
    nodes = [{"id": "start", "type": "start"}]
    if node_type != NodeType.START:
        nodes.append({"id": "node_1", "type": node_type.value, "config": config})
    kind = AgentKind.TASK if node_type == NodeType.END else AgentKind.CHAT
    Graph.model_validate({"dsl_version": 1, "kind": kind, "nodes": nodes})


@pytest.mark.parametrize(
    "case", TEMPLATE_CASES, ids=[str(index) for index in range(len(TEMPLATE_CASES))]
)
def test_template_table(case: dict[str, Any]) -> None:
    assert [segment_view(item) for item in parse_template(case["text"])] == case["segments"]
    assert [list(item) for item in template_refs(case["text"])] == case["refs"]


def test_operator_table_covers_every_type_in_order() -> None:
    assert [row["left"] for row in OPERATOR_ROWS] == [item.value for item in VarType]


@pytest.mark.parametrize("row", OPERATOR_ROWS, ids=lambda row: row["left"])
def test_operator_table(row: dict[str, Any]) -> None:
    left = VarType(row["left"])
    operators = [CompareOp(item["op"]) for item in row["operators"]]
    assert operators == list(OPERATORS_BY_TYPE[left])
    rights = [
        None if item["right"] is None else VarType(item["right"]) for item in row["operators"]
    ]
    assert [right_type(op, left) for op in operators] == rights
