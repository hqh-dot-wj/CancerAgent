"""运行接口错误（docs/design/agent-v1.md 第 9.1 节）：状态码、错误码和说明。"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from app.core.errors import AppError
from app.runtime import errors

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("build", "status", "code"),
    [
        (errors.run_not_found, 404, "RUN_NOT_FOUND"),
        (errors.run_step_not_found, 404, "RUN_STEP_NOT_FOUND"),
        (errors.run_not_paused, 409, "RUN_NOT_PAUSED"),
        (errors.pending_item_not_found, 409, "PENDING_ITEM_NOT_FOUND"),
        (errors.run_already_ended, 409, "RUN_ALREADY_ENDED"),
    ],
)
def test_plain_errors(build: Callable[[], AppError], status: int, code: str) -> None:
    exc = build()
    assert (exc.status_code, exc.code) == (status, code)
    assert exc.title
    assert exc.detail is None


@pytest.mark.parametrize(
    ("build", "code"),
    [
        (errors.run_input_invalid, "RUN_INPUT_INVALID"),
        (errors.human_input_invalid, "HUMAN_INPUT_INVALID"),
        (errors.base_run_incompatible, "BASE_RUN_INCOMPATIBLE"),
    ],
)
def test_input_errors_are_400_with_detail(build: Callable[[str], AppError], code: str) -> None:
    exc = build("query 是必填项")
    assert (exc.status_code, exc.code) == (400, code)
    assert exc.detail == "query 是必填项"


def test_debug_run_limit_is_429_and_names_the_limit() -> None:
    exc = errors.debug_run_limit(3)
    assert (exc.status_code, exc.code) == (429, "DEBUG_RUN_LIMIT")
    assert exc.detail is not None
    assert "3" in exc.detail
