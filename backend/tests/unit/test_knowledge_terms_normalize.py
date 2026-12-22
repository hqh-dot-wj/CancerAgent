"""术语的规范化与去重、请求体的数量上限。"""

from __future__ import annotations

from http import HTTPStatus

import pytest
from pydantic import ValidationError

from app.core.errors import AppError
from app.knowledge.schemas.terms import TERMS_PER_REQUEST_MAX, TermsAddIn
from app.knowledge.terms_service import normalized_term_entries, normalized_terms
from app.knowledge.text import TermTrie, build_tsquery, expanded_query_lexemes, query_lexemes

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


def test_inline_synonym_syntax_and_merge() -> None:
    entries = normalized_term_entries(
        ["红冲 = 费用冲销, 红字冲销", "年假=PTO，带薪年休假", "红冲 = 冲账"],
        {"年假": ["年休假", "年假"]},
    )
    assert entries == [
        ("红冲", ["费用冲销", "红字冲销", "冲账"]),
        ("年假", ["pto", "带薪年休假", "年休假"]),
    ]


def test_fullwidth_equals_splits_inline_synonyms() -> None:
    # 全角 ＝ 和半角一样当赋值号，不会把整行存成一个术语
    assert normalized_term_entries(["红冲＝费用冲销，红字冲销"]) == [
        ("红冲", ["费用冲销", "红字冲销"])
    ]


def test_term_trie_transitive_synonym_expansion_and_tsquery() -> None:
    trie = TermTrie(["接口"], synonym_groups=[("红冲", "费用冲销"), ("费用冲销", "冲账")])
    assert trie.expand("冲账") == ("冲账", "红冲", "费用冲销")
    base, extra = expanded_query_lexemes("请问一下帮我查红冲流程", trie)
    assert "一下" not in base
    assert "帮我" not in base
    assert "红冲" in base
    assert set(extra) == {"冲账", "费用冲销"}
    tsq = build_tsquery("请问一下红冲", trie)
    assert tsq is not None
    assert "'红冲'" in tsq and "'费用冲销'" in tsq and "'冲账'" in tsq


def test_query_fillers_preserved_when_no_other_words_remain() -> None:
    assert query_lexemes("麻烦帮我一下") != ()
