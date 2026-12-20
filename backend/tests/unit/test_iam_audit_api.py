"""审计查询与导出接口：权限守卫、筛选、键集翻页、total 上限、游标校验、CSV 导出与导出审计。"""

from __future__ import annotations

import base64
import csv
import io
import re
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http import HTTPStatus

import httpx
import pytest
from fastapi import FastAPI

from app.core.audit import AuditOutcome
from app.core.config import Settings
from app.core.errors import register_error_handlers
from app.core.pagination import TOTAL_COUNT_CAP, CursorPayload, decode_cursor, encode_cursor
from app.iam.api.audit import get_audit_export_source, get_audit_query_store, router
from app.iam.audit_query import (
    CSV_BOM,
    CSV_FORMULA_PREFIXES,
    CSV_HEADER,
    EXPORT_MAX_ROWS,
    AuditLogFilter,
    AuditLogRecord,
    csv_safe_cell,
    escape_like,
)
from app.iam.deps import get_audit_sink, resolve_principal
from app.iam.principal import Principal
from tests.helpers.audit_memory import MemoryAuditSink
from tests.helpers.audit_query_memory import (
    DEFAULT_AT,
    InMemoryAuditExportSource,
    InMemoryAuditQueryStore,
    make_audit_record,
    sort_key,
)

LOGS_URL = "/api/admin/v1/audit/logs"
EXPORT_URL = "/api/admin/v1/audit/logs/export"
READ = "audit.log.read"
EXPORT = "audit.log.export"
OUT_FIELDS = {
    "id",
    "at",
    "actor_id",
    "actor_type",
    "actor_name",
    "action",
    "category",
    "outcome",
    "error_code",
    "resource_type",
    "resource_id",
    "resource_name",
    "summary",
    "ip",
    "user_agent",
    "request_id",
    "trace_id",
}


def minutes(n: int) -> datetime:
    return DEFAULT_AT + timedelta(minutes=n)


def make_principal(*permissions: str, super_admin: bool = False) -> Principal:
    return Principal(
        user_id="u_auditor",
        username="auditor",
        display_name="审计员",
        permissions=frozenset(permissions),
        is_super_admin=super_admin,
        client_ip="10.1.1.1",
        user_agent="pytest-agent",
    )


@dataclass
class AuditApi:
    app: FastAPI
    client: httpx.AsyncClient
    store: InMemoryAuditQueryStore
    source: InMemoryAuditExportSource
    sink: MemoryAuditSink

    def login(self, principal: Principal) -> None:
        self.app.dependency_overrides[resolve_principal] = lambda: principal


@pytest.fixture
async def api(test_settings: Settings) -> AsyncIterator[AuditApi]:
    store = InMemoryAuditQueryStore()
    source = InMemoryAuditExportSource(store)
    sink = MemoryAuditSink()
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    app.state.settings = test_settings
    app.dependency_overrides[get_audit_sink] = lambda: sink
    app.dependency_overrides[get_audit_query_store] = lambda: store
    app.dependency_overrides[get_audit_export_source] = lambda: source
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        harness = AuditApi(app=app, client=client, store=store, source=source, sink=sink)
        harness.login(make_principal(READ, EXPORT))
        yield harness


def seed(store: InMemoryAuditQueryStore) -> dict[str, AuditLogRecord]:
    records = {
        "create": make_audit_record(
            at=minutes(0), actor_id="u_zhang", actor_name="张三", action="iam.user.create"
        ),
        "delete": make_audit_record(
            at=minutes(1), actor_id="u_li", actor_name="李四", action="iam.user.delete"
        ),
        "login": make_audit_record(
            at=minutes(2),
            actor_id=None,
            actor_type="anonymous",
            actor_name=None,
            action="auth.login",
            category="auth",
            outcome="failure",
            error_code="INVALID_CREDENTIALS",
        ),
        "denied": make_audit_record(
            at=minutes(3),
            actor_id="u_wang",
            actor_name="Wang Wu",
            action="authz.denied",
            category="authz",
            outcome="denied",
            error_code="PERMISSION_DENIED",
        ),
        "grant": make_audit_record(
            at=minutes(4),
            actor_id="u_zhang",
            actor_name="张三",
            action="iam.grant.set",
            resource_type="knowledge_base",
            resource_id="kb_1",
            resource_name="产品手册",
        ),
        "grant_other": make_audit_record(
            at=minutes(5),
            actor_id="u_li",
            actor_name="李四",
            action="iam.grant.set",
            resource_type="knowledge_base",
            resource_id="kb_2",
        ),
    }
    store.records.extend(records.values())
    return records


