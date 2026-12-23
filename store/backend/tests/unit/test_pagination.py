"""游标分页。"""

from __future__ import annotations

import base64
from datetime import UTC, datetime

import pytest

from app.errors import StoreError
from app.pagination import decode_cursor, decode_time_cursor, encode_cursor, make_page

pytestmark = pytest.mark.unit


def test_cursor_round_trip() -> None:
    cursor = encode_cursor("2026-12-23T08:00:00+00:00", "pkg_1")
    assert decode_cursor(cursor) == ("2026-12-23T08:00:00+00:00", "pkg_1")


@pytest.mark.parametrize("cursor", ["", "%%%", "bm90LWpzb24", "WzEsMl0", "WyJhIl0"])
def test_bad_cursor_is_400(cursor: str) -> None:
    with pytest.raises(StoreError) as caught:
        decode_cursor(cursor)
    assert caught.value.status_code == 400
    assert caught.value.code == "INVALID_CURSOR"


def _cursor(raw: str) -> str:
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


@pytest.mark.parametrize(
    "raw",
    ['["a", "\\u0000"]', '["\\ud800", "b"]', "[" * 40_000],
    ids=["nul", "surrogate", "nested"],
)
def test_cursor_that_the_database_would_choke_on(raw: str) -> None:
    with pytest.raises(StoreError) as caught:
        decode_cursor(_cursor(raw))
    assert caught.value.code == "INVALID_CURSOR"


def test_time_cursor_is_in_utc() -> None:
    at, row_id = decode_time_cursor(encode_cursor("2026-12-23T08:00:00+08:00", "acc_1"))
    assert (at, at.tzinfo, row_id) == (datetime(2026, 12, 23, tzinfo=UTC), UTC, "acc_1")
    # PostgreSQL 的时区偏移不到 16 小时，换成 UTC 就没有这个限制
    far, _ = decode_time_cursor(encode_cursor("2026-12-23T00:00:00-20:00", "acc_1"))
    assert far == datetime(2026, 12, 23, 20, tzinfo=UTC)


@pytest.mark.parametrize("value", ["昨天", "2026-12-23T08:00:00", "0001-01-01T00:00:00+14:00"])
def test_bad_time_cursor_is_400(value: str) -> None:
    with pytest.raises(StoreError) as caught:
        decode_time_cursor(encode_cursor(value, "acc_1"))
    assert caught.value.code == "INVALID_CURSOR"


def test_make_page_drops_the_extra_row() -> None:
    page = make_page(["a", "b", "c"], 2, 5, cursor_of=lambda row: (row, row), view=str.upper)
    assert page.items == ["A", "B"]
    assert page.has_more is True
    assert page.next_cursor == encode_cursor("b", "b")
    assert page.total == 5

    last = make_page(["a", "b"], 2, 2, cursor_of=lambda row: (row, row), view=str.upper)
    assert (last.has_more, last.next_cursor) == (False, None)
