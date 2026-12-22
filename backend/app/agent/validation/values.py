"""取值校验（docs/design/agent-v1.md 第 2.1、2.5、2.7、2.10、3.1、3.2 节）：结构校验的最后一步。

schema 里只写上限，没填完的草稿才能保存；必填、下限、名字的格式和重复、只能用于某种类型的字段，
都在这里报。字符串的必填按去掉首尾空白后是否为空判断。FIELD_REQUIRED、FIELD_INVALID 不带参数。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from app.agent.dsl.conditions import Condition, const_matches, takes_right
from app.agent.dsl.graph import Graph
from app.agent.dsl.nodes import (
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
    StartConfig,
    TemplateConfig,
    VariableAssignerConfig,
)
from app.agent.dsl.types import NAME_RE, ConstValue, FieldDecl, ModelSelection, ValueOrRef, VarType
from app.agent.enums import AgentKind
from app.agent.validation.report import Issue, IssueCode, IssueParam, make_issue

__all__ = ["check_values"]

# 下限；上限写在 schema 里（le）
MAX_STEPS_MIN = 1
TOOL_CALLS_MIN = 1
OUTPUT_TOKENS_MIN = 1
RETRY_MIN = 1
RETRY_INTERVAL_MIN_MS = 100


@dataclass(slots=True)
class _Found:
    """一个节点（node_id 为 None 时是整张图）上的问题。"""

    node_id: str | None
    issues: list[Issue] = field(default_factory=list)

    def report(self, code: IssueCode, path: str, **params: IssueParam) -> None:
        self.issues.append(make_issue(code, node_id=self.node_id, path=path, params=params))


def check_values(graph: Graph, kind: AgentKind) -> list[Issue]:
    """会话变量和各节点的配置。图上的 limits 由 structure.py 按传入的范围查。"""
    issues = _conversation_variables(graph, kind)
    for node in graph.nodes:
        found = _Found(node.id)
        config_values = _CONFIG_VALUES.get(node.type)
        if config_values is not None:
            config_values(node.config, kind, found)
        _retry_values(found, node)
        _ref_names(found, node)
        issues.extend(found.issues)
    return issues


# ---------------------------------------------------------------- 共用


def _blank(text: str | None) -> bool:
    return text is None or not text.strip()


def _require_text(found: _Found, path: str, text: str | None) -> None:
    if _blank(text):
        found.report(IssueCode.FIELD_REQUIRED, path)


def _require_items(found: _Found, path: str, items: Sequence[object]) -> None:
    """列表至少要有一项。问题分类的类别数（至少 2 个）在结构校验的第 1 步查。"""
    if not items:
        found.report(IssueCode.FIELD_REQUIRED, path)


def _require_value(found: _Found, path: str, value: ValueOrRef | None) -> None:
    """常量或引用；常量 null 也算没填，要清空请用对应的运算。"""
    if value is None or (isinstance(value, ConstValue) and value.value is None):
        found.report(IssueCode.FIELD_REQUIRED, path)


def _names(
    found: _Found, base: str, names: Sequence[str], reserved: frozenset[str] = frozenset()
) -> None:
    """用户输入的名字：必填、格式（NAME_RE，fullmatch）、保留名、重复的报在后出现的那个上。"""
    seen: set[str] = set()
    for index, name in enumerate(names):
        path = f"{base}/{index}/name"
        if not name:
            found.report(IssueCode.FIELD_REQUIRED, path)
        elif NAME_RE.fullmatch(name) is None:
            found.report(IssueCode.FIELD_INVALID, path)
        elif name in reserved:
            found.report(IssueCode.HANDLE_RESERVED, path, name=name)
        elif name in seen:
            found.report(IssueCode.NAME_DUPLICATE, path, name=name)
        seen.add(name)


def _fields(
    found: _Found,
    base: str,
    fields: Sequence[FieldDecl],
    *,
    allowed: frozenset[VarType],
    reserved: frozenset[str],
) -> None:
    """字段声明（第 3.1 节）：名字，各处限定的类型，options、max_length 只用于 string。"""
    _names(found, base, [item.name for item in fields], reserved)
    for index, decl in enumerate(fields):
        path = f"{base}/{index}"
        is_string = decl.type == VarType.STRING
        if decl.type not in allowed:
            found.report(IssueCode.FIELD_INVALID, f"{path}/type")
        if decl.options and not is_string:
            found.report(IssueCode.FIELD_INVALID, f"{path}/options")
        if decl.max_length is not None and (not is_string or decl.max_length < 1):
            found.report(IssueCode.FIELD_INVALID, f"{path}/max_length")
        if decl.default is not None and not _default_fits(decl, decl.default):
            found.report(IssueCode.FIELD_INVALID, f"{path}/default")


def _default_fits(decl: FieldDecl, default: ConstValue) -> bool:
    value = default.value
    if not const_matches(value, decl.type):
        return False
    if not isinstance(value, str):
        return True
    short_enough = decl.max_length is None or len(value) <= decl.max_length
    return short_enough and (not decl.options or value in decl.options)


def _model(found: _Found, model: ModelSelection, fallbacks: Sequence[str]) -> None:
    """模型发布时必填；temperature、top_p 的下限是 0。"""
    _require_text(found, "/config/model/model_or_route", model.model_or_route)
    params = model.params
    if params.temperature is not None and params.temperature < 0:
        found.report(IssueCode.FIELD_INVALID, "/config/model/params/temperature")
    if params.top_p is not None and params.top_p < 0:
        found.report(IssueCode.FIELD_INVALID, "/config/model/params/top_p")
    for index, item in enumerate(fallbacks):
        _require_text(found, f"/config/fallback_models/{index}", item)


def _history(found: _Found, kind: AgentKind, turns: int) -> None:
    """0–20，只有对话型能大于 0。"""
    if turns < 0 or (kind == AgentKind.TASK and turns > 0):
        found.report(IssueCode.FIELD_INVALID, "/config/history_turns")


# ---------------------------------------------------------------- 各节点


def _start_values(config: StartConfig, kind: AgentKind, found: _Found) -> None:
    _fields(
        found,
        "/config/inputs",
        config.inputs,
        allowed=START_INPUT_TYPES,
        reserved=START_RESERVED_INPUT_NAMES,
    )


def _agent_values(config: AgentConfig, kind: AgentKind, found: _Found) -> None:
    _model(found, config.model, config.fallback_models)
    _require_text(found, "/config/query", config.query)
    if config.knowledge is not None:
        _knowledge_values(found, config.knowledge)
    _history(found, kind, config.history_turns)
    _agent_limits(found, config.limits)


def _knowledge_values(found: _Found, knowledge: AgentKnowledge) -> None:
    _require_items(found, "/config/knowledge/kb_ids", knowledge.kb_ids)
    policy = knowledge.no_hit_policy
    if isinstance(policy, NoHitFixedReply):
        _require_text(found, "/config/knowledge/no_hit_policy/text", policy.text)


def _agent_limits(found: _Found, limits: AgentLimits) -> None:
    pairs = (
        ("max_steps", limits.max_steps, MAX_STEPS_MIN),
        ("max_tool_calls", limits.max_tool_calls, TOOL_CALLS_MIN),
        ("max_output_tokens", limits.max_output_tokens, OUTPUT_TOKENS_MIN),
    )
    for name, value, minimum in pairs:
        if value < minimum:
            found.report(IssueCode.FIELD_INVALID, f"/config/limits/{name}")


def _llm_values(config: LlmConfig, kind: AgentKind, found: _Found) -> None:
    _model(found, config.model, config.fallback_models)
    _require_text(found, "/config/prompt", config.prompt)
    _history(found, kind, config.history_turns)
    if config.max_output_tokens < OUTPUT_TOKENS_MIN:
        found.report(IssueCode.FIELD_INVALID, "/config/max_output_tokens")
    response = config.response_format
    if isinstance(response, JsonResponseFormat):
        base = "/config/response_format/fields"
        _require_items(found, base, response.fields)
        _fields(
            found,
            base,
            response.fields,
            allowed=LLM_JSON_FIELD_TYPES,
            reserved=LLM_JSON_RESERVED_NAMES,
        )


def _knowledge_retrieval_values(
    config: KnowledgeRetrievalConfig, kind: AgentKind, found: _Found
) -> None:
    _require_text(found, "/config/query", config.query)
    _require_items(found, "/config/kb_ids", config.kb_ids)


def _if_else_values(config: IfElseConfig, kind: AgentKind, found: _Found) -> None:
    _require_items(found, "/config/cases", config.cases)
    for index, case in enumerate(config.cases):
        _condition_values(found, f"/config/cases/{index}/condition", case.condition)


def _condition_values(found: _Found, path: str, condition: Condition) -> None:
    """每行要有左边和运算符；有右边的运算符要填右边，一元运算符不能带右边（第 2.7 节）。"""
    _require_items(found, f"{path}/items", condition.items)
    for index, item in enumerate(condition.items):
        base = f"{path}/items/{index}"
        if item.left is None:
            found.report(IssueCode.FIELD_REQUIRED, f"{base}/left")
        if item.op is None:
            found.report(IssueCode.FIELD_REQUIRED, f"{base}/op")
        elif takes_right(item.op):
            _require_value(found, f"{base}/right", item.right)
        elif item.right is not None:
            found.report(IssueCode.FIELD_INVALID, f"{base}/right")


def _question_classifier_values(
    config: QuestionClassifierConfig, kind: AgentKind, found: _Found
) -> None:
    # 类别的 id 和个数决定出口，在结构校验的第 1 步查
    _model(found, config.model, ())
    _require_text(found, "/config/query", config.query)
    for index, item in enumerate(config.classes):
        _require_text(found, f"/config/classes/{index}/name", item.name)
    _history(found, kind, config.history_turns)


def _parameter_extractor_values(
    config: ParameterExtractorConfig, kind: AgentKind, found: _Found
) -> None:
    _model(found, config.model, ())
    _require_text(found, "/config/query", config.query)
    base = "/config/parameters"
    _require_items(found, base, config.parameters)
    _fields(
        found, base, config.parameters, allowed=PARAMETER_TYPES, reserved=PARAMETER_RESERVED_NAMES
    )


def _template_values(config: TemplateConfig, kind: AgentKind, found: _Found) -> None:
    _require_text(found, "/config/template", config.template)


def _variable_assigner_values(
    config: VariableAssignerConfig, kind: AgentKind, found: _Found
) -> None:
    """会话变量名的格式在这里查，存不存在、append 用在不在数组上由引用校验查。"""
    _require_items(found, "/config/items", config.items)
    for index, item in enumerate(config.items):
        base = f"/config/items/{index}"
        if not item.variable:
            found.report(IssueCode.FIELD_REQUIRED, f"{base}/variable")
        elif NAME_RE.fullmatch(item.variable) is None:
            found.report(IssueCode.FIELD_INVALID, f"{base}/variable")
        if item.op != "clear":
            _require_value(found, f"{base}/value", item.value)
        elif item.value is not None:
            found.report(IssueCode.FIELD_INVALID, f"{base}/value")


def _answer_values(config: AnswerConfig, kind: AgentKind, found: _Found) -> None:
    _require_text(found, "/config/text", config.text)


def _end_values(config: EndConfig, kind: AgentKind, found: _Found) -> None:
    _require_items(found, "/config/outputs", config.outputs)
    _names(found, "/config/outputs", [item.name for item in config.outputs])
    for index, item in enumerate(config.outputs):
        if item.value is None:
            found.report(IssueCode.FIELD_REQUIRED, f"/config/outputs/{index}/value")


_CONFIG_VALUES: Mapping[NodeType, Callable[[Any, AgentKind, _Found], None]] = MappingProxyType(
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
    }
)


# ---------------------------------------------------------------- 节点的公共部分与整张图


def _retry_values(found: _Found, node: AnyNode) -> None:
    """重试的下限（第 2.8 节）。M2.1 带 retry 在第 1 步就报 FEATURE_UNAVAILABLE，走不到这里。"""
    policy = node.error_policy
    retry = None if policy is None else policy.retry
    if retry is None:
        return
    if retry.max_retries < RETRY_MIN:
        found.report(IssueCode.FIELD_INVALID, "/error_policy/retry/max_retries")
    if retry.interval_ms < RETRY_INTERVAL_MIN_MS:
        found.report(IssueCode.FIELD_INVALID, "/error_policy/retry/interval_ms")


def _ref_names(found: _Found, node: AnyNode) -> None:
    """Ref 的第二段是用户输入的名字，schema 只限了长度。"""
    for site in NODE_SPECS[node.type].ref_sites(node.config):
        if NAME_RE.fullmatch(site.ref.name) is None:
            found.report(IssueCode.FIELD_INVALID, site.path)


def _conversation_variables(graph: Graph, kind: AgentKind) -> list[Issue]:
    """只有对话型能声明；名字同字段声明，默认值要符合类型。"""
    found = _Found(None)
    variables = graph.conversation_variables
    if kind != AgentKind.CHAT:
        if variables:
            found.report(IssueCode.FIELD_INVALID, "/conversation_variables")
        return found.issues
    _names(found, "/conversation_variables", [item.name for item in variables])
    for index, item in enumerate(variables):
        if item.default is not None and not const_matches(item.default.value, item.type):
            found.report(IssueCode.FIELD_INVALID, f"/conversation_variables/{index}/default")
    return found.issues
