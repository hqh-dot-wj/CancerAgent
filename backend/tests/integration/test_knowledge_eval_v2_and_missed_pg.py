"""AI 均匀抽样合成候选评测集、批量建用例与零命中回流池的 PostgreSQL 集成测试；
用例带期望段落的展示信息、作业列表带参数（knowledge-admin-v2.md 第 3.6 节）。
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from itertools import count

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.knowledge.router import router as knowledge_router
from app.knowledge.tables import EvalCaseTable, ParagraphTable
from app.knowledge.vectors import SpaceLayout
from app.model_hub.domain import ChatRequest, ChatResponse, UsagePurpose
from tests.helpers.knowledge_app import KnowledgeTestApp, build_knowledge_app, create_user
from tests.helpers.knowledge_bases_support import kb_url
from tests.helpers.knowledge_fakes import FakeModelHub, chat_response
from tests.helpers.knowledge_seed import seed_chunks, seed_document, seed_kb, seed_vectors

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

SPACE_ID = 1
DIMS = 32


@pytest.fixture
async def kapp(
    pg_session_factory: Factory, test_settings: Settings
) -> AsyncIterator[KnowledgeTestApp]:
    hub = FakeModelHub()
    hub.add_space(SPACE_ID, dims=DIMS)
    harness = build_knowledge_app(
        knowledge_router, pg_session_factory, settings=test_settings, prefix="", model_hub=hub
    )
    try:
        yield harness
    finally:
        await harness.aclose()


async def test_synthesize_round_robin_and_batch_save_cases(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "synth_owner")
    client = await kapp.login(owner)
    layout = SpaceLayout.from_space(kapp.model_hub.spaces[SPACE_ID])

    async with kapp.factory() as session:
        kb = await seed_kb(session, owner_id=owner.id, space_id=SPACE_ID)
        d1 = await seed_document(session, kb, name="薪酬制度.md")
        d2 = await seed_document(session, kb, name="网络规范.md")
        await seed_chunks(
            session,
            d1,
            [
                "正式员工每月十五日发放上月基本工资与绩效奖金，遇节假日顺延或提前。",
                "年终绩效考核为S级的员工享有额外两个月基本工资的年度激励奖金。",
            ],
        )
        await seed_chunks(
            session,
            d2,
            ["办公内网无线WiFi密码每季度第一天自动轮换并通过企业微信推送。"],
        )
        await seed_vectors(session, kb_id=kb.id, layout=layout, hub=kapp.model_hub)
        await session.commit()
        kb_id = kb.id

    seq = count(1)

    def _synth_reply(req: ChatRequest) -> ChatResponse:
        idx = next(seq)
        return chat_response(f'{{"question": "合成测试提问第{idx}题？"}}', model=req.model_or_route)

    kapp.model_hub.chat_handler = _synth_reply

    synth = await client.post(
        kb_url(kb_id, "eval-cases", "synthesize"),
        json={"model_or_route": "@chat", "count": 2},
    )
    assert synth.status_code == HTTPStatus.OK, synth.text
    candidates = synth.json()["candidates"]
    assert len(candidates) == 2
    # 按文档轮询抽样：抽 2 道题应分别来自两篇不同文档
    assert {c["document_name"] for c in candidates} == {"薪酬制度.md", "网络规范.md"}

    batch_payload = {
        "cases": [
            {
                "question": c["question"],
                "expected_paragraph_ids": [c["expected_paragraph_id"]],
            }
            for c in candidates
        ]
    }
    saved = await client.post(kb_url(kb_id, "eval-cases", "batch"), json=batch_payload)
    assert saved.status_code == HTTPStatus.CREATED, saved.text
    assert len(saved.json()) == 2

    # 再次批量提交相同问题时自动跳过，不重复入库
    dup_saved = await client.post(kb_url(kb_id, "eval-cases", "batch"), json=batch_payload)
    assert dup_saved.status_code == HTTPStatus.CREATED
    assert dup_saved.json() == []


async def test_synthesize_skips_expired_and_disabled_documents(kapp: KnowledgeTestApp) -> None:
    owner = await create_user(kapp.factory, "synth_pool_owner")
    client = await kapp.login(owner)
    async with kapp.factory() as session:
        kb = await seed_kb(session, owner_id=owner.id, space_id=SPACE_ID)
        live = await seed_document(session, kb, name="在用制度.md")
        expired = await seed_document(
            session, kb, name="过期制度.md", expires_at=datetime.now(UTC) - timedelta(days=1)
        )
        disabled = await seed_document(session, kb, name="停用制度.md", enabled=False)
        body = "这一段写的是差旅报销需要在出差结束后十五个工作日内提交审批单据。"
        for doc in (live, expired, disabled):
            await seed_chunks(
                session,
                doc,
                [body, f"{doc.name}：住宿标准按城市等级划分，一线城市每晚不超过五百元。"],
            )
        await session.commit()
        kb_id = kb.id
    seq = count(1)
    kapp.model_hub.chat_handler = lambda req: chat_response(
        f'{{"question": "合成题{next(seq)}"}}', model=req.model_or_route
    )

    synth = await client.post(
        kb_url(kb_id, "eval-cases", "synthesize"),
        json={"model_or_route": "@chat", "count": 6},
    )
    assert synth.status_code == HTTPStatus.OK, synth.text
    assert {c["document_name"] for c in synth.json()["candidates"]} == {"在用制度.md"}
    # 合成评测题记在操作人名下：用途 eval_synthesize，带库，不带文档
    attributions = kapp.model_hub.attributed("chat")
    assert len(attributions) == 2  # 只有在用文档的两段进了候选池
    for item in attributions:
        assert (item.purpose, item.kb_id, item.document_id, item.user_id) == (
            UsagePurpose.EVAL_SYNTHESIZE,
            str(kb_id),
            None,
            owner.id,
        )


async def test_cases_show_expected_paragraphs_and_runs_list_options(
    kapp: KnowledgeTestApp,
) -> None:
    owner = await create_user(kapp.factory, "case_view_owner")
    client = await kapp.login(owner)
    async with kapp.factory() as session:
        kb = await seed_kb(session, owner_id=owner.id, space_id=SPACE_ID)
        doc = await seed_document(session, kb, name="差旅制度.md")
        texts = ["差旅报销在出差结束后十五个工作日内提交。", "住宿标准按城市等级划分。"]
        chunks = await seed_chunks(session, doc, texts, title_path=("差旅", "报销"))
        await session.commit()
        kb_id, doc_id = kb.id, doc.id
    first, second = (str(chunk.paragraph_id) for chunk in chunks)
    created = await client.post(
        kb_url(kb_id, "eval-cases"),
        json={"question": "差旅多久内报销", "expected_paragraph_ids": [first, second]},
    )
    assert created.status_code == HTTPStatus.CREATED, created.text
    expected = created.json()["expected_paragraphs"]
    assert expected[0] == {
        "id": first,
        "document_id": str(doc_id),
        "document_name": "差旅制度.md",
        "title_path": ["差旅", "报销"],
        "snippet": texts[0],
    }
    assert [item["id"] for item in expected] == [first, second]
    case_id = uuid.UUID(created.json()["id"])

    # 第二段正文变了（sha 对不上）就失效：只在 stale_paragraph_ids 里。第一段重建后 id 变了、
    # 正文没变：仍算在服务，expected_paragraphs 给现在在服务的那个段落
    async with kapp.factory() as session:
        await session.execute(
            update(ParagraphTable)
            .where(ParagraphTable.id == uuid.UUID(second))
            .values(content_sha="0" * 64)
        )
        rebuilt_ids = [uuid.uuid4(), uuid.UUID(second)]
        await session.execute(
            update(EvalCaseTable)
            .where(EvalCaseTable.id == case_id)
            .values(expected_paragraph_ids=rebuilt_ids)
        )
        await session.commit()
    [case] = (await client.get(kb_url(kb_id, "eval-cases"))).json()["items"]
    assert case["stale_paragraph_ids"] == [second]
    assert [item["id"] for item in case["expected_paragraphs"]] == [first]

    # 带参数提交评测：作业列表上能看出这次带了哪些参数
    run = await client.post(
        kb_url(kb_id, "eval-runs"), json={"options": {"top_n": 3, "rerank": False}}
    )
    assert run.status_code == HTTPStatus.ACCEPTED, run.text
    [listed] = (await client.get(kb_url(kb_id, "eval-runs"))).json()["items"]
    assert (listed["options"]["top_n"], listed["options"]["rerank"]) == (3, False)
    assert listed["options"]["neighbor_window"] is None  # 没给的参数不算自定义


async def test_missed_queries_idempotent_upsert_resolve_and_reopen(
    kapp: KnowledgeTestApp,
) -> None:
    owner = await create_user(kapp.factory, "missed_owner")
    client = await kapp.login(owner)
    async with kapp.factory() as session:
        kb = await seed_kb(session, owner_id=owner.id, space_id=SPACE_ID)
        await session.commit()
        kb_id = kb.id

    missed_url = kb_url(kb_id, "missed-queries")

    # 1. 同一问题（首尾空白、全半角、大小写不同）未解决时累加 occurrences
    r1 = await client.post(missed_url, json={"query": "海外出差VISA补贴怎么算", "hit_count": 0})
    assert r1.status_code == HTTPStatus.CREATED, r1.text
    first_id = r1.json()["id"]
    assert r1.json()["occurrences"] == 1

    r2 = await client.post(
        missed_url, json={"query": "  海外出差VISA补贴怎么算  ", "hit_count": 1, "top_score": 0.18}
    )
    assert r2.status_code == HTTPStatus.CREATED
    assert r2.json()["id"] == first_id
    assert r2.json()["occurrences"] == 2
    assert r2.json()["top_score"] == pytest.approx(0.18)

    r2b = await client.post(
        missed_url, json={"query": "海外出差ｖｉｓａ补贴怎么算", "hit_count": 0}
    )
    assert r2b.status_code == HTTPStatus.CREATED
    assert r2b.json()["id"] == first_id
    assert r2b.json()["occurrences"] == 3

    # 2. 标记为 resolved 后，open 列表为空；若再次出现零命中则新建一条 open 记录
    resolved = await client.patch(f"{missed_url}/{first_id}", json={"status": "resolved"})
    assert resolved.status_code == HTTPStatus.OK
    assert resolved.json()["status"] == "resolved"

    open_list = (await client.get(missed_url, params={"status": "open"})).json()
    assert open_list["items"] == []

    r3 = await client.post(missed_url, json={"query": "海外出差VISA补贴怎么算", "hit_count": 0})
    assert r3.status_code == HTTPStatus.CREATED
    assert r3.json()["id"] != first_id
    assert r3.json()["occurrences"] == 1

    assert (await client.delete(f"{missed_url}/{first_id}")).status_code == HTTPStatus.NO_CONTENT
