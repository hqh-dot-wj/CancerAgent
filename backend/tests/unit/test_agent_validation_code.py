"""代码节点的取值校验（docs/design/executor-v1.md 9.2）。

名字的必填、格式、保留名、重复；输出不能是文件；输入的值和代码必填；不查语法、不读签名。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.dsl import Graph, LimitBounds
from app.agent.enums import AgentKind
from app.agent.validation import Issue, validate_draft

pytestmark = pytest.mark.unit

BOUNDS = LimitBounds.model_validate(
    {
        "max_node_executions": {"default": 100, "max": 200},
        "timeout_seconds": {"default": 300, "max": 600},
        "max_run_tokens": {"default": 200000, "max": 400000},
    }
)
START = {"id": "start", "type": "start"}
ANSWER = {"id": "answer", "type": "answer", "config": {"text": "好的"}}
END = {
    "id": "end",
    "type": "end",
    "config": {"outputs": [{"name": "out", "value": {"ref": ["code", "result"]}}]},
}
FILLED: dict[str, Any] = {
    "code": 'def main(text: str) -> dict:\n    return {"result": text}\n',
    "inputs": [{"name": "text", "value": {"ref": ["sys", "user_name"]}}],
    "outputs": [{"name": "result", "type": "string"}],
}


class NoResources:
    async def check(self, graph: Graph, *, kind: AgentKind, with_permissions: bool) -> list[Issue]:
        return []


def _graph(config: dict[str, Any] | None = None, *, kind: AgentKind = AgentKind.CHAT) -> Graph:
    """start → code → answer（任务型是 end）。config 不给时用默认配置。"""
    code: dict[str, Any] = {"id": "code", "type": "code"}
    if config is not None:
        code["config"] = config
    ordered = [START, code, ANSWER if kind == AgentKind.CHAT else END]
    edges = [
        {"source": a["id"], "target": b["id"]} for a, b in zip(ordered, ordered[1:], strict=False)
    ]
    return Graph.model_validate(
        {"dsl_version": 1, "kind": kind.value, "nodes": ordered, "edges": edges}
    )


async def _issues(config: dict[str, Any] | None, **kwargs: Any) -> list[tuple[str, str | None]]:
    graph = _graph(config, **kwargs)
    issues = await validate_draft(graph, kind=graph.kind, bounds=BOUNDS, resources=NoResources())
    return [(item.code.value, item.path) for item in issues]


async def _params(config: dict[str, Any]) -> list[tuple[str, str | None, dict[str, Any]]]:
    graph = _graph(config)
    issues = await validate_draft(graph, kind=graph.kind, bounds=BOUNDS, resources=NoResources())
    return [(item.code.value, item.path, dict(item.params)) for item in issues]


@pytest.mark.parametrize("kind", [AgentKind.CHAT, AgentKind.TASK])
async def test_a_filled_code_node_is_clean(kind: AgentKind) -> None:
    assert await _issues(FILLED, kind=kind) == []


async def test_the_default_node_only_lacks_the_input_value() -> None:
    assert await _issues(None) == [("FIELD_REQUIRED", "/config/inputs/0/value")]


async def test_input_names_follow_the_name_rules_and_skip_python_keywords() -> None:
    names = ["", "Text", "class", "text", "text", "match", "type", "lambda_", "async"]
    inputs = [{"name": name, "value": {"value": 1}} for name in names]
    issues = await _params({**FILLED, "inputs": inputs})
    assert issues == [
        ("FIELD_REQUIRED", "/config/inputs/0/name", {}),
        ("FIELD_INVALID", "/config/inputs/1/name", {}),
        ("HANDLE_RESERVED", "/config/inputs/2/name", {"name": "class"}),
        ("NAME_DUPLICATE", "/config/inputs/4/name", {"name": "text"}),
        ("HANDLE_RESERVED", "/config/inputs/8/name", {"name": "async"}),
    ]


@pytest.mark.parametrize(
    "value",
    [None, {"value": None}],
    ids=["missing", "const-null"],
)
async def test_input_values_are_required(value: dict[str, Any] | None) -> None:
    inputs = [{"name": "text", "value": value}]
    assert await _issues({**FILLED, "inputs": inputs}) == [
        ("FIELD_REQUIRED", "/config/inputs/0/value")
    ]


@pytest.mark.parametrize("const", [0, "", False, [], {}])
async def test_falsy_constants_are_values(const: Any) -> None:
    inputs = [{"name": "text", "value": {"value": const}}]
    assert await _issues({**FILLED, "inputs": inputs}) == []


async def test_a_node_may_have_no_inputs_and_no_outputs() -> None:
    config = {"code": "def main() -> dict:\n    return {}\n", "inputs": [], "outputs": []}
    assert await _issues(config) == []


async def test_output_names_skip_the_failure_outputs_and_duplicates() -> None:
    outputs = [
        {"name": "error_code", "type": "string"},
        {"name": "error_message", "type": "string"},
        {"name": "result", "type": "string"},
        {"name": "result", "type": "number"},
        {"name": "Result", "type": "string"},
        {"name": "", "type": "string"},
    ]
    issues = await _params({**FILLED, "outputs": outputs})
    assert issues == [
        ("HANDLE_RESERVED", "/config/outputs/0/name", {"name": "error_code"}),
        ("HANDLE_RESERVED", "/config/outputs/1/name", {"name": "error_message"}),
        ("NAME_DUPLICATE", "/config/outputs/3/name", {"name": "result"}),
        ("FIELD_INVALID", "/config/outputs/4/name", {}),
        ("FIELD_REQUIRED", "/config/outputs/5/name", {}),
    ]


async def test_outputs_cannot_be_files() -> None:
    allowed = [
        "string",
        "number",
        "boolean",
        "object",
        "array[string]",
        "array[number]",
        "array[boolean]",
        "array[object]",
    ]
    outputs = [{"name": f"v{index}", "type": var_type} for index, var_type in enumerate(allowed)]
    outputs += [{"name": "report", "type": "file"}, {"name": "pages", "type": "array[file]"}]
    issues = await _issues({**FILLED, "outputs": [*FILLED["outputs"], *outputs]})
    assert issues == [
        ("FIELD_INVALID", f"/config/outputs/{len(allowed) + 1}/type"),
        ("FIELD_INVALID", f"/config/outputs/{len(allowed) + 2}/type"),
    ]


@pytest.mark.parametrize("code", ["", "  \n\t"])
async def test_code_is_required(code: str) -> None:
    assert await _issues({**FILLED, "code": code}) == [("FIELD_REQUIRED", "/config/code")]


@pytest.mark.parametrize(
    "code",
    ["def main(:\n", "print('no main')\n", "def other(text):\n    return 1\n", "import os"],
)
async def test_the_platform_does_not_read_the_code(code: str) -> None:
    assert await _issues({**FILLED, "code": code}) == []
