"""版本的接口模型（docs/design/agent-v1.md 第 8、12.3–12.5 节）。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import Field

from app.agent.dsl import Graph, GraphShape
from app.core.schemas import BaseSchema
from app.iam.schemas.common import UserBrief
from app.iam.schemas.names import TEXT_RULE

PUBLISH_NOTE_MAX_LENGTH = 200

PublishNote = Annotated[str, Field(max_length=PUBLISH_NOTE_MAX_LENGTH), TEXT_RULE]


class PublishIn(BaseSchema):
    """请求头带草稿的 If-Match。"""

    note: PublishNote = ""


class RollbackIn(BaseSchema):
    version_id: str


class AgentVersionOut(BaseSchema):
    id: str
    version: int
    note: str
    graph_hash: str
    published_by: UserBrief | None
    published_at: datetime
    is_current: bool


class AgentVersionDetailOut(AgentVersionOut):
    """只读查看和对比用：graph 已经过 dsl/migrate.py 升级。"""

    graph: Graph
    shape: GraphShape
