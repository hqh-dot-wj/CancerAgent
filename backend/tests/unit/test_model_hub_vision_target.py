"""target_supports_vision：按目录配置判断模型 id 或路由别名能否看图。"""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from app.model_hub.domain import ModelCapability, ModelCategory, ModelTier, ResourceStatus
from app.model_hub.domain.snapshots import ModelSnapshot, RouteGroupSnapshot
from app.model_hub.routing.capabilities import target_supports_vision

pytestmark = pytest.mark.unit

VISION = frozenset({ModelCapability.TEXT, ModelCapability.VISION})
TEXT = frozenset({ModelCapability.TEXT})
DISABLED = ResourceStatus.DISABLED


@dataclass
class Catalog:
    models: dict[str, ModelSnapshot] = field(default_factory=dict)
    routes: dict[str, RouteGroupSnapshot] = field(default_factory=dict)

    async def get_model(self, model_id: str) -> ModelSnapshot | None:
        return self.models.get(model_id)

    async def get_route_by_alias(self, alias: str) -> RouteGroupSnapshot | None:
        return self.routes.get(alias)

    def model(
        self,
        model_id: str,
        capabilities: frozenset[ModelCapability],
        *,
        category: ModelCategory = ModelCategory.LLM,
        status: ResourceStatus = ResourceStatus.ENABLED,
        vision_upgrade: str | None = None,
    ) -> None:
        self.models[model_id] = ModelSnapshot(
            id=model_id,
            provider_id="p",
            category=category,
            model_name=model_id,
            display_name=model_id,
            tier=ModelTier.BALANCED,
            capabilities=capabilities,
            status=status,
            vision_upgrade_model_id=vision_upgrade,
        )

    def route(
        self,
        alias: str,
        primary: str,
        *,
        category: ModelCategory = ModelCategory.LLM,
        status: ResourceStatus = ResourceStatus.ENABLED,
    ) -> None:
        self.routes[alias] = RouteGroupSnapshot(
            id=alias, alias=alias, category=category, primary_model_id=primary, status=status
        )


@pytest.fixture
def catalog() -> Catalog:
    catalog = Catalog()
    catalog.model("vl", VISION)
    catalog.model("chat", TEXT)
    catalog.model("chat-up", TEXT, vision_upgrade="vl")
    catalog.model("chat-up-off", TEXT, vision_upgrade="vl-off")
    catalog.model("vl-off", VISION, status=DISABLED)
    catalog.model("ocr", VISION, category=ModelCategory.OCR_DOC)
    catalog.route("@vision", "vl")
    catalog.route("@chat", "chat")
    catalog.route("@upgrade", "chat-up")
    catalog.route("@off", "vl", status=DISABLED)
    catalog.route("@ocr", "ocr", category=ModelCategory.OCR_DOC)
    return catalog


@pytest.mark.parametrize(
    ("target", "expected"),
    [
        ("vl", True),
        ("chat", False),
        ("chat-up", True),  # 自己不能看图，但配了能看图的视觉升级模型
        ("chat-up-off", False),  # 升级模型已停用
        ("vl-off", False),
        ("ocr", False),  # 不是对话模型
        ("missing", False),
        ("@vision", True),
        ("@chat", False),
        ("@upgrade", True),
        ("@off", False),
        ("@ocr", False),
        ("@missing", False),
    ],
)
async def test_vision_follows_the_catalog(catalog: Catalog, target: str, expected: bool) -> None:
    assert await target_supports_vision(catalog, target) is expected
