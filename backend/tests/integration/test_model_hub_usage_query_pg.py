"""真实 PostgreSQL：用量汇总、分组、趋势、明细的数字和手工插入的流水一致。

docs/design/model-hub-v2.md 第 5 节、第 10 节第 5 条。
- 时间窗口取上海时间 12-10 00:00 到 12-13 00:00；窗口外前后各一行（费用 100），确认左闭右开。
- 12-11 00:30 那行在 UTC 下仍是 12-10，用来确认按时区分桶。
- 费用都取二进制能精确表示的值，排序比较不受浮点误差影响。
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.core.errors import AppError
from app.core.utils.ids import uuid7
from app.model_hub.admin.references import ModelReferenceRegistry
from app.model_hub.admin.usage import ModelHubUsage, UsageDeps, usage_query_from
from app.model_hub.domain.enums import ModelCategory
from app.model_hub.domain.references import ExternalReference, ReferenceQuery
from app.model_hub.domain.usage import UsageGranularity, UsageGroupBy, UsageQuery
from app.model_hub.repo import SqlAlchemyModelHubRepository
from app.model_hub.schemas.usage import UsageGroupRowOut, UsageQueryIn
from app.model_hub.tables import (
    ModelTable,
    ModelUsageLogTable,
    ProviderCredentialTable,
    ProviderTable,
)
from app.model_hub.usage_repo import SqlAlchemyUsageQueryStore

pytestmark = pytest.mark.integration

SHANGHAI = ZoneInfo("Asia/Shanghai")
SINCE = datetime(2026, 12, 10, tzinfo=SHANGHAI)
UNTIL = datetime(2026, 12, 13, tzinfo=SHANGHAI)
WINDOW = UsageQuery(since=SINCE, until=UNTIL)

P_QWEN, P_DEEPSEEK = "prv_qwen", "prv_deepseek"
M_MAX, M_EMBED, M_V3 = "mdl_qwen_max", "mdl_qwen_embed", "mdl_deepseek_v3"
CRED = "cred_main"
KB_DOCS, KB_OTHER = "kb-docs", "kb-other"


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2026, 12, day, hour, minute, tzinfo=SHANGHAI)


def _row(created_at: datetime, **values: Any) -> ModelUsageLogTable:
    base: dict[str, Any] = {
        "provider_id": P_QWEN,
        "model_id": M_MAX,
        "credential_id": CRED,
        "category": "llm",
        "status": "ok",
        "latency_ms": 100.0,
    }
    return ModelUsageLogTable(id=uuid7(), created_at=created_at, **{**base, **values})


def _rows() -> list[ModelUsageLogTable]:
    """按时间顺序生成，id（UUIDv7）和时间同序。窗口内 6 行，编号见行尾注释。"""
    return [
        _row(_at(9, 23, 59), cost_cny=100.0),  # 窗口前
        _row(  # 1
            _at(10, 1),
            input_tokens=100,
            output_tokens=50,
            reasoning_tokens=10,
            cached_input_tokens=20,
            cost_cny=1.0,
            purpose="hit_test",
            kb_id=KB_DOCS,
            user_id="u-1",
            requested_target="@chat",
        ),
        _row(  # 2：历史流水，没有用途和知识库
            _at(10, 23, 30),
            input_tokens=200,
            output_tokens=100,
            cost_cny=2.0,
            latency_ms=300.0,
            estimated_usage=True,
            user_id="u-2",
            requested_target="@chat",
        ),
        _row(  # 3：UTC 下仍是 12-10
            _at(11, 0, 30),
            provider_id=P_DEEPSEEK,
            model_id=M_V3,
            credential_id=None,
            input_tokens=50,
            cost_cny=0.5,
            latency_ms=900.0,
            status="error",
            error_code="UPSTREAM_TIMEOUT",
            purpose="hit_test",
            kb_id=KB_OTHER,
            requested_target=M_V3,
        ),
        _row(  # 4
            _at(11, 10),
            model_id=M_EMBED,
            category="embedding",
            input_tokens=1000,
            cost_cny=0.25,
            latency_ms=50.0,
            purpose="ingest_embed",
            kb_id=KB_DOCS,
            document_id="doc-1",
            requested_target="space:1",
        ),
        _row(  # 5
            _at(12, 9),
            provider_id=P_DEEPSEEK,
            model_id=M_V3,
            credential_id=None,
            category="ocr_doc",
            billing_unit="pages",
            unit_quantity=12.0,
            cost_cny=0.75,
            latency_ms=2000.0,
            purpose="ocr",
            kb_id=KB_OTHER,
            document_id="doc-2",
            requested_target="@ocr",
        ),
        _row(  # 6：路由不存在，没有供应商和模型
            _at(12, 20),
            provider_id=None,
            model_id=None,
            credential_id=None,
            latency_ms=5.0,
            status="error",
            error_code="ROUTE_NOT_FOUND",
            purpose="hit_test",
            kb_id=KB_DOCS,
            requested_target="@missing",
        ),
        _row(_at(13, 0), cost_cny=100.0),  # 窗口后（until 不含）
    ]


def _catalog() -> tuple[list[Any], list[Any]]:
    """(供应商, 模型与凭据)：没有 relationship，分两次 flush 保证外键顺序。"""
    providers = [
        ProviderTable(
            id=pid,
            name=name,
            hosting_type="domestic_cloud",
            data_residency="domestic",
            chat_protocol="openai_compat",
            base_url="https://example.invalid/v1",
        )
        for pid, name in ((P_QWEN, "通义千问"), (P_DEEPSEEK, "DeepSeek"))
    ]
    models = [
        ModelTable(id=mid, provider_id=pid, category=cat, model_name=mid, display_name=label)
        for mid, pid, cat, label in (
            (M_MAX, P_QWEN, "llm", "千问 Max"),
            (M_EMBED, P_QWEN, "embedding", "文本向量 v4"),
            (M_V3, P_DEEPSEEK, "llm", "DeepSeek V3"),
        )
    ]
    credential = ProviderCredentialTable(
        id=CRED, provider_id=P_QWEN, label="主账号", secret_enc="x", secret_prefix="sk-ab...xyz"
    )
    return providers, [*models, credential]


@dataclass
class FakeKbNames:
    """知识库登记的引用源替身：只认识一个库名。"""

    names: dict[str, str]
    calls: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)

    async def find_references(
        self, session: AsyncSession, query: ReferenceQuery
    ) -> list[ExternalReference]:
        return []

    async def describe(
        self, session: AsyncSession, kind: str, ids: Sequence[str]
    ) -> dict[str, str]:
        self.calls.append((kind, tuple(ids)))
        return {key: self.names[key] for key in ids if key in self.names} if kind == "kb" else {}


@dataclass
class Harness:
    usage: ModelHubUsage
    kb_names: FakeKbNames


@pytest.fixture
async def harness(
    pg_session_factory: async_sessionmaker[AsyncSession],
) -> AsyncIterator[Harness]:
    async with pg_session_factory() as session:
        providers, children = _catalog()
        session.add_all(providers)
        await session.flush()
        session.add_all(children)
        await session.flush()
        session.add_all(_rows())
        await session.commit()
    async with pg_session_factory() as session:
        kb_names = FakeKbNames({KB_DOCS: "产品手册"})
        registry = ModelReferenceRegistry()
        registry.register(kb_names)
        usage = ModelHubUsage(
            UsageDeps(
                catalog=SqlAlchemyModelHubRepository(session),
                usage_store=SqlAlchemyUsageQueryStore(session),
                references=registry,
                session=session,
            )
        )
        yield Harness(usage=usage, kb_names=kb_names)


def _keys(rows: Sequence[UsageGroupRowOut]) -> list[tuple[str | None, str | None, int, float]]:
    return [(row.key, row.label, row.calls, row.cost_cny) for row in rows]


def _query(**values: Any) -> UsageQuery:
    return UsageQuery(since=SINCE, until=UNTIL, **values)


async def test_summary_matches_inserted_rows(harness: Harness) -> None:
    out = await harness.usage.summary(WINDOW)
    assert (out.since, out.until) == (SINCE, UNTIL)
    assert (out.calls, out.failed_calls, out.estimated_calls) == (6, 2, 1)
    assert (out.input_tokens, out.output_tokens) == (1350, 150)
    assert (out.reasoning_tokens, out.cached_input_tokens) == (10, 20)
    assert out.cost_cny == pytest.approx(4.5)
    assert out.unit_quantity == {"pages": 12.0}
    # 只算成功的 4 行：50、100、300、2000
    assert out.p50_latency_ms == pytest.approx(200.0)
    assert out.p95_latency_ms == pytest.approx(1745.0)


@pytest.mark.parametrize(
    ("filters", "calls"),
    [
        ({"purpose": "none"}, 1),
        ({"purpose": "hit_test"}, 3),
        ({"kb_id": KB_DOCS}, 3),
        ({"document_id": "doc-1"}, 1),
        ({"status": "error"}, 2),
        ({"model_id": M_MAX, "category": "llm"}, 2),
        ({"requested_target": "@chat"}, 2),
        ({"credential_id": CRED}, 3),
        ({"provider_id": P_DEEPSEEK}, 2),
        ({"user_id": "u-1"}, 1),
    ],
)
async def test_summary_filters(harness: Harness, filters: dict[str, str], calls: int) -> None:
    assert (await harness.usage.summary(_query(**filters))).calls == calls


async def test_no_successful_calls_leave_percentiles_empty(harness: Harness) -> None:
    out = await harness.usage.summary(_query(status="error"))
    assert (out.p50_latency_ms, out.p95_latency_ms) == (None, None)


async def test_groups_by_model_use_one_query_per_step(
    harness: Harness, pg_engine: AsyncEngine
) -> None:
    statements: list[str] = []

    def _count(*args: Any) -> None:
        statements.append(str(args[2]))

    event.listen(pg_engine.sync_engine, "before_cursor_execute", _count)
    try:
        out = await harness.usage.groups(WINDOW, group_by=UsageGroupBy.MODEL, limit=50)
    finally:
        event.remove(pg_engine.sync_engine, "before_cursor_execute", _count)
    assert _keys(out.items) == [
        (M_MAX, "千问 Max", 2, 3.0),
        (M_V3, "DeepSeek V3", 2, 1.25),
        (M_EMBED, "文本向量 v4", 1, 0.25),
        (None, None, 1, 0.0),
    ]
    assert out.others is None
    # 合计、按单位合计、名称各一条
    assert len(statements) == 3


async def test_groups_merge_the_rest_into_others(harness: Harness) -> None:
    out = await harness.usage.groups(WINDOW, group_by=UsageGroupBy.MODEL, limit=1)
    assert _keys(out.items) == [(M_MAX, "千问 Max", 2, 3.0)]
    others = out.others
    assert others is not None
    assert (others.calls, others.failed_calls, others.input_tokens) == (4, 2, 1050)
    assert others.cost_cny == pytest.approx(1.5)
    assert others.unit_quantity == {"pages": 12.0}
    # 其他里成功的只有 50、2000 两行
    assert others.p50_latency_ms == pytest.approx(1025.0)
    assert others.p95_latency_ms == pytest.approx(1902.5)


async def test_groups_tie_on_cost_breaks_by_calls_and_kb_names_come_from_registry(
    harness: Harness,
) -> None:
    out = await harness.usage.groups(WINDOW, group_by=UsageGroupBy.KB, limit=50)
    assert _keys(out.items) == [
        (None, None, 1, 2.0),
        (KB_DOCS, "产品手册", 3, 1.25),
        (KB_OTHER, None, 2, 1.25),
    ]
    assert harness.kb_names.calls == [("kb", (KB_DOCS, KB_OTHER))]


@pytest.mark.parametrize(
    ("group_by", "expected"),
    [
        (
            UsageGroupBy.PROVIDER,
            [
                (P_QWEN, "通义千问", 3, 3.25),
                (P_DEEPSEEK, "DeepSeek", 2, 1.25),
                (None, None, 1, 0.0),
            ],
        ),
        (
            UsageGroupBy.CREDENTIAL,
            [(CRED, "主账号 · sk-ab...xyz", 3, 3.25), (None, None, 3, 1.25)],
        ),
        (
            UsageGroupBy.ROUTE,
            [
                ("@chat", "@chat", 2, 3.0),
                ("@ocr", "@ocr", 1, 0.75),
                ("@missing", "@missing", 1, 0.0),
            ],
        ),
        (
            UsageGroupBy.PURPOSE,
            [
                (None, None, 1, 2.0),
                ("hit_test", None, 3, 1.5),
                ("ocr", None, 1, 0.75),
                ("ingest_embed", None, 1, 0.25),
            ],
        ),
        (
            UsageGroupBy.CATEGORY,
            [("llm", None, 4, 3.5), ("ocr_doc", None, 1, 0.75), ("embedding", None, 1, 0.25)],
        ),
        (
            UsageGroupBy.USER,
            [("u-2", None, 1, 2.0), (None, None, 4, 1.5), ("u-1", None, 1, 1.0)],
        ),
    ],
)
async def test_groups_by_each_dimension(
    harness: Harness, group_by: UsageGroupBy, expected: list[tuple[Any, ...]]
) -> None:
    """路由只算 @ 开头的目标；类别、用途、用户这一轮没有名称。"""
    out = await harness.usage.groups(WINDOW, group_by=group_by, limit=50)
    assert _keys(out.items) == expected


async def test_trend_by_day_buckets_in_the_requested_time_zone(harness: Harness) -> None:
    out = await harness.usage.trend(WINDOW, granularity=UsageGranularity.DAY, tz="Asia/Shanghai")
    assert [
        (p.bucket_start, p.calls, p.failed_calls, p.input_tokens, p.output_tokens, p.cost_cny)
        for p in out.points
    ] == [
        (_at(10, 0), 2, 0, 300, 150, 3.0),
        (_at(11, 0), 2, 1, 1050, 0, 0.75),
        (_at(12, 0), 2, 1, 0, 0, 0.75),
    ]
    utc = await harness.usage.trend(WINDOW, granularity=UsageGranularity.DAY, tz="UTC")
    assert [(p.bucket_start, p.calls) for p in utc.points] == [
        (datetime(2026, 12, day, tzinfo=UTC), calls)
        for day, calls in ((9, 1), (10, 2), (11, 1), (12, 2))
    ]


async def test_trend_fills_empty_buckets_with_zero(harness: Harness) -> None:
    query = UsageQuery(since=_at(8, 0), until=_at(14, 0))
    out = await harness.usage.trend(query, granularity=UsageGranularity.DAY, tz="Asia/Shanghai")
    assert [(p.bucket_start, p.calls) for p in out.points] == [
        (_at(day, 0), calls) for day, calls in ((8, 0), (9, 1), (10, 2), (11, 2), (12, 2), (13, 1))
    ]
    hourly = await harness.usage.trend(
        UsageQuery(since=_at(11, 0), until=_at(11, 12)),
        granularity=UsageGranularity.HOUR,
        tz="Asia/Shanghai",
    )
    assert len(hourly.points) == 12
    assert {
        p.bucket_start.astimezone(SHANGHAI).hour: p.calls for p in hourly.points if p.calls
    } == {
        0: 1,
        10: 1,
    }
    assert all(p.cost_cny == 0 for p in hourly.points if not p.calls)


async def test_trend_rejects_bad_time_zone_and_long_hourly_range(harness: Harness) -> None:
    with pytest.raises(AppError) as tz_error:
        await harness.usage.trend(WINDOW, granularity=UsageGranularity.DAY, tz="Mars/Olympus")
    assert tz_error.value.code == "MODEL_USAGE_TZ_INVALID"
    eight_days = UsageQuery(since=SINCE, until=SINCE + timedelta(days=8))
    with pytest.raises(AppError) as range_error:
        await harness.usage.trend(eight_days, granularity=UsageGranularity.HOUR, tz="UTC")
    assert range_error.value.code == "MODEL_USAGE_RANGE_TOO_LARGE"
    seven_days = UsageQuery(since=SINCE, until=SINCE + timedelta(days=7))
    out = await harness.usage.trend(seven_days, granularity=UsageGranularity.HOUR, tz="UTC")
    assert len(out.points) == 7 * 24


async def test_records_page_by_id_desc_with_names(harness: Harness) -> None:
    first = await harness.usage.records(WINDOW, cursor=None, limit=4)
    assert (first.total, first.total_capped, first.has_more) == (6, False, True)
    assert [r.requested_target for r in first.items] == ["@missing", "@ocr", "space:1", M_V3]
    missing, ocr = first.items[0], first.items[1]
    assert (missing.provider_name, missing.model_label, missing.error_code) == (
        None,
        None,
        "ROUTE_NOT_FOUND",
    )
    assert (ocr.provider_name, ocr.model_label, ocr.billing_unit, ocr.unit_quantity) == (
        "DeepSeek",
        "DeepSeek V3",
        "pages",
        12.0,
    )
    assert (ocr.kb_id, ocr.document_id, ocr.purpose, ocr.category) == (
        KB_OTHER,
        "doc-2",
        "ocr",
        "ocr_doc",
    )
    assert first.next_cursor is not None
    second = await harness.usage.records(WINDOW, cursor=first.next_cursor, limit=4)
    assert (second.has_more, second.next_cursor) == (False, None)
    assert [(r.model_label, r.user_id) for r in second.items] == [
        ("千问 Max", "u-2"),
        ("千问 Max", "u-1"),
    ]


async def test_records_carry_kb_names_fetched_once_per_page(harness: Harness) -> None:
    page = await harness.usage.records(WINDOW, cursor=None, limit=20)
    assert [(r.kb_id, r.kb_name) for r in page.items] == [
        (KB_DOCS, "产品手册"),
        (KB_OTHER, None),
        (KB_DOCS, "产品手册"),
        (KB_OTHER, None),
        (None, None),
        (KB_DOCS, "产品手册"),
    ]
    # 一页里的 kb_id 去重后问一次注册表
    assert harness.kb_names.calls == [("kb", (KB_DOCS, KB_OTHER))]
    no_kb = await harness.usage.records(_query(user_id="u-2"), cursor=None, limit=20)
    assert [(r.kb_id, r.kb_name) for r in no_kb.items] == [(None, None)]
    assert len(harness.kb_names.calls) == 1


async def test_records_filter_and_bad_cursor(harness: Harness) -> None:
    failed = await harness.usage.records(_query(status="error"), cursor=None, limit=20)
    assert [r.error_code for r in failed.items] == ["ROUTE_NOT_FOUND", "UPSTREAM_TIMEOUT"]
    assert (failed.total, failed.has_more, failed.next_cursor) == (2, False, None)
    with pytest.raises(AppError) as error:
        await harness.usage.records(WINDOW, cursor="not-a-cursor", limit=20)
    assert error.value.code == "INVALID_CURSOR"


def test_query_from_params_defaults_and_range_errors() -> None:
    params = UsageQueryIn(until=UNTIL, purpose="none", category=ModelCategory.LLM)
    query = usage_query_from(params)
    assert (query.until - query.since, query.purpose, query.category) == (
        timedelta(days=7),
        "none",
        "llm",
    )
    assert type(query.category) is str
    assert usage_query_from(UsageQueryIn(since=SINCE, until=SINCE + timedelta(days=92))).since
    for since, until, code in (
        (UNTIL, UNTIL, "MODEL_USAGE_RANGE_INVALID"),
        (UNTIL, SINCE, "MODEL_USAGE_RANGE_INVALID"),
        (SINCE, SINCE + timedelta(days=92, seconds=1), "MODEL_USAGE_RANGE_TOO_LARGE"),
    ):
        with pytest.raises(AppError) as error:
            usage_query_from(UsageQueryIn(since=since, until=until))
        assert error.value.code == code
