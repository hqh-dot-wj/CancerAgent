"""DSL 节点模型与节点注册表（docs/design/agent-v1.md 第 2.2–2.8、3.2、13.2 节）。

每种节点能解析，未知类型和未知字段被拒；默认值；草稿里没填完的配置也能存；
NODE_SPECS 的出口、输出、引用位置和模板位置符合第 3.2 节。
"""

from __future__ import annotations

import copy
from typing import Any

import pytest
from pydantic import TypeAdapter, ValidationError

from app.agent.dsl import (
    AGENT_HARNESS,
    BOTH_KINDS,
    CHAT_ONLY,
    CURRENT_MILESTONE,
    HANDLE_ELSE,
    HANDLE_ERROR,
    HANDLE_OUT,
    NODE_ID_RE,
    NODE_SPECS,
    OPERATORS_BY_TYPE,
    TASK_ONLY,
    TEMPLATE_MAX_LENGTH,
    AgentConfig,
    AgentKnowledge,
    AgentNode,
    AnyNode,
    CompareOp,
    Condition,
    ConditionItem,
    ConstValue,
    Edge,
    ErrorPolicy,
    FieldDecl,
    JsonResponseFormat,
    LlmConfig,
    NodeType,
    NoHitAllowModel,
    NoHitFixedReply,
    OutputDecl,
    Ref,
    RetryPolicy,
    VariableAssignment,
    VarType,
    array_of,
    element_of,
    milestone_reached,
    node_handles,
)
from app.agent.dsl.node_base import NodeSpec
from app.agent.dsl.types import ValueOrRef
from app.agent.enums import AgentKind

pytestmark = pytest.mark.unit

NODE = TypeAdapter[Any](AnyNode)
VALUE_OR_REF = TypeAdapter[Any](ValueOrRef)

# 每种节点一份带典型配置的样例，后面的出口、输出和引用位置都按它断言
SAMPLES: dict[NodeType, dict[str, Any]] = {
    NodeType.START: {
        "id": "start",
        "type": "start",
        "config": {
            "inputs": [
                {"name": "city", "type": "string", "required": True, "options": ["北京", "上海"]},
                {"name": "", "type": "number"},  # 正在填写、名字还空着
            ]
        },
    },
    NodeType.AGENT: {
        "id": "agent",
        "type": "agent",
        "title": "售前助手",
        "config": {
            "model": {"model_or_route": "@default/chat", "params": {"temperature": 0.3}},
            "fallback_models": ["mdl_backup"],
            "system_prompt": "你在帮 {{#sys.user_name#}} 答题",
            "query": "{{#start.query#}}",
            "context": {"ref": ["kb", "result"]},
            "knowledge": {
                "kb_ids": ["0193a1b2-0000-7000-8000-000000000001"],
                "query": "  {{#start.query#}}  ",
                "options": {"top_n": 3},
                "no_hit_policy": {"mode": "allow_model"},
            },
            "history_turns": 6,
            "limits": {"max_steps": 4},
        },
    },
    NodeType.LLM: {
        "id": "llm",
        "type": "llm",
        "config": {
            "system_prompt": "只输出 JSON",
            "prompt": "{{#start.query#}}",
            "response_format": {
                "kind": "json",
                "fields": [{"name": "score", "type": "number"}, {"name": "tags", "type": "object"}],
            },
        },
    },
    NodeType.KNOWLEDGE_RETRIEVAL: {
        "id": "kb",
        "type": "knowledge_retrieval",
        "config": {"query": "{{#start.query#}}", "kb_ids": ["k1"], "options": {"rerank": False}},
    },
    NodeType.IF_ELSE: {
        "id": "if_1",
        "type": "if_else",
        "config": {
            "cases": [
                {
                    "id": "refund",
                    "condition": {
                        "logic": "and",
                        "items": [
                            {
                                "left": {"ref": ["cls", "class_id"]},
                                "op": "eq",
                                "right": {"value": "refund"},
                            },
                            {
                                "left": {"ref": ["start", "amount"]},
                                "op": "gt",
                                "right": {"ref": ["conv", "limit"]},
                            },
                        ],
                    },
                },
                {
                    "id": "empty",
                    "condition": {"items": [{"left": {"ref": ["start", "city"]}, "op": "empty"}]},
                },
            ]
        },
    },
    NodeType.QUESTION_CLASSIFIER: {
        "id": "cls",
        "type": "question_classifier",
        "config": {
            "query": "{{#start.query#}}",
            "classes": [
                {"id": "refund", "name": "退款", "description": "要退钱"},
                {"id": "other", "name": "其他"},
            ],
            "instruction": "今天是 {{#sys.today#}}",
        },
    },
    NodeType.PARAMETER_EXTRACTOR: {
        "id": "ext",
        "type": "parameter_extractor",
        "config": {
            "query": "{{#start.query#}}",
            "parameters": [{"name": "order_no", "type": "string", "required": True}],
            "instruction": "",
        },
    },
    NodeType.TEMPLATE: {
        "id": "tpl",
        "type": "template",
        "config": {"template": "订单 {{#ext.order_no#}}"},
    },
    NodeType.VARIABLE_ASSIGNER: {
        "id": "var_1",
        "type": "variable_assigner",
        "config": {
            "items": [
                {"variable": "user_level", "op": "set", "value": {"value": "vip"}},
                {"variable": "history", "op": "append", "value": {"ref": ["tpl", "output"]}},
                {"variable": "tags", "op": "clear"},
            ]
        },
    },
    NodeType.ANSWER: {"id": "answer", "type": "answer", "config": {"text": "{{#agent.text#}}"}},
    NodeType.END: {
        "id": "end",
        "type": "end",
        "config": {
            "outputs": [
                {"name": "text", "value": {"ref": ["agent", "text"]}},
                {"name": "", "value": None},  # 正在填写的一行
            ]
        },
    },
}

