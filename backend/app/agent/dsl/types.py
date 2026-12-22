"""DSL 的基础类型（docs/design/agent-v1.md 第 2.2–2.6、3.1 节）。

这些模型经 OpenAPI 生成前端类型，所以不写自定义序列化器，联合类型用 Literal 判别。
字符串原样保存、不去首尾空白：模板里的空白有意义。
草稿要能存下没填完的配置（第 2.10 节），所以 schema 里只写上限；
必填、下限和用户输入的名字的格式，由发布校验报 FIELD_REQUIRED、FIELD_INVALID。
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints


class DslModel(BaseModel):
    """DSL 模型的基类：拒绝未知字段，字符串原样保存。"""

    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------- 标识符

NODE_ID_MAX_LENGTH = 32
NAME_MAX_LENGTH = 64
NODE_ID_PATTERN = r"^[a-z][a-z0-9_]{0,31}$"
NAME_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
HANDLE_PATTERN = NODE_ID_PATTERN
# Python 里判断要用 fullmatch：$ 会匹配末尾换行符之前的位置
NODE_ID_RE = re.compile(NODE_ID_PATTERN)
NAME_RE = re.compile(NAME_PATTERN)
HANDLE_RE = re.compile(HANDLE_PATTERN)

# 写成 Literal：StartNode.id 的类型就是它
START_NODE_ID: Literal["start"] = "start"
NS_SYS = "sys"
NS_CONV = "conv"
NS_START = START_NODE_ID
# 节点 id 不能用：它们是变量的命名空间
RESERVED_NODE_IDS = frozenset({NS_SYS, NS_CONV})

# 出口（第 2.3 节）。条件、类别和按钮的 id 不能用保留名
HANDLE_OUT = "out"
HANDLE_ELSE = "else"
HANDLE_TIMEOUT = "timeout"
HANDLE_BODY = "body"
HANDLE_ERROR = "error"
RESERVED_HANDLES = frozenset({HANDLE_OUT, HANDLE_ELSE, HANDLE_TIMEOUT, HANDLE_BODY, HANDLE_ERROR})

RESOURCE_ID_MAX_LENGTH = 64
MODEL_REF_MAX_LENGTH = 128
TEMPLATE_MAX_LENGTH = 20000
LABEL_MAX_LENGTH = 50
DESCRIPTION_MAX_LENGTH = 500
FIELD_OPTIONS_MAX = 50
FIELD_OPTION_MAX_LENGTH = 100

# 节点 id、条件和类别的 id 由前端生成，格式写进 schema
NodeId = Annotated[str, StringConstraints(max_length=NODE_ID_MAX_LENGTH, pattern=NODE_ID_PATTERN)]
HandleName = Annotated[
    str, StringConstraints(max_length=NODE_ID_MAX_LENGTH, pattern=HANDLE_PATTERN)
]
# 字段名、会话变量名、输出名由用户输入，正在填写时可能为空，格式交给发布校验
VarName = Annotated[str, StringConstraints(max_length=NAME_MAX_LENGTH)]
# 知识库、工具绑定等资源的 ID；存不存在由资源校验判断
ResourceId = Annotated[str, StringConstraints(max_length=RESOURCE_ID_MAX_LENGTH)]
# 模型 ID（mdl_…）或路由别名（如 @default/chat）
ModelOrRoute = Annotated[str, StringConstraints(max_length=MODEL_REF_MAX_LENGTH)]
OptionText = Annotated[str, StringConstraints(max_length=FIELD_OPTION_MAX_LENGTH)]

# 模板：占位符 {{#节点 id.输出名#}}，只做替换（第 2.6 节）
type Template = Annotated[str, StringConstraints(max_length=TEMPLATE_MAX_LENGTH)]


# ---------------------------------------------------------------- 变量类型


class VarType(StrEnum):
    """变量类型（第 2.4 节）。类型检查按完全相等，只有模板例外。"""

    STRING = "string"
    NUMBER = "number"
    BOOLEAN = "boolean"
    OBJECT = "object"
    FILE = "file"
    ARRAY_STRING = "array[string]"
    ARRAY_NUMBER = "array[number]"
    ARRAY_BOOLEAN = "array[boolean]"
    ARRAY_OBJECT = "array[object]"
    ARRAY_FILE = "array[file]"


_ARRAY_OF: Mapping[VarType, VarType] = MappingProxyType(
    {
        VarType.STRING: VarType.ARRAY_STRING,
        VarType.NUMBER: VarType.ARRAY_NUMBER,
        VarType.BOOLEAN: VarType.ARRAY_BOOLEAN,
        VarType.OBJECT: VarType.ARRAY_OBJECT,
        VarType.FILE: VarType.ARRAY_FILE,
    }
)
_ELEMENT_OF: Mapping[VarType, VarType] = MappingProxyType(
    {array: element for element, array in _ARRAY_OF.items()}
)


def array_of(element: VarType) -> VarType | None:
    """元素类型对应的数组类型；数组不能再套数组，这时返回 None。"""
    return _ARRAY_OF.get(element)


def element_of(var_type: VarType) -> VarType | None:
    """数组类型的元素类型；不是数组时返回 None。"""
    return _ELEMENT_OF.get(var_type)


# 系统变量（第 2.5 节），都是可信的
SYS_VARIABLES: Mapping[str, VarType] = MappingProxyType(
    {
        "user_id": VarType.STRING,
        "user_name": VarType.STRING,
        "department_names": VarType.ARRAY_STRING,
        "agent_id": VarType.STRING,
        "run_id": VarType.STRING,
        "conversation_id": VarType.STRING,
        "today": VarType.STRING,
        "now": VarType.STRING,
    }
)


# ---------------------------------------------------------------- 取值


class Ref(DslModel):
    """引用一个变量：[命名空间或节点 id, 名字]，固定两段，不支持属性访问。"""

    ref: tuple[NodeId, VarName]

    @property
    def namespace(self) -> str:
        return self.ref[0]

    @property
    def name(self) -> str:
        return self.ref[1]

    @property
    def dotted(self) -> str:
        """问题参数里的写法，如 agent.text。"""
        return f"{self.ref[0]}.{self.ref[1]}"


class ConstValue(DslModel):
    """常量。"""

    value: JsonValue


# 取值的地方统一用「常量或引用」
type ValueOrRef = ConstValue | Ref


# ---------------------------------------------------------------- 字段声明与模型选择


class FieldDecl(DslModel):
    """字段声明（第 3.1 节）。能用哪些类型由用到它的地方限定，发布校验检查。"""

    name: VarName = ""
    type: VarType = VarType.STRING
    label: str = Field(default="", max_length=LABEL_MAX_LENGTH)
    description: str = Field(default="", max_length=DESCRIPTION_MAX_LENGTH)
    required: bool = False
    default: ConstValue | None = None
    options: list[OptionText] = Field(
        default_factory=list, max_length=FIELD_OPTIONS_MAX, description="只用于 string"
    )
    max_length: int | None = Field(default=None, description="只用于 string")


ReasoningEffort = Literal["low", "medium", "high"]


class ModelParams(DslModel):
    """模型参数，都可省略，省略时用模型自己的默认值。"""

    temperature: float | None = Field(default=None, le=2)
    top_p: float | None = Field(default=None, le=1)
    reasoning_effort: ReasoningEffort | None = None


class ModelSelection(DslModel):
    """模型选择：模型 ID 或路由别名，没选时为 null，发布时必填。"""

    model_or_route: ModelOrRoute | None = None
    params: ModelParams = Field(default_factory=ModelParams)
