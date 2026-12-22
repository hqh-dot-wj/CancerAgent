"""草稿的接口模型（docs/design/agent-v1.md 第 8、12.2 节）。"""

from __future__ import annotations

from enum import StrEnum

from pydantic import Field

from app.agent.dsl import Graph, GraphShape, LimitBounds, VarType
from app.agent.dsl.scope import VariableSource
from app.agent.validation.report import Issue
from app.core.errors import ProblemDetail
from app.core.schemas import BaseSchema


class IssueScope(StrEnum):
    DRAFT = "draft"  # 和保存草稿时一样：资源只查存在性
    PUBLISH = "publish"  # 按发布的标准检查，包括使用权


class DraftOut(BaseSchema):
    """响应头带 ETag（由 revision 生成），保存和发布都要带 If-Match。"""

    graph: Graph
    revision: int
    shape: GraphShape = Field(description="后端判断的形状：simple 时前端可以用表单")
    issues: list[Issue]
    has_unpublished_changes: bool
    limit_bounds: LimitBounds = Field(
        description="按智能体类型给出图上 limits 每一项的默认值和上限"
    )


class DraftPutIn(BaseSchema):
    graph: Graph


class DraftIssuesOut(BaseSchema):
    revision: int
    issues: list[Issue]


class NodeRefOut(BaseSchema):
    """节点用到的一个变量。单节点试跑的表单按它生成，source 为 sys 的不用填。"""

    ref: str = Field(
        description="「命名空间.名字」，如 start.query、kb_1.result；也是 node_inputs 的键"
    )
    type: VarType | None = Field(description="推不出类型时为 null，如引用了结束节点的输出")
    source: VariableSource


class NodeRefsOut(BaseSchema):
    """按配置里第一次出现的顺序；同一个变量只列一次。"""

    revision: int = Field(description="按哪一版草稿算的")
    refs: list[NodeRefOut]


class GraphInvalidProblem(ProblemDetail):
    """保存草稿、发布、回滚、调试运行的 400：problem+json，GRAPH_INVALID 时带扩展成员 issues。

    DSL_VERSION_UNSUPPORTED、AGENT_KIND_MISMATCH 等其他 400 只有标准成员。
    """

    issues: list[Issue] | None = Field(default=None, description="只有 GRAPH_INVALID 带")
