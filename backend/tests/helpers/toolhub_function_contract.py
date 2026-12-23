"""函数工具仓储（app/toolhub/repo/functions.py 的 FunctionStore）的行为契约：内存实现（单测）和
SQL 实现（集成测试）都要过。

用法同 tests/helpers/toolhub_admin_contract.py：每一项是一个 async 函数，参数是 ContractHarness，
stores 是被测的工作单元，seed 直接写入数据（不经仓储）。
"""

from __future__ import annotations

import uuid

import pytest

from app.core.errors import AppError
from app.toolhub.function_tables import ToolFunctionVersionTable
from tests.helpers.toolhub_admin_contract import ContractCase, ContractHarness
from tests.helpers.toolhub_function_support import (
    function_draft,
    function_operation,
    function_tool,
    function_version,
)


def _numbers(rows: list[ToolFunctionVersionTable]) -> list[int]:
    return [row.number for row in rows]


def _name(prefix: str) -> str:
    """SQL 实现跑在同一个库里，名字带上随机后缀。"""
    return f"{prefix} {uuid.uuid4().hex[:8]}"


async def tools_come_with_their_draft(h: ContractHarness) -> None:
    name = _name("大写")
    tool = function_tool(name=name)
    store = h.stores.functions
    assert not await store.is_name_taken(name)
    await store.add_tool(tool, function_draft(tool))
    assert await store.is_name_taken(name)
    locked = await store.lock_tool(tool.id)
    assert locked is not None
    assert locked.type == "function"
    draft = await store.lock_draft(tool.id)
    assert draft is not None
    assert (draft.operation, draft.version) == ("run", 1)
    assert await store.get_draft("tool_missing") is None
    assert await store.lock_tool("tool_missing") is None


async def tool_names_are_unique(h: ContractHarness) -> None:
    store = h.stores.functions
    name = _name("同名")
    first = function_tool(name=name)
    await store.add_tool(first, function_draft(first))
    second = function_tool(name=name)
    with pytest.raises(AppError) as caught:
        await store.add_tool(second, function_draft(second))
    assert (caught.value.status_code, caught.value.code) == (409, "TOOL_NAME_DUPLICATE")
    # 冲突只撤掉这一步，同一个事务里接着建别的
    third = function_tool(name=_name("别的名字"))
    await store.add_tool(third, function_draft(third))
    assert await store.get_draft(second.id) is None
    assert await store.get_draft(third.id) is not None


async def versions_are_listed_newest_first(h: ContractHarness) -> None:
    tool, other = function_tool(), function_tool()
    versions = [function_version(tool, number) for number in (1, 2, 3)]
    await h.seed(tool, other)
    await h.seed(*versions, function_version(other, 1))
    store = h.stores.functions
    assert _numbers(await store.list_versions(tool.id, before_number=None, limit=2)) == [3, 2]
    assert _numbers(await store.list_versions(tool.id, before_number=2, limit=5)) == [1]
    assert await store.count_versions(tool.id) == len(versions)
    assert await store.last_version_number(tool.id) == len(versions)
    assert await store.last_version_number(function_tool().id) == 0


async def versions_belong_to_their_tool(h: ContractHarness) -> None:
    tool, other = function_tool(), function_tool()
    mine, theirs = function_version(tool, 1), function_version(other, 1)
    await h.seed(tool, other)
    await h.seed(mine, theirs)
    store = h.stores.functions
    found = await store.get_version(tool.id, mine.id)
    assert found is not None
    assert found.source == mine.source
    assert await store.get_version(tool.id, theirs.id) is None
    batch = await store.get_versions([mine.id, theirs.id, "fnv_missing"])
    assert set(batch) == {mine.id, theirs.id}
    assert await store.get_versions([]) == {}


async def published_rows_are_written(h: ContractHarness) -> None:
    tool = function_tool()
    await h.seed(tool)
    await h.seed(function_draft(tool))
    version = function_version(tool, 1)
    store = h.stores.functions
    await store.add_version(version)
    await store.add_operation(function_operation(tool, version))
    assert await store.last_version_number(tool.id) == 1
    row = await h.stores.operations.lock_operation(tool.id, "run")
    assert row is not None
    assert (row.review_status, row.current_hash) == ("approved", row.approved_hash)


CONTRACT: tuple[ContractCase, ...] = (
    tools_come_with_their_draft,
    tool_names_are_unique,
    versions_are_listed_newest_first,
    versions_belong_to_their_tool,
    published_rows_are_written,
)
