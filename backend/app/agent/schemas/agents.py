"""智能体的接口模型（docs/design/agent-v1.md 第 8、12.1、12.7 节）。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import Field

from app.agent.dsl import FieldDecl, VarType
from app.agent.enums import AgentKind
from app.core.schemas import BaseSchema
from app.iam.schemas.common import UserBrief
from app.iam.schemas.names import NAME_RULE, TEXT_RULE

AGENT_NAME_MAX_LENGTH = 50
AGENT_DESCRIPTION_MAX_LENGTH = 500

# 名称规则同 IAM：NFC、拒绝不可见字符；说明在多行文本框里填写，允许换行
AgentName = Annotated[str, Field(min_length=1, max_length=AGENT_NAME_MAX_LENGTH), NAME_RULE]
AgentDescription = Annotated[str, Field(max_length=AGENT_DESCRIPTION_MAX_LENGTH), TEXT_RULE]


class AgentCreateIn(BaseSchema):
    """按类型生成简单模式的默认草稿（第 2.9 节）。"""

    name: AgentName
    kind: AgentKind
    description: AgentDescription = ""


class AgentUpdateIn(BaseSchema):
    """只改名称和说明；类型不能改。"""

    name: AgentName | None = None
    description: AgentDescription | None = None


class AgentVersionBrief(BaseSchema):
    id: str
    version: int
    published_at: datetime


class AgentListItem(BaseSchema):
    """my_actions：当前登录人在这个智能体上能做的动作，排好序。"""

    id: str
    name: str
    description: str
    kind: AgentKind
    owner_id: str
    current_version: AgentVersionBrief | None
    has_unpublished_changes: bool
    updated_at: datetime
    my_actions: list[str]


class AgentOut(AgentListItem):
    draft_revision: int
    draft_updated_at: datetime
    draft_updated_by: UserBrief | None = Field(description="最后编辑人；账号已删除时为 null")
    created_at: datetime


class AgentIoOutput(BaseSchema):
    name: str
    type: VarType


class AgentIoOut(BaseSchema):
    """当前版本的输入输出，子流程和智能体工具的面板用（第 28.4 节）。

    inputs：任务型是开始节点的 inputs，对话型是 query；
    outputs：任务型是结束节点的输出（类型已推导），对话型是 text。
    """

    agent_id: str
    version_id: str
    name: str
    description: str
    kind: AgentKind
    inputs: list[FieldDecl]
    outputs: list[AgentIoOutput]
