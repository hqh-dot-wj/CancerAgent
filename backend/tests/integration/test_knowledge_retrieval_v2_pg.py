"""混合检索 v2 进阶能力集成测试（真实 PostgreSQL + pgvector）：
- access_controlled 受控知识库与 IAM 授权（个人及部门）求交过滤；
- 文档 tags 交集过滤与 expires_at 过期文档自动剔除；
- neighbor_window 前后相邻段落上下文补全；
- 轻量云 API 查询改写 / 复合子问题拆解多路 RRF 融合及异常降级。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.iam.permissions import Level, ResourceType, Subject, SubjectType
from app.iam.ports import GrantRecord
from app.iam.principal import Principal
from app.iam.repo import SqlAlchemyIamStore
from app.knowledge.retrieval import RetrievalRequest, RetrievalService
from app.knowledge.schemas.common import RetrievalOptions
from app.knowledge.vectors import SpaceLayout
from app.model_hub.domain import ChatRequest, ChatResponse, ModelGatewayError
from tests.helpers.knowledge_app import create_user
from tests.helpers.knowledge_fakes import FakeModelHub, chat_response
from tests.helpers.knowledge_seed import seed_chunks, seed_document, seed_kb, seed_vectors

pytestmark = pytest.mark.integration

type Factory = async_sessionmaker[AsyncSession]

SPACE_ID = 1
DIMS = 32


def _make_principal(user_id: str, group_ids: tuple[str, ...] = ()) -> Principal:
    return Principal(
        user_id=user_id,
        username=user_id,
        display_name=user_id,
        is_super_admin=False,
        permissions=frozenset(),
        group_ids=group_ids,
    )


async def test_access_controlled_kb_intersects_with_iam_grants(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    hub = FakeModelHub()
    layout = SpaceLayout.from_space(hub.add_space(SPACE_ID, dims=DIMS))
    owner = await create_user(pg_session_factory, "kb_owner")
    staff = await create_user(pg_session_factory, "kb_staff")

    async with pg_session_factory() as session:
        open_kb = await seed_kb(
            session, owner_id=owner.id, name="公开手册", access_controlled=False
        )
        secret_kb = await seed_kb(
            session, owner_id=owner.id, name="财务密件", access_controlled=True
        )
        d1 = await seed_document(session, open_kb)
        d2 = await seed_document(session, secret_kb)
        await seed_chunks(session, d1, ["全员可见的食堂就餐时间说明。"])
        await seed_chunks(session, d2, ["财务总监审批权限为五百万元以内。"])
        await seed_vectors(session, kb_id=open_kb.id, layout=layout, hub=hub)
        await seed_vectors(session, kb_id=secret_kb.id, layout=layout, hub=hub)
        await session.commit()
        both_kbs = (open_kb.id, secret_kb.id)
        secret_id_str = str(secret_kb.id)

    # 1. 未授权员工检索绑定了两个库的智能体：只能搜到公开库，搜不到受控库
    staff_p = _make_principal(staff.id, group_ids=("dept_finance",))
    async with pg_session_factory() as session:
        res1 = await RetrievalService(session, hub, test_settings).retrieve(
            RetrievalRequest(kb_ids=both_kbs, query="财务总监审批权限", principal=staff_p)
        )
    assert all(p.kb_id != secret_kb.id for p in res1.paragraphs)

    # 2. 给员工所属部门授予 USE 权限后：立刻能检索出受控库段落！
    async with pg_session_factory() as session:
        await SqlAlchemyIamStore(session).upsert_resource_grant(
            GrantRecord(
                resource_type=ResourceType.KNOWLEDGE_BASE,
                resource_id=secret_id_str,
                subject=Subject(SubjectType.GROUP, "dept_finance"),
                level=Level.USE,
                granted_by=owner.id,
                granted_at=datetime.now(UTC),
            )
        )
        await session.commit()

    async with pg_session_factory() as session:
        res2 = await RetrievalService(session, hub, test_settings).retrieve(
            RetrievalRequest(kb_ids=both_kbs, query="财务总监审批权限", principal=staff_p)
        )
    assert res2.paragraphs[0].kb_id == secret_kb.id


async def test_tags_expiration_neighbors_and_query_rewrite(
    pg_session_factory: Factory, test_settings: Settings
) -> None:
    hub = FakeModelHub()
    layout = SpaceLayout.from_space(hub.add_space(SPACE_ID, dims=DIMS))
    now = datetime.now(UTC)

    async with pg_session_factory() as session:
        kb = await seed_kb(session, space_id=SPACE_ID)
        expired_doc = await seed_document(
            session, kb, name="2024旧报价.txt", tags=["报价"], expires_at=now - timedelta(days=1)
        )
        vip_doc = await seed_document(
            session,
            kb,
            name="2026企业版手册.txt",
            tags=["报价", "VIP"],
            expires_at=now + timedelta(days=30),
        )
        await seed_chunks(session, expired_doc, ["标准版年费已废止旧价为一万元。"])
        chunks = await seed_chunks(
            session,
            vip_doc,
            [
                "前置条件：客户需完成企业实名认证。",
                "黄金套餐违约金按剩余合同金额的百分之十收取。",
                "补充条款：不可抗力免除违约责任。",
            ],
            title_path=("套餐合同",),
        )
        await seed_vectors(session, kb_id=kb.id, layout=layout, hub=hub)
        await session.commit()
        kb_id = kb.id
        middle_pid = chunks[1].paragraph_id

    # 1. 过期文档默认被过滤；显式开启 include_expired=True 时可召回
    async with pg_session_factory() as session:
        no_exp = await RetrievalService(session, hub, test_settings).retrieve(
            RetrievalRequest(kb_ids=(kb_id,), query="已废止旧价为一万元")
        )
        with_exp = await RetrievalService(session, hub, test_settings).retrieve(
            RetrievalRequest(
                kb_ids=(kb_id,),
                query="已废止旧价为一万元",
                options=RetrievalOptions(include_expired=True),
            )
        )
    assert all("旧价" not in p.content for p in no_exp.paragraphs)
    assert "旧价" in with_exp.paragraphs[0].content

    # 2. 标签过滤 + neighbor_window=1 自动补全前后相邻段落
    async with pg_session_factory() as session:
        win_res = await RetrievalService(session, hub, test_settings).retrieve(
            RetrievalRequest(
                kb_ids=(kb_id,),
                query="黄金套餐违约金",
                options=RetrievalOptions(tags=["VIP"], neighbor_window=1, top_n=1),
            )
        )
    top = win_res.paragraphs[0]
    assert top.paragraph_id == middle_pid
    assert win_res.trace.neighbor_ms is not None  # 开了邻段补全才记耗时
    assert top.context_before == ("前置条件：客户需完成企业实名认证。",)
    assert top.context_after == ("补充条款：不可抗力免除违约责任。",)

    # 3. 开启查询改写拆解子查询并记录 trace.rewritten_queries；网关异常时无感降级
    hub.chat_handler = lambda req: chat_response(
        '{"queries": ["黄金套餐违约金", "不可抗力免责条款"]}', model=req.model_or_route
    )
    async with pg_session_factory() as session:
        rewritten_res = await RetrievalService(session, hub, test_settings).retrieve(
            RetrievalRequest(
                kb_ids=(kb_id,),
                query="它违约怎么赔以及免责？",
                history=(("我想了解黄金套餐", "好的"),),
                options=RetrievalOptions(rewrite_query=True, query_model_or_route="@fast-chat"),
            )
        )
    assert rewritten_res.trace.rewritten_queries == ("黄金套餐违约金", "不可抗力免责条款")
    assert any(r.route.endswith("#2") for r in rewritten_res.trace.routes)
    rewrite = rewritten_res.trace.rewrite
    assert rewrite is not None and rewrite.model_or_route == "@fast-chat"
    assert rewrite.degraded is None and rewrite.ms is not None
    # 子查询的路名带 #2，候选的原始分按同样的路名记
    assert any(
        any(name.endswith("#2") for name in item.route_scores)
        for item in rewritten_res.trace.candidates
    )

    def _fail_chat(_req: ChatRequest) -> ChatResponse:
        raise ModelGatewayError(status_code=503, code="CHAT_DOWN")

    hub.chat_handler = _fail_chat
    async with pg_session_factory() as session:
        degraded = await RetrievalService(session, hub, test_settings).retrieve(
            RetrievalRequest(
                kb_ids=(kb_id,),
                query="黄金套餐违约金",
                options=RetrievalOptions(rewrite_query=True, query_model_or_route="@fast-chat"),
            )
        )
    assert degraded.trace.rewritten_queries == ()
    assert degraded.trace.rewrite is not None
    assert (degraded.trace.rewrite.degraded, degraded.trace.rewrite.error) == ("error", "CHAT_DOWN")
    assert degraded.paragraphs[0].paragraph_id == middle_pid
