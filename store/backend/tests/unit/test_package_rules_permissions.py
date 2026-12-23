"""风险等级、权限摘要和两个版本的权限变化（docs/design/store-v1.md 3.6）。"""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest

from app.packages import rules
from tests.support.package_rules import find_case, load_cases

pytestmark = pytest.mark.unit

FUNCTION: dict[str, Any] = find_case("manifests", "function-l0")["manifest"]
SKILL: dict[str, Any] = find_case("manifests", "skill-l2")["manifest"]
OPERATION: dict[str, Any] = FUNCTION["operations"][0]


def _facts(base: dict[str, Any], **fields: Any) -> rules.PackageFacts:
    facts, issues = rules.inspect_manifest(json.dumps(base | fields).encode())
    assert issues == ()
    assert facts is not None
    return facts


def _domains(count: int) -> dict[str, Any]:
    return {"network": [f"n{index}.example.com" for index in range(count)]}


# ---------------------------------------------------------------- 风险等级


@pytest.mark.parametrize(
    ("permissions", "side_effect", "risk"),
    [
        ({}, False, "L0"),
        ({"network": [], "subprocess": False}, False, "L0"),
        (_domains(1), False, "L1"),
        (_domains(10), False, "L1"),
        ({}, True, "L2"),
        (_domains(10), True, "L2"),
        (_domains(11), False, "L3"),
        (_domains(11), True, "L3"),
        ({"subprocess": True}, False, "L3"),
        ({"subprocess": True}, True, "L3"),
    ],
)
def test_risk_level(permissions: dict[str, Any], side_effect: bool, risk: str) -> None:
    operations = [OPERATION, OPERATION | {"name": "second", "sideEffect": side_effect}]
    facts = _facts(FUNCTION, permissions=permissions, operations=operations)
    assert facts.risk == facts.permissions["risk"] == risk


def test_side_effect_is_the_default() -> None:
    operation = {key: value for key, value in OPERATION.items() if key != "sideEffect"}
    assert _facts(FUNCTION, operations=[operation]).risk == "L2"
    script = {"name": "a", "path": "scripts/a.py"}
    skill = {"name": "douyin-publisher", "scripts": [script]}
    assert _facts(SKILL, permissions={}, skill=skill).risk == "L2"
    skill["scripts"] = [script | {"sideEffect": False}]
    assert _facts(SKILL, permissions={}, skill=skill).risk == "L0"


# ---------------------------------------------------------------- 权限摘要


def test_summary_fills_in_defaults() -> None:
    assert _facts(FUNCTION).permissions == {
        "type": "function",
        "risk": "L0",
        "network": [],
        "subprocess": False,
        "limits": {"timeoutSeconds": 30, "memoryMb": 256},
        "actions": [{"name": "count_words", "sideEffect": False}],
        "secrets": [],
        "runtime": [],
    }


def test_manifest_itself_is_not_changed() -> None:
    """清单原样返回，不补默认值，也不排序。"""
    manifest = FUNCTION | {"permissions": {"network": ["b.example.com", "a.example.com"]}}
    assert _facts(manifest).manifest == manifest


def test_summary_is_sorted() -> None:
    config = {
        "type": "object",
        "properties": {
            "zeta": {"type": "string", "x-secret": True},
            "alpha": {"type": "string", "x-secret": True},
            "plain": {"type": "string", "x-secret": False},
        },
    }
    operations = [OPERATION | {"name": name} for name in ("b", "a_b", "a", "a1")]
    summary = _facts(
        FUNCTION,
        config=config,
        operations=operations,
        permissions={"network": ["b.example.com", "*.example.com", "a.example.com"]},
        runtime={"base": "python-3.13", "requires": ["httpx>=0.27", "Pillow", "PyYAML"]},
    ).permissions
    assert summary["secrets"] == ["alpha", "zeta"]
    assert [action["name"] for action in summary["actions"]] == ["a", "a1", "a_b", "b"]
    assert summary["network"] == ["*.example.com", "a.example.com", "b.example.com"]
    assert summary["runtime"] == ["Pillow", "PyYAML", "httpx>=0.27"]


def test_whole_number_written_as_a_decimal() -> None:
    """30.0 也是 JSON Schema 的整数，摘要值要和写成 30 的一样。"""
    decimal = _facts(FUNCTION, permissions={"limits": {"timeoutSeconds": 60.0, "memoryMb": 512.0}})
    whole = _facts(FUNCTION, permissions={"limits": {"timeoutSeconds": 60, "memoryMb": 512}})
    assert decimal.permissions_sha256 == whole.permissions_sha256


