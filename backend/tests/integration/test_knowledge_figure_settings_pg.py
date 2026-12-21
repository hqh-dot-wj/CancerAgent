"""知识库的图片理解设置：接口、校验、权限与库里的约束（knowledge-figures-v1.md 第 7 节）。

- 开图片理解必须允许外发解析，否则 400 FIGURE_REQUIRES_EXTERNAL_PARSE，库里也有 CHECK 兜底；
- 模型按「知识库填的 → 配置默认值」取：都为空报 FIGURE_MODEL_REQUIRED，
  不能看图报 FIGURE_MODEL_NOT_VISION；
- 更新只在图片模式、图片模型、外发开关变了时校验；被拒的更新记一条失败审计；
- 只能看、能用的人改不了这些字段，能编辑的人可以。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from http import HTTPStatus

import pytest
from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.iam.permissions import Level
from app.knowledge.tables import KnowledgeBaseTable
from tests.helpers.knowledge_app import KnowledgeTestApp, create_user
from tests.helpers.knowledge_bases_support import (
    KB_COLLECTION_URL,
    SPACE_ID,
    audit_rows,
    build_k2b_app,
    kb_url,
    load_kb,
    make_kb,
)

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

VISION = "@vision"
TEXT_ONLY = "@chat"
DEFAULT_ROUTE = "@vision-default"
DESCRIBE = {"figure_mode": "describe"}


@pytest.fixture
async def kapp(
    pg_session_factory: Factory, test_settings: Settings
) -> AsyncIterator[KnowledgeTestApp]:
    harness = build_k2b_app(pg_session_factory, test_settings)
    harness.model_hub.vision_targets.update({VISION, DEFAULT_ROUTE})
    try:
        yield harness
    finally:
        await harness.aclose()


def _create(**fields: object) -> dict[str, object]:
    return {"name": "图文手册", "space_id": SPACE_ID, **fields}


async def test_create_defaults_to_off_and_accepts_a_vision_model(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "owner", permissions={"knowledge.create"})
    client = await kapp.login(owner)
    plain = await client.post(KB_COLLECTION_URL, json=_create())
    assert plain.status_code == HTTPStatus.CREATED, plain.text
    body = plain.json()
    assert (body["figure_mode"], body["figure_model_or_route"]) == ("off", None)
    assert body["figure_max_per_document"] == 50
    payload = _create(
        allow_external_parse=True,
        figure_model_or_route=VISION,
        figure_max_per_document=12,
        **DESCRIBE,
    )
    described = await client.post(KB_COLLECTION_URL, json=payload)
    assert described.status_code == HTTPStatus.CREATED, described.text
    body = described.json()
    assert (body["figure_mode"], body["figure_model_or_route"]) == ("describe", VISION)
    assert body["figure_max_per_document"] == 12
    audits = await audit_rows(kapp.factory, "knowledge.base.create")
    assert [audit.summary["figure_mode"] for audit in audits] == ["off", "describe"]


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        # 外发开关不传时取配置默认值 false
        ({"figure_model_or_route": VISION}, "FIGURE_REQUIRES_EXTERNAL_PARSE"),
        (
            {"allow_external_parse": False, "figure_model_or_route": VISION},
            "FIGURE_REQUIRES_EXTERNAL_PARSE",
        ),
        ({"allow_external_parse": True}, "FIGURE_MODEL_REQUIRED"),
        (
            {"allow_external_parse": True, "figure_model_or_route": TEXT_ONLY},
            "FIGURE_MODEL_NOT_VISION",
        ),
    ],
)
async def test_create_rejects_unusable_figure_settings(
    kapp: KnowledgeTestApp, fields: dict[str, object], code: str
) -> None:
    owner = await create_user(kapp.factory, "owner", permissions={"knowledge.create"})
    client = await kapp.login(owner)
    response = await client.post(KB_COLLECTION_URL, json=_create(**DESCRIBE, **fields))
    assert response.status_code == HTTPStatus.BAD_REQUEST, response.text
    assert response.json()["code"] == code
    assert await audit_rows(kapp.factory, "knowledge.base.create") == []


async def test_create_falls_back_to_the_configured_route(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    settings = test_settings.model_copy(update={"knowledge_figure_default_route": DEFAULT_ROUTE})
    harness = build_k2b_app(pg_session_factory, settings)
    harness.model_hub.vision_targets.add(DEFAULT_ROUTE)
    try:
        owner = await create_user(harness.factory, "owner", permissions={"knowledge.create"})
        client = await harness.login(owner)
        payload = _create(allow_external_parse=True, **DESCRIBE)
        response = await client.post(KB_COLLECTION_URL, json=payload)
        assert response.status_code == HTTPStatus.CREATED, response.text
        assert response.json()["figure_model_or_route"] is None  # 库里不抄默认值，改配置即生效
    finally:
        await harness.aclose()


async def test_update_checks_the_values_after_the_change(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "owner")
    kb_id = await make_kb(kapp.factory, owner)
    client = await kapp.login(owner)
    closed = await client.patch(kb_url(kb_id), json={**DESCRIBE, "figure_model_or_route": VISION})
    assert closed.status_code == HTTPStatus.BAD_REQUEST
    assert closed.json()["code"] == "FIGURE_REQUIRES_EXTERNAL_PARSE"
    [rejected] = await audit_rows(kapp.factory, "knowledge.base.update")
    assert (rejected.outcome, rejected.error_code) == ("failure", "FIGURE_REQUIRES_EXTERNAL_PARSE")
    assert rejected.summary["changes"]["figure_mode"] == {"from": "off", "to": "describe"}
    row = await load_kb(kapp.factory, kb_id)
    assert row is not None and (row.figure_mode, row.version) == ("off", 1)

    opened = await client.patch(
        kb_url(kb_id),
        json={**DESCRIBE, "figure_model_or_route": VISION, "allow_external_parse": True},
    )
    assert opened.status_code == HTTPStatus.OK, opened.text
    assert opened.json()["figure_mode"] == "describe"

    # 开着图片理解时不能单独关掉外发，也不能换成看不了图的模型
    for change, code in (
        ({"allow_external_parse": False}, "FIGURE_REQUIRES_EXTERNAL_PARSE"),
        ({"figure_model_or_route": TEXT_ONLY}, "FIGURE_MODEL_NOT_VISION"),
        ({"figure_model_or_route": None}, "FIGURE_MODEL_REQUIRED"),
    ):
        refused = await client.patch(kb_url(kb_id), json=change)
        assert refused.status_code == HTTPStatus.BAD_REQUEST, change
        assert refused.json()["code"] == code
    both_off = await client.patch(
        kb_url(kb_id), json={"figure_mode": "off", "allow_external_parse": False}
    )
    assert both_off.status_code == HTTPStatus.OK, both_off.text


async def test_unrelated_updates_skip_the_model_check(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "owner")
    kb_id = await make_kb(
        kapp.factory,
        owner,
        allow_external_parse=True,
        figure_mode="describe",
        figure_model_or_route=VISION,
    )
    kapp.model_hub.vision_targets.clear()  # 模型后来被停用
    client = await kapp.login(owner)
    renamed = await client.patch(kb_url(kb_id), json={"name": "改名", "figure_max_per_document": 8})
    assert renamed.status_code == HTTPStatus.OK, renamed.text
    assert renamed.json()["figure_max_per_document"] == 8
    [audit] = await audit_rows(kapp.factory, "knowledge.base.update")
    assert audit.summary["changes"]["figure_max_per_document"] == {"from": 50, "to": 8}
    toggled = await client.patch(kb_url(kb_id), json={"figure_mode": "off"})
    assert toggled.status_code == HTTPStatus.OK  # 关掉不需要模型


@pytest.mark.parametrize("level", [Level.VIEW, Level.USE])
async def test_viewers_and_users_cannot_change_figure_settings(
    kapp: KnowledgeTestApp, level: Level
) -> None:
    owner = await create_user(kapp.factory, "owner")
    member = await create_user(kapp.factory, "member")
    kb_id = await make_kb(
        kapp.factory, owner, allow_external_parse=True, viewers=((member, level),)
    )
    client = await kapp.login(member)
    for change in (DESCRIBE, {"figure_model_or_route": VISION}, {"figure_max_per_document": 9}):
        denied = await client.patch(kb_url(kb_id), json=change)
        assert denied.status_code == HTTPStatus.FORBIDDEN, change
    row = await load_kb(kapp.factory, kb_id)
    assert row is not None and (row.figure_mode, row.figure_max_per_document) == ("off", 50)


async def test_editors_can_change_figure_settings(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "owner")
    editor = await create_user(kapp.factory, "editor")
    kb_id = await make_kb(
        kapp.factory, owner, allow_external_parse=True, viewers=((editor, Level.EDIT),)
    )
    client = await kapp.login(editor)
    response = await client.patch(kb_url(kb_id), json={**DESCRIBE, "figure_model_or_route": VISION})
    assert response.status_code == HTTPStatus.OK, response.text
    assert response.json()["figure_mode"] == "describe"


async def test_database_rejects_figures_without_external_parse(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "owner")
    kb_id = await make_kb(kapp.factory, owner)
    for values in ({"figure_mode": "describe"}, {"figure_max_per_document": 0}):
        async with kapp.factory() as session:
            stmt = update(KnowledgeBaseTable).where(KnowledgeBaseTable.id == kb_id)
            with pytest.raises(IntegrityError):
                await session.execute(stmt.values(**values))
    row = await load_kb(kapp.factory, uuid.UUID(str(kb_id)))
    assert row is not None and row.figure_mode == "off"
