"""平台的包规则逐条通过契约里的测试向量（docs/api/agentpkg/vectors）。

代码和仓库的逐字节相同（test_toolhub_package_rules_sync.py），但两边装的依赖版本不同，所以向量在这边
也要跑一遍。
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from app.toolhub.packages import rules
from tests.helpers.package_rules import (
    case_name,
    expected_issues,
    load_cases,
    manifest_bytes,
    vector_archive,
)

pytestmark = pytest.mark.unit


def _found(issues: tuple[rules.Issue, ...]) -> set[tuple[str, str]]:
    return {(issue.code.value, issue.path) for issue in issues}


@pytest.mark.parametrize("case", load_cases("manifests"), ids=case_name)
def test_manifest(case: dict[str, Any]) -> None:
    facts, issues = rules.inspect_manifest(manifest_bytes(case))
    assert _found(issues) == expected_issues(case)
    if issues:
        assert facts is None
        return
    assert facts is not None
    assert facts.risk == case["risk"]
    assert facts.permissions == case["permissions"]
    assert facts.permissions_sha256 == case["permissionsSha256"]


@pytest.mark.parametrize("case", load_cases("skills"), ids=case_name)
def test_skill_md(case: dict[str, Any]) -> None:
    directory = case["directory"]
    document, issues = rules.inspect_skill_md(
        case["content"].encode(), directory=directory, path=f"skills/{directory}/SKILL.md"
    )
    assert _found(issues) == expected_issues(case)
    assert (document is None) == bool(issues)


@pytest.mark.parametrize("case", load_cases("archives"), ids=case_name)
def test_archive(case: dict[str, Any]) -> None:
    data = vector_archive(case)
    if not case["issues"]:
        assert rules.inspect_package(data).identity == rules.read_identity(data)
        return
    with pytest.raises(rules.PackageRejected) as caught:
        rules.inspect_package(data)
    assert _found(caught.value.issues) == expected_issues(case)


@pytest.mark.parametrize("case", load_cases("permissions"), ids=case_name)
def test_permission_changes(case: dict[str, Any]) -> None:
    changes = rules.permission_changes(case["old"], case["new"])
    assert [dataclasses.asdict(change) for change in changes] == case["changes"]
    assert rules.is_expanded(changes) == case["expanded"]
