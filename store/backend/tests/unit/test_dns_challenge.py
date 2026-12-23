"""命名空间的格式和 TXT 记录的写法（docs/design/store-v1.md 3.2、4.3）。"""

from __future__ import annotations

import pytest

from app.publishers.challenge import is_namespace, record_name, record_value

pytestmark = pytest.mark.unit


def test_record_is_on_the_reversed_domain() -> None:
    assert record_name("com.example") == "_agentpkg-challenge.example.com"
    assert record_name("com.example.tools") == "_agentpkg-challenge.tools.example.com"
    assert record_value("test-token") == "agentpkg-verification=test-token"


@pytest.mark.parametrize(
    "value",
    [
        "com.example",
        "a.b.c.d.e.f.g.h",
        "com.xn--fiqs8s",
        "io.a-b",
        f"com.{'a' * 63}",
        f"com.{'a' * 63}.{'b' * 32}",
    ],
)
def test_valid_namespaces(value: str) -> None:
    assert is_namespace(value)


@pytest.mark.parametrize(
    "value",
    [
        "",
        "example",
        "a.b.c.d.e.f.g.h.i",
        "Com.example",
        "com.example\n",
        "com.\x00",
        "com..example",
        ".com.example",
        "com.example.",
        "com.-example",
        "com.example-",
        "com.exa_mple",
        "com.示例",
        f"com.{'a' * 64}",
        f"com.{'a' * 63}.{'b' * 33}",
    ],
)
def test_invalid_namespaces(value: str) -> None:
    assert not is_namespace(value)