# M2.1 的 11 种。后面的组加节点类型时，这里按样例断言的用例不受影响
M21_TYPES = tuple(SAMPLES)
# M2.3 的三种节点：样例和配置的测试在 test_agent_dsl_m23_nodes.py，SAMPLES 只放 M2.1 的
M23_TYPES = (NodeType.TOOL, NodeType.HUMAN_INPUT, NodeType.HTTP_REQUEST)
# M2.4 的四种节点：配置和规格的测试在 test_agent_dsl_m24_nodes.py
M24_TYPES = (NodeType.ITERATION, NodeType.LOOP, NodeType.AGGREGATOR, NodeType.SUBFLOW)
# M3 的代码节点：校验和运行的测试在 test_agent_validation_code.py、test_runtime_code_node.py
M3_TYPES = (NodeType.CODE,)
# M4 的技能节点：配置和规格的测试在 test_agent_dsl_skill.py
M4_TYPES = (NodeType.SKILL,)


def parse(payload: dict[str, Any]) -> Any:
    return NODE.validate_python(payload)


def spec_of(node_type: NodeType) -> NodeSpec[Any]:
    return NODE_SPECS[node_type]


def sample_node(node_type: NodeType) -> Any:
    return parse(copy.deepcopy(SAMPLES[node_type]))


# ---------------------------------------------------------------- 解析


@pytest.mark.parametrize("node_type", M21_TYPES)
def test_every_node_type_parses_and_round_trips(node_type: NodeType) -> None:
    node = sample_node(node_type)
    assert isinstance(node, spec_of(node_type).node_model)
    assert isinstance(node.config, spec_of(node_type).config_model)
    assert node.type is node_type
    assert NODE.validate_json(NODE.dump_json(node)) == node


def test_templates_keep_surrounding_whitespace() -> None:
    node = sample_node(NodeType.AGENT)
    assert node.config.knowledge.query == "  {{#start.query#}}  "