def newest_first(records: list[AuditLogRecord]) -> list[str]:
    return [record.id for record in sorted(records, key=sort_key, reverse=True)]


def parse_csv(resp: httpx.Response) -> list[dict[str, str]]:
    rows = list(csv.reader(io.StringIO(resp.content.decode("utf-8-sig"), newline="")))
    assert rows[0] == list(CSV_HEADER)
    return [dict(zip(CSV_HEADER, row, strict=True)) for row in rows[1:]]


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


# ---------------------------------------------------------------- 权限


@pytest.mark.unit
@pytest.mark.security
async def test_list_without_permission_is_denied_and_audited(api: AuditApi) -> None:
    api.login(make_principal())
    resp = await api.client.get(LOGS_URL)
    assert resp.status_code == HTTPStatus.FORBIDDEN
    assert resp.json()["code"] == "PERMISSION_DENIED"
    [denied] = api.sink.detached_rows
    assert (denied.action, denied.category, denied.outcome, denied.error_code) == (
        "authz.denied",
        "authz",
        "denied",
        "PERMISSION_DENIED",
    )
    assert denied.summary == {"method": "GET", "path": LOGS_URL, "permission": READ}
    assert api.sink.rows == []
    assert api.store.seen_filters == []


@pytest.mark.unit
@pytest.mark.security
@pytest.mark.parametrize("url", [LOGS_URL, EXPORT_URL])
async def test_guard_runs_before_parameter_checks(api: AuditApi, url: str) -> None:
    api.login(make_principal())
    params = {
        "since": "2026-12-02T00:00:00Z",
        "until": "2026-12-01T00:00:00Z",
        "outcome": "bogus",
        "cursor": "!!!",
    }
    resp = await api.client.get(url, params=params)
    assert resp.status_code == HTTPStatus.FORBIDDEN


@pytest.mark.unit
@pytest.mark.security
async def test_read_permission_does_not_allow_export(api: AuditApi) -> None:
    api.login(make_principal(READ))
    seed(api.store)
    assert (await api.client.get(LOGS_URL)).status_code == HTTPStatus.OK
    resp = await api.client.get(EXPORT_URL)
    assert resp.status_code == HTTPStatus.FORBIDDEN
    assert api.source.calls == []
    assert api.sink.rows == []
    [denied] = api.sink.detached_rows
    assert denied.summary == {"method": "GET", "path": EXPORT_URL, "permission": EXPORT}


@pytest.mark.unit
@pytest.mark.security
async def test_export_permission_does_not_allow_list(api: AuditApi) -> None:
    api.login(make_principal(EXPORT))
    seed(api.store)
    assert (await api.client.get(EXPORT_URL)).status_code == HTTPStatus.OK
    resp = await api.client.get(LOGS_URL)
    assert resp.status_code == HTTPStatus.FORBIDDEN
    assert [row.summary["permission"] for row in api.sink.detached_rows] == [READ]


@pytest.mark.unit
async def test_super_admin_can_list_and_export(api: AuditApi) -> None:
    api.login(make_principal(super_admin=True))
    assert (await api.client.get(LOGS_URL)).status_code == HTTPStatus.OK
    assert (await api.client.get(EXPORT_URL)).status_code == HTTPStatus.OK


# ---------------------------------------------------------------- 列表与筛选


@pytest.mark.unit
async def test_list_returns_newest_first_with_all_fields(api: AuditApi) -> None:
    older = make_audit_record(at=minutes(0))
    newer = make_audit_record(
        at=datetime(2026, 12, 1, 8, 1, 30, 123456, tzinfo=UTC),
        resource_type="knowledge_base",
        resource_id="kb_1",
        resource_name="产品手册",
        summary={"fields": ["name"]},
        request_id="req-1",
        trace_id="ab" * 16,
    )
    api.store.records.extend([older, newer])
    body = (await api.client.get(LOGS_URL)).json()
    assert [item["id"] for item in body["items"]] == [newer.id, older.id]
    assert {key: body[key] for key in ("next_cursor", "has_more", "total", "total_capped")} == {
        "next_cursor": None,
        "has_more": False,
        "total": 2,
        "total_capped": False,
    }
    first = body["items"][0]
    assert set(first) == OUT_FIELDS
    assert first["at"] == "2026-12-01T08:01:30.123456Z"
    assert first["summary"] == {"fields": ["name"]}
    assert (first["actor_type"], first["outcome"]) == ("user", "success")
    assert (first["resource_name"], first["request_id"]) == ("产品手册", "req-1")


