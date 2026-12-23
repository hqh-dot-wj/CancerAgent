"""版本号的先后按 SemVer 2.0 第 11 条（docs/design/store-v1.md 3.2、4.5）。"""

from __future__ import annotations

import itertools

import pytest

from app.packages.versions import highest_below, version_key

pytestmark = pytest.mark.unit

# 从低到高；预发布的这一段是规范里的例子
ORDERED = [
    "0.9.9",
    "1.0.0-0",
    "1.0.0-2",
    "1.0.0-10",
    "1.0.0-alpha",
    "1.0.0-alpha.1",
    "1.0.0-alpha.beta",
    "1.0.0-beta",
    "1.0.0-beta.2",
    "1.0.0-beta.11",
    "1.0.0-rc.1",
    "1.0.0",
    "1.0.1",
    "1.2.0",
    "1.10.0",
    "2.0.0-rc.1",
    "2.0.0",
    "10.0.0",
]


def test_every_pair_follows_semver_precedence() -> None:
    for lower, higher in itertools.combinations(ORDERED, 2):
        assert version_key(lower) < version_key(higher), f"{lower} < {higher}"


def test_hyphens_inside_the_label_stay_in_it() -> None:
    """只有第一个连字符分隔预发布标签；a-10 是带字母的标识符，按 ASCII 比。"""
    assert version_key("1.0.0-a-10") < version_key("1.0.0-a-9")
    assert version_key("1.0.0-a-b.2") < version_key("1.0.0-a-b.10")


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("1.2.0", "1.2.0-rc.1"),
        ("1.2.0-rc.1", "1.1.0"),
        ("1.1.0", "1.0.0"),
        ("1.10.0", "1.2.0"),
        ("1.0.0", None),
        ("0.1.0", None),
    ],
)
def test_highest_below_is_strictly_lower(version: str, expected: str | None) -> None:
    published = ["1.1.0", "1.2.0", "1.0.0", "1.2.0-rc.1"]
    assert highest_below(version, published) == expected


def test_highest_below_without_candidates() -> None:
    assert highest_below("1.0.0", []) is None
