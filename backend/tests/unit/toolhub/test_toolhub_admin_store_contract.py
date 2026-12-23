"""工具中心后台仓储的内存实现过一遍行为契约（tests/helpers/toolhub_admin_contract.py，函数工具的
草稿和版本在 tests/helpers/toolhub_function_contract.py，从仓库装的工具在
tests/helpers/toolhub_package_contract.py）。

SQL 实现在 tests/integration/ 的 test_toolhub_bindings_pg.py、test_toolhub_functions_pg.py、
test_toolhub_package_store_pg.py 里过同一套契约。
"""

from __future__ import annotations

import pytest

from app.toolhub.function_tables import ToolFunctionDraftTable, ToolFunctionVersionTable
from app.toolhub.store_tables import StorePackageTable, StorePackageVersionTable
from app.toolhub.tables import (
    EgressRuleTable,
    HttpCredentialTable,
    InstalledToolTable,
    ToolBindingOperationTable,
    ToolBindingTable,
    ToolOperationTable,
)
from tests.helpers.toolhub_admin_contract import CONTRACT, ContractCase
from tests.helpers.toolhub_admin_memory import MemoryAdminStores, ToolhubMemory
from tests.helpers.toolhub_function_contract import CONTRACT as FUNCTION_CONTRACT
from tests.helpers.toolhub_package_contract import CONTRACT as PACKAGE_CONTRACT

pytestmark = pytest.mark.unit


class MemoryHarness:
    def __init__(self) -> None:
        self.memory = ToolhubMemory()
        self.stores = MemoryAdminStores(self.memory)

    async def seed(self, *rows: object) -> None:
        memory = self.memory
        for row in rows:
            if isinstance(row, InstalledToolTable):
                memory.tools[row.id] = row
            elif isinstance(row, ToolOperationTable):
                memory.operations.append(row)
            elif isinstance(row, ToolBindingTable):
                memory.bindings[row.id] = row
            elif isinstance(row, ToolBindingOperationTable):
                memory.links[(row.binding_id, row.operation)] = row
            elif isinstance(row, HttpCredentialTable):
                memory.credentials[row.id] = row
            elif isinstance(row, EgressRuleTable):
                memory.rules[row.id] = row
            elif isinstance(row, ToolFunctionDraftTable):
                memory.drafts[row.tool_id] = row
            elif isinstance(row, ToolFunctionVersionTable):
                memory.versions[row.id] = row
            elif isinstance(row, StorePackageTable | StorePackageVersionTable):
                memory.add_catalog(row)
            else:
                raise TypeError(type(row).__name__)


@pytest.mark.parametrize("case", CONTRACT, ids=lambda case: case.__name__)
async def test_memory_stores(case: ContractCase) -> None:
    await case(MemoryHarness())


@pytest.mark.parametrize("case", FUNCTION_CONTRACT, ids=lambda case: case.__name__)
async def test_memory_function_store(case: ContractCase) -> None:
    await case(MemoryHarness())


@pytest.mark.parametrize("case", PACKAGE_CONTRACT, ids=lambda case: case.__name__)
async def test_memory_package_store(case: ContractCase) -> None:
    await case(MemoryHarness())
