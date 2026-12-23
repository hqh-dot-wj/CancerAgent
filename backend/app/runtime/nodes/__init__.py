"""节点执行器的注册表：节点类型 → 执行器（docs/design/agent-v1.md 第 10.2、14.4 节）。

执行器无状态，整个进程共用一个实例。
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from app.agent.dsl import NodeType
from app.runtime.engine.context import NodeExecutor
from app.runtime.nodes.agent import AgentExecutor
from app.runtime.nodes.aggregator import AggregatorExecutor
from app.runtime.nodes.answer import AnswerExecutor
from app.runtime.nodes.code import CodeExecutor
from app.runtime.nodes.end import EndExecutor
from app.runtime.nodes.http_request import HttpRequestExecutor
from app.runtime.nodes.human_input import HumanInputExecutor
from app.runtime.nodes.if_else import IfElseExecutor
from app.runtime.nodes.iteration import IterationExecutor
from app.runtime.nodes.knowledge_retrieval import KnowledgeRetrievalExecutor
from app.runtime.nodes.llm import LlmExecutor
from app.runtime.nodes.loop import LoopExecutor
from app.runtime.nodes.parameter_extractor import ParameterExtractorExecutor
from app.runtime.nodes.question_classifier import QuestionClassifierExecutor
from app.runtime.nodes.skill import SkillExecutor
from app.runtime.nodes.start import StartExecutor
from app.runtime.nodes.subflow import SubflowExecutor
from app.runtime.nodes.template import TemplateExecutor
from app.runtime.nodes.tool import ToolExecutor
from app.runtime.nodes.variable_assigner import VariableAssignerExecutor

EXECUTORS: Mapping[NodeType, NodeExecutor] = MappingProxyType(
    {
        NodeType.START: StartExecutor(),
        NodeType.IF_ELSE: IfElseExecutor(),
        NodeType.TEMPLATE: TemplateExecutor(),
        NodeType.VARIABLE_ASSIGNER: VariableAssignerExecutor(),
        NodeType.ANSWER: AnswerExecutor(),
        NodeType.END: EndExecutor(),
        NodeType.AGENT: AgentExecutor(),
        NodeType.LLM: LlmExecutor(),
        NodeType.QUESTION_CLASSIFIER: QuestionClassifierExecutor(),
        NodeType.PARAMETER_EXTRACTOR: ParameterExtractorExecutor(),
        NodeType.KNOWLEDGE_RETRIEVAL: KnowledgeRetrievalExecutor(),
        NodeType.TOOL: ToolExecutor(),
        NodeType.HUMAN_INPUT: HumanInputExecutor(),
        NodeType.HTTP_REQUEST: HttpRequestExecutor(),
        NodeType.ITERATION: IterationExecutor(),
        NodeType.LOOP: LoopExecutor(),
        NodeType.AGGREGATOR: AggregatorExecutor(),
        NodeType.SUBFLOW: SubflowExecutor(),
        NodeType.CODE: CodeExecutor(),
        NodeType.SKILL: SkillExecutor(),
    }
)


def executor_for(node_type: NodeType) -> NodeExecutor:
    """没有执行器的类型说明快照里混进了当前版本不认识的节点，是程序错误。"""
    try:
        return EXECUTORS[node_type]
    except KeyError:
        raise RuntimeError(f"节点类型没有执行器：{node_type}") from None
