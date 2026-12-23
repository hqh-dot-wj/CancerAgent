"""数据库引擎的设置。"""

from __future__ import annotations

import pytest
from sqlalchemy.exc import DBAPIError

from app.database import StoreDatabaseManager
from tests.conftest import make_settings

pytestmark = pytest.mark.unit

FAKE_HASH = "test-hash-value-01"


def _error_text(*, hidden: bool) -> str:
    error = DBAPIError.instance(
        "UPDATE store_account SET password_hash = :hash",
        {"hash": FAKE_HASH},
        RuntimeError("server closed the connection"),
        Exception,
        hide_parameters=hidden,
    )
    return str(error)


def test_errors_do_not_carry_parameters() -> None:
    """报错会原样写进日志，不能带出密码、令牌的哈希。"""
    engine = StoreDatabaseManager(make_settings()).engine.sync_engine
    assert FAKE_HASH not in _error_text(hidden=engine.hide_parameters)
    assert FAKE_HASH in _error_text(hidden=False)
