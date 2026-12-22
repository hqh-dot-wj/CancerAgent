"""带 action=use 的模型、路由列表项（docs/design/agent-v1.md 第 18.4 节）。

画布和表单的下拉框用：只要求登录，只列当前登录人能用的，字段是 ModelOut、ModelRouteOut 的子集，
不含供应商、凭据、单价、限流和调用参数（完整的列表照旧要 model.read）。
"""

from __future__ import annotations

from app.core.schemas import BaseSchema
from app.model_hub.domain.enums import ModelCapability, ModelCategory, ModelTier, ResourceStatus

__all__ = ["UsableModelOut", "UsableRouteOut"]


class UsableModelOut(BaseSchema):
    """vision_upgrade_model_id 留着：判断能不能看图要算上视觉升级模型，和完整列表同一口径。"""

    id: str
    category: ModelCategory
    model_name: str
    display_name: str
    tier: ModelTier
    capabilities: list[ModelCapability]
    max_context_tokens: int
    max_output_tokens: int
    vision_upgrade_model_id: str | None
    status: ResourceStatus


class UsableRouteOut(BaseSchema):
    """category、capabilities 取主模型的，和发布校验（describe_targets）同一口径：
    主模型对当前登录人不可见时也能按能力筛选。路由或主模型停用时 status 为 disabled。
    """

    id: str
    alias: str
    description: str | None
    primary_model_id: str
    category: ModelCategory
    capabilities: list[ModelCapability]
    status: ResourceStatus