FILTER_CASES = [
    pytest.param({"actor": "张"}, {"create", "grant"}, id="actor-name-contains"),
    pytest.param({"actor": "wang"}, {"denied"}, id="actor-name-ignores-case"),
    pytest.param({"actor": "u_li"}, {"delete", "grant_other"}, id="actor-id-exact"),
    pytest.param({"category": "auth"}, {"login"}, id="category"),
    pytest.param({"action": "iam.grant.set"}, {"grant", "grant_other"}, id="action"),
    pytest.param({"outcome": "denied"}, {"denied"}, id="outcome"),
    pytest.param(
        {"resource_type": "knowledge_base", "resource_id": "kb_1"}, {"grant"}, id="resource"
    ),
    pytest.param(
        {"since": "2026-12-01T08:01:00Z", "until": "2026-12-01T08:03:00Z"},
        {"delete", "login"},
        id="since-inclusive-until-exclusive",
    ),
    pytest.param({"since": "2026-12-01T08:04:00"}, {"grant", "grant_other"}, id="naive-is-utc"),
    pytest.param({"category": "iam", "actor": "李"}, {"delete", "grant_other"}, id="combined"),
]


@pytest.mark.unit
@pytest.mark.parametrize(("params", "expected"), FILTER_CASES)
async def test_list_filters(api: AuditApi, params: dict[str, str], expected: set[str]) -> None:
    records = seed(api.store)
    resp = await api.client.get(LOGS_URL, params=params)
    assert resp.status_code == HTTPStatus.OK
    body = resp.json()
    returned = {item["id"] for item in body["items"]}
    assert {name for name, record in records.items() if record.id in returned} == expected
    assert body["total"] == len(expected)


@pytest.mark.unit
async def test_filter_params_are_normalized(api: AuditApi) -> None:
    params = {
        "actor": "  张三 ",
        "category": "  ",
        "outcome": "failure",
        "since": "2026-12-01T08:00:00",
        "until": "2026-12-01T16:00:00+08:00",
    }
    resp = await api.client.get(LOGS_URL, params=params)
    assert resp.status_code == HTTPStatus.OK
    instant = datetime(2026, 12, 1, 8, tzinfo=UTC)
    assert api.store.seen_filters == [
        AuditLogFilter(actor="张三", outcome=AuditOutcome.FAILURE, since=instant, until=instant)
    ]


@pytest.mark.unit
@pytest.mark.parametrize("url", [LOGS_URL, EXPORT_URL])
async def test_since_after_until_is_rejected(api: AuditApi, url: str) -> None:
    params = {"since": "2026-12-01T00:00:01Z", "until": "2026-12-01T00:00:00Z"}
    resp = await api.client.get(url, params=params)
    assert resp.status_code == HTTPStatus.BAD_REQUEST
    assert resp.json()["code"] == "INVALID_TIME_RANGE"
    assert api.sink.rows == []
    assert api.source.calls == []


@pytest.mark.unit
@pytest.mark.parametrize(
    "params",
    [
        {"limit": "0"},
        {"limit": "101"},
        {"outcome": "ok"},
        {"since": "yesterday"},
        {"actor": "x" * 129},
    ],
)
async def test_invalid_params_are_rejected(api: AuditApi, params: dict[str, str]) -> None:
    resp = await api.client.get(LOGS_URL, params=params)
    assert resp.status_code == HTTPStatus.UNPROCESSABLE_ENTITY


@pytest.mark.unit
async def test_default_limit_is_twenty(api: AuditApi) -> None:
    api.store.records.extend(make_audit_record(at=minutes(i)) for i in range(25))
    body = (await api.client.get(LOGS_URL)).json()
    assert len(body["items"]) == 20
    assert (body["has_more"], body["total"]) == (True, 25)


# ---------------------------------------------------------------- 翻页与 total


