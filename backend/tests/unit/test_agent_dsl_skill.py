"""技能的 DSL（docs/design/store-v1.md 10.3、11.1）：技能节点，智能体节点的 agent-loop/2。

- 技能节点：默认值和上限、输出、出口、引用和模板的位置；
- 智能体节点：files 输出只有 agent-loop/2 有；默认值不变，老图的哈希不变；
- 新建的草稿明写 agent-loop/2；快照记的运行框架版本。
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from app.agent.dsl import (
    HANDLE_ERROR,
    HANDLE_OUT,
    NODE_SPECS,
    SKILL_HARNESS,
    AgentNode,
    Graph,
    NodeType,
    OutputDecl,
    SkillNode,
    VarType,
    default_graph,
    node_handles,
)
from app.agent.dsl.canonical import canonical_graph_bytes
from app.agent.dsl.snapshot import snapshot_harness
from app.agent.enums import AgentKind

pytestmark = pytest.mark.unit

TEXT = OutputDecl("text", VarType.STRING)
FILES = OutputDecl("files", VarType.ARRAY_FILE)
CITATIONS = OutputDecl("citations", VarType.ARRAY_OBJECT)
DATA = OutputDecl("data", VarType.OBJECT)
SPEC = NODE_SPECS[NodeType.SKILL]


def skill(**config: Any) -> SkillNode:
    return SkillNode.model_validate({"id": "skill", "type": "skill", "config": config})


def agent(**config: Any) -> dict[str, Any]:
    return {"id": "agent", "type": "agent", "config": config}


def graph_of(*nodes: dict[str, Any]) -> Graph:
    ordered = [{"id": "start", "type": "start"}, *nodes]
    return Graph.model_validate({"dsl_version": 1, "kind": "chat", "nodes": ordered})


# ---------------------------------------------------------------- 技能节点


def test_skill_defaults() -> None:
    config = skill().config
    assert (config.skill_binding_id, config.instruction, config.files) == ("", "", None)
    limits = config.limits
    assert (limits.max_steps, limits.max_tool_calls, limits.max_output_tokens) == (8, 20, 2000)
    assert config.output_schema is None


@pytest.mark.parametrize(
    "config",
    [
        {"limits": {"max_steps": 21}},
        {"limits": {"max_tool_calls": 51}},
        {"instruction": "长" * 8001},
        {"harness": "agent-loop/1"},  # 运行框架是固定的，不在配置里
    ],
)
def test_skill_config_bounds(config: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        skill(**config)


@pytest.mark.parametrize("kind", list(AgentKind))
def test_skill_outputs(kind: AgentKind) -> None:
    assert SPEC.outputs(skill().config, kind) == (TEXT, FILES)
    structured = skill(output_schema={"fields": [{"name": "title", "type": "string"}]})
    assert SPEC.outputs(structured.config, kind) == (TEXT, FILES, DATA)


def test_skill_sites_and_handles() -> None:
    node = skill(instruction="读 {{#start.query#}}", files={"ref": ["agent", "files"]})
    refs = [(site.path, site.ref.dotted) for site in SPEC.ref_sites(node.config)]
    assert refs == [("/config/files", "agent.files")]
    templates = [(site.path, site.sys_only) for site in SPEC.template_sites(node.config)]
    # 说明是用户消息，不是系统提示词：可以引用任何变量
    assert templates == [("/config/instruction", False)]
    assert node_handles(node) == (HANDLE_OUT,)
    branched = node.model_copy(
        update={"error_policy": skill_policy({"on_error": "fail_branch"}).error_policy}
    )
    assert node_handles(branched) == (HANDLE_OUT, HANDLE_ERROR)


def skill_policy(policy: dict[str, Any]) -> SkillNode:
    return SkillNode.model_validate({"id": "skill", "type": "skill", "error_policy": policy})


# ---------------------------------------------------------------- 智能体节点


def test_agent_files_output_follows_the_harness() -> None:
    spec = NODE_SPECS[NodeType.AGENT]
    old = AgentNode.model_validate(agent())
    new = AgentNode.model_validate(agent(harness=SKILL_HARNESS))
    assert old.config.harness == "agent-loop/1"
    assert spec.outputs(old.config, AgentKind.CHAT) == (TEXT, CITATIONS)
    assert spec.outputs(new.config, AgentKind.CHAT) == (TEXT, CITATIONS, FILES)


def test_skill_bindings_are_limited() -> None:
    AgentNode.model_validate(agent(skill_binding_ids=[f"bind_{i}" for i in range(5)]))
    with pytest.raises(ValidationError):
        AgentNode.model_validate(agent(skill_binding_ids=[f"bind_{i}" for i in range(6)]))


def test_graphs_without_skills_keep_their_hash() -> None:
    """哈希只算不是默认值的字段：已发布的图加了这两个字段以后还是原来的内容。"""
    raw = canonical_graph_bytes(graph_of(agent(query="你好")))
    assert b"skill_binding_ids" not in raw
    assert b"harness" not in raw


# ---------------------------------------------------------------- 默认草稿和快照


@pytest.mark.parametrize("kind", list(AgentKind))
def test_new_drafts_use_the_skill_harness(kind: AgentKind) -> None:
    node = next(item for item in default_graph(kind).nodes if isinstance(item, AgentNode))
    assert node.config.harness == SKILL_HARNESS
    assert node.config.skill_binding_ids == []


@pytest.mark.parametrize(
    ("nodes", "harness"),
    [
        ([agent()], "agent-loop/1"),
        ([agent(harness="agent-loop/2")], "agent-loop/2"),
        ([agent(), {**agent(harness="agent-loop/2"), "id": "agent2"}], "agent-loop/2"),
        ([{"id": "skill", "type": "skill"}], "agent-loop/2"),
        ([], "agent-loop/1"),
    ],
)
def test_snapshot_records_the_newest_harness_in_use(
    nodes: list[dict[str, Any]], harness: str
) -> None:
    assert snapshot_harness(graph_of(*nodes)).agent == harness
