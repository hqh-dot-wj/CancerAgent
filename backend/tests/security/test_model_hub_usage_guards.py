"""用量接口的守卫（不连数据库，门面换成替身）。

docs/design/model-hub-v2.md 第 5.3 节、第 10 节第 6 条。

只有 model.read：汇总、趋势，以及按模型、供应商、路由、类别、用途分组可以看；按知识库、用户、凭据
分组，带凭据、知识库、文档、用户筛选，或查明细，都是 403 并记拒绝审计，门面一次都不调。
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any

import pytest

from app.core.config import Settings
from app.core.pagination import CursorPage
from app.model_hub.domain.usage import UsageGranularity, UsageGroupBy, UsageQuery
from app.model_hub.router import get_model_hub_service, router
from app.model_hub.schemas.usage import (
    UsageGroupsOut,
    UsageRecordOut,
    UsageSummaryOut,
    UsageTrendOut,
)
from tests.helpers.iam_app import IamTestApp, LoggedIn, build_iam_app

pytestmark = pytest.mark.security

PREFIX = "/api/admin/v1/model-hub/usage"
ZERO_TOTALS: dict[str, Any] = {
    "calls": 0,
    "failed_calls": 0,
    "input_tokens": 0,
    "output_tokens": 0,
    "reasoning_tokens": 0,
    "cached_input_tokens": 0,
    "cost_cny": 0.0,
}

Case = tuple[str, dict[str, str]]

READER_CASES: tuple[Case, ...] = (
    ("summary", {}),
    ("trend", {}),
    ("trend", {"granularity": "hour", "tz": "UTC"}),
    *(("groups", {"group_by": g}) for g in ("model", "provider", "route", "category", "purpose")),
    (
        "summary",
        {
            "provider_id": "prv_a",
            "model_id": "mdl_a",
            "requested_target": "@chat",
            "category": "llm",
            "purpose": "none",
            "status": "error",
        },
    ),
)
MANAGE_CASES: tuple[Case, ...] = (
    *(("groups", {"group_by": g}) for g in ("kb", "user", "credential")),
    *(("summary", {name: "x"}) for name in ("credential_id", "kb_id", "document_id", "user_id")),
    ("trend", {"kb_id": "kb-1"}),
    ("groups", {"group_by": "model", "user_id": "u-1"}),
    ("records", {}),
)


@dataclass
class FakeUsage:
    """ModelHubUsage 的替身：记下收到的查询，返回空结果。"""

    calls: list[tuple[str, UsageQuery, dict[str, Any]]] = field(default_factory=list)

    async def summary(self, query: UsageQuery) -> UsageSummaryOut:
        self.calls.append(("summary", query, {}))
        return UsageSummaryOut(**ZERO_TOTALS, since=query.since, until=query.until)

    async def groups(
        self, query: UsageQuery, *, group_by: UsageGroupBy, limit: int
    ) -> UsageGroupsOut:
        self.calls.append(("groups", query, {"group_by": group_by, "limit": limit}))
        return UsageGroupsOut(group_by=group_by, items=[])

    async def trend(
        self, query: UsageQuery, *, granularity: UsageGranularity, tz: str
    ) -> UsageTrendOut:
        self.calls.append(("trend", query, {"granularity": granularity, "tz": tz}))
        return UsageTrendOut(granularity=granularity, tz=tz, points=[])

    async def records(
        self, query: UsageQuery, *, cursor: str | None, limit: int
    ) -> CursorPage[UsageRecordOut]:
        self.calls.append(("records", query, {"cursor": cursor, "limit": limit}))
        return CursorPage[UsageRecordOut](items=[])


@dataclass
class FakeService:
    usage: FakeUsage


@dataclass
class Harness:
    iam: IamTestApp
    usage: FakeUsage


@pytest.fixture
async def harness(test_settings: Settings) -> AsyncIterator[Harness]:
    usage = FakeUsage()
    async with build_iam_app(router, settings=test_settings) as iam:
        iam.app.dependency_overrides[get_model_hub_service] = lambda: FakeService(usage)
        yield Harness(iam=iam, usage=usage)


async def _get(who: LoggedIn, case: Case) -> Any:
    endpoint, params = case
    return await who.client.get(f"{PREFIX}/{endpoint}", params=params)


async def test_reader_sees_summary_trend_and_basic_groups(harness: Harness) -> None:
    reader = await harness.iam.login_as("reader", permissions={"model.read"})
    for case in READER_CASES:
        response = await _get(reader, case)
        assert response.status_code == HTTPStatus.OK, (case, response.text)
    assert len(harness.usage.calls) == len(READER_CASES)
    assert harness.iam.audit.detached_rows == []


async def test_reader_is_denied_manage_scopes_and_denial_is_audited(harness: Harness) -> None:
    reader = await harness.iam.login_as("reader", permissions={"model.read"})
    for case in MANAGE_CASES:
        response = await _get(reader, case)
        assert response.status_code == HTTPStatus.FORBIDDEN, case
        assert response.json()["code"] == "PERMISSION_DENIED", case
    assert harness.usage.calls == []
    denied = [row for row in harness.iam.audit.detached_rows if row.outcome == "denied"]
    # 同一人、同一接口每分钟记一条。path 取的是路由模板，子路由上不含 router.py 的前缀
    assert {row.summary["path"].rsplit("/", 1)[-1] for row in denied} == {
        "summary",
        "groups",
        "trend",
        "records",
    }
    assert {row.summary["scope"] for row in denied} == {
        "group_by=kb",
        "filter=credential_id",
        "filter=kb_id",
        "records",
    }
    assert {row.actor_id for row in denied} == {reader.user.id}
    assert {row.summary["permission"] for row in denied} == {"model.manage"}
    assert {row.error_code for row in denied} == {"PERMISSION_DENIED"}


async def test_manager_can_use_every_scope(harness: Harness) -> None:
    manager = await harness.iam.login_as("ops", permissions={"model.read", "model.manage"})
    for case in (*READER_CASES, *MANAGE_CASES):
        response = await _get(manager, case)
        assert response.status_code == HTTPStatus.OK, (case, response.text)
    assert len(harness.usage.calls) == len(READER_CASES) + len(MANAGE_CASES)


async def test_without_model_read_everything_is_rejected(harness: Harness) -> None:
    nobody = await harness.iam.login_as("nobody")
    anonymous = harness.iam.client()
    for endpoint, params in (*READER_CASES, *MANAGE_CASES):
        url = f"{PREFIX}/{endpoint}"
        assert (await nobody.client.get(url, params=params)).status_code == HTTPStatus.FORBIDDEN
        assert (await anonymous.get(url, params=params)).status_code == HTTPStatus.UNAUTHORIZED
    assert harness.usage.calls == []


async def test_query_params_reach_the_facade(harness: Harness) -> None:
    manager = await harness.iam.login_as("ops", permissions={"model.read", "model.manage"})
    await _get(manager, READER_CASES[-1])
    await _get(manager, ("groups", {"group_by": "kb", "limit": "7", "kb_id": "kb-1"}))
    await _get(manager, ("records", {"cursor": "abc", "limit": "5", "document_id": "doc-1"}))
    await _get(manager, ("trend", {"granularity": "hour", "tz": "UTC"}))
    (_, summary, _), (_, groups, by), (_, records, page), (_, trend, bucket) = harness.usage.calls
    assert (summary.purpose, summary.category, summary.status) == ("none", "llm", "error")
    assert (summary.provider_id, summary.model_id, summary.requested_target) == (
        "prv_a",
        "mdl_a",
        "@chat",
    )
    assert (groups.kb_id, by) == ("kb-1", {"group_by": UsageGroupBy.KB, "limit": 7})
    assert (records.document_id, page) == ("doc-1", {"cursor": "abc", "limit": 5})
    assert bucket == {"granularity": UsageGranularity.HOUR, "tz": "UTC"}
    # 默认时间范围：until 是当前时间，since 往前 7 天
    assert (trend.until - trend.since).days == 7


async def test_range_errors_and_limits(harness: Harness) -> None:
    reader = await harness.iam.login_as("reader", permissions={"model.read"})
    since = "2026-12-10T00:00:00Z"
    for params, code in (
        ({"since": since, "until": since}, "MODEL_USAGE_RANGE_INVALID"),
        ({"since": since, "until": "2027-03-13T00:00:00Z"}, "MODEL_USAGE_RANGE_TOO_LARGE"),
    ):
        response = await _get(reader, ("summary", params))
        assert response.status_code == HTTPStatus.BAD_REQUEST
        assert response.headers["content-type"].startswith("application/problem+json")
        assert response.json()["code"] == code
    # 权限先于范围校验：没有 model.manage 时明细直接 403
    response = await _get(reader, ("records", {"since": since, "until": since}))
    assert response.status_code == HTTPStatus.FORBIDDEN
    for case in (("groups", {"group_by": "model", "limit": "201"}), ("groups", {"limit": "1"})):
        assert (await _get(reader, case)).status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert harness.usage.calls == []
