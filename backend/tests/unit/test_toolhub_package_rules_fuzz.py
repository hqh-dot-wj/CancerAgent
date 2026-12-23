"""固定种子的模糊测试：下载下来的包无论坏成什么样，都只会得到结果或者 PackageRejected。

和仓库共用一份代码，那边测得更细（store/backend/tests/unit/test_package_rules_fuzz.py），这里按平台装的
依赖版本再跑一遍主要的路径。
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from app.toolhub.packages import rules
from tests.helpers.package_rules import (
    Dice,
    Item,
    find_case,
    mutate,
    mutate_value,
    package_zip,
    splice,
)

pytestmark = [pytest.mark.unit, pytest.mark.security]

READERS: tuple[Callable[[bytes], Any], ...] = (
    rules.inspect_package,
    rules.read_identity,
    rules.list_package_files,
    rules.read_package_files,
    lambda data: rules.read_package_file(data, "manifest.json"),
)
FRAGMENTS = ("&a ", "*a", "<<: ", "!!int ", ": ", "- ", "[", "{", "|", '"', "---\n", "\t", "\x00")


def _accepts(read: Callable[[bytes], Any], data: bytes) -> bool:
    try:
        read(data)
    except rules.PackageRejected as exc:
        assert 0 < len(exc.issues) <= rules.ISSUES_MAX
        return False
    return True


@pytest.mark.parametrize("kind", ["function", "skill"])
def test_damaged_packages(kind: str) -> None:
    data = package_zip(kind)
    assert all(_accepts(read, data) for read in READERS)
    dice = Dice(f"damaged-{kind}")
    for _ in range(400):
        damaged = mutate(data, dice)
        for read in READERS:
            _accepts(read, damaged)


def test_odd_manifests() -> None:
    manifest = find_case("manifests", "skill-l2")["manifest"]
    dice = Dice("manifest")
    for _ in range(400):
        raw = json.dumps(mutate_value(manifest, dice)).encode()
        facts, issues = rules.inspect_manifest(raw)
        assert (facts is None) == bool(issues)
        _accepts(rules.inspect_package, package_zip("skill", Item("manifest.json", raw)))


def test_broken_skill_md() -> None:
    content = find_case("skills", "all-keys")["content"]
    dice = Dice("skill")
    for _ in range(400):
        document, issues = rules.inspect_skill_md(
            splice(content, FRAGMENTS, dice).encode(),
            directory="douyin-publisher",
            path="skills/douyin-publisher/SKILL.md",
        )
        assert (document is None) == bool(issues)
