"""引用检查（docs/design/model-hub-v2.md 第 6.8 节）：内部引用与知识库登记的引用合在一起。

内部引用的 SQL 在 test_model_hub_manage_pg.py 里用真实行验证；这里用替身覆盖门面的口径：
有引用时删除返回 409 且引用接口列全，没有引用时删除成功，各类查询把对的对象交给引用源。
"""

from __future__ import annotations

from collections.abc import Awaitable, Sequence
from dataclasses import dataclass, field, replace
from http import HTTPStatus

import pytest

from app.core.audit import AuditLogTable
from app.core.errors import AppError
from app.model_hub.admin.management import Actor, ManagementDeps, ModelHubManagement
from app.model_hub.admin.references import ModelReferenceRegistry
from app.model_hub.domain import DataResidency, ModelCategory, ModelTier, ProtocolKind
from app.model_hub.domain.enums import AuthType, DialectKind, HostingType
from app.model_hub.domain.ports import RowMeta
from app.model_hub.domain.references import ExternalReference, ReferenceKind, ReferenceQuery
from app.model_hub.domain.snapshots import (
    EmbeddingSpaceSnapshot,
    ModelSnapshot,
    ProviderSnapshot,
    RouteGroupSnapshot,
)
from app.model_hub.gateway import ModelGateway
from tests.unit.test_model_hub_gateway_and_admin import InMemoryModelHubStore, _new_cipher

pytestmark = pytest.mark.unit

ACTOR = Actor(actor_id="usr_ops", client_ip="10.1.2.3")
PROVIDER_ID = "prv_ref"
TARGET = "mdl_target"
LONELY = "mdl_lonely"
ALIAS = "@kb/ocr"
SPACE_ID = 7


def _ref(kind: ReferenceKind, ref_id: str, field_name: str, target: str) -> ExternalReference:
    return ExternalReference(kind, ref_id, f"{kind.value}:{ref_id}", field_name, target)


INTERNAL = [
    _ref(ReferenceKind.ROUTE, "mrt_fb", "fallback_model_ids", TARGET),
    _ref(ReferenceKind.EMBEDDING_SPACE, str(SPACE_ID), "model_id", TARGET),
    _ref(ReferenceKind.MODEL, "mdl_big", "long_context_upgrade_model_id", TARGET),
]
KNOWLEDGE = _ref(ReferenceKind.KNOWLEDGE_BASE, "kb_1", "ocr_model_or_route", TARGET)
OCR_SETTING = "KNOWLEDGE_OCR_DEFAULT_ROUTE"
CONFIG = _ref(ReferenceKind.CONFIG, OCR_SETTING, OCR_SETTING, ALIAS)
SPACE_USER = _ref(ReferenceKind.KNOWLEDGE_BASE, "kb_2", "space_id", str(SPACE_ID))


@dataclass
class FakeSession:
    """只接审计行：record_audit 只调 session.add。"""

    added: list[AuditLogTable] = field(default_factory=list)

    def add(self, row: AuditLogTable) -> None:
        self.added.append(row)

    def actions(self) -> list[str]:
        return [row.action for row in self.added]


@dataclass
class FakeKnowledgeSource:
    """按查询里的对象返回知识库与配置的引用，并记下每次查询。"""

    queries: list[ReferenceQuery] = field(default_factory=list)

    async def find_references(
        self, session: object, query: ReferenceQuery
    ) -> list[ExternalReference]:
        _ = session
        self.queries.append(query)
        found = [KNOWLEDGE] if TARGET in query.model_ids else []
        found += [CONFIG] if ALIAS in query.route_aliases else []
        found += [SPACE_USER] if SPACE_ID in query.space_ids else []
        return found

    async def describe(self, session: object, kind: str, ids: Sequence[str]) -> dict[str, str]:
        _ = (session, kind, ids)
        return {}


@dataclass
class FakeManageStore:
    """ModelHubManageStore 里这几个流程用到的方法。"""

    routes: dict[str, RouteGroupSnapshot] = field(default_factory=dict)
    deleted: list[str] = field(default_factory=list)
    queries: list[ReferenceQuery] = field(default_factory=list)

    async def find_internal_references(self, query: ReferenceQuery) -> list[ExternalReference]:
        self.queries.append(query)
        return [ref for ref in INTERNAL if ref.target in query.model_ids]

    async def load_route(self, route_id: str) -> RouteGroupSnapshot | None:
        return self.routes.get(route_id)

    async def load_model_meta(self, model_ids: Sequence[str]) -> dict[str, RowMeta]:
        _ = model_ids
        return {}

    async def delete_model(self, model_id: str) -> bool:
        self.deleted.append(model_id)
        return True

    async def delete_route(self, route_id: str) -> bool:
        self.deleted.append(route_id)
        return True


@dataclass
class Env:
    deps: ManagementDeps
    store: FakeManageStore
    source: FakeKnowledgeSource
    session: FakeSession

    @property
    def management(self) -> ModelHubManagement:
        return ModelHubManagement(self.deps)


def _model(model_id: str) -> ModelSnapshot:
    return ModelSnapshot(
        id=model_id,
        provider_id=PROVIDER_ID,
        category=ModelCategory.LLM,
        model_name=model_id,
        display_name=model_id,
        tier=ModelTier.BALANCED,
    )


