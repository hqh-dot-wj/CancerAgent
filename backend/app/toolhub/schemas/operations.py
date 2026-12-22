"""操作的接口模型（docs/design/toolhub-v1.md 第 3.4–3.6、9.2 节）。

- GET /tools/{id}/operations 只列可调用的（2.7 的前两条），字段取自复核过的定义，
  同 agent-v1.md 第 7 节的 OperationDescriptor，另带 timeout_ms；
- GET /tools/{id}/catalog 列全部操作，含待复核、已移除、已停用的，字段取自当前定义；
- 复核和改开关不带 If-Match：tool_operation 没有 version 列，复核靠 definition_hash 防并发。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Self

from pydantic import Field, model_validator

from app.core.schemas import BaseSchema
from app.toolhub.enums import ReviewStatus, SideEffectSource
from app.toolhub.schemas.common import (
    DefinitionHash,
    OperationAnnotationsOut,
    ToolhubInput,
    ToolhubWarning,
    reject_nulls,
)


class ToolOperationOut(BaseSchema):
    """可调用的操作。title 依次取 title、annotations.title、name；description 去掉了零宽和
    双向控制字符；output_schema 的根不是对象时包了一层 {"value": …}（4.4）。"""

    operation: str
    title: str
    description: str
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None
    side_effect: bool
    timeout_ms: int = Field(description="工具的单次调用上限，节点面板的超时控件用")


class CatalogOperationOut(ToolOperationOut):
    """工具详情「操作」页签的一行。title、description、schema 取自当前定义。"""

    review_status: ReviewStatus
    enabled: bool
    side_effect_source: SideEffectSource
    warnings: list[ToolhubWarning]


class OperationDefinitionOut(BaseSchema):
    """一份操作定义，字段名从 MCP 的写法转成下划线写法；描述是原文，复核时对比用。"""

    title: str | None
    description: str | None
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None
    annotations: OperationAnnotationsOut | None


class OperationDetailOut(BaseSchema):
    """复核抽屉：当前定义和已复核定义。复核时把 current_hash 作为 definition_hash 提交。"""

    operation: str
    review_status: ReviewStatus
    enabled: bool
    side_effect: bool
    side_effect_source: SideEffectSource
    warnings: list[ToolhubWarning]
    current_definition: OperationDefinitionOut
    current_hash: str
    approved_definition: OperationDefinitionOut | None
    approved_hash: str | None
    approved_by: str | None
    approved_at: datetime | None
    first_seen_at: datetime
    last_seen_at: datetime


# 都不能传 null
_NO_NULLABLE_FIELDS: frozenset[str] = frozenset()


class OperationUpdateIn(ToolhubInput):
    """改副作用或启停。改了 side_effect 以后 side_effect_source 变成 admin（3.6）。"""

    enabled: bool | None = None
    side_effect: bool | None = None

    @model_validator(mode="after")
    def _reject_nulls(self) -> Self:
        reject_nulls(self, _NO_NULLABLE_FIELDS)
        return self


class OperationApproveIn(ToolhubInput):
    """definition_hash 不等于当前的 current_hash 时 409 OPERATION_CHANGED（3.5）。"""

    definition_hash: DefinitionHash
    side_effect: bool
    enabled: bool