@pytest.mark.parametrize(
    "payload",
    [
        {"id": "schedule_1", "type": "schedule"},  # 没有这种类型
        {"id": "x"},
        {"id": "x", "type": "START"},
    ],
)
def test_unknown_node_type_is_rejected(payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        parse(payload)


@pytest.mark.parametrize(
    ("node_type", "path"),
    [
        (NodeType.ANSWER, ()),
        (NodeType.ANSWER, ("config",)),
        (NodeType.AGENT, ("config", "model")),
        (NodeType.AGENT, ("config", "limits")),
        (NodeType.AGENT, ("config", "knowledge", "no_hit_policy")),
        (NodeType.LLM, ("config", "response_format")),
        (NodeType.START, ("config", "inputs", 0)),
        (NodeType.IF_ELSE, ("config", "cases", 0, "condition", "items", 1)),
        (NodeType.IF_ELSE, ("config", "cases", 0, "condition", "items", 1, "left")),
        (NodeType.VARIABLE_ASSIGNER, ("config", "items", 0, "value")),
        (NodeType.END, ("config", "outputs", 0)),
    ],
)
def test_unknown_field_is_rejected(node_type: NodeType, path: tuple[str | int, ...]) -> None:
    payload = copy.deepcopy(SAMPLES[node_type])
    target: Any = payload
    for key in path:
        target = target[key]
    target["unexpected"] = 1
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        parse(payload)


def test_error_policy_rejects_unknown_fields() -> None:
    payload = {"id": "llm", "type": "llm", "error_policy": {"on_error": "skip"}}
    with pytest.raises(ValidationError):
        parse(payload)
    payload["error_policy"] = {"retry": {"max_retries": 1, "jitter": True}}
    with pytest.raises(ValidationError):
        parse(payload)


@pytest.mark.parametrize("node_id", ["Agent", "1agent", "agent-1", "a" * 33, "agent\n", ""])
def test_node_id_must_match_pattern(node_id: str) -> None:
    with pytest.raises(ValidationError):
        parse({"id": node_id, "type": "template"})
    assert NODE_ID_RE.fullmatch(node_id) is None


def test_start_node_id_is_fixed() -> None:
    with pytest.raises(ValidationError):
        parse({"id": "begin", "type": "start"})


def test_case_and_class_ids_are_handle_names() -> None:
    bad_case = {"id": "if_1", "type": "if_else", "config": {"cases": [{"id": "Case 1"}]}}
    bad_class = {"id": "cls", "type": "question_classifier", "config": {"classes": [{"id": ""}]}}
    for payload in (bad_case, bad_class):
        with pytest.raises(ValidationError):
            parse(payload)


@pytest.mark.parametrize(
    "payload",
    [
        {
            "id": "if_1",
            "type": "if_else",
            "config": {"cases": [{"id": f"c{i}"} for i in range(11)]},
        },
        {"id": "agent", "type": "agent", "config": {"history_turns": 21}},
        {"id": "agent", "type": "agent", "config": {"limits": {"max_steps": 21}}},
        {"id": "agent", "type": "agent", "config": {"limits": {"max_tool_calls": 51}}},
        {"id": "agent", "type": "agent", "config": {"limits": {"max_output_tokens": 32001}}},
        {"id": "agent", "type": "agent", "config": {"fallback_models": ["a", "b", "c", "d"]}},
        {"id": "agent", "type": "agent", "config": {"model": {"model_or_route": "m" * 129}}},
        {"id": "agent", "type": "agent", "config": {"model": {"params": {"temperature": 2.1}}}},
        {"id": "llm", "type": "llm", "config": {"max_output_tokens": 32001}},
        {"id": "tpl", "type": "template", "config": {"template": "x" * (TEMPLATE_MAX_LENGTH + 1)}},
        {"id": "tpl", "type": "template", "title": "名" * 51},
        {"id": "llm", "type": "llm", "error_policy": {"retry": {"max_retries": 4}}},
    ],
)
def test_upper_bounds_are_in_schema(payload: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        parse(payload)


@pytest.mark.parametrize(
    "payload",
    [
        {"id": "if_1", "type": "if_else", "config": {"cases": []}},
        {"id": "if_1", "type": "if_else", "config": {"cases": [{"id": "a", "condition": {}}]}},
        {
            "id": "if_1",
            "type": "if_else",
            "config": {"cases": [{"id": "a", "condition": {"items": [{}]}}]},
        },
        {"id": "cls", "type": "question_classifier", "config": {"classes": [{"id": "only"}]}},
        {"id": "ext", "type": "parameter_extractor", "config": {"parameters": [{}]}},
        {"id": "var_1", "type": "variable_assigner", "config": {"items": [{}]}},
        {"id": "end", "type": "end", "config": {"outputs": [{}]}},
        {"id": "agent", "type": "agent", "config": {"history_turns": -1}},
        {"id": "llm", "type": "llm", "error_policy": {"retry": {"max_retries": 0}}},
    ],
)
def test_unfinished_drafts_still_parse(payload: dict[str, Any]) -> None:
    """必填和下限交给发布校验（第 2.10 节），草稿照样能存。"""
    parse(payload)


# ---------------------------------------------------------------- 默认值


@pytest.mark.parametrize("node_type", M21_TYPES)
def test_config_defaults_to_empty_config(node_type: NodeType) -> None:
    node_id = "start" if node_type is NodeType.START else "n1"
    node = parse({"id": node_id, "type": node_type.value})
    assert node.config == spec_of(node_type).config_model()
    assert (node.title, node.parent_id, node.error_policy) == ("", None, None)


def test_agent_and_llm_defaults() -> None:
    agent = AgentConfig()
    assert agent.harness == AGENT_HARNESS == "agent-loop/1"
    assert agent.model.model_or_route is None
    assert agent.model.params.model_dump() == {
        "temperature": None,
        "top_p": None,
        "reasoning_effort": None,
    }
    assert (agent.system_prompt, agent.query, agent.context, agent.knowledge) == (
        "",
        "",
        None,
        None,
    )
    assert agent.tool_binding_ids == []
    assert agent.history_turns == 0
    limits = agent.limits
    assert (limits.max_steps, limits.max_tool_calls, limits.max_output_tokens) == (8, 10, 2000)

    knowledge = AgentKnowledge()
    assert knowledge.kb_ids == []
    assert knowledge.query == ""
    assert knowledge.no_hit_policy == NoHitFixedReply(mode="fixed_reply", text="")
    assert knowledge.options.model_dump(exclude_none=True) == {"rerank": True}

    llm = LlmConfig()
    assert llm.response_format.kind == "text"
    assert (llm.history_turns, llm.max_output_tokens) == (0, 2000)


def test_small_model_defaults() -> None:
    assert Edge(source="a", target="b").source_handle == HANDLE_OUT
    assert FieldDecl().model_dump() == {
        "name": "",
        "type": VarType.STRING,
        "label": "",
        "description": "",
        "required": False,
        "default": None,
        "options": [],
        "max_length": None,
    }
    policy = ErrorPolicy()
    assert (policy.retry, policy.on_error, policy.default_output) == (None, "terminate", None)
    retry = RetryPolicy()
    assert (retry.max_retries, retry.interval_ms) == (2, 1000)
    assignment = VariableAssignment()
    assert (assignment.variable, assignment.op, assignment.value) == (None, "set", None)
    assert Condition().logic == "and"
    item = ConditionItem()
    assert (item.left, item.op, item.right) == (None, None, None)


def test_discriminated_unions() -> None:
    allow = parse({"id": "agent", "type": "agent", "config": {"knowledge": {}}})
    assert isinstance(allow.config.knowledge.no_hit_policy, NoHitFixedReply)
    picked = sample_node(NodeType.AGENT).config.knowledge.no_hit_policy
    assert isinstance(picked, NoHitAllowModel)
    assert isinstance(sample_node(NodeType.LLM).config.response_format, JsonResponseFormat)
    bad_policy = {"knowledge": {"no_hit_policy": {"mode": "silent"}}}
    with pytest.raises(ValidationError):
        parse({"id": "agent", "type": "agent", "config": bad_policy})
    # allow_model 没有 text
    with pytest.raises(ValidationError):
        parse(
            {
                "id": "agent",
                "type": "agent",
                "config": {"knowledge": {"no_hit_policy": {"mode": "allow_model", "text": "x"}}},
            }
        )


def test_value_or_ref() -> None:
    assert VALUE_OR_REF.validate_python({"value": None}) == ConstValue(value=None)
    assert VALUE_OR_REF.validate_python({"value": {"ref": ["a", "b"]}}) == ConstValue(
        value={"ref": ["a", "b"]}
    )
    ref = VALUE_OR_REF.validate_python({"ref": ["agent", "text"]})
    assert isinstance(ref, Ref)
    assert (ref.namespace, ref.name, ref.dotted) == ("agent", "text", "agent.text")
    for bad in (
        {},
        {"value": 1, "ref": ["a", "b"]},
        {"ref": ["agent"]},
        {"ref": ["agent", "text", "extra"]},
        {"ref": ["Agent", "text"]},
        {"ref": "agent.text"},
    ):
        with pytest.raises(ValidationError):
            VALUE_OR_REF.validate_python(bad)


# ---------------------------------------------------------------- 注册表


def test_node_specs_cover_every_node_type() -> None:
    assert set(NODE_SPECS) == set(NodeType)
    for node_type, spec in NODE_SPECS.items():
        assert spec.type is node_type
        assert spec.node_model.model_fields["config"].default_factory is spec.config_model
    assert CURRENT_MILESTONE == "M4"
    for node_type in M21_TYPES:
        assert spec_of(node_type).milestone == "M2.1"
    for node_type in M23_TYPES:
        assert spec_of(node_type).milestone == "M2.3"
    for node_type in M24_TYPES:
        assert spec_of(node_type).milestone == "M2.4"
        assert milestone_reached(spec_of(node_type).milestone)
    for node_type in M3_TYPES:
        assert spec_of(node_type).milestone == "M3"
        assert milestone_reached(spec_of(node_type).milestone)
    for node_type in M4_TYPES:
        assert spec_of(node_type).milestone == "M4"
        assert milestone_reached(spec_of(node_type).milestone)
    covered = (*M21_TYPES, *M23_TYPES, *M24_TYPES, *M3_TYPES, *M4_TYPES)
    assert set(covered) == set(NodeType)
    assert not milestone_reached("M4", current="M3")
    assert milestone_reached("M3", current="M3")
    assert not milestone_reached("M3", current="M2.4")


def test_kinds_and_error_policy_support() -> None:
    kinds = {node_type: spec_of(node_type).kinds for node_type in M21_TYPES}
    assert kinds.pop(NodeType.VARIABLE_ASSIGNER) == CHAT_ONLY
    assert kinds.pop(NodeType.ANSWER) == CHAT_ONLY
    assert kinds.pop(NodeType.END) == TASK_ONLY
    assert set(kinds.values()) == {BOTH_KINDS}
    with_policy = {node_type for node_type in M21_TYPES if spec_of(node_type).supports_error_policy}
    assert with_policy == {
        NodeType.AGENT,
        NodeType.LLM,
        NodeType.KNOWLEDGE_RETRIEVAL,
        NodeType.QUESTION_CLASSIFIER,
        NodeType.PARAMETER_EXTRACTOR,
    }


S = VarType.STRING
EXPECTED_OUTPUTS: dict[NodeType, tuple[tuple[str, VarType | None], ...]] = {
    NodeType.AGENT: (("text", S), ("citations", VarType.ARRAY_OBJECT)),
    NodeType.LLM: (("text", S), ("score", VarType.NUMBER), ("tags", VarType.OBJECT)),
    NodeType.KNOWLEDGE_RETRIEVAL: (("result", VarType.ARRAY_OBJECT),),
    NodeType.IF_ELSE: (),
    NodeType.QUESTION_CLASSIFIER: (("class_id", S), ("class_name", S)),
    NodeType.PARAMETER_EXTRACTOR: (("order_no", S), ("missing", VarType.ARRAY_STRING)),
    NodeType.TEMPLATE: (("output", S),),
    NodeType.VARIABLE_ASSIGNER: (),
    NodeType.ANSWER: (),
    NodeType.END: (("text", None),),
}
EXPECTED_HANDLES: dict[NodeType, tuple[str, ...]] = {
    NodeType.START: (HANDLE_OUT,),
    NodeType.AGENT: (HANDLE_OUT,),
    NodeType.LLM: (HANDLE_OUT,),
    NodeType.KNOWLEDGE_RETRIEVAL: (HANDLE_OUT,),
    NodeType.IF_ELSE: ("refund", "empty", HANDLE_ELSE),
    NodeType.QUESTION_CLASSIFIER: ("refund", "other"),
    NodeType.PARAMETER_EXTRACTOR: (HANDLE_OUT,),
    NodeType.TEMPLATE: (HANDLE_OUT,),
    NodeType.VARIABLE_ASSIGNER: (HANDLE_OUT,),
    NodeType.ANSWER: (HANDLE_OUT,),
    NodeType.END: (),
}


@pytest.mark.parametrize("node_type", M21_TYPES)
def test_handles_follow_section_3_2(node_type: NodeType) -> None:
    node = sample_node(node_type)
    assert spec_of(node_type).handles(node.config) == EXPECTED_HANDLES[node_type]
    assert node_handles(node) == EXPECTED_HANDLES[node_type]


@pytest.mark.parametrize("node_type", [t for t in M21_TYPES if t is not NodeType.START])
@pytest.mark.parametrize("kind", list(AgentKind))
def test_outputs_follow_section_3_2(node_type: NodeType, kind: AgentKind) -> None:
    node = sample_node(node_type)
    expected = tuple(OutputDecl(name, var_type) for name, var_type in EXPECTED_OUTPUTS[node_type])
    assert spec_of(node_type).outputs(node.config, kind) == expected


def test_start_outputs_depend_on_kind() -> None:
    config = sample_node(NodeType.START).config
    outputs = spec_of(NodeType.START).outputs
    assert outputs(config, AgentKind.CHAT) == (
        OutputDecl("query", VarType.STRING),
        OutputDecl("files", VarType.ARRAY_FILE),
        OutputDecl("city", VarType.STRING),
    )
    assert outputs(config, AgentKind.TASK) == (OutputDecl("city", VarType.STRING),)


def test_llm_text_format_has_only_text() -> None:
    assert spec_of(NodeType.LLM).outputs(LlmConfig(), AgentKind.TASK) == (
        OutputDecl("text", VarType.STRING),
    )


def test_fail_branch_adds_error_handle_only_where_supported() -> None:
    llm = parse({"id": "llm", "type": "llm", "error_policy": {"on_error": "fail_branch"}})
    assert node_handles(llm) == (HANDLE_OUT, HANDLE_ERROR)
    default = parse({"id": "llm", "type": "llm", "error_policy": {"on_error": "default"}})
    assert node_handles(default) == (HANDLE_OUT,)
    tpl = parse({"id": "tpl", "type": "template", "error_policy": {"on_error": "fail_branch"}})
    assert node_handles(tpl) == (HANDLE_OUT,)


EXPECTED_REF_PATHS: dict[NodeType, tuple[tuple[str, str], ...]] = {
    NodeType.AGENT: (("/config/context", "kb.result"),),
    NodeType.IF_ELSE: (
        ("/config/cases/0/condition/items/0/left", "cls.class_id"),
        ("/config/cases/0/condition/items/1/left", "start.amount"),
        ("/config/cases/0/condition/items/1/right", "conv.limit"),
        ("/config/cases/1/condition/items/0/left", "start.city"),
    ),
    NodeType.VARIABLE_ASSIGNER: (("/config/items/1/value", "tpl.output"),),
    NodeType.END: (("/config/outputs/0/value", "agent.text"),),
}
EXPECTED_TEMPLATE_PATHS: dict[NodeType, tuple[tuple[str, bool], ...]] = {
    NodeType.AGENT: (
        ("/config/system_prompt", True),
        ("/config/query", False),
        ("/config/knowledge/query", False),
    ),
    NodeType.LLM: (("/config/system_prompt", True), ("/config/prompt", False)),
    NodeType.KNOWLEDGE_RETRIEVAL: (("/config/query", False),),
    NodeType.QUESTION_CLASSIFIER: (("/config/query", False), ("/config/instruction", True)),
    NodeType.PARAMETER_EXTRACTOR: (("/config/query", False), ("/config/instruction", True)),
    NodeType.TEMPLATE: (("/config/template", False),),
    NodeType.ANSWER: (("/config/text", False),),
}


@pytest.mark.parametrize("node_type", M21_TYPES)
def test_ref_sites(node_type: NodeType) -> None:
    node = sample_node(node_type)
    sites = spec_of(node_type).ref_sites(node.config)
    assert tuple((site.path, site.ref.dotted) for site in sites) == EXPECTED_REF_PATHS.get(
        node_type, ()
    )


@pytest.mark.parametrize("node_type", M21_TYPES)
def test_template_sites(node_type: NodeType) -> None:
    node = sample_node(node_type)
    sites = spec_of(node_type).template_sites(node.config)
    assert tuple((site.path, site.sys_only) for site in sites) == EXPECTED_TEMPLATE_PATHS.get(
        node_type, ()
    )
    for site in sites:  # path 指到的就是模板原文
        target: Any = node
        for key in site.path.strip("/").split("/"):
            target = getattr(target, key)
        assert target == site.text


def test_agent_without_knowledge_has_no_knowledge_query_site() -> None:
    sites = spec_of(NodeType.AGENT).template_sites(AgentConfig())
    assert [site.path for site in sites] == ["/config/system_prompt", "/config/query"]
    assert AgentNode(id="agent", type=NodeType.AGENT).config == AgentConfig()


# ---------------------------------------------------------------- 类型与条件


def test_array_and_element_types() -> None:
    for element in (VarType.STRING, VarType.NUMBER, VarType.BOOLEAN, VarType.OBJECT, VarType.FILE):
        array = array_of(element)
        assert array is not None
        assert array.value == f"array[{element.value}]"
        assert element_of(array) is element
        assert element_of(element) is None
        assert array_of(array) is None


def test_operator_table_covers_every_type() -> None:
    assert set(OPERATORS_BY_TYPE) == set(VarType)
    assert set(OPERATORS_BY_TYPE[VarType.STRING]) >= {CompareOp.IN, CompareOp.STARTS_WITH}
    assert CompareOp.GT in OPERATORS_BY_TYPE[VarType.NUMBER]
    assert OPERATORS_BY_TYPE[VarType.BOOLEAN][:2] == (CompareOp.IS_TRUE, CompareOp.IS_FALSE)
    assert OPERATORS_BY_TYPE[VarType.ARRAY_FILE] == (CompareOp.EMPTY, CompareOp.NOT_EMPTY)
    used = {op for ops in OPERATORS_BY_TYPE.values() for op in ops}
    assert used == set(CompareOp)
