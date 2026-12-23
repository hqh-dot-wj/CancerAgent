"""节点的公共部分（docs/design/agent-v1.md 第 2.2、2.3、2.8、3、13.2 节）。

节点类型、错误策略、节点基类，以及节点规格 NodeSpec 和它返回的输出声明、引用位置、模板位置。
这些放在这里而不是 nodes/__init__.py：各节点模块要登记自己的规格，放进 nodes 包会循环导入。
nodes 包和 app.agent.dsl 都会转出这里的名字。
"""

from __future__ import annotations

import builtins
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from pydantic import Field, JsonValue

from app.agent.dsl.conditions import Condition
from app.agent.dsl.types import (
    HANDLE_BODY,
    HANDLE_OUT,
    LABEL_MAX_LENGTH,
    DslModel,
    FieldDecl,
    NodeId,
    Ref,
    ValueOrRef,
    VarName,
    VarType,
)
from app.agent.enums import AgentKind
from app.knowledge.schemas.common import RetrievalOptions


class NodeType(StrEnum):
    """节点类型（第 3 节）。"""

    START = "start"
    AGENT = "agent"
    LLM = "llm"
    KNOWLEDGE_RETRIEVAL = "knowledge_retrieval"
    IF_ELSE = "if_else"
    QUESTION_CLASSIFIER = "question_classifier"
    PARAMETER_EXTRACTOR = "parameter_extractor"
    TEMPLATE = "template"
    VARIABLE_ASSIGNER = "variable_assigner"
    ANSWER = "answer"
    END = "end"
    TOOL = "tool"
    HUMAN_INPUT = "human_input"
    HTTP_REQUEST = "http_request"
    ITERATION = "iteration"
    LOOP = "loop"
    AGGREGATOR = "aggregator"
    SUBFLOW = "subflow"
    CODE = "code"
    SKILL = "skill"


# 容器（第 3.4 节）：内部节点的 parent_id 指向它，body 出口连向内部，out 连向容器之后
CONTAINER_TYPES = frozenset({NodeType.ITERATION, NodeType.LOOP})
# 不能放进容器的节点：开始、结束、回复、人工输入和另一个容器
CONTAINER_FORBIDDEN_TYPES = frozenset(
    {NodeType.START, NodeType.END, NodeType.ANSWER, NodeType.HUMAN_INPUT, *CONTAINER_TYPES}
)
# 迭代、循环都给内部节点的容器变量：第几项或第几轮，从 0 起
CONTAINER_INDEX = "index"

Milestone = Literal["M2.1", "M2.2", "M2.3", "M2.4", "M3", "M4"]
# 从早到晚；判断某个里程碑到没到，比较它们在这里的位置
MILESTONES: tuple[Milestone, ...] = ("M2.1", "M2.2", "M2.3", "M2.4", "M3", "M4")

BOTH_KINDS = frozenset({AgentKind.CHAT, AgentKind.TASK})
CHAT_ONLY = frozenset({AgentKind.CHAT})
TASK_ONLY = frozenset({AgentKind.TASK})

# 几种调模型的节点共用的上限（第 3.2 节）
FALLBACK_MODELS_MAX = 3
KB_IDS_MAX = 10
HISTORY_TURNS_MAX = 20
OUTPUT_TOKENS_DEFAULT = 2000
OUTPUT_TOKENS_MAX = 32000

RETRY_DEFAULT = 2
RETRY_MAX = 3
RETRY_INTERVAL_DEFAULT_MS = 1000
RETRY_INTERVAL_MAX_MS = 5000
DEFAULT_OUTPUT_KEYS_MAX = 64


def default_retrieval_options() -> RetrievalOptions:
    """检索参数都留空，用各知识库自己的默认值。

    RetrievalOptions 的默认值写成位置参数，类型检查认不出无参构造，所以经 model_validate。
    """
    return RetrievalOptions.model_validate({})


class RetryPolicy(DslModel):
    """重试，只对可重试的错误生效（第 9.2 节）。"""

    max_retries: int = Field(default=RETRY_DEFAULT, le=RETRY_MAX)
    interval_ms: int = Field(default=RETRY_INTERVAL_DEFAULT_MS, le=RETRY_INTERVAL_MAX_MS)


OnError = Literal["terminate", "default", "fail_branch"]


class ErrorPolicy(DslModel):
    """重试也失败以后怎么办（第 2.8、28.1 节）。

    retry 的下限（1 次、100 毫秒）由校验查：M2.1–M2.3 存下的草稿里可能有 0，写进 schema 会读不出来。
    """

    retry: RetryPolicy | None = None
    on_error: OnError = "terminate"
    default_output: dict[VarName, JsonValue] | None = Field(
        default=None,
        max_length=DEFAULT_OUTPUT_KEYS_MAX,
        description="on_error = default 时用：键是这个节点的输出名，值是常量",
    )


