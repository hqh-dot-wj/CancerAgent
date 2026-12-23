"""简单模式（docs/design/agent-v1.md 第 2.9 节）：固定形状的图，表单和画布都能编辑。

形状只由后端判断，草稿接口返回 shape，前端据此决定能不能用表单。
"""

from __future__ import annotations

from typing import Literal

from app.agent.dsl.graph import DSL_VERSION, Edge, Graph
from app.agent.dsl.node_base import NodeType
from app.agent.dsl.nodes import (
    SKILL_HARNESS,
    AgentConfig,
    AgentNode,
    AnswerConfig,
    AnswerNode,
    AnyNode,
    EndConfig,
    EndNode,
    EndOutput,
    StartConfig,
    StartNode,
)
from app.agent.dsl.types import HANDLE_OUT, START_NODE_ID, FieldDecl, Ref, VarType
from app.agent.enums import AgentKind

GraphShape = Literal["simple", "custom"]

SIMPLE_AGENT_ID = "agent"
SIMPLE_ANSWER_ID = "answer"
SIMPLE_END_ID = "end"
SIMPLE_OUTPUT_NAME = "text"
SIMPLE_ANSWER_TEXT = "{{#agent.text#}}"

CHAT_DEFAULT_QUERY = "{{#start.query#}}"
CHAT_DEFAULT_HISTORY_TURNS = 6
TASK_INPUT_NAME = "input"
TASK_DEFAULT_QUERY = "{{#start.input#}}"


def _simple_end_outputs() -> list[EndOutput]:
    # 每次新建：模型是可变的，不能让多张图共用同一个实例
    return [
        EndOutput(name=SIMPLE_OUTPUT_NAME, value=Ref(ref=(SIMPLE_AGENT_ID, SIMPLE_OUTPUT_NAME)))
    ]


def _tail_id(kind: AgentKind) -> str:
    return SIMPLE_ANSWER_ID if kind == AgentKind.CHAT else SIMPLE_END_ID


def graph_shape(graph: Graph) -> GraphShape:
    """开始节点的输入、智能体节点的配置不限；其余必须和默认草稿的形状一样。"""
    return "simple" if _is_simple(graph) else "custom"


def _is_simple(graph: Graph) -> bool:
    if graph.conversation_variables:
        return False
    tail_id = _tail_id(graph.kind)
    expected_edges = {
        (START_NODE_ID, HANDLE_OUT, SIMPLE_AGENT_ID),
        (SIMPLE_AGENT_ID, HANDLE_OUT, tail_id),
    }
    edges = [(edge.source, edge.source_handle, edge.target) for edge in graph.edges]
    if len(edges) != len(expected_edges) or set(edges) != expected_edges:
        return False
    nodes = {node.id: node for node in graph.nodes}
    if len(graph.nodes) != len(nodes) or set(nodes) != {START_NODE_ID, SIMPLE_AGENT_ID, tail_id}:
        return False
    return (
        isinstance(nodes[START_NODE_ID], StartNode)
        and isinstance(nodes[SIMPLE_AGENT_ID], AgentNode)
        and _is_simple_tail(nodes[tail_id], graph.kind)
    )


def _is_simple_tail(node: AnyNode, kind: AgentKind) -> bool:
    if kind == AgentKind.CHAT:
        return isinstance(node, AnswerNode) and node.config.text == SIMPLE_ANSWER_TEXT
    return isinstance(node, EndNode) and node.config.outputs == _simple_end_outputs()


def _default_tail(kind: AgentKind) -> AnyNode:
    if kind == AgentKind.CHAT:
        config = AnswerConfig(text=SIMPLE_ANSWER_TEXT)
        return AnswerNode(id=SIMPLE_ANSWER_ID, type=NodeType.ANSWER, config=config)
    return EndNode(
        id=SIMPLE_END_ID, type=NodeType.END, config=EndConfig(outputs=_simple_end_outputs())
    )


def default_graph(kind: AgentKind) -> Graph:
    """新建智能体时的默认草稿：简单形状，模型留空，发布前要选；运行框架用能带技能的版本。"""
    if kind == AgentKind.CHAT:
        inputs: list[FieldDecl] = []
        agent = AgentConfig(
            harness=SKILL_HARNESS,
            query=CHAT_DEFAULT_QUERY,
            history_turns=CHAT_DEFAULT_HISTORY_TURNS,
        )
    else:
        inputs = [FieldDecl(name=TASK_INPUT_NAME, type=VarType.STRING, required=True)]
        agent = AgentConfig(harness=SKILL_HARNESS, query=TASK_DEFAULT_QUERY, history_turns=0)
    tail = _default_tail(kind)
    nodes: list[AnyNode] = [
        StartNode(id=START_NODE_ID, type=NodeType.START, config=StartConfig(inputs=inputs)),
        AgentNode(id=SIMPLE_AGENT_ID, type=NodeType.AGENT, config=agent),
        tail,
    ]
    edges = [
        Edge(source=START_NODE_ID, target=SIMPLE_AGENT_ID),
        Edge(source=SIMPLE_AGENT_ID, target=tail.id),
    ]
    return Graph(dsl_version=DSL_VERSION, kind=kind, nodes=nodes, edges=edges)