# ---------------------------------------------------------------- 摘要值


def test_digest_is_canonical() -> None:
    """键排序、不留空白、非 ASCII 字符不转义，再按 UTF-8 取 SHA-256。"""
    summary = {"b": ["例子", "é"], "a": {"y": 1, "x": True}}
    text = '{"a":{"x":true,"y":1},"b":["例子","é"]}'
    assert rules.permissions_digest(summary) == hashlib.sha256(text.encode()).hexdigest()


def test_digest_ignores_key_order_but_not_values() -> None:
    summary = find_case("manifests", "skill-l2")["permissions"]
    digest = rules.permissions_digest(summary)
    assert rules.permissions_digest(dict(reversed(summary.items()))) == digest
    for change in ({"risk": "L3"}, {"network": []}, {"extra": None}):
        assert rules.permissions_digest(summary | change) != digest


def test_facts_carry_the_digest_of_their_summary() -> None:
    for base in (FUNCTION, SKILL):
        facts = _facts(base)
        assert facts.permissions_sha256 == rules.permissions_digest(facts.permissions)


# ---------------------------------------------------------------- 权限变化

OLD: dict[str, Any] = {
    "type": "skill",
    "risk": "L2",
    "network": ["a.example.com", "b.example.com"],
    "subprocess": False,
    "limits": {"timeoutSeconds": 60, "memoryMb": 512},
    "actions": [{"name": "a", "sideEffect": False}, {"name": "b", "sideEffect": True}],
    "secrets": ["key"],
    "runtime": ["httpx>=0.27"],
}


def _changes(**fields: Any) -> list[tuple[Any, ...]]:
    return [
        (change.kind, change.change, change.name, change.before, change.after, change.expanded)
        for change in rules.permission_changes(OLD, OLD | fields)
    ]


@pytest.mark.parametrize("case", load_cases("manifests")[:7], ids=lambda case: str(case["name"]))
def test_no_changes(case: dict[str, Any]) -> None:
    changes = rules.permission_changes(case["permissions"], case["permissions"])
    assert changes == ()
    assert not rules.is_expanded(changes)


def test_everything_changes_in_the_contract_order() -> None:
    changes = _changes(
        risk="L3",
        network=["c.example.com", "b.example.com"],
        subprocess=True,
        limits={"timeoutSeconds": 30, "memoryMb": 1024},
        actions=[{"name": "0", "sideEffect": True}, {"name": "b", "sideEffect": False}],
        secrets=["another", "zeta"],
        runtime=["httpx>=0.28"],
    )
    assert changes == [
        ("risk", "changed", None, "L2", "L3", True),
        ("network", "removed", "a.example.com", None, None, False),
        ("network", "added", "c.example.com", None, None, True),
        ("subprocess", "changed", None, False, True, True),
        ("timeout", "changed", None, 60, 30, False),
        ("memory", "changed", None, 512, 1024, True),
        ("action", "added", "0", None, True, True),
        ("action", "removed", "a", False, None, False),
        ("action", "changed", "b", True, False, False),
        ("secret", "added", "another", None, None, False),
        ("secret", "removed", "key", None, None, False),
        ("secret", "added", "zeta", None, None, False),
        ("runtime", "removed", "httpx>=0.27", None, None, False),
        ("runtime", "added", "httpx>=0.28", None, None, False),
    ]


@pytest.mark.parametrize(
    ("fields", "expanded"),
    [
        ({"risk": "L1"}, False),
        ({"risk": "L3"}, True),
        ({"network": ["a.example.com"]}, False),
        ({"network": ["a.example.com", "b.example.com", "*.example.com"]}, True),
        ({"limits": {"timeoutSeconds": 61, "memoryMb": 256}}, True),
        ({"limits": {"timeoutSeconds": 59, "memoryMb": 256}}, False),
        ({"actions": [{"name": "a", "sideEffect": False}]}, False),
        ({"actions": [{"name": "a", "sideEffect": True}]}, True),
        ({"actions": [*OLD["actions"], {"name": "c", "sideEffect": False}]}, False),
        ({"actions": [*OLD["actions"], {"name": "c", "sideEffect": True}]}, True),
        ({"secrets": ["key", "more"], "runtime": ["Pillow"]}, False),
    ],
    ids=lambda value: json.dumps(value)[:60],
)
def test_expansion(fields: dict[str, Any], expanded: bool) -> None:
    assert rules.is_expanded(rules.permission_changes(OLD, OLD | fields)) == expanded
