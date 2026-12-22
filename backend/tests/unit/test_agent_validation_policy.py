"""错误策略的取值（结构校验第 7 步，docs/design/agent-v1.md 第 2.8、28.1 节）。

重试的下限；出错后输出默认值时 default_output 必填、可以为空对象，键是本节点的输出名（不能是
error_code、error_message），值的类型和输出一致、null 也行；问题分类的 class_id 必填且是某个类别。
接进 check_structure 的顺序（不支持错误策略的节点在第 1 步报）见
test_agent_validation_structure.py。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.dsl import Graph
from app.agent.validation.ordering import sort_issues
from app.agent.validation.values import check_values

pytestmark = pytest.mark.unit

MODEL = {"model_or_route": "@default/chat"}
BASE = "/error_policy/default_output"


def node_values(node: dict[str, Any]) -> list[tuple[str, str | None]]:
    """只看这个节点的问题：[(code, path)]。"""
    nodes = [{"id": "start", "type": "start"}, node]
    graph = Graph.model_validate({"dsl_version": 1, "kind": "chat", "nodes": nodes})
    issues = sort_issues(graph, check_values(graph, graph.kind))
    return [(item.code.value, item.path) for item in issues if item.node_id == node["id"]]


def llm(**policy: Any) -> dict[str, Any]:
    config = {"model": MODEL, "prompt": "p"}
    return {"id": "llm", "type": "llm", "config": config, "error_policy": policy}


def kb(**policy: Any) -> dict[str, Any]:
    config = {"query": "q", "kb_ids": ["kb_1"]}
    return {"id": "kb", "type": "knowledge_retrieval", "config": config, "error_policy": policy}


def classifier(**policy: Any) -> dict[str, Any]:
    classes = [{"id": "a", "name": "A"}, {"id": "b", "name": "B"}]
    config = {"model": MODEL, "query": "q", "classes": classes}
    return {"id": "cls", "type": "question_classifier", "config": config, "error_policy": policy}


def extractor(**policy: Any) -> dict[str, Any]:
    parameters = [{"name": "city"}, {"name": "days", "type": "number"}]
    config = {"model": MODEL, "query": "q", "parameters": parameters}
    return {"id": "ext", "type": "parameter_extractor", "config": config, "error_policy": policy}


# ---------------------------------------------------------------- 重试


@pytest.mark.parametrize(
    ("retry", "expected"),
    [
        (
            {"max_retries": 0, "interval_ms": 99},
            [
                ("FIELD_INVALID", "/error_policy/retry/interval_ms"),
                ("FIELD_INVALID", "/error_policy/retry/max_retries"),
            ],
        ),
        ({"max_retries": 1, "interval_ms": 100}, []),
        ({"max_retries": 3, "interval_ms": 5000}, []),
        ({}, []),
    ],
)
def test_retry_lower_bounds(retry: dict[str, int], expected: list[tuple[str, str]]) -> None:
    """上限在 schema 里；下限在这里查：M2.1–M2.3 存下的草稿里可能有 0。"""
    assert node_values(llm(retry=retry)) == expected


# ---------------------------------------------------------------- 出错后输出默认值


def test_default_output_is_required_but_may_be_empty() -> None:
    assert node_values(llm(on_error="default")) == [("FIELD_REQUIRED", BASE)]
    assert node_values(llm(on_error="default", default_output={})) == []
    assert node_values(llm(on_error="default", default_output={"text": "暂时答不上来"})) == []


def test_default_output_keys_are_the_node_outputs() -> None:
    """失败分支的两个输出不是这个节点的输出，不能给默认值；问题按键的路径排。"""
    default = {"result": [], "ghost": 1, "error_code": "E", "error_message": "m"}
    assert node_values(kb(on_error="default", default_output=default)) == [
        ("FIELD_INVALID", f"{BASE}/error_code"),
        ("FIELD_INVALID", f"{BASE}/error_message"),
        ("FIELD_INVALID", f"{BASE}/ghost"),
    ]


def test_default_output_values_follow_the_output_types() -> None:
    """常量按输出的类型查，null 表示这个输出没有值，总是可以。"""
    assert node_values(kb(on_error="default", default_output={"result": "无"})) == [
        ("FIELD_INVALID", f"{BASE}/result")
    ]
    assert node_values(kb(on_error="default", default_output={"result": [{"a": 1}]})) == []
    assert node_values(kb(on_error="default", default_output={"result": None})) == []
    wrong = {"city": 1, "days": "三", "missing": ["city", 2]}
    assert node_values(extractor(on_error="default", default_output=wrong)) == [
        ("FIELD_INVALID", f"{BASE}/city"),
        ("FIELD_INVALID", f"{BASE}/days"),
        ("FIELD_INVALID", f"{BASE}/missing"),
    ]
    right = {"city": None, "days": 2, "missing": ["city"]}
    assert node_values(extractor(on_error="default", default_output=right)) == []


def test_default_output_keys_are_escaped_in_the_path() -> None:
    default = {"a/b": 1, "x~y": 2}
    assert node_values(llm(on_error="default", default_output=default)) == [
        ("FIELD_INVALID", f"{BASE}/a~1b"),
        ("FIELD_INVALID", f"{BASE}/x~0y"),
    ]


@pytest.mark.parametrize(
    ("default", "expected"),
    [
        ({"class_name": "其他"}, [("FIELD_REQUIRED", f"{BASE}/class_id")]),
        ({"class_id": None}, [("FIELD_REQUIRED", f"{BASE}/class_id")]),
        ({"class_id": "c"}, [("FIELD_INVALID", f"{BASE}/class_id")]),
        # 不是字符串的只按类型报一次
        ({"class_id": 1}, [("FIELD_INVALID", f"{BASE}/class_id")]),
        ({}, [("FIELD_REQUIRED", f"{BASE}/class_id")]),
        ({"class_id": "b"}, []),
        ({"class_id": "a", "class_name": None}, []),
    ],
)
def test_classifier_default_names_a_class(
    default: dict[str, Any], expected: list[tuple[str, str]]
) -> None:
    """问题分类按默认值里的 class_id 走出口。"""
    assert node_values(classifier(on_error="default", default_output=default)) == expected


@pytest.mark.parametrize("on_error", ["terminate", "fail_branch"])
def test_default_output_is_ignored_unless_used(on_error: str) -> None:
    assert node_values(classifier(on_error=on_error, default_output={"ghost": 1})) == []
    assert node_values(classifier(on_error=on_error)) == []


def test_nodes_without_error_policies_are_left_to_step_one() -> None:
    """不支持错误策略的节点在第 1 步报 FIELD_INVALID，这里不再查里面的值。"""
    node = {
        "id": "tpl",
        "type": "template",
        "config": {"template": "x"},
        "error_policy": {"retry": {"max_retries": 0}, "on_error": "default"},
    }
    assert node_values(node) == []
