"""代码节点的取值校验（docs/design/executor-v1.md 9.2）：结构校验第 7 步的一部分，不查库。

- 输入名、输出名按 check_names：必填、格式、保留名、重复（报在后出现的那个上）。
  输入名是 main 的参数名，不能是 Python 的关键字（软关键字 match、case、type、_ 可以当参数名）；
  输出名不能是失败分支写的 error_code、error_message；
- 输出类型不能是 file、array[file]：沙箱里没有平台的文件存储（FIELD_INVALID）；
- 输入的值没填（含常量 null）、代码为空：FIELD_REQUIRED；
- 不查语法、不读签名：平台进程不解析用户代码，写错了运行时报 CODE_FAILED。
"""

from __future__ import annotations

import keyword

from app.agent.dsl.node_base import FAILURE_OUTPUTS
from app.agent.dsl.nodes import CODE_OUTPUT_FILE_TYPES, CodeConfig
from app.agent.enums import AgentKind
from app.agent.validation.common import Found, check_names, require_text, require_value
from app.agent.validation.report import IssueCode

__all__ = ["CODE_PATH", "INPUT_RESERVED_NAMES", "OUTPUT_RESERVED_NAMES", "code_values"]

CODE_PATH = "/config/code"
INPUT_RESERVED_NAMES = frozenset(keyword.kwlist)
OUTPUT_RESERVED_NAMES = frozenset(item.name for item in FAILURE_OUTPUTS)
_INPUTS = "/config/inputs"
_OUTPUTS = "/config/outputs"


def code_values(config: CodeConfig, kind: AgentKind, found: Found) -> None:
    require_text(found, CODE_PATH, config.code)
    check_names(found, _INPUTS, [item.name for item in config.inputs], INPUT_RESERVED_NAMES)
    for index, item in enumerate(config.inputs):
        require_value(found, f"{_INPUTS}/{index}/value", item.value)
    check_names(found, _OUTPUTS, [item.name for item in config.outputs], OUTPUT_RESERVED_NAMES)
    for index, output in enumerate(config.outputs):
        if output.type in CODE_OUTPUT_FILE_TYPES:
            found.report(IssueCode.FIELD_INVALID, f"{_OUTPUTS}/{index}/type")
