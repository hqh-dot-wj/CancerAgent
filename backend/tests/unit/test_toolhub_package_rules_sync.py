"""包规则在仓库和平台各有一份（docs/design/store-v1.md 3.7），内容必须逐字节相同。"""

from __future__ import annotations

from pathlib import Path

import pytest

from app.toolhub.packages import rules
from tests.helpers.package_rules import CONTRACT

pytestmark = pytest.mark.unit

REPOSITORY = CONTRACT.parents[2]
PLATFORM_RULES = Path(rules.__file__).parent
STORE_RULES = REPOSITORY / "store/backend/app/packages/rules"
SCHEMA_NAME = "manifest-v1.schema.json"


def _contents(directory: Path) -> dict[str, bytes]:
    return {
        path.relative_to(directory).as_posix(): path.read_bytes()
        for path in directory.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }


def test_both_copies_are_identical() -> None:
    platform, store = _contents(PLATFORM_RULES), _contents(STORE_RULES)
    assert sorted(platform) == sorted(store)
    assert [name for name in platform if platform[name] != store[name]] == []


def test_schema_is_the_contract() -> None:
    """运行时读的是规则目录里的那份。"""
    assert (PLATFORM_RULES / SCHEMA_NAME).read_bytes() == (CONTRACT / SCHEMA_NAME).read_bytes()


def test_test_helper_is_shared() -> None:
    """两边按同一份代码造压缩包，向量的含义才一样。"""
    platform = REPOSITORY / "backend/tests/helpers/package_rules.py"
    store = REPOSITORY / "store/backend/tests/support/package_rules.py"
    assert platform.read_bytes() == store.read_bytes()
