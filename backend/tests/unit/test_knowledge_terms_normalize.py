"""术语的规范化与去重、请求体的数量上限。"""

from __future__ import annotations

from http import HTTPStatus

import pytest
from pydantic import ValidationError

from app.core.errors import AppError
from app.knowledge.schemas.terms import TERMS_PER_REQUEST_MAX, TermsAddIn
from app.knowledge.terms_service import normalized_terms

pytestmark = pytest.mark.unit


def test_normalized_terms_fold_and_dedupe_in_first_seen_order() -> None:
    raw = ["  大模型   网关 ", "API", "ａｐｉ", "Api", "大模型 网关", "RAG"]
    assert normalized_terms(raw) == ["大模型 网关", "api", "rag"]


@pytest.mark.parametrize(
    "bad",
    ["   ", "——", "x" * 65, "零宽\u200b字符"],
)
def test_normalized_terms_reject_whole_batch_and_name_the_term(bad: str) -> None:
    with pytest.raises(AppError) as caught:
        normalized_terms(["正常术语", bad])
    error = caught.value
    assert (error.status_code, error.code) == (HTTPStatus.BAD_REQUEST, "TERM_INVALID")
    assert error.detail is not None and bad in error.detail


def test_terms_add_in_bounds() -> None:
    assert TermsAddIn(terms=["a" * 10]).terms == ["a" * 10]
    with pytest.raises(ValidationError):
        TermsAddIn(terms=[])
    with pytest.raises(ValidationError):
        TermsAddIn(terms=[f"t{i}" for i in range(TERMS_PER_REQUEST_MAX + 1)])
    with pytest.raises(ValidationError):
        TermsAddIn(terms=["x" * 257])