@pytest.mark.unit
async def test_keyset_pages_neither_repeat_nor_skip(api: AuditApi) -> None:
    # 三条同一时刻，靠 id 定序
    records = [make_audit_record(at=minutes(0)) for _ in range(3)]
    records += [make_audit_record(at=minutes(1)), make_audit_record(at=minutes(2))]
    api.store.records.extend(records)
    expected = newest_first(records)

    first = (await api.client.get(LOGS_URL, params={"limit": 2})).json()
    second_params = {"limit": 2, "cursor": first["next_cursor"]}
    second = (await api.client.get(LOGS_URL, params=second_params)).json()
    third_params = {"limit": 2, "cursor": second["next_cursor"]}
    third = (await api.client.get(LOGS_URL, params=third_params)).json()

    pages = [first, second, third]
    assert [item["id"] for page in pages for item in page["items"]] == expected
    assert [page["has_more"] for page in pages] == [True, True, False]
    assert third["next_cursor"] is None
    assert all(page["total"] == len(records) for page in pages)

    # 游标载荷：sort_value 是本页最后一条的 at（ISO 8601），id 是它的 id
    payload = decode_cursor(first["next_cursor"])
    last = next(record for record in records if record.id == expected[1])
    assert payload.id == last.id
    assert datetime.fromisoformat(payload.sort_value) == last.at


@pytest.mark.unit
async def test_total_is_capped(api: AuditApi) -> None:
    api.store.records.extend(make_audit_record() for _ in range(TOTAL_COUNT_CAP + 1))
    body = (await api.client.get(LOGS_URL, params={"limit": 1})).json()
    assert (body["total"], body["total_capped"], body["has_more"]) == (TOTAL_COUNT_CAP, True, True)

    api.store.records.pop()
    body = (await api.client.get(LOGS_URL, params={"limit": 1})).json()
    assert (body["total"], body["total_capped"]) == (TOTAL_COUNT_CAP, False)


INVALID_CURSORS = [
    pytest.param("!!!", id="not-base64"),
    pytest.param(b64(b"not json"), id="not-json"),
    pytest.param(b64(b'{"sort_value": "2026-12-01T08:00:00Z"}'), id="missing-id"),
    pytest.param(
        encode_cursor(CursorPayload(sort_value="yesterday", id=str(uuid.uuid4()))), id="bad-time"
    ),
    pytest.param(
        encode_cursor(CursorPayload(sort_value="2026-12-01T08:00:00Z", id="u_1")), id="bad-id"
    ),
]


@pytest.mark.unit
@pytest.mark.security
@pytest.mark.parametrize("cursor", INVALID_CURSORS)
async def test_invalid_cursor_is_400(api: AuditApi, cursor: str) -> None:
    resp = await api.client.get(LOGS_URL, params={"cursor": cursor})
    assert resp.status_code == HTTPStatus.BAD_REQUEST
    assert resp.json()["code"] == "INVALID_CURSOR"
    assert api.store.seen_filters == []


# ---------------------------------------------------------------- 导出


@pytest.mark.unit
async def test_export_streams_csv_with_bom_and_chinese_header(api: AuditApi) -> None:
    records = seed(api.store)
    resp = await api.client.get(EXPORT_URL)
    assert resp.status_code == HTTPStatus.OK
    assert resp.headers["content-type"] == "text/csv; charset=utf-8"
    disposition = resp.headers["content-disposition"]
    assert re.fullmatch(r'attachment; filename="audit-\d{8}-\d{6}\.csv"', disposition)
    assert resp.headers["cache-control"] == "no-store"
    assert resp.content.startswith(b"\xef\xbb\xbf")
    assert resp.content.count(CSV_BOM.encode("utf-8")) == 1

    rows = parse_csv(resp)
    assert [row["记录 ID"] for row in rows] == newest_first(list(records.values()))
    login = next(row for row in rows if row["记录 ID"] == records["login"].id)
    assert login == {
        "时间（UTC）": "2026-12-01T08:02:00Z",
        "操作人": "",
        "操作人 ID": "",
        "操作人类型": "匿名",
        "类别": "auth",
        "动作": "auth.login",
        "结果": "失败",
        "错误码": "INVALID_CREDENTIALS",
        "资源类型": "",
        "资源 ID": "",
        "资源名称": "",
        "摘要": "",
        "IP": "10.0.0.1",
        "客户端": "pytest",
        "请求 ID": "",
        "链路 ID": "",
        "记录 ID": records["login"].id,
    }
    grant = next(row for row in rows if row["记录 ID"] == records["grant"].id)
    assert (grant["操作人"], grant["资源名称"], grant["结果"]) == ("张三", "产品手册", "成功")


@pytest.mark.unit
async def test_export_with_no_rows_has_header_only(api: AuditApi) -> None:
    resp = await api.client.get(EXPORT_URL)
    assert resp.status_code == HTTPStatus.OK
    assert parse_csv(resp) == []


