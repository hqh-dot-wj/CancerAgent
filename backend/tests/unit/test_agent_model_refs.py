"""模型引用里对图的扫描（docs/design/agent-v1.md 第 11.2 节）：graph_targets 读原始 JSON。

算引用的有：节点选的模型、备用模型，智能体节点 knowledge.options、知识检索节点 options 里
另选的重排模型和查询改写模型。库里的图可能是坏的，扫描不能抛错。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent.model_refs import graph_targets
from tests.helpers.agent_app import CHAT_MODEL, RERANK_MODEL, agent_knowledge, graph_with_model

pytestmark = pytest.mark.unit


def test_collects_models_fallbacks_and_retrieval_options() -> None:
    knowledge = agent_knowledge(
        ["kb"], rerank_model_or_route=RERANK_MODEL, query_model_or_route="mdl_rewrite"
    )
    graph = graph_with_model(fallback_models=["@chat"], knowledge=knowledge)
    data = graph.model_dump(mode="json")
    options = {"rerank_model_or_route": "@rerank", "query_model_or_route": "mdl_kr_rewrite"}
    retrieval = {"kb_ids": ["kb"], "options": options}
    data["nodes"].append({"id": "kr", "type": "knowledge_retrieval", "config": retrieval})
    assert graph_targets(data) == {
        CHAT_MODEL,
        "@chat",
        RERANK_MODEL,
        "mdl_rewrite",
        "@rerank",
        "mdl_kr_rewrite",
    }


def test_broken_graphs_do_not_raise() -> None:
    bad_config: dict[str, Any] = {
        "model": "mdl_x",
        "fallback_models": "mdl_x",
        "options": ["mdl_x"],
        "knowledge": "mdl_x",
    }
    bad_values: dict[str, Any] = {
        "options": {"rerank_model_or_route": 1, "query_model_or_route": None},
        "knowledge": {"options": None},
    }
    nested_only: dict[str, Any] = {"knowledge": {"options": {"query_model_or_route": "mdl_ok"}}}
    graphs: list[dict[str, Any]] = [
        {},
        {"nodes": "x"},
        {"nodes": [None, 1, "x", {"config": None}, {"config": []}]},
        {"nodes": [{"config": bad_config}]},
        {"nodes": [{"config": bad_values}]},
        {"nodes": [{"config": nested_only}]},
    ]
    assert [graph_targets(graph) for graph in graphs] == [set()] * 5 + [{"mdl_ok"}]
