"""包规则逐条通过契约里的测试向量（docs/api/agentpkg/vectors）。"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest

from app.packages import rules
from tests.support.package_rules import (
    CONTRACT,
    case_name,
    expected_issues,
    load_cases,
    manifest_bytes,
    vector_archive,
)

pytestmark = pytest.mark.unit

SCHEMA_NAME = "manifest-v1.schema.json"


def _found(issues: tuple[rules.Issue, ...]) -> set[tuple[str, str]]:
    assert all(issue.message for issue in issues)
    return {(issue.code.value, issue.path) for issue in issues}


@pytest.mark.parametrize("case", load_cases("manifests"), ids=case_name)
def test_manifest(case: dict[str, Any]) -> None:
    facts, issues = rules.inspect_manifest(manifest_bytes(case))
    assert _found(issues) == expected_issues(case)
    if issues:
        assert facts is None
        return
    assert facts is not None
    assert facts.manifest == case["manifest"]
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
        package = rules.inspect_package(data)
        assert package.identity == rules.read_identity(data)
        return
    with pytest.raises(rules.PackageRejected) as caught:
        rules.inspect_package(data)
    assert _found(caught.value.issues) == expected_issues(case)


@pytest.mark.parametrize("case", load_cases("permissions"), ids=case_name)
def test_permission_changes(case: dict[str, Any]) -> None:
    changes = rules.permission_changes(case["old"], case["new"])
    assert [dataclasses.asdict(change) for change in changes] == case["changes"]
    assert rules.is_expanded(changes) == case["expanded"]


def test_every_issue_code_has_a_vector() -> None:
    cases = [*load_cases("manifests"), *load_cases("skills"), *load_cases("archives")]
    covered = {code for case in cases for code, _ in expected_issues(case)}
    assert covered == {code.value for code in rules.IssueCode}


def test_schema_is_the_contract() -> None:
    """运行时读的是规则目录里的那份。"""
    copy = Path(rules.__file__).with_name(SCHEMA_NAME)
    assert copy.read_bytes() == (CONTRACT / SCHEMA_NAME).read_bytes()