@pytest.mark.unit
async def test_export_applies_filters_and_row_cap(api: AuditApi) -> None:
    records = seed(api.store)
    resp = await api.client.get(EXPORT_URL, params={"action": "iam.grant.set"})
    rows = parse_csv(resp)
    assert {row["记录 ID"] for row in rows} == {records["grant"].id, records["grant_other"].id}
    assert api.source.calls == [(AuditLogFilter(action="iam.grant.set"), EXPORT_MAX_ROWS)]


@pytest.mark.unit
async def test_export_records_audit_with_filters(api: AuditApi) -> None:
    params = {
        "actor": "张三",
        "category": "iam",
        "outcome": "failure",
        "since": "2026-12-01T00:00:00+08:00",
    }
    resp = await api.client.get(EXPORT_URL, params=params)
    assert resp.status_code == HTTPStatus.OK
    assert api.sink.detached_rows == []
    [row] = api.sink.rows
    assert (row.action, row.category, row.outcome) == ("audit.log.export", "audit", "success")
    assert (row.actor_id, row.actor_type, row.actor_name) == ("u_auditor", "user", "审计员")
    assert (row.ip, row.user_agent) == ("10.1.1.1", "pytest-agent")
    assert row.summary == {
        "filters": {
            "actor": "张三",
            "category": "iam",
            "outcome": "failure",
            "since": "2026-11-30T16:00:00Z",
        }
    }


@pytest.mark.unit
@pytest.mark.security
async def test_export_neutralizes_formula_cells(api: AuditApi) -> None:
    record = make_audit_record(
        actor_name='=HYPERLINK("http://evil.example","点我")',
        actor_id="+u_1",
        resource_name="-1+2",
        resource_id="@SUM(A1:A2)",
        user_agent="\t=cmd",
        request_id="\r=cmd",
        summary={"name": "=1+1"},
    )
    api.store.records.append(record)
    [row] = parse_csv(await api.client.get(EXPORT_URL))
    assert row["操作人"] == '\'=HYPERLINK("http://evil.example","点我")'
    assert row["操作人 ID"] == "'+u_1"
    assert row["资源名称"] == "'-1+2"
    assert row["资源 ID"] == "'@SUM(A1:A2)"
    assert row["客户端"] == "'\t=cmd"
    assert row["请求 ID"] == "'\r=cmd"
    assert row["摘要"] == '{"name":"=1+1"}'
    assert not any(cell.startswith(CSV_FORMULA_PREFIXES) for cell in row.values())


@pytest.mark.unit
async def test_export_without_database_is_unavailable(api: AuditApi) -> None:
    del api.app.dependency_overrides[get_audit_export_source]
    resp = await api.client.get(EXPORT_URL)
    assert resp.status_code == HTTPStatus.SERVICE_UNAVAILABLE
    assert resp.json()["code"] == "IAM_UNINITIALIZED"
    assert api.sink.rows == []


# ---------------------------------------------------------------- 工具函数


@pytest.mark.unit
@pytest.mark.security
@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, ""),
        ("", ""),
        ("张三", "张三"),
        ("a=b", "a=b"),
        ("=1+1", "'=1+1"),
        ("+1", "'+1"),
        ("-1", "'-1"),
        ("@x", "'@x"),
        ("\tx", "'\tx"),
        ("\rx", "'\rx"),
    ],
)
def test_csv_safe_cell(raw: str | None, expected: str) -> None:
    assert csv_safe_cell(raw) == expected


@pytest.mark.unit
@pytest.mark.security
def test_escape_like_neutralizes_wildcards() -> None:
    assert escape_like("100%_a\\b") == "100\\%\\_a\\\\b"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("count", "max_rows", "sizes"),
    [(7, 100, [3, 3, 1]), (6, 100, [3, 3]), (7, 5, [3, 2]), (0, 100, [])],
)
async def test_export_batches_respect_batch_size_and_row_cap(
    count: int, max_rows: int, sizes: list[int]
) -> None:
    records = [make_audit_record(at=minutes(i)) for i in range(count)]
    source = InMemoryAuditExportSource(InMemoryAuditQueryStore(records), batch_size=3)
    stream = source.stream_audit_logs(AuditLogFilter(), max_rows=max_rows)
    batches = [batch async for batch in stream]
    assert [len(batch) for batch in batches] == sizes
    assert [record.id for batch in batches for record in batch] == newest_first(records)[:max_rows]
