"""校验问题（docs/design/agent-v1.md 第 4 节）。

保存草稿的响应、发布和调试运行的 400 GRAPH_INVALID 都用这里的 Issue；前端按 code 翻译，
message 只是中文的默认说明。
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum, auto
from types import MappingProxyType

from pydantic import BaseModel, ConfigDict, Field

from app.core.codes import CodeEnum


class IssueLevel(StrEnum):
    ERROR = "error"
    WARNING = "warning"


class IssueCode(CodeEnum):
    # 保存草稿就拒绝（400 GRAPH_INVALID），不会出现在草稿的 issues 里
    NODE_ID_DUPLICATE = auto()
    EDGE_DUPLICATE = auto()
    GRAPH_TOO_LARGE = auto()
    # 结构
    START_MISSING = auto()
    START_DUPLICATE = auto()
    NODE_TYPE_UNAVAILABLE = auto()
    FEATURE_UNAVAILABLE = auto()
    KIND_NODE_MISMATCH = auto()
    EDGE_DANGLING = auto()
    HANDLE_UNKNOWN = auto()
    NODE_UNREACHABLE = auto()
    PATH_NOT_TERMINATED = auto()
    CYCLE = auto()
    CONTAINER_EDGE_CROSSING = auto()
    CONTAINER_NODE_FORBIDDEN = auto()
    OUTLET_UNCONNECTED = auto()
    # 配置
    FIELD_REQUIRED = auto()
    FIELD_INVALID = auto()
    NAME_DUPLICATE = auto()
    HANDLE_RESERVED = auto()
    HARNESS_UNSUPPORTED = auto()
    # 引用
    REF_NOT_FOUND = auto()
    REF_NOT_UPSTREAM = auto()
    REF_TYPE_MISMATCH = auto()
    REF_UNTRUSTED = auto()
    OP_TYPE_MISMATCH = auto()
    # 资源
    MODEL_NOT_FOUND = auto()
    MODEL_DISABLED = auto()
    MODEL_CAPABILITY_MISSING = auto()
    MODEL_NOT_USABLE = auto()
    KB_NOT_FOUND = auto()
    KB_NOT_USABLE = auto()
    TOOL_BINDING_NOT_FOUND = auto()
    TOOL_OPERATION_NOT_FOUND = auto()
    TOOL_OPERATION_PENDING_REVIEW = auto()
    TOOL_OPERATION_REMOVED = auto()
    TOOL_DISABLED = auto()
    TOOL_REVOKED = auto()
    TOOL_NOT_USABLE = auto()
    TOOL_ARGUMENT_MISSING = auto()
    TOOL_FUNCTIONS_TOO_MANY = auto()
    TOOL_OUTPUTS_CHANGED = auto()
    FUNCTION_CONFIG_MISSING = auto()
    PACKAGE_CONFIG_MISSING = auto()
    SKILL_BINDING_INVALID = auto()
    HTTP_TARGET_NOT_ALLOWED = auto()
    CREDENTIAL_NOT_FOUND = auto()
    CREDENTIAL_ORIGIN_MISMATCH = auto()
    SECRET_IN_DSL = auto()
    SUBFLOW_NOT_FOUND = auto()
    SUBFLOW_NOT_PUBLISHED = auto()
    SUBFLOW_NOT_USABLE = auto()
    CALL_CYCLE = auto()
    CALL_DEPTH_EXCEEDED = auto()
    SUBFLOW_INPUT_MISSING = auto()
    SUBFLOW_OUTPUTS_CHANGED = auto()
    SUBFLOW_PAUSE_UNSUPPORTED = auto()
    CONTAINER_PAUSE_UNSUPPORTED = auto()


# 默认是 error；只有这几个是 warning，不阻止发布
WARNING_CODES = frozenset({IssueCode.OUTLET_UNCONNECTED, IssueCode.SECRET_IN_DSL})

# 默认说明。{名字} 由 params 里的同名参数替换，参数缺了就原样保留
ISSUE_MESSAGES: Mapping[IssueCode, str] = MappingProxyType(
    {
        IssueCode.NODE_ID_DUPLICATE: "节点 id 重复：{node_id}",
        IssueCode.EDGE_DUPLICATE: "同一个出口到同一个节点的连线重复",
        # item 是 nodes、edges、conversation_variables 或 bytes，前端按它翻译
        IssueCode.GRAPH_TOO_LARGE: "图超过上限：{item} 最多 {max}",
        IssueCode.START_MISSING: "缺少开始节点",
        IssueCode.START_DUPLICATE: "开始节点只能有一个",
        IssueCode.NODE_TYPE_UNAVAILABLE: "当前版本还不能用这种节点：{node_type}",
        IssueCode.FEATURE_UNAVAILABLE: "当前版本还不能用这项功能：{feature}",
        IssueCode.KIND_NODE_MISMATCH: "这种类型的智能体不能用这种节点：{node_type}",
        IssueCode.EDGE_DANGLING: "连线的一端没有对应的节点",
        IssueCode.HANDLE_UNKNOWN: "节点没有这个出口：{handle}",
        IssueCode.NODE_UNREACHABLE: "从开始节点走不到这个节点",
        IssueCode.PATH_NOT_TERMINATED: "有路径走不到回复或结束节点",
        IssueCode.CYCLE: "连线构成了环",
        IssueCode.CONTAINER_EDGE_CROSSING: "连线不能跨越容器的边界",
        IssueCode.CONTAINER_NODE_FORBIDDEN: "容器里不能放这种节点：{node_type}",
        IssueCode.OUTLET_UNCONNECTED: "出口没有连线：{handle}",
        IssueCode.FIELD_REQUIRED: "必填项未填写",
        IssueCode.FIELD_INVALID: "填写的值不合法",
        IssueCode.NAME_DUPLICATE: "名字重复：{name}",
        IssueCode.HANDLE_RESERVED: "不能使用保留名：{name}",
        IssueCode.HARNESS_UNSUPPORTED: "这个版本的运行框架不能带技能",
        IssueCode.REF_NOT_FOUND: "引用的变量不存在：{ref}",
        IssueCode.REF_NOT_UPSTREAM: "引用的节点不在上游：{ref}",
        IssueCode.REF_TYPE_MISMATCH: "引用的变量类型不符：{ref}",
        IssueCode.REF_UNTRUSTED: "这里只能引用系统变量：{ref}",
        IssueCode.OP_TYPE_MISMATCH: "运算符不适用于这种类型：{op}",
        IssueCode.MODEL_NOT_FOUND: "模型不存在：{model}",
        IssueCode.MODEL_DISABLED: "模型已停用：{model}",
        IssueCode.MODEL_CAPABILITY_MISSING: "模型不支持所需的能力：{capability}",
        IssueCode.MODEL_NOT_USABLE: "没有这个模型的使用权：{model}",
        IssueCode.KB_NOT_FOUND: "知识库不存在：{kb_id}",
        IssueCode.KB_NOT_USABLE: "没有这个知识库的使用权：{kb_id}",
        IssueCode.TOOL_BINDING_NOT_FOUND: "工具绑定不存在",
        IssueCode.TOOL_OPERATION_NOT_FOUND: "工具操作不存在：{operation}",
        IssueCode.TOOL_OPERATION_PENDING_REVIEW: "工具操作等待管理员复核：{operation}",
        IssueCode.TOOL_OPERATION_REMOVED: "工具操作已从服务上消失：{operation}",
        IssueCode.TOOL_DISABLED: "工具或操作已停用",
        IssueCode.TOOL_REVOKED: "工具已吊销",
        IssueCode.TOOL_NOT_USABLE: "没有这个工具的使用权",
        IssueCode.TOOL_ARGUMENT_MISSING: "缺少必填参数：{argument}",
        IssueCode.TOOL_FUNCTIONS_TOO_MANY: "暴露给模型的函数超过 {max} 个",
        IssueCode.TOOL_OUTPUTS_CHANGED: "操作的输出结构变了，请重新选择操作或刷新输出",
        IssueCode.FUNCTION_CONFIG_MISSING: "函数工具必填的配置还没有填",
        IssueCode.PACKAGE_CONFIG_MISSING: "工具必填的配置还没有填",
        IssueCode.SKILL_BINDING_INVALID: "选的绑定不是技能",
        IssueCode.HTTP_TARGET_NOT_ALLOWED: "地址不在允许访问的范围内",
        IssueCode.CREDENTIAL_NOT_FOUND: "凭据不存在",
        IssueCode.CREDENTIAL_ORIGIN_MISMATCH: "凭据的目标地址和请求地址不一致",
        IssueCode.SECRET_IN_DSL: "请求头里直接写了密钥，建议改用凭据",
        IssueCode.SUBFLOW_NOT_FOUND: "子流程的智能体不存在",
        IssueCode.SUBFLOW_NOT_PUBLISHED: "子流程的智能体还没有发布",
        IssueCode.SUBFLOW_NOT_USABLE: "没有子流程智能体的使用权",
        IssueCode.CALL_CYCLE: "子流程的调用构成了环",
        IssueCode.CALL_DEPTH_EXCEEDED: "子流程嵌套太深",
        IssueCode.SUBFLOW_INPUT_MISSING: "子流程缺少必填的输入：{name}",
        IssueCode.SUBFLOW_OUTPUTS_CHANGED: "子流程的输出和目标的当前版本对不上",
        IssueCode.SUBFLOW_PAUSE_UNSUPPORTED: "目标里有人工输入或要确认的工具，不能在这里调用",
        IssueCode.CONTAINER_PAUSE_UNSUPPORTED: "容器里的节点不能等待确认",
    }
)

IssueParam = str | int | float | bool | None


class IssueEdge(BaseModel):
    """连线类问题指向的连线；字段同 DSL 的 Edge。"""

    model_config = ConfigDict(frozen=True)

    source: str
    source_handle: str
    target: str


class Issue(BaseModel):
    model_config = ConfigDict(frozen=True)

    code: IssueCode
    level: IssueLevel
    node_id: str | None = Field(default=None, description="整张图的问题为 null")
    path: str | None = Field(default=None, description="节点内的 JSON Pointer，如 /config/prompt")
    message: str
    params: dict[str, IssueParam] = Field(default_factory=dict)
    edge: IssueEdge | None = None


class _KeepMissing(dict[str, IssueParam]):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def make_issue(
    code: IssueCode,
    *,
    node_id: str | None = None,
    path: str | None = None,
    params: Mapping[str, IssueParam] | None = None,
    edge: IssueEdge | None = None,
    level: IssueLevel | None = None,
) -> Issue:
    """按问题码取默认级别和说明。level 只在需要偏离默认时传。"""
    values = dict(params or {})
    resolved = level or (IssueLevel.WARNING if code in WARNING_CODES else IssueLevel.ERROR)
    message = ISSUE_MESSAGES[code].format_map(_KeepMissing(values))
    return Issue(
        code=code,
        level=resolved,
        node_id=node_id,
        path=path,
        message=message,
        params=values,
        edge=edge,
    )


def has_errors(issues: list[Issue]) -> bool:
    return any(item.level == IssueLevel.ERROR for item in issues)
