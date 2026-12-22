"""模型、路由列表的 action=use（真实 PostgreSQL + SQL 版 IAM，agent-v1.md 第 18.4 节）。

- 带 action=use 只要求登录，只列自己能用的：全员、本人被授了「使用」的；
  持有 model.manage 的人看到全部。
- 每项只有选模型要用的字段，不含供应商、凭据、单价、限流和调用参数。
- 路由的类别、能力取主模型的，主模型对他不可见也一样；路由或主模型停用时 status 为 disabled。
- 不带 action 照旧要 model.read：没有时 403 并记拒绝审计，门面不被调用。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.iam.permissions import Subject, SubjectType
from app.iam.ports import UserRecord
from app.model_hub.domain import ModelCapability, ModelCategory
from app.model_hub.router import get_model_hub_service
from app.model_hub.router import router as model_hub_router
from tests.helpers.knowledge_app import KnowledgeTestApp, build_knowledge_app, create_user
from tests.helpers.knowledge_bases_support import audit_rows
from tests.helpers.model_hub_seed import (
    disable,
    grant_use,
    revoke_everyone,
    seed_model,
    seed_provider,
    seed_route,
)

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

MODELS = "/api/admin/v1/model-hub/models"
ROUTES = "/api/admin/v1/model-hub/routes"
USABLE_MODEL_FIELDS = {
    "id",
    "category",
    "model_name",
    "display_name",
    "tier",
    "capabilities",
    "max_context_tokens",
    "max_output_tokens",
    "vision_upgrade_model_id",
    "status",
}
USABLE_ROUTE_FIELDS = {
    "id",
    "alias",
    "description",
    "primary_model_id",
    "category",
    "capabilities",
    "status",
}


class _Facade:
    """不带 action 的列表走门面。

    门面返回空列表，按使用权过滤则会列出公共模型：从结果能看出走了哪条路。
    """

    async def list_models(self, **_kwargs: object) -> list[object]:
        return []

    async def list_routes(self) -> list[object]:
        return []


@dataclass(frozen=True)
class Catalog:
    public: str
    private: str
    hidden: str


@pytest.fixture
async def mapp(
    pg_session_factory: Factory, test_settings: Settings
) -> AsyncIterator[KnowledgeTestApp]:
    harness = build_knowledge_app(
        model_hub_router, pg_session_factory, settings=test_settings, prefix=""
    )
    harness.app.dependency_overrides[get_model_hub_service] = _Facade
    try:
        yield harness
    finally:
        await harness.aclose()


@pytest.fixture
async def alice(mapp: KnowledgeTestApp) -> UserRecord:
    return await create_user(mapp.factory, "alice")


@pytest.fixture
async def catalog(mapp: KnowledgeTestApp, alice: UserRecord) -> Catalog:
    """公共模型全员可用；专用模型只授给 alice；收回的谁都没授。

    @assist 的主模型是专用模型，@offline 的主模型收回且停用，@private 收回了全员授权。
    """
    async with mapp.factory() as session:
        provider_id = await seed_provider(session)
        public = await seed_model(
            session,
            provider_id,
            "公共",
            capabilities=(ModelCapability.TEXT, ModelCapability.VISION),
        )
        private = await seed_model(
            session,
            provider_id,
            "专用",
            capabilities=(ModelCapability.TEXT, ModelCapability.TOOL_CALL),
        )
        hidden = await seed_model(session, provider_id, "收回", category=ModelCategory.RERANK)
        await seed_route(session, "@assist", private, description="助手")
        await seed_route(session, "@offline", hidden, category=ModelCategory.RERANK)
        private_route = await seed_route(session, "@private", public)
        for resource_id in (private, hidden, private_route):
            await revoke_everyone(session, resource_id)
        await grant_use(session, private, Subject(SubjectType.USER, alice.id))
        await disable(session, hidden)
        await session.commit()
    return Catalog(public=public, private=private, hidden=hidden)


async def _client(mapp: KnowledgeTestApp, username: str, *permissions: str) -> httpx.AsyncClient:
    return await mapp.login(await create_user(mapp.factory, username, permissions=permissions))


async def _items(client: httpx.AsyncClient, url: str, **params: str) -> list[dict[str, Any]]:
    response = await client.get(url, params={"action": "use", **params})
    assert response.status_code == HTTPStatus.OK, response.text
    return list(response.json())


@pytest.mark.security
async def test_models_use_list_only_shows_usable(
    mapp: KnowledgeTestApp, alice: UserRecord, catalog: Catalog
) -> None:
    nobody = await _client(mapp, "nobody")
    items = await _items(nobody, MODELS)
    assert [item["id"] for item in items] == [catalog.public]
    assert set(items[0]) == USABLE_MODEL_FIELDS
    assert items[0]["capabilities"] == ["text", "vision"]

    alice_items = await _items(await mapp.login(alice), MODELS)
    assert [item["id"] for item in alice_items] == [catalog.public, catalog.private]

    manager = await _client(mapp, "manager", "model.manage")
    managed = await _items(manager, MODELS)
    assert [item["id"] for item in managed] == [catalog.public, catalog.private, catalog.hidden]
    assert managed[-1]["status"] == "disabled"


@pytest.mark.security
async def test_routes_use_list_takes_primary_model_fields(
    mapp: KnowledgeTestApp, catalog: Catalog
) -> None:
    nobody = await _client(mapp, "nobody")
    items = {item["alias"]: item for item in await _items(nobody, ROUTES)}
    assert list(items) == ["@assist", "@offline"]
    assert set(items["@assist"]) == USABLE_ROUTE_FIELDS
    # 主模型（专用）对他不可见，路由照样按主模型的类别和能力给出
    assert items["@assist"]["primary_model_id"] == catalog.private
    assert items["@assist"]["category"] == "llm"
    assert items["@assist"]["capabilities"] == ["text", "tool_call"]
    assert (items["@assist"]["description"], items["@assist"]["status"]) == ("助手", "enabled")
    assert (items["@offline"]["category"], items["@offline"]["status"]) == ("rerank", "disabled")

    manager = await _client(mapp, "manager", "model.manage")
    aliases = [item["alias"] for item in await _items(manager, ROUTES)]
    assert aliases == ["@assist", "@offline", "@private"]


@pytest.mark.security
async def test_use_list_filters_by_category(mapp: KnowledgeTestApp, catalog: Catalog) -> None:
    nobody = await _client(mapp, "nobody")
    assert [item["id"] for item in await _items(nobody, MODELS, category="llm")] == [catalog.public]
    assert await _items(nobody, MODELS, category="rerank") == []
    manager = await _client(mapp, "manager", "model.manage")
    assert [item["id"] for item in await _items(manager, MODELS, category="rerank")] == [
        catalog.hidden
    ]
    wrong = await nobody.get(MODELS, params={"action": "view"})
    assert wrong.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


@pytest.mark.security
@pytest.mark.usefixtures("catalog")
async def test_lists_without_action_still_need_model_read(mapp: KnowledgeTestApp) -> None:
    nobody = await _client(mapp, "nobody")
    for url in (MODELS, ROUTES):
        denied = await nobody.get(url)
        assert denied.status_code == HTTPStatus.FORBIDDEN, url
        assert denied.json()["code"] == "PERMISSION_DENIED"
    rows = await audit_rows(mapp.factory, "authz.denied")
    assert [row.summary["permission"] for row in rows] == ["model.read", "model.read"]

    reader = await _client(mapp, "reader", "model.read")
    for url in (MODELS, ROUTES):
        response = await reader.get(url)
        assert response.status_code == HTTPStatus.OK, response.text
        assert response.json() == []
