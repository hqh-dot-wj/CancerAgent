"""代码节点（docs/design/executor-v1.md 第 9 节）：在 executor 的沙箱里跑一段 Python。

入口是 def main(<声明的输入>) -> dict，也可以是 async def；断网，只能用镜像里预装的库。
输入是「名字 + 常量或引用」，按名字传给 main；输出按声明的名字从 main 返回的对象里取，
类型由 runtime 校验，多出来的键丢掉。平台不检查语法、不读签名：平台进程不解析用户代码。
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, StringConstraints

from app.agent.dsl.node_base import (
    BOTH_KINDS,
    NodeBase,
    NodeSpec,
    NodeType,
    OutputDecl,
    RefSite,
    no_template_sites,
    out_handle,
    value_ref_sites,
)
from app.agent.dsl.types import DslModel, ValueOrRef, VarName, VarType
from app.agent.enums import AgentKind

CODE_MAX_LENGTH = 65536
CODE_INPUTS_MAX = 20
CODE_OUTPUTS_MAX = 20
CODE_TIMEOUT_DEFAULT_MS = 30000
CODE_TIMEOUT_MIN_MS = 1000
CODE_TIMEOUT_MAX_MS = 300000
DEFAULT_CODE_INPUT = "arg1"
DEFAULT_CODE_OUTPUT = "result"
DEFAULT_CODE = 'def main(arg1: str) -> dict:\n    return {"result": arg1}\n'
# 输出不能是文件：沙箱里没有平台的文件存储（第 9.2 节）
CODE_OUTPUT_FILE_TYPES = frozenset({VarType.FILE, VarType.ARRAY_FILE})

type CodeSource = Annotated[str, StringConstraints(max_length=CODE_MAX_LENGTH)]


class CodeInput(DslModel):
    """一个输入：name 是 main 的参数名，value 是常量或引用。"""

    name: VarName = ""
    value: ValueOrRef | None = None


class CodeOutput(DslModel):
    """一个输出：从 main 返回的对象里按 name 取。"""

    name: VarName = ""
    type: VarType = VarType.STRING


def _default_inputs() -> list[CodeInput]:
    return [CodeInput(name=DEFAULT_CODE_INPUT)]


def _default_outputs() -> list[CodeOutput]:
    return [CodeOutput(name=DEFAULT_CODE_OUTPUT, type=VarType.STRING)]


class CodeConfig(DslModel):
    """代码节点的配置。"""

    language: Literal["python3"] = "python3"
    code: CodeSource = DEFAULT_CODE
    inputs: list[CodeInput] = Field(default_factory=_default_inputs, max_length=CODE_INPUTS_MAX)
    outputs: list[CodeOutput] = Field(default_factory=_default_outputs, max_length=CODE_OUTPUTS_MAX)
    timeout_ms: int = Field(
        default=CODE_TIMEOUT_DEFAULT_MS, ge=CODE_TIMEOUT_MIN_MS, le=CODE_TIMEOUT_MAX_MS
    )


class CodeNode(NodeBase):
    """代码节点。"""

    type: Literal[NodeType.CODE]
    config: CodeConfig = Field(default_factory=CodeConfig)


def code_outputs(config: CodeConfig, kind: AgentKind) -> tuple[OutputDecl, ...]:
    """声明的输出；名字还空着的不算。"""
    return tuple(OutputDecl(item.name, item.type) for item in config.outputs if item.name)


def code_ref_sites(config: CodeConfig) -> tuple[RefSite, ...]:
    sites: list[RefSite] = []
    for index, item in enumerate(config.inputs):
        sites.extend(value_ref_sites(f"/config/inputs/{index}/value", item.value))
    return tuple(sites)


CODE_SPEC = NodeSpec(
    type=NodeType.CODE,
    node_model=CodeNode,
    config_model=CodeConfig,
    kinds=BOTH_KINDS,
    milestone="M3",
    supports_error_policy=True,
    outputs=code_outputs,
    handles=out_handle,
    ref_sites=code_ref_sites,
    template_sites=no_template_sites,
)
