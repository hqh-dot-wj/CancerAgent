"""从仓库装的工具的仓储（app/toolhub/repo/packages.py 的 PackageStore）的行为契约：内存实现
（单测）和 SQL 实现（集成测试）都要过。用法同 tests/helpers/toolhub_admin_contract.py。
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest

from app.core.errors import AppError
from app.core.utils import utcnow
from app.toolhub.enums import PackageVersionStatus, ReviewStatus
from tests.helpers.agentpkg import SamplePackage, catalog_rows, function_package, operation
from tests.helpers.toolhub_admin_contract import ContractCase, ContractHarness
from tests.helpers.toolhub_admin_seed import make_binding
from tests.helpers.toolhub_package_support import (
    InstalledPackage,
    installed_package,
    package_version,
)


def _package(version: str = "1.0.0", *, name: str | None = None) -> SamplePackage:
    """SQL 实现跑在同一个库里，包 ID 带上随机后缀。"""
    return function_package(version, package_id=f"com.example/{name or uuid.uuid4().hex[:12]}")


def _name() -> str:
    return f"文本工具 {uuid.uuid4().hex[:8]}"


async def _add(h: ContractHarness, installed: InstalledPackage) -> None:
    await h.stores.packages.add_tool(installed.tool, installed.version, installed.operations)


async def _conflict(h: ContractHarness, installed: InstalledPackage) -> str:
    with pytest.raises(AppError) as caught:
        await _add(h, installed)
    return caught.value.code


async def a_package_is_installed_once(h: ContractHarness) -> None:
    store = h.stores.packages
    package = _package()
    assert await store.get_installed(package.id) is None

    first = installed_package(package, name=_name())
    await _add(h, first)
    second = installed_package(package, name=_name())
    assert await _conflict(h, second) == "PACKAGE_ALREADY_INSTALLED"

    found = await store.get_installed(package.id)
    assert found is not None
    assert found.id == first.tool.id
    assert await store.lock_tool(second.tool.id) is None
    assert await store.list_versions(second.tool.id) == []
    # 冲突只撤掉这一步，同一个事务里接着写别的
    await _add(h, installed_package(_package(), name=_name()))


async def tool_names_are_unique(h: ContractHarness) -> None:
    store = h.stores.packages
    name = _name()
    assert not await store.is_name_taken(name)
    await _add(h, installed_package(_package(), name=name))
    assert await store.is_name_taken(name)

    other = installed_package(_package(), name=name)
    assert await _conflict(h, other) == "TOOL_NAME_DUPLICATE"
    assert await store.get_installed(str(other.tool.package_id)) is None


async def versions_are_listed_last_installed_first(h: ContractHarness) -> None:
    store, now, name = h.stores.packages, utcnow(), uuid.uuid4().hex[:12]
    current = installed_package(_package("1.1.0", name=name), name=_name(), installed_at=now)
    tool = current.tool
    older = package_version(
        tool, _package("1.2.0", name=name), installed_at=now - timedelta(days=1)
    )
    revoked = package_version(
        tool,
        _package("1.0.0", name=name),
        status=PackageVersionStatus.REVOKED,
        installed_at=now - timedelta(days=2),
    )
    await _add(h, current)
    for row in (revoked, older):
        await store.add_version(row)

    listed = await store.list_versions(tool.id)
    assert [row.version for row in listed] == ["1.1.0", "1.2.0", "1.0.0"]
    found = await store.get_version(tool.id, "1.0.0")
    assert found is not None
    assert found.status == "revoked"
    assert await store.get_version(tool.id, "9.9.9") is None

    await store.delete_versions([older, revoked])
    assert [row.version for row in await store.list_versions(tool.id)] == ["1.1.0"]


async def archives_in_use_are_left_out(h: ContractHarness) -> None:
    installed = installed_package(_package(), name=_name())
    await _add(h, installed)
    used, loose = installed.version.object_key, f"packages/{uuid.uuid4().hex}/1.0.0.agentpkg"
    store = h.stores.packages
    assert await store.list_unused_archives([used, loose, loose]) == [loose]
    await store.delete_versions([installed.version])
    assert await store.list_unused_archives([used]) == [used]


async def the_catalog_is_read_in_every_state(h: ContractHarness) -> None:
    name = uuid.uuid4().hex[:12]
    old, new = _package("1.0.0", name=name), _package("1.1.0", name=name)
    revoked = old.version_row(
        status="revoked", revoked_reason="malicious", revoked_note="", revoked_at=utcnow()
    )
    await h.seed(*catalog_rows(revoked, new))
    store = h.stores.packages

    listed = await store.get_store_package(new.id)
    assert listed is not None
    assert listed.latest_version == "1.1.0"
    versions = await store.list_store_versions(new.id)
    assert sorted((row.version, row.status) for row in versions) == [
        ("1.0.0", "revoked"),
        ("1.1.0", "published"),
    ]
    for find in (store.get_store_version, store.lock_store_version):
        row = await find(old.id, "1.0.0")
        assert row is not None
        assert row.status == "revoked"
        assert await find(old.id, "2.0.0") is None
    assert await store.get_store_package("com.example/missing") is None
    assert await store.list_store_versions("com.example/missing") == []


async def operations_include_removed_ones(h: ContractHarness) -> None:
    package = function_package(
        package_id=f"com.example/{uuid.uuid4().hex[:12]}",
        operations=[operation("count_words"), operation("split")],
    )
    installed = installed_package(package, name=_name())
    await _add(h, installed)
    installed.operations[0].review_status = ReviewStatus.REMOVED.value
    await h.stores.flush()
    store = h.stores.packages
    rows = await store.lock_operations(installed.tool.id)
    assert {(row.name, row.review_status) for row in rows} == {
        ("count_words", "removed"),
        ("split", "approved"),
    }


async def bindings_of_other_tools_are_left_out(h: ContractHarness) -> None:
    first = installed_package(_package(), name=_name())
    second = installed_package(_package(), name=_name())
    await _add(h, first)
    await _add(h, second)
    agent_id = uuid.uuid4()
    mine = [make_binding(first.tool, agent_id, alias) for alias in ("a", "b")]
    await h.seed(*mine, make_binding(second.tool, agent_id, "c"))
    locked = await h.stores.packages.lock_tool_bindings(first.tool.id)
    assert [row.id for row in locked] == sorted(row.id for row in mine)


CONTRACT: list[ContractCase] = [
    a_package_is_installed_once,
    tool_names_are_unique,
    versions_are_listed_last_installed_first,
    archives_in_use_are_left_out,
    the_catalog_is_read_in_every_state,
    operations_include_removed_ones,
    bindings_of_other_tools_are_left_out,
]
