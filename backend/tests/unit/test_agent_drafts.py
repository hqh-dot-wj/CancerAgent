"""草稿的纯函数（docs/design/agent-v1.md 第 12.2 节）：ETag、保存时就拒绝的问题、写草稿、上限。

不连数据库：只测 app/agent/drafts.py 里不碰会话的部分，读写接口由 PG 集成测试覆盖。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.agents_service import has_unpublished_changes
from app.agent.drafts import (
    draft_etag,
    kind_bounds,
    limit_defaults,
    parse_graph,
    save_rejections,
    write_draft,
)
from app.agent.dsl import (
    MAX_CONVERSATION_VARIABLES,
    MAX_EDGES,
    MAX_GRAPH_BYTES,
    MAX_NODES,
    TEMPLATE_MAX_LENGTH,
    Graph,
    default_graph,
    graph_hash,
    limit_bounds,
)
from app.agent.enums import AgentKind
from app.agent.schemas import DraftPutIn
from app.agent.tables import AgentTable, AgentVersionTable
from app.agent.validation import IssueCode, IssueEdge
from app.core.config import Settings
from app.core.errors import AppError
from app.core.etag import assert_if_match

pytestmark = pytest.mark.unit

ANSWER_TEXT = "{{#agent.text#}}"
# 三个字节一个字：20 个节点就超过 1 MiB，节点数还远没到上限
WIDE_CHAR = "字"
WIDE_NODES = 20


def _chat_data() -> dict[str, Any]:
    return default_graph(AgentKind.CHAT).model_dump(mode="json")


def _answer(node_id: str, text: str = ANSWER_TEXT) -> dict[str, Any]:
    return {"id": node_id, "type": "answer", "config": {"text": text}}


def _codes(graph: Graph) -> list[tuple[IssueCode, Any]]:
    return [(issue.code, issue.params.get("item")) for issue in save_rejections(graph)]


def test_draft_etag_changes_with_revision_only() -> None:
    assert draft_etag(3) == draft_etag(3)
    assert draft_etag(3) != draft_etag(4)
    assert_if_match(draft_etag(3), draft_etag(3))
    with pytest.raises(AppError) as caught:
        assert_if_match(draft_etag(3), draft_etag(4))
    assert caught.value.code == "ETAG_MISMATCH"


def test_default_graphs_have_no_save_rejections() -> None:
    for kind in AgentKind:
        assert save_rejections(default_graph(kind)) == []


def test_duplicate_node_ids_are_rejected_once_per_id() -> None:
    data = _chat_data()
    data["nodes"] += [_answer("answer"), _answer("answer"), _answer("other")]
    issues = save_rejections(Graph.model_validate(data))
    assert [(issue.code, issue.node_id, issue.params) for issue in issues] == [
        (IssueCode.NODE_ID_DUPLICATE, "answer", {"node_id": "answer"})
    ]


def test_duplicate_edges_point_at_the_edge() -> None:
    data = _chat_data()
    data["nodes"].append(_answer("second"))
    data["edges"] += [
        {"source": "agent", "target": "answer"},
        # 不同的出口不算重复
        {"source": "agent", "source_handle": "error", "target": "answer"},
        {"source": "agent", "target": "second"},
    ]
    issues = save_rejections(Graph.model_validate(data))
    assert [(issue.code, issue.edge) for issue in issues] == [
        (
            IssueCode.EDGE_DUPLICATE,
            IssueEdge(source="agent", source_handle="out", target="answer"),
        )
    ]


def test_too_many_nodes_edges_and_variables() -> None:
    data = _chat_data()
    data["nodes"] += [_answer(f"n{index}") for index in range(MAX_NODES)]
    data["edges"] += [
        {"source": "start", "source_handle": f"h{index}", "target": "agent"}
        for index in range(MAX_EDGES)
    ]
    data["conversation_variables"] = [
        {"name": f"v{index}"} for index in range(MAX_CONVERSATION_VARIABLES + 1)
    ]
    issues = save_rejections(Graph.model_validate(data))
    assert {(issue.code, issue.params["item"], issue.params["max"]) for issue in issues} == {
        (IssueCode.GRAPH_TOO_LARGE, "nodes", MAX_NODES),
        (IssueCode.GRAPH_TOO_LARGE, "edges", MAX_EDGES),
        (IssueCode.GRAPH_TOO_LARGE, "conversation_variables", MAX_CONVERSATION_VARIABLES),
    }


def test_limits_are_inclusive() -> None:
    data = _chat_data()
    data["nodes"] += [_answer(f"n{index}") for index in range(MAX_NODES - len(data["nodes"]))]
    data["conversation_variables"] = [
        {"name": f"v{index}"} for index in range(MAX_CONVERSATION_VARIABLES)
    ]
    assert _codes(Graph.model_validate(data)) == []


def test_serialized_size_over_one_mib_is_rejected() -> None:
    data = _chat_data()
    text = WIDE_CHAR * TEMPLATE_MAX_LENGTH
    data["nodes"] += [_answer(f"n{index}", text) for index in range(WIDE_NODES)]
    graph = Graph.model_validate(data)
    assert len(graph.model_dump_json().encode("utf-8")) > MAX_GRAPH_BYTES
    assert _codes(graph) == [(IssueCode.GRAPH_TOO_LARGE, "bytes")]


def test_unknown_dsl_version_is_rejected_before_parsing() -> None:
    data = _chat_data()
    for version in (2, 0, "1", None):
        data["dsl_version"] = version
        with pytest.raises(AppError) as caught:
            parse_graph(data)
        assert caught.value.code == "DSL_VERSION_UNSUPPORTED"
        assert caught.value.status_code == 400


def test_template_whitespace_survives_the_request_model() -> None:
    """DraftPutIn 去首尾空白（BaseSchema），图是 DslModel，模板里的空白原样保留。"""
    data = _chat_data()
    prompt = "  你是助手。\n\n  "
    data["nodes"][1]["config"]["system_prompt"] = prompt
    data["nodes"][2]["config"]["text"] = f" {ANSWER_TEXT}\n"
    body = DraftPutIn.model_validate({"graph": data})
    reparsed = parse_graph(body.graph.model_dump(mode="json"))
    agent = reparsed.nodes[1].model_dump(mode="json")
    answer = reparsed.nodes[2].model_dump(mode="json")
    assert agent["config"]["system_prompt"] == prompt
    assert answer["config"]["text"] == f" {ANSWER_TEXT}\n"


def _row(graph: Graph, revision: int = 1) -> AgentTable:
    return AgentTable(
        kind=graph.kind.value,
        draft=graph.model_dump(mode="json"),
        draft_revision=revision,
        draft_hash=graph_hash(graph),
        draft_updated_by="u_owner",
    )


def test_write_draft_bumps_revision_and_hash() -> None:
    before = default_graph(AgentKind.CHAT)
    row = _row(before, revision=4)
    data = before.model_dump(mode="json")
    data["nodes"][1]["config"]["system_prompt"] = "新的提示词"
    after = Graph.model_validate(data)
    write_draft(row, after, "u_editor")
    assert row.draft_revision == 5
    assert row.draft_hash == graph_hash(after) != graph_hash(before)
    assert row.draft == data
    assert row.draft_updated_by == "u_editor"
    assert row.draft_updated_at is not None


def test_unpublished_changes_compare_the_draft_hash() -> None:
    graph = default_graph(AgentKind.TASK)
    row = _row(graph)
    assert has_unpublished_changes(row, None)  # 没发布过
    same = AgentVersionTable(graph_hash=graph_hash(graph))
    assert not has_unpublished_changes(row, same)
    other = AgentVersionTable(graph_hash="0" * 64)
    assert has_unpublished_changes(row, other)


def test_limit_defaults_and_bounds_follow_the_kind(test_settings: Settings) -> None:
    settings = test_settings.model_copy(
        update={
            "runtime_chat_max_node_executions": 50,
            "runtime_chat_timeout_seconds": 60,
            "runtime_chat_max_run_tokens": 1000,
            "runtime_task_max_node_executions": 70,
            "runtime_task_timeout_seconds": 600,
            "runtime_task_max_run_tokens": 9000,
        }
    )
    chat = limit_defaults(AgentKind.CHAT, settings)
    task = limit_defaults(AgentKind.TASK, settings)
    assert (chat.max_node_executions, chat.timeout_seconds, chat.max_run_tokens) == (50, 60, 1000)
    assert (task.max_node_executions, task.timeout_seconds, task.max_run_tokens) == (70, 600, 9000)
    assert kind_bounds(AgentKind.TASK, settings) == limit_bounds(
        max_node_executions=70, timeout_seconds=600, max_run_tokens=9000
    )
