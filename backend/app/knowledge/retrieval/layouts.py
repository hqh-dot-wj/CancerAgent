"""向量空间布局的进程内缓存：空间创建后不可修改，按空间 id 缓存，省掉每次检索去模型中心取一遍。"""

from __future__ import annotations

from app.knowledge.ports import ModelHubPort
from app.knowledge.vectors import SpaceLayout

__all__ = ["LAYOUTS", "SpaceLayoutCache"]


class SpaceLayoutCache:
    """refresh=True 时绕过缓存重取：查询向量的维度和缓存对不上时用（库被重建、id 被复用）。"""

    def __init__(self) -> None:
        self._items: dict[int, SpaceLayout] = {}

    async def layout_for(
        self, model_hub: ModelHubPort, space_id: int, *, refresh: bool = False
    ) -> SpaceLayout | None:
        cached = None if refresh else self._items.get(space_id)
        if cached is not None:
            return cached
        space = await model_hub.get_embedding_space(space_id)
        if space is None:
            self._items.pop(space_id, None)
            return None
        layout = SpaceLayout.from_space(space)
        self._items[space_id] = layout
        return layout


LAYOUTS = SpaceLayoutCache()
