"""邮箱、显示名的规则（app/schemas.py）：入库的是变换过的值，长度也按变换以后的算。"""

from __future__ import annotations

import pytest
from pydantic import TypeAdapter, ValidationError

from app.columns import EMAIL_MAX_LENGTH, NAME_MAX_LENGTH
from app.schemas import DisplayName, Email

pytestmark = pytest.mark.unit
EMAILS: TypeAdapter[str] = TypeAdapter(Email)
NAMES: TypeAdapter[str] = TypeAdapter(DisplayName)
DOMAIN = "@example.test"
# 转成小写变两个字符：İ → i 加一个上点
GROWS_IN_LOWER = "\u0130"
# NFC 以后变两个字符：天城文的 क़ 不合成
GROWS_IN_NFC = "\u0958"


def test_values_are_normalized() -> None:
    assert EMAILS.validate_python(" User@Example.TEST ") == "user@example.test"
    assert NAMES.validate_python(" e\u0301 ") == "\u00e9"


def test_longest_values_still_fit() -> None:
    email = "a" * (EMAIL_MAX_LENGTH - len(DOMAIN)) + DOMAIN
    assert EMAILS.validate_python(email) == email
    assert NAMES.validate_python("名" * NAME_MAX_LENGTH) == "名" * NAME_MAX_LENGTH


@pytest.mark.parametrize(
    ("adapter", "value"),
    [
        (EMAILS, GROWS_IN_LOWER * (EMAIL_MAX_LENGTH - len(DOMAIN)) + DOMAIN),
        (NAMES, GROWS_IN_NFC * NAME_MAX_LENGTH),
    ],
    ids=["email", "name"],
)
def test_values_that_grow_past_the_column_are_refused(
    adapter: TypeAdapter[str], value: str
) -> None:
    with pytest.raises(ValidationError, match="不能超过"):
        adapter.validate_python(value)


@pytest.mark.parametrize("filler", "\u034f\u115f\u1160\u3164\uffa0", ids=ascii)
def test_characters_that_look_blank_are_refused(filler: str) -> None:
    """类别上不是不可见字符，显示出来却是空的：只写它就像没有名字，夹在中间就能冒充别的名字。"""
    for value in (filler, f"示例{filler}公司"):
        with pytest.raises(ValidationError, match="不可见字符"):
            NAMES.validate_python(value)