class NodeBase(DslModel):
    """节点的公共字段。各节点类型把 type 收窄成 Literal，再加上 config。"""

    id: NodeId
    type: NodeType
    title: str = Field(default="", max_length=LABEL_MAX_LENGTH, description="画布上的显示名")
    parent_id: NodeId | None = Field(default=None, description="只有容器内部的节点有")
    error_policy: ErrorPolicy | None = None


# ---------------------------------------------------------------- 规格


@dataclass(frozen=True, slots=True)
class OutputDecl:
    """节点的一个输出。type 为 None 表示类型同所引用的变量，只有结束节点用。"""

    name: str
    type: VarType | None


@dataclass(frozen=True, slots=True)
class RefSite:
    """配置里的一处引用。path 是节点内的 JSON Pointer，如 /config/context。"""

    path: str
    ref: Ref


@dataclass(frozen=True, slots=True)
class TemplateSite:
    """配置里的一个模板。sys_only 为真时只能引用 sys.*：系统提示词和指令。"""

    path: str
    text: str
    sys_only: bool = False


# 推导类型时查一个引用的类型；推不出来为 None（第 28.1 节）
type TypeOf = Callable[[Ref], VarType | None]


@dataclass(frozen=True, slots=True)
class NodeSpec[C: DslModel]:
    """一种节点的规格。前四个函数都只看配置，错误策略带来的 error 出口和输出另算。

    最后三个是第 28.1 节的钩子，没有的节点为 None：
    - derived_outputs：输出类型跟着引用走的节点（结束、迭代、聚合），按 type_of 算出类型；
      outputs 里这些输出的类型记 None；
    - container_variables：容器给内部节点的变量（迭代的 item、index，循环的 index 和循环变量）；
    - body_ref_sites：每轮跑完时在容器里取值的引用，可以引用容器内的全部节点，不在 ref_sites 里。
    """

    type: NodeType
    node_model: builtins.type[NodeBase]
    config_model: builtins.type[C]
    kinds: frozenset[AgentKind]
    milestone: Milestone
    supports_error_policy: bool
    outputs: Callable[[C, AgentKind], tuple[OutputDecl, ...]]
    handles: Callable[[C], tuple[str, ...]]
    ref_sites: Callable[[C], tuple[RefSite, ...]]
    template_sites: Callable[[C], tuple[TemplateSite, ...]]
    derived_outputs: Callable[[C, TypeOf], tuple[OutputDecl, ...]] | None = None
    container_variables: Callable[[C, TypeOf], tuple[OutputDecl, ...]] | None = None
    body_ref_sites: Callable[[C], tuple[RefSite, ...]] | None = None


# 选了失败分支时，error 出口那一侧能引用的两个输出（第 2.8 节）
FAILURE_OUTPUTS = (
    OutputDecl("error_code", VarType.STRING),
    OutputDecl("error_message", VarType.STRING),
)


def declared_outputs(fields: Iterable[FieldDecl]) -> tuple[OutputDecl, ...]:
    """字段声明对应的输出。名字还空着的字段不算输出。"""
    return tuple(OutputDecl(item.name, item.type) for item in fields if item.name)


def no_outputs(config: DslModel, kind: AgentKind) -> tuple[OutputDecl, ...]:
    return ()


def out_handle(config: DslModel) -> tuple[str, ...]:
    return (HANDLE_OUT,)


def container_handles(config: DslModel) -> tuple[str, ...]:
    """迭代、循环：body 连向内部的第一个节点，out 连向容器之后。"""
    return (HANDLE_BODY, HANDLE_OUT)


def no_handles(config: DslModel) -> tuple[str, ...]:
    return ()


def no_ref_sites(config: DslModel) -> tuple[RefSite, ...]:
    return ()


def no_template_sites(config: DslModel) -> tuple[TemplateSite, ...]:
    return ()


def value_ref_sites(path: str, value: ValueOrRef | None) -> tuple[RefSite, ...]:
    """取值是引用时给出这一处；常量和空值没有引用。"""
    return (RefSite(path, value),) if isinstance(value, Ref) else ()


def condition_ref_sites(path: str, condition: Condition) -> tuple[RefSite, ...]:
    """条件里的引用：每条比较的 left 和 right。path 指到条件本身。"""
    sites: list[RefSite] = []
    for index, item in enumerate(condition.items):
        sites.extend(value_ref_sites(f"{path}/items/{index}/left", item.left))
        sites.extend(value_ref_sites(f"{path}/items/{index}/right", item.right))
    return tuple(sites)
