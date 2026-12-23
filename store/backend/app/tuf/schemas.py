"""签名状态接口的响应（docs/design/store-v1.md 4.9、13 节）。"""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from app.enums import TufRole


class SigningRoleOut(BaseModel):
    role: TufRole
    version: int
    signed_at: datetime
    expires_at: datetime
    key_ids: list[str]
    threshold: int


class SigningStatusOut(BaseModel):
    """roles 为空：还没做过 root 仪式，或者第一次元数据还没发布。"""

    roles: list[SigningRoleOut]
    pending_changes: int = Field(description="等着发布的变动：签名中的版本，等着撤回、恢复、吊销的")
    busy: bool = Field(description="有发布或重签的任务在排队或运行")
    last_error: str | None = Field(description="最近一次任务失败的原因，成功以后清空")
