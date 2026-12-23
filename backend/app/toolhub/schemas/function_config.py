"""函数工具的配置与密钥（docs/design/executor-v1.md 10.4），工具详情和绑定共用的模型。

- 非密钥的值原样进出；密钥只写不读：请求里是 SecretStr，响应里只有每项一个提示；
- 配置项的名字、类型、是否密钥由版本的 config_schema 决定，服务层按它校验，模型只限形状；
- 和 functions.py 分开放，是因为 tools.py、bindings.py 都要用，而 functions.py 又要用 tools.py
  里的名称类型。
"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import Field

from app.core.schemas import BaseSchema

CONFIG_NAME_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
CONFIG_ITEMS_MAX = 20
CONFIG_STRING_MAX_LENGTH = 4096

ConfigName = Annotated[str, Field(pattern=CONFIG_NAME_PATTERN)]
ConfigValue = Annotated[str, Field(max_length=CONFIG_STRING_MAX_LENGTH)] | bool | int | float
JsonSchema = dict[str, Any]


class FunctionConfigOut(BaseSchema):
    """一份配置：工具级的（shared），或者绑定上的（per_binding）。"""

    config_schema: JsonSchema | None = Field(
        description="当前版本的 config_schema；还没发布时取草稿的"
    )
    config: dict[str, Any] = Field(description="非密钥配置的值")
    secret_hints: dict[str, str] = Field(description="已经填了的密钥，每项一个脱敏提示")
    missing: list[str] = Field(
        description="必填但还没有值的配置项；不为空时调用报 TOOL_UNAVAILABLE"
    )


class FunctionToolOut(BaseSchema):
    """ToolOut.function：函数工具的摘要。"""

    current_version_id: str | None = Field(description="还没发布过时为空，不能调用")
    current_version_number: int | None
    operation: str | None = Field(description="当前版本的操作名；还没发布时为空")
    config: FunctionConfigOut | None = Field(description="工具级的配置；per_binding 的工具为空")
