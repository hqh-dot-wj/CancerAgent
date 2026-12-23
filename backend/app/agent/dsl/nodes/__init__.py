"""节点注册表（docs/design/agent-v1.md 第 3、10.1、13 节）。

NODE_SPECS 是后端判断节点的唯一来源：结构校验看可用的里程碑和能用在哪种智能体里，
引用校验看输出、引用和模板的位置，执行计划看出口和输出。
前端的注册表按同一套规则推导，两边一致靠第 21 节的共用样例保证。
加一种节点：新建 nodes/<type>.py 定义配置、节点和规格，再在这里登记到 AnyNode 和 NODE_SPECS。
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Annotated, Any

from pydantic import Field

from app.agent.dsl.node_base import (
    CONTAINER_FORBIDDEN_TYPES,
    CONTAINER_INDEX,
    CONTAINER_TYPES,
    FAILURE_OUTPUTS,
    MILESTONES,
    Milestone,
    NodeSpec,
    NodeType,
    OutputDecl,
    RefSite,
    TemplateSite,
    TypeOf,
)
from app.agent.dsl.nodes.agent import (
    AGENT_HARNESS,
    AGENT_SPEC,
    AGENT_TOOLS_MAX,
    SKILL_HARNESS,
    AgentConfig,
    AgentHarness,
    AgentKnowledge,
    AgentLimits,
    AgentNode,
    AgentTool,
    NoHitAllowModel,
    NoHitFixedReply,
    NoHitPolicy,
)
from app.agent.dsl.nodes.aggregator import (
    AGGREGATOR_REFS_MIN,
    AGGREGATOR_SPEC,
    AggregateMode,
    AggregatorConfig,
    AggregatorGroup,
    AggregatorNode,
)
from app.agent.dsl.nodes.answer import ANSWER_SPEC, AnswerConfig, AnswerNode
from app.agent.dsl.nodes.code import (
    CODE_OUTPUT_FILE_TYPES,
    CODE_SPEC,
    CodeConfig,
    CodeInput,
    CodeNode,
    CodeOutput,
)
from app.agent.dsl.nodes.end import END_SPEC, EndConfig, EndNode, EndOutput
from app.agent.dsl.nodes.http_request import (
    HTTP_REQUEST_SPEC,
    HttpAuth,
    HttpAuthCredential,
    HttpAuthNone,
    HttpBody,
    HttpPair,
    HttpRequestConfig,
    HttpRequestNode,
)
from app.agent.dsl.nodes.human_input import (
    HUMAN_INPUT_FIELD_TYPES,
    HUMAN_INPUT_RESERVED_NAMES,
    HUMAN_INPUT_SPEC,
    HumanInputAction,
    HumanInputConfig,
    HumanInputField,
    HumanInputNode,
)
from app.agent.dsl.nodes.if_else import IF_ELSE_SPEC, IfElseCase, IfElseConfig, IfElseNode
from app.agent.dsl.nodes.iteration import (
    ITERATION_ITEM,
    ITERATION_ITEMS_MAX,
    ITERATION_OUTPUT,
    ITERATION_SPEC,
    IterationConfig,
    IterationNode,
    OnItemError,
)
from app.agent.dsl.nodes.knowledge_retrieval import (
    KNOWLEDGE_RETRIEVAL_SPEC,
    KnowledgeRetrievalConfig,
    KnowledgeRetrievalNode,
)
from app.agent.dsl.nodes.llm import (
    LLM_JSON_FIELD_TYPES,
    LLM_JSON_RESERVED_NAMES,
    LLM_SPEC,
    JsonResponseFormat,
    LlmConfig,
    LlmNode,
    ResponseFormat,
    TextResponseFormat,
)
from app.agent.dsl.nodes.loop import (
    LOOP_ITERATIONS_OUTPUT,
    LOOP_RESERVED_NAMES,
    LOOP_SPEC,
    LOOP_VARIABLE_TYPES,
    LoopConfig,
    LoopNode,
    LoopUpdate,
    LoopVariable,
)
from app.agent.dsl.nodes.parameter_extractor import (
    PARAMETER_EXTRACTOR_SPEC,
    PARAMETER_RESERVED_NAMES,
    PARAMETER_TYPES,
    ParameterExtractorConfig,
    ParameterExtractorNode,
)
from app.agent.dsl.nodes.question_classifier import (
    QUESTION_CLASSIFIER_SPEC,
    QuestionClass,
    QuestionClassifierConfig,
    QuestionClassifierNode,
)
from app.agent.dsl.nodes.skill import (
    SKILL_SPEC,
    SkillConfig,
    SkillLimits,
    SkillNode,
    SkillOutputSchema,
)
from app.agent.dsl.nodes.start import (
    START_INPUT_TYPES,
    START_RESERVED_INPUT_NAMES,
    START_SPEC,
    StartConfig,
    StartNode,
)
from app.agent.dsl.nodes.subflow import (
    SUBFLOW_QUERY_INPUT,
    SUBFLOW_SPEC,
    SUBFLOW_TEXT_OUTPUT,
    SubflowConfig,
    SubflowNode,
    SubflowOutputField,
)
from app.agent.dsl.nodes.template import TEMPLATE_SPEC, TemplateConfig, TemplateNode
from app.agent.dsl.nodes.tool import (
    TOOL_RESERVED_OUTPUT_NAMES,
    TOOL_SPEC,
    ToolConfig,
    ToolNode,
    ToolOutputField,
)
from app.agent.dsl.nodes.variable_assigner import (
    VARIABLE_ASSIGNER_SPEC,
    AssignOp,
    VariableAssignerConfig,
    VariableAssignerNode,
    VariableAssignment,
)
from app.agent.dsl.types import HANDLE_ERROR

__all__ = [
    "AGENT_HARNESS",
    "AGENT_TOOLS_MAX",
    "AGGREGATOR_REFS_MIN",
    "CONTAINER_FORBIDDEN_TYPES",
    "CONTAINER_INDEX",
    "CONTAINER_TYPES",
    "CURRENT_MILESTONE",
    "FAILURE_OUTPUTS",
    "HUMAN_INPUT_FIELD_TYPES",
    "HUMAN_INPUT_RESERVED_NAMES",
    "ITERATION_ITEM",
    "ITERATION_ITEMS_MAX",
    "ITERATION_OUTPUT",
    "LLM_JSON_FIELD_TYPES",
    "LLM_JSON_RESERVED_NAMES",
    "LOOP_ITERATIONS_OUTPUT",
    "LOOP_RESERVED_NAMES",
    "LOOP_VARIABLE_TYPES",
    "CODE_OUTPUT_FILE_TYPES",
    "MILESTONES",
    "NODE_SPECS",
    "PARAMETER_RESERVED_NAMES",
    "PARAMETER_TYPES",
    "SKILL_HARNESS",
    "START_INPUT_TYPES",
    "START_RESERVED_INPUT_NAMES",
    "SUBFLOW_QUERY_INPUT",
    "SUBFLOW_TEXT_OUTPUT",
    "TOOL_RESERVED_OUTPUT_NAMES",
    "AgentConfig",
    "AgentHarness",
    "AgentKnowledge",
    "AgentLimits",
    "AgentNode",
    "AgentTool",
    "AggregateMode",
    "AggregatorConfig",
    "AggregatorGroup",
    "AggregatorNode",
    "AnswerConfig",
    "AnswerNode",
    "AnyNode",
    "AssignOp",
    "EndConfig",
    "EndNode",
    "EndOutput",
    "HttpAuth",
    "HttpAuthCredential",
    "HttpAuthNone",
    "HttpBody",
    "HttpPair",
    "CodeConfig",
    "CodeInput",
    "CodeNode",
    "CodeOutput",
    "HttpRequestConfig",
    "HttpRequestNode",
    "HumanInputAction",
    "HumanInputConfig",
    "HumanInputField",
    "HumanInputNode",
    "IfElseCase",
    "IfElseConfig",
    "IfElseNode",
    "IterationConfig",
    "IterationNode",
    "JsonResponseFormat",
    "KnowledgeRetrievalConfig",
    "KnowledgeRetrievalNode",
    "LlmConfig",
    "LlmNode",
    "LoopConfig",
    "LoopNode",
    "LoopUpdate",
    "LoopVariable",
    "Milestone",
    "NoHitAllowModel",
    "NoHitFixedReply",
    "NoHitPolicy",
    "NodeSpec",
    "NodeType",
    "OnItemError",
    "OutputDecl",
    "ParameterExtractorConfig",
    "ParameterExtractorNode",
    "QuestionClass",
    "QuestionClassifierConfig",
    "QuestionClassifierNode",
    "RefSite",
    "ResponseFormat",
    "SkillConfig",
    "SkillLimits",
    "SkillNode",
    "SkillOutputSchema",
    "StartConfig",
    "StartNode",
    "SubflowConfig",
    "SubflowNode",
    "SubflowOutputField",
    "TemplateConfig",
    "TemplateNode",
    "TemplateSite",
    "TextResponseFormat",
    "ToolConfig",
    "ToolNode",
    "ToolOutputField",
    "TypeOf",
    "VariableAssignerConfig",
    "VariableAssignerNode",
    "VariableAssignment",
    "milestone_reached",
    "node_handles",
]

CURRENT_MILESTONE: Milestone = "M4"

type AnyNode = Annotated[
    StartNode
    | AgentNode
    | LlmNode
    | KnowledgeRetrievalNode
    | IfElseNode
    | QuestionClassifierNode
    | ParameterExtractorNode
    | TemplateNode
    | VariableAssignerNode
    | AnswerNode
    | EndNode
    | ToolNode
    | HumanInputNode
    | HttpRequestNode
    | IterationNode
    | LoopNode
    | AggregatorNode
    | SubflowNode
    | CodeNode
    | SkillNode,
    Field(discriminator="type"),
]

NODE_SPECS: Mapping[NodeType, NodeSpec[Any]] = MappingProxyType(
    {
        spec.type: spec
        for spec in (
            START_SPEC,
            AGENT_SPEC,
            LLM_SPEC,
            KNOWLEDGE_RETRIEVAL_SPEC,
            IF_ELSE_SPEC,
            QUESTION_CLASSIFIER_SPEC,
            PARAMETER_EXTRACTOR_SPEC,
            TEMPLATE_SPEC,
            VARIABLE_ASSIGNER_SPEC,
            ANSWER_SPEC,
            END_SPEC,
            TOOL_SPEC,
            HUMAN_INPUT_SPEC,
            HTTP_REQUEST_SPEC,
            ITERATION_SPEC,
            LOOP_SPEC,
            AGGREGATOR_SPEC,
            SUBFLOW_SPEC,
            CODE_SPEC,
            SKILL_SPEC,
        )
    }
)


def milestone_reached(milestone: Milestone, current: Milestone | None = None) -> bool:
    """milestone 是否已经到了；current 不传时用 CURRENT_MILESTONE。"""
    reached = CURRENT_MILESTONE if current is None else current
    return MILESTONES.index(milestone) <= MILESTONES.index(reached)


def node_handles(node: AnyNode) -> tuple[str, ...]:
    """节点的全部出口：配置推出的，加上选了失败分支时的 error（第 2.3 节）。"""
    spec = NODE_SPECS[node.type]
    handles = spec.handles(node.config)
    policy = node.error_policy
    if spec.supports_error_policy and policy is not None and policy.on_error == "fail_branch":
        return (*handles, HANDLE_ERROR)
    return handles
