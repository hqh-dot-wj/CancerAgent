"""取值校验（docs/design/agent-v1.md 第 2.1、2.5、2.7、2.10、3.1–3.3 节）：结构校验的最后一步。

schema 里只写上限，没填完的草稿才能保存；必填、下限、名字的格式和重复、只能用于某种类型的字段，
都在这里报。字符串的必填按去掉首尾空白后是否为空判断。FIELD_REQUIRED、FIELD_INVALID 不带参数。
工具、人工输入、HTTP 请求、代码的规则在各自的文件里（tools.py、human_input.py、http.py、code.py），
迭代、循环、聚合、子流程的在 flow_values.py，错误策略的在 policy.py；共用的小工具在 common.py。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType
from typing import Any

from app.agent.dsl.conditions import const_matches
from app.agent.dsl.graph import Graph
from app.agent.dsl.nodes import (
    AGENT_HARNESS,
    LLM_JSON_FIELD_TYPES,
    LLM_JSON_RESERVED_NAMES,
    NODE_SPECS,
    PARAMETER_RESERVED_NAMES,
    PARAMETER_TYPES,
    START_INPUT_TYPES,
    START_RESERVED_INPUT_NAMES,
    AgentConfig,
    AgentKnowledge,
    AgentLimits,
    AnswerConfig,
    AnyNode,
    EndConfig,
    IfElseConfig,
    JsonResponseFormat,
    KnowledgeRetrievalConfig,
    LlmConfig,
    NodeType,
    NoHitFixedReply,
    ParameterExtractorConfig,
    QuestionClassifierConfig,
    SkillConfig,
    StartConfig,
    TemplateConfig,
    VariableAssignerConfig,
)
from app.agent.dsl.nodes.skill import SKILL_BINDING_PATH, SKILL_INSTRUCTION_PATH
from app.agent.dsl.types import NAME_RE, ModelSelection
from app.agent.enums import AgentKind
from app.agent.validation.code import code_values
from app.agent.validation.common import (
    Found,
    check_fields,
    check_names,
    condition_values,
    require_items,
    require_text,
    require_value,
)
from app.agent.validation.flow_values import (
    aggregator_values,
    iteration_values,
    loop_values,
    subflow_values,
)
from app.agent.validation.http import http_request_values
from app.agent.validation.human_input import human_input_values
from app.agent.validation.policy import policy_values
from app.agent.validation.report import Issue, IssueCode
from app.agent.validation.tools import (
    BINDING_IDS_PATH,
    SKILL_BINDING_IDS_PATH,
    agent_binding_values,
    tool_values,
)

__all__ = ["check_values"]

# 下限；上限写在 schema 里（le）
MAX_STEPS_MIN = 1
TOOL_CALLS_MIN = 1
OUTPUT_TOKENS_MIN = 1


def check_values(graph: Graph, kind: AgentKind) -> list[Issue]:
    """会话变量和各节点的配置。图上的 limits 由 structure.py 按传入的范围查。"""
    issues = _conversation_variables(graph, kind)
    for node in graph.nodes:
        found = Found(node.id)
        config_values = _CONFIG_VALUES.get(node.type)
        if config_values is not None:
            config_values(node.config, kind, found)
        policy_values(found, node, kind)
        _ref_names(found, node)
        issues.extend(found.issues)
    return issues


# ---------------------------------------------------------------- 共用


def _model(found: Found, model: ModelSelection, fallbacks: Sequence[str]) -> None:
    """模型发布时必填；temperature、top_p 的下限是 0。"""
    require_text(found, "/config/model/model_or_route", model.model_or_route)
    params = model.params
    if params.temperature is not None and params.temperature < 0:
        found.report(IssueCode.FIELD_INVALID, "/config/model/params/temperature")
    if params.top_p is not None and params.top_p < 0:
        found.report(IssueCode.FIELD_INVALID, "/config/model/params/top_p")
    for index, item in enumerate(fallbacks):
        require_text(found, f"/config/fallback_models/{index}", item)


def _history(found: Found, kind: AgentKind, turns: int) -> None:
    """0–20，只有对话型能大于 0。"""
    if turns < 0 or (kind == AgentKind.TASK and turns > 0):
        found.report(IssueCode.FIELD_INVALID, "/config/history_turns")


# ---------------------------------------------------------------- 各节点


def _start_values(config: StartConfig, kind: AgentKind, found: Found) -> None:
    check_fields(
        found,
        "/config/inputs",
        config.inputs,
        allowed=START_INPUT_TYPES,
        reserved=START_RESERVED_INPUT_NAMES,
    )


def _agent_values(config: AgentConfig, kind: AgentKind, found: Found) -> None:
    _model(found, config.model, config.fallback_models)
    require_text(found, "/config/query", config.query)
    if config.knowledge is not None:
        _knowledge_values(found, config.knowledge)
    _history(found, kind, config.history_turns)
    _agent_limits(found, config.limits)
    agent_binding_values(found, BINDING_IDS_PATH, config.tool_binding_ids)
    agent_binding_values(found, SKILL_BINDING_IDS_PATH, config.skill_binding_ids)
    if config.skill_binding_ids and config.harness == AGENT_HARNESS:
        found.report(IssueCode.HARNESS_UNSUPPORTED, "/config/harness")


def _knowledge_values(found: Found, knowledge: AgentKnowledge) -> None:
    require_items(found, "/config/knowledge/kb_ids", knowledge.kb_ids)
    policy = knowledge.no_hit_policy
    if isinstance(policy, NoHitFixedReply):
        require_text(found, "/config/knowledge/no_hit_policy/text", policy.text)


def _agent_limits(found: Found, limits: AgentLimits) -> None:
    pairs = (
        ("max_steps", limits.max_steps, MAX_STEPS_MIN),
        ("max_tool_calls", limits.max_tool_calls, TOOL_CALLS_MIN),
        ("max_output_tokens", limits.max_output_tokens, OUTPUT_TOKENS_MIN),
    )
    for name, value, minimum in pairs:
        if value < minimum:
            found.report(IssueCode.FIELD_INVALID, f"/config/limits/{name}")


def _llm_values(config: LlmConfig, kind: AgentKind, found: Found) -> None:
    _model(found, config.model, config.fallback_models)
    require_text(found, "/config/prompt", config.prompt)
    _history(found, kind, config.history_turns)
    if config.max_output_tokens < OUTPUT_TOKENS_MIN:
        found.report(IssueCode.FIELD_INVALID, "/config/max_output_tokens")
    response = config.response_format
    if isinstance(response, JsonResponseFormat):
        base = "/config/response_format/fields"
        require_items(found, base, response.fields)
        check_fields(
            found,
            base,
            response.fields,
            allowed=LLM_JSON_FIELD_TYPES,
            reserved=LLM_JSON_RESERVED_NAMES,
        )


def _skill_values(config: SkillConfig, kind: AgentKind, found: Found) -> None:
    """结构化输出的字段规则同大模型节点；字段都在 data 里，不和别的输出重名，没有保留名。"""
    require_text(found, SKILL_BINDING_PATH, config.skill_binding_id)
    _model(found, config.model, ())
    require_text(found, SKILL_INSTRUCTION_PATH, config.instruction)
    _agent_limits(found, config.limits)
    if config.output_schema is not None:
        base, fields = "/config/output_schema/fields", config.output_schema.fields
        require_items(found, base, fields)
        check_fields(found, base, fields, allowed=LLM_JSON_FIELD_TYPES, reserved=frozenset())


def _knowledge_retrieval_values(
    config: KnowledgeRetrievalConfig, kind: AgentKind, found: Found
) -> None:
    require_text(found, "/config/query", config.query)
    require_items(found, "/config/kb_ids", config.kb_ids)


def _if_else_values(config: IfElseConfig, kind: AgentKind, found: Found) -> None:
    require_items(found, "/config/cases", config.cases)
    for index, case in enumerate(config.cases):
        condition_values(found, f"/config/cases/{index}/condition", case.condition)


def _question_classifier_values(
    config: QuestionClassifierConfig, kind: AgentKind, found: Found
) -> None:
    # 类别的 id 和个数决定出口，在结构校验的第 1 步查
    _model(found, config.model, ())
    require_text(found, "/config/query", config.query)
    for index, item in enumerate(config.classes):
        require_text(found, f"/config/classes/{index}/name", item.name)
    _history(found, kind, config.history_turns)


def _parameter_extractor_values(
    config: ParameterExtractorConfig, kind: AgentKind, found: Found
) -> None:
    _model(found, config.model, ())
    require_text(found, "/config/query", config.query)
    base = "/config/parameters"
    require_items(found, base, config.parameters)
    check_fields(
        found, base, config.parameters, allowed=PARAMETER_TYPES, reserved=PARAMETER_RESERVED_NAMES
    )


def _template_values(config: TemplateConfig, kind: AgentKind, found: Found) -> None:
    require_text(found, "/config/template", config.template)


def _variable_assigner_values(
    config: VariableAssignerConfig, kind: AgentKind, found: Found
) -> None:
    """会话变量名的格式在这里查，存不存在、append 用在不在数组上由引用校验查。"""
    require_items(found, "/config/items", config.items)
    for index, item in enumerate(config.items):
        base = f"/config/items/{index}"
        if not item.variable:
            found.report(IssueCode.FIELD_REQUIRED, f"{base}/variable")
        elif NAME_RE.fullmatch(item.variable) is None:
            found.report(IssueCode.FIELD_INVALID, f"{base}/variable")
        if item.op != "clear":
            require_value(found, f"{base}/value", item.value)
        elif item.value is not None:
            found.report(IssueCode.FIELD_INVALID, f"{base}/value")


def _answer_values(config: AnswerConfig, kind: AgentKind, found: Found) -> None:
    require_text(found, "/config/text", config.text)


def _end_values(config: EndConfig, kind: AgentKind, found: Found) -> None:
    require_items(found, "/config/outputs", config.outputs)
    check_names(found, "/config/outputs", [item.name for item in config.outputs])
    for index, item in enumerate(config.outputs):
        if item.value is None:
            found.report(IssueCode.FIELD_REQUIRED, f"/config/outputs/{index}/value")


_CONFIG_VALUES: Mapping[NodeType, Callable[[Any, AgentKind, Found], None]] = MappingProxyType(
    {
        NodeType.START: _start_values,
        NodeType.AGENT: _agent_values,
        NodeType.LLM: _llm_values,
        NodeType.KNOWLEDGE_RETRIEVAL: _knowledge_retrieval_values,
        NodeType.IF_ELSE: _if_else_values,
        NodeType.QUESTION_CLASSIFIER: _question_classifier_values,
        NodeType.PARAMETER_EXTRACTOR: _parameter_extractor_values,
        NodeType.TEMPLATE: _template_values,
        NodeType.VARIABLE_ASSIGNER: _variable_assigner_values,
        NodeType.ANSWER: _answer_values,
        NodeType.END: _end_values,
        NodeType.TOOL: tool_values,
        NodeType.HUMAN_INPUT: human_input_values,
        NodeType.HTTP_REQUEST: http_request_values,
        NodeType.ITERATION: iteration_values,
        NodeType.LOOP: loop_values,
        NodeType.AGGREGATOR: aggregator_values,
        NodeType.SUBFLOW: subflow_values,
        NodeType.CODE: code_values,
        NodeType.SKILL: _skill_values,
    }
)


# ---------------------------------------------------------------- 节点的公共部分与整张图


def _ref_names(found: Found, node: AnyNode) -> None:
    """Ref 的第二段是用户输入的名字，schema 只限了长度；容器每轮跑完时取值的引用也一样。"""
    spec = NODE_SPECS[node.type]
    body = () if spec.body_ref_sites is None else spec.body_ref_sites(node.config)
    for site in (*spec.ref_sites(node.config), *body):
        if NAME_RE.fullmatch(site.ref.name) is None:
            found.report(IssueCode.FIELD_INVALID, site.path)


def _conversation_variables(graph: Graph, kind: AgentKind) -> list[Issue]:
    """只有对话型能声明；名字同字段声明，默认值要符合类型。"""
    found = Found(None)
    variables = graph.conversation_variables
    if kind != AgentKind.CHAT:
        if variables:
            found.report(IssueCode.FIELD_INVALID, "/conversation_variables")
        return found.issues
    check_names(found, "/conversation_variables", [item.name for item in variables])
    for index, item in enumerate(variables):
        if item.default is not None and not const_matches(item.default.value, item.type):
            found.report(IssueCode.FIELD_INVALID, f"/conversation_variables/{index}/default")
    return found.issues
