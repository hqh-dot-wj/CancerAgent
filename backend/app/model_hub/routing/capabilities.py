"""按配置判断一个调用目标（模型 id 或 @ 开头的路由别名）有没有某项能力。

给保存设置时的校验用，比如知识库的图片理解模型要能看图。只看目录配置：
模型或路由不存在、已停用、不是对话模型都算没有；供应商此刻是否可用、驻留等级不在这里管，
那些在真正调用时由 RoutingPolicyEngine 判断。
"""

from __future__ import annotations

from app.model_hub.domain.enums import ModelCapability, ModelCategory, ResourceStatus
from app.model_hub.domain.ports import ModelCatalogStore
from app.model_hub.domain.snapshots import ModelSnapshot

__all__ = ["ROUTE_PREFIX", "target_supports_vision"]

ROUTE_PREFIX = "@"


async def _enabled_llm(store: ModelCatalogStore, model_id: str) -> ModelSnapshot | None:
    model = await store.get_model(model_id)
    if model is None or model.status != ResourceStatus.ENABLED:
        return None
    return model if model.category == ModelCategory.LLM else None


async def _primary_model_id(store: ModelCatalogStore, target: str) -> str | None:
    """路由别名取主模型；不是别名就是模型 id 本身。"""
    if not target.startswith(ROUTE_PREFIX):
        return target
    route = await store.get_route_by_alias(target)
    if route is None or route.status != ResourceStatus.ENABLED:
        return None
    return route.primary_model_id if route.category == ModelCategory.LLM else None


async def target_supports_vision(store: ModelCatalogStore, target: str) -> bool:
    """主模型本身带 vision，或配了带 vision 的视觉升级模型（和调用时的第 0 层升级一致）。"""
    model_id = await _primary_model_id(store, target)
    model = await _enabled_llm(store, model_id) if model_id else None
    if model is None:
        return False
    if ModelCapability.VISION in model.capabilities:
        return True
    upgrade_id = model.vision_upgrade_model_id
    upgrade = await _enabled_llm(store, upgrade_id) if upgrade_id else None
    return upgrade is not None and ModelCapability.VISION in upgrade.capabilities