def _env() -> Env:
    catalog = InMemoryModelHubStore()
    catalog.providers[PROVIDER_ID] = ProviderSnapshot(
        id=PROVIDER_ID,
        preset_key="qwen",
        name="百炼",
        hosting_type=HostingType.DOMESTIC_CLOUD,
        data_residency=DataResidency.DOMESTIC,
        chat_protocol=ProtocolKind.OPENAI_COMPAT,
        embed_protocol=None,
        rerank_protocol=None,
        dialect=DialectKind.QWEN,
        auth_type=AuthType.BEARER,
        base_url="https://dashscope.example.com/v1",
    )
    catalog.models = {TARGET: _model(TARGET), LONELY: _model(LONELY)}
    catalog.spaces[SPACE_ID] = EmbeddingSpaceSnapshot(
        id=SPACE_ID, name="kb-space", model_id=TARGET, model_version="v1", dims=32
    )
    store = FakeManageStore(
        routes={
            "mrt_ocr": RouteGroupSnapshot(
                id="mrt_ocr", alias=ALIAS, category=ModelCategory.LLM, primary_model_id=LONELY
            ),
            "mrt_free": RouteGroupSnapshot(
                id="mrt_free", alias="@free", category=ModelCategory.LLM, primary_model_id=LONELY
            ),
        }
    )
    source = FakeKnowledgeSource()
    registry = ModelReferenceRegistry()
    registry.register(source)
    session = FakeSession()
    cipher = _new_cipher()
    deps = ManagementDeps(
        catalog=catalog,
        gateway=ModelGateway(store=catalog, cipher=cipher),
        cipher=cipher,
        manage_store=store,
        audit_session=session,
        references=registry,
    )
    return Env(deps, store, source, session)


async def _error(coro: Awaitable[object]) -> AppError:
    with pytest.raises(AppError) as caught:
        await coro
    return caught.value


async def test_model_references_list_internal_then_external() -> None:
    env = _env()
    refs = await env.management.model_references(TARGET)
    assert [(r.kind, r.id, r.field) for r in refs.items] == [
        (ReferenceKind.ROUTE, "mrt_fb", "fallback_model_ids"),
        (ReferenceKind.EMBEDDING_SPACE, str(SPACE_ID), "model_id"),
        (ReferenceKind.MODEL, "mdl_big", "long_context_upgrade_model_id"),
        (ReferenceKind.KNOWLEDGE_BASE, "kb_1", "ocr_model_or_route"),
    ]
    assert env.source.queries == [ReferenceQuery(model_ids=(TARGET,))]


async def test_delete_referenced_model_is_409_and_keeps_the_row() -> None:
    env = _env()
    err = await _error(env.management.delete_model(TARGET, actor=ACTOR))
    assert (err.status_code, err.code) == (HTTPStatus.CONFLICT, "MODEL_HUB_RESOURCE_IN_USE")
    assert err.detail == f"被 {len(INTERNAL) + 1} 处引用"
    assert env.store.deleted == []
    assert env.session.actions() == []


async def test_delete_unreferenced_model_succeeds_and_audits() -> None:
    env = _env()
    await env.management.delete_model(LONELY, actor=ACTOR)
    assert env.store.deleted == [LONELY]
    assert env.session.actions() == ["model_hub.model.delete"]
    row = env.session.added[0]
    assert (row.actor_id, row.ip, row.resource_id) == (ACTOR.actor_id, ACTOR.client_ip, LONELY)


async def test_route_referenced_by_config_cannot_be_deleted() -> None:
    env = _env()
    refs = await env.management.route_references("mrt_ocr")
    assert [(r.kind, r.target) for r in refs.items] == [(ReferenceKind.CONFIG, ALIAS)]
    err = await _error(env.management.delete_route("mrt_ocr", actor=ACTOR))
    assert err.code == "MODEL_HUB_RESOURCE_IN_USE"
    # 引用源按别名查，而不是路由 id
    assert env.source.queries[-1] == ReferenceQuery(route_aliases=(ALIAS,))

    await env.management.delete_route("mrt_free", actor=ACTOR)
    assert env.store.deleted == ["mrt_free"]
    assert env.session.actions() == ["model_hub.route.delete"]


async def test_space_references_come_from_knowledge() -> None:
    env = _env()
    refs = await env.management.space_references(SPACE_ID)
    assert [(r.kind, r.id, r.field) for r in refs.items] == [
        (ReferenceKind.KNOWLEDGE_BASE, "kb_2", "space_id")
    ]
    err = await _error(env.management.space_references(SPACE_ID + 1))
    assert (err.status_code, err.code) == (HTTPStatus.NOT_FOUND, "EMBEDDING_SPACE_NOT_FOUND")


async def test_missing_targets_are_404() -> None:
    env = _env()
    model_err = await _error(env.management.model_references("mdl_missing"))
    route_err = await _error(env.management.delete_route("mrt_missing", actor=ACTOR))
    assert (model_err.code, route_err.code) == ("MODEL_NOT_FOUND", "ROUTE_NOT_FOUND")


async def test_without_session_only_internal_references_count() -> None:
    """不连数据库的装配里没有会话，知识库的引用源不被调用。"""
    env = _env()
    deps = replace(env.deps, audit_session=None)
    refs = await ModelHubManagement(deps).model_references(TARGET)
    assert len(refs.items) == len(INTERNAL)
    assert env.source.queries == []


async def test_uninitialized_without_manage_store() -> None:
    env = _env()
    deps = replace(env.deps, manage_store=None)
    err = await _error(ModelHubManagement(deps).route_detail("mrt_ocr"))
    assert err.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert err.code == "MODEL_HUB_UNINITIALIZED"
