"""术语接口的请求、响应模型（docs/design/knowledge-v1.md 第 11.3 节）。"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import Field

from app.core.schemas import BaseSchema

__all__ = ["TermOut", "TermsAddIn"]

TERMS_PER_REQUEST_MAX = 200
# 只限制请求体大小；规范化之后的长度、字符由 text.normalize_term 校验，不合法报 TERM_INVALID
TERM_INPUT_MAX_LENGTH = 256

RawTerm = Annotated[str, Field(max_length=TERM_INPUT_MAX_LENGTH)]


class TermsAddIn(BaseSchema):
    terms: list[RawTerm] = Field(min_length=1, max_length=TERMS_PER_REQUEST_MAX)


class TermOut(BaseSchema):
    """term 是规范化后的值（NFKC、casefold、空白合一），分词和查询都按它匹配。"""

    id: str
    term: str
    created_by: str
    created_at: datetime
