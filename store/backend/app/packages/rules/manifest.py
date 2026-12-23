"""清单（docs/design/store-v1.md 3.2–3.4）：先查结构，再查语义，算出风险等级和权限摘要。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .domains import domain_problem
from .fields import (
    distribution_name,
    homepage_problem,
    id_problem,
    license_problem,
    platform_problem,
    requirement_problem,
)
from .issues import MANIFEST_PATH, Issue, IssueCode, IssueLog
from .limits import MANIFEST_MAX_BYTES, shown_size
from .model import PackageIdentity
from .paths import path_problem
from .permissions import permission_summary, permissions_digest
from .portable import check_config, check_input_schema, check_output_schema
from .strict_json import JsonRefused, load_strict
from .structure import IDENTITY_FIELDS, CheckedManifest, pointer
from .text import name_problem

type _Rules = Mapping[str, Callable[[str], str | None]]

_IDENTITY_RULES: _Rules = {
    "id": id_problem,
    "displayName": name_problem,
    "summary": name_problem,
}
_FIELD_RULES: _Rules = {
    **_IDENTITY_RULES,
    "license": license_problem,
    "platform": platform_problem,
    "homepage": homepage_problem,
}
_SCHEMAS = {"inputSchema": check_input_schema, "outputSchema": check_output_schema}


@dataclass(frozen=True, slots=True)
class PackageFacts:
    """合规的清单算出来的东西。manifest 是解析后的原样 JSON，没有补默认值。"""

    manifest: dict[str, Any]
    risk: str
    permissions: dict[str, Any]
    permissions_sha256: str


def inspect_manifest(raw: bytes) -> tuple[PackageFacts | None, tuple[Issue, ...]]:
    """只查清单自己，不查它引用的文件在不在。有问题时第一项为空。"""
    log = IssueLog()
    manifest = read_manifest(raw, log)
    facts = None if manifest is None or log else manifest_facts(manifest)
    return facts, log.items()


def read_manifest(
    raw: bytes, log: IssueLog, *, identity_only: bool = False
) -> CheckedManifest | None:
    """解析并检查清单，问题记进 log。identity_only 时只查标识包的几个字段。

    解析不了时为空。解析得了但不合规时也返回：查文件布局要用里面能读出来的部分。
    """
    if len(raw) > MANIFEST_MAX_BYTES:
        message = f"最多 {shown_size(MANIFEST_MAX_BYTES)}"
        log.add(IssueCode.PACKAGE_TOO_LARGE, MANIFEST_PATH, message)
        return None
    try:
        value = load_strict(raw)
    except JsonRefused as exc:
        log.add_manifest("", str(exc))
        return None
    manifest = CheckedManifest(value, log, identity_only=identity_only)
    _check_fields(manifest, log, _IDENTITY_RULES if identity_only else _FIELD_RULES)
    if not identity_only:
        _check_requires(manifest, log)
        _check_network(manifest, log)
        _check_schemas(manifest, log)
        _check_actions(manifest, log)
    return manifest


def manifest_facts(manifest: CheckedManifest) -> PackageFacts:
    """清单没有问题时才能调。"""
    summary = permission_summary(manifest.value)
    return PackageFacts(manifest.value, summary["risk"], summary, permissions_digest(summary))


def manifest_identity(manifest: CheckedManifest) -> PackageIdentity:
    """标识包的几个字段都没有问题时才能调。"""
    return PackageIdentity(*(manifest.value[name] for name in IDENTITY_FIELDS))


# ---------------------------------------------------------------- 语义规则


def _report(log: IssueLog, problem: str | None, *tokens: str | int) -> None:
    if problem is not None:
        log.add_manifest(pointer(*tokens), problem)


def _check_fields(manifest: CheckedManifest, log: IssueLog, rules: _Rules) -> None:
    for name, problem_of in rules.items():
        value = manifest.at(name)
        if value is not None:
            _report(log, problem_of(value), name)


def _check_requires(manifest: CheckedManifest, log: IssueLog) -> None:
    seen: set[str] = set()
    for index, value in manifest.each("runtime", "requires"):
        problem = requirement_problem(value)
        if problem is None:
            name = distribution_name(value)
            problem = f"{name} 写了不止一次" if name in seen else None
            seen.add(name)
        _report(log, problem, "runtime", "requires", index)


def _check_network(manifest: CheckedManifest, log: IssueLog) -> None:
    for index, value in manifest.each("permissions", "network"):
        _report(log, domain_problem(value), "permissions", "network", index)


def _check_schemas(manifest: CheckedManifest, log: IssueLog) -> None:
    for index, _ in manifest.each("operations"):
        for key, check in _SCHEMAS.items():
            schema = manifest.at("operations", index, key)
            if schema is not None:
                check(schema, pointer("operations", index, key), log.add_manifest)
    config = manifest.at("config")
    if config is not None:
        check_config(config, pointer("config"), log.add_manifest)


def _check_actions(manifest: CheckedManifest, log: IssueLog) -> None:
    """操作名、脚本名包内唯一；脚本路径合规；技能名等于 id 里的名称。"""
    _check_names(manifest, log, "operations")
    _check_names(manifest, log, "skill", "scripts")
    for index, _ in manifest.each("skill", "scripts"):
        path = manifest.at("skill", "scripts", index, "path")
        if path is not None:
            _report(log, path_problem(path), "skill", "scripts", index, "path")
    package_id, name = manifest.at("id"), manifest.at("skill", "name")
    if None not in (package_id, name) and package_id.partition("/")[2] != name:
        _report(log, "要和 id 里的名称相同", "skill", "name")


def _check_names(manifest: CheckedManifest, log: IssueLog, *tokens: str) -> None:
    seen: set[str] = set()
    for index, _ in manifest.each(*tokens):
        name = manifest.at(*tokens, index, "name")
        if name is not None:
            _report(log, "和前面的重名" if name in seen else None, *tokens, index, "name")
            seen.add(name)
