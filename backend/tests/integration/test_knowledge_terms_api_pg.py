"""术语接口（真实 PostgreSQL）：批量新增（规范化、去重、跳过已有）、列表翻页、删除。

每次真的增删了术语：知识库 term_version + 1，提交之后投递整库重新分词。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from http import HTTPStatus

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.iam.permissions import Level
from app.knowledge import task_names
from app.knowledge.tables import TermTable
from app.knowledge.text.terms import MAX_SYNONYMS_PER_TERM
from tests.helpers.knowledge_app import KnowledgeTestApp, create_user
from tests.helpers.knowledge_bases_support import (
    audit_rows,
    build_k2b_app,
    kb_url,
    load_kb,
    make_kb,
)
from tests.helpers.knowledge_fakes import SentTask

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]


@dataclass(frozen=True)
class Library:
    kb_id: uuid.UUID
    editor_id: str
    client: httpx.AsyncClient

    @property
    def terms_url(self) -> str:
        return kb_url(self.kb_id, "terms")

    def retokenize(self) -> SentTask:
        return SentTask(task_names.RETOKENIZE_KNOWLEDGE_BASE, (str(self.kb_id),), None)


@pytest.fixture
async def kapp(
    pg_session_factory: Factory, test_settings: Settings
) -> AsyncIterator[KnowledgeTestApp]:
    harness = build_k2b_app(pg_session_factory, test_settings)
    try:
        yield harness
    finally:
        await harness.aclose()


@pytest.fixture
async def library(kapp: KnowledgeTestApp) -> Library:
    owner = await create_user(kapp.factory, "owner")
    editor = await create_user(kapp.factory, "editor")
    kb_id = await make_kb(kapp.factory, owner, viewers=((editor, Level.EDIT),))
    return Library(kb_id=kb_id, editor_id=editor.id, client=await kapp.login(editor))


async def term_version(kapp: KnowledgeTestApp, kb_id: uuid.UUID) -> int:
    row = await load_kb(kapp.factory, kb_id)
    assert row is not None
    return row.term_version


async def test_add_normalizes_dedupes_and_bumps_the_version(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    response = await library.client.post(
        library.terms_url, json={"terms": ["  大模型   网关 ", "API", "ａｐｉ"]}
    )
    assert response.status_code == HTTPStatus.OK, response.text
    added = response.json()
    assert [item["term"] for item in added] == ["大模型 网关", "api"]
    assert {item["created_by"] for item in added} == {library.editor_id}
    assert await term_version(kapp, library.kb_id) == 1
    assert kapp.queue.take() == [library.retokenize()]
    [audit] = await audit_rows(kapp.factory, "knowledge.term.add")
    assert audit.summary == {"count": 2, "terms": ["大模型 网关", "api"], "term_version": 1}
    assert audit.resource_id == str(library.kb_id)

    more = await library.client.post(library.terms_url, json={"terms": ["Api", "RAG"]})
    assert [item["term"] for item in more.json()] == ["rag"]  # 已有的跳过
    assert await term_version(kapp, library.kb_id) == 2
    assert kapp.queue.take() == [library.retokenize()]

    nothing = await library.client.post(library.terms_url, json={"terms": ["rag", "大模型 网关"]})
    assert (nothing.status_code, nothing.json()) == (HTTPStatus.OK, [])
    assert await term_version(kapp, library.kb_id) == 2  # 没有新增：不改版本、不投递、不记审计
    assert kapp.queue.sent == []
    assert len(await audit_rows(kapp.factory, "knowledge.term.add")) == 2


async def test_one_invalid_term_rejects_the_batch(kapp: KnowledgeTestApp, library: Library) -> None:
    response = await library.client.post(library.terms_url, json={"terms": ["正常", "——"]})
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert response.json()["code"] == "TERM_INVALID"
    assert "——" in response.json()["detail"]
    empty = await library.client.post(library.terms_url, json={"terms": []})
    assert empty.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    async with kapp.factory() as session:
        assert await session.scalar(select(func.count()).select_from(TermTable)) == 0
    assert await term_version(kapp, library.kb_id) == 0
    assert kapp.queue.sent == []


async def test_list_pages_newest_first(kapp: KnowledgeTestApp, library: Library) -> None:
    for term in ("甲", "乙", "丙"):
        await library.client.post(library.terms_url, json={"terms": [term]})
    first = (await library.client.get(library.terms_url, params={"limit": 2})).json()
    assert [item["term"] for item in first["items"]] == ["丙", "乙"]
    assert (first["has_more"], first["total"]) == (True, 3)
    second = (
        await library.client.get(
            library.terms_url, params={"limit": 2, "cursor": first["next_cursor"]}
        )
    ).json()
    assert [item["term"] for item in second["items"]] == ["甲"]
    assert second["has_more"] is False


async def test_remove_bumps_the_version_and_scopes_to_the_kb(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    [added] = (await library.client.post(library.terms_url, json={"terms": ["网关"]})).json()
    kapp.queue.take()
    owner = await create_user(kapp.factory, "owner2")
    other_kb = await make_kb(kapp.factory, owner)
    other_client = await kapp.login(owner)
    [foreign] = (
        await other_client.post(kb_url(other_kb, "terms"), json={"terms": ["网关"]})
    ).json()
    kapp.queue.take()

    removed = await library.client.delete(f"{library.terms_url}/{added['id']}")
    assert removed.status_code == HTTPStatus.NO_CONTENT
    assert await term_version(kapp, library.kb_id) == 2
    assert kapp.queue.take() == [library.retokenize()]
    [audit] = await audit_rows(kapp.factory, "knowledge.term.remove")
    assert audit.summary == {"term_id": added["id"], "term": "网关", "term_version": 2}
    for term_id in (added["id"], foreign["id"], "not-a-uuid"):
        missing = await library.client.delete(f"{library.terms_url}/{term_id}")
        assert missing.status_code == HTTPStatus.NOT_FOUND, term_id
        assert missing.json()["code"] == "TERM_NOT_FOUND"
    assert await term_version(kapp, library.kb_id) == 2
    assert kapp.queue.sent == []


async def test_inline_synonyms_and_patch_term(kapp: KnowledgeTestApp, library: Library) -> None:
    created = await library.client.post(
        library.terms_url, json={"terms": ["红冲 = 费用冲销, 红字冲销"]}
    )
    assert created.status_code == HTTPStatus.OK, created.text
    [item] = created.json()
    assert item["term"] == "红冲"
    assert item["synonyms"] == ["费用冲销", "红字冲销"]
    assert await term_version(kapp, library.kb_id) == 1
    assert kapp.queue.take() == [library.retokenize()]

    # 同义词未变时不升版本、不投递
    noop = await library.client.patch(
        f"{library.terms_url}/{item['id']}",
        json={"synonyms": ["费用冲销", "红字冲销", "红冲"]},
    )
    assert noop.status_code == HTTPStatus.OK
    assert await term_version(kapp, library.kb_id) == 1
    assert kapp.queue.sent == []

    # 更新同义词后版本 +1 并投递重算
    updated = await library.client.patch(
        f"{library.terms_url}/{item['id']}",
        json={"synonyms": ["费用冲销单", "冲账"]},
    )
    assert updated.status_code == HTTPStatus.OK
    assert updated.json()["synonyms"] == ["费用冲销单", "冲账"]
    assert await term_version(kapp, library.kb_id) == 2
    assert kapp.queue.take() == [library.retokenize()]
    [audit] = await audit_rows(kapp.factory, "knowledge.term.update")
    assert audit.summary["synonym_count"] == 2


async def test_adding_synonyms_to_an_existing_term_merges_them(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    created = await library.client.post(library.terms_url, json={"terms": ["红冲＝费用冲销"]})
    [item] = created.json()
    assert (item["term"], item["synonyms"]) == ("红冲", ["费用冲销"])  # 全角 ＝ 也拆开
    assert kapp.queue.take() == [library.retokenize()]

    # 逆向诊断补同义词：主词已存在时并进去，去重、不含主词
    merged = await library.client.post(
        library.terms_url,
        json={"terms": ["红冲", "冲账"], "synonyms": {"红冲": ["红字冲销", "费用冲销", "红冲"]}},
    )
    assert merged.status_code == HTTPStatus.OK, merged.text
    assert [(row["term"], row["synonyms"]) for row in merged.json()] == [
        ("红冲", ["费用冲销", "红字冲销"]),
        ("冲账", []),
    ]
    assert merged.json()[0]["id"] == item["id"]
    assert await term_version(kapp, library.kb_id) == 2
    assert kapp.queue.take() == [library.retokenize()]
    audit = (await audit_rows(kapp.factory, "knowledge.term.add"))[-1]
    assert audit.summary == {"count": 1, "terms": ["冲账"], "merged": ["红冲"], "term_version": 2}

    # 全部已在：不改版本、不投递，返回空
    again = await library.client.post(
        library.terms_url, json={"terms": ["红冲"], "synonyms": {"红冲": ["红字冲销"]}}
    )
    assert (again.status_code, again.json()) == (HTTPStatus.OK, [])
    assert await term_version(kapp, library.kb_id) == 2
    assert kapp.queue.sent == []


async def test_merged_synonyms_over_the_limit_reject_the_batch(
    kapp: KnowledgeTestApp, library: Library
) -> None:
    full = [f"同义{i}" for i in range(MAX_SYNONYMS_PER_TERM)]
    await library.client.post(
        library.terms_url, json={"terms": ["主词"], "synonyms": {"主词": full}}
    )
    kapp.queue.take()
    over = await library.client.post(
        library.terms_url, json={"terms": ["主词", "新词"], "synonyms": {"主词": ["再多一个"]}}
    )
    assert over.status_code == HTTPStatus.BAD_REQUEST
    assert over.json()["code"] == "TERM_INVALID"
    assert await term_version(kapp, library.kb_id) == 1  # 整批拒绝，新词也没加
    assert kapp.queue.sent == []
