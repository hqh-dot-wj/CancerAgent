"""工具中心后台仓储的内存实现（app/toolhub/repo/ 的 OperationStore、BindingStore、CredentialStore、
EgressStore、FunctionStore，以及工作单元 AdminStores）。从仓库装的工具和版本、仓库目录在
toolhub_package_memory.py。

单测用 app.dependency_overrides[admin_stores] 换成 MemoryAdminStores。行为和 SQL 实现一致的部分由
tests/helpers/toolhub_admin_contract.py 钉住（两套都跑）：排序、只认本智能体的行、唯一约束转成的
409、删绑定时级联删它的操作；函数工具的草稿、版本另由 toolhub_function_contract.py 钉住。

和真实库不同的地方：没有事务，请求失败时已经改过的行不会回滚，只有服务层自己调 rollback 时回到
请求开始或者上一次提交时的样子；函数名的唯一约束在这里直接断言（服务层先查后写，撞上就是服务层的
bug）。outbox 事件记在 ToolhubMemory.events 里。
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence
from copy import copy
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import inspect

from app.toolhub.errors import (
    binding_alias_duplicate,
    egress_rule_duplicate,
    http_credential_name_duplicate,
    tool_name_duplicate,
)
from app.toolhub.function_tables import ToolFunctionDraftTable, ToolFunctionVersionTable
from app.toolhub.package_tables import ToolPackageVersionTable
from app.toolhub.store_tables import (
    StorePackageTable,
    StorePackageVersionTable,
    StoreSyncStateTable,
)
from app.toolhub.tables import (
    EgressRuleTable,
    HttpCredentialTable,
    InstalledToolTable,
    ToolBindingOperationTable,
    ToolBindingTable,
    ToolOperationTable,
)
from tests.helpers.toolhub_package_memory import MemoryPackageStore

# rollback 要恢复的几张“表”
_TABLES = (
    "tools",
    "operations",
    "bindings",
    "links",
    "drafts",
    "versions",
    "package_versions",
    "events",
)


@dataclass(frozen=True)
class MemorySnapshot:
    tables: dict[str, Any]
    rows: list[tuple[Any, dict[str, Any]]]  # 行和它当时各列的值


@dataclass
class ToolhubMemory:
    """一个测试里全部请求共用的数据。"""

    tools: dict[str, InstalledToolTable] = field(default_factory=dict)
    operations: list[ToolOperationTable] = field(default_factory=list)
    bindings: dict[str, ToolBindingTable] = field(default_factory=dict)
    links: dict[tuple[str, str], ToolBindingOperationTable] = field(default_factory=dict)
    credentials: dict[str, HttpCredentialTable] = field(default_factory=dict)
    rules: dict[str, EgressRuleTable] = field(default_factory=dict)
    drafts: dict[str, ToolFunctionDraftTable] = field(default_factory=dict)
    versions: dict[str, ToolFunctionVersionTable] = field(default_factory=dict)
    package_versions: dict[str, ToolPackageVersionTable] = field(default_factory=dict)
    store_packages: dict[str, StorePackageTable] = field(default_factory=dict)
    store_versions: dict[tuple[str, str], StorePackageVersionTable] = field(default_factory=dict)
    sync_state: StoreSyncStateTable | None = None
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    commits: int = 0
    agent_locks: list[uuid.UUID] = field(default_factory=list)
    package_locks: list[str] = field(default_factory=list)

    def add_tool(self, tool: InstalledToolTable, *operations: ToolOperationTable) -> None:
        self.tools[tool.id] = tool
        self.operations.extend(operations)

    def add_function(
        self,
        tool: InstalledToolTable,
        draft: ToolFunctionDraftTable,
        *rows: ToolFunctionVersionTable | ToolOperationTable,
    ) -> None:
        """函数工具、它的草稿，以及版本和操作行。"""
        self.tools[tool.id] = tool
        self.drafts[tool.id] = draft
        for row in rows:
            if isinstance(row, ToolFunctionVersionTable):
                self.versions[row.id] = row
            else:
                self.operations.append(row)

    def add_binding(self, binding: ToolBindingTable, *links: ToolBindingOperationTable) -> None:
        self.bindings[binding.id] = binding
        for link in links:
            self.links[(link.binding_id, link.operation)] = link

    def add_catalog(self, *rows: StorePackageTable | StorePackageVersionTable) -> None:
        """仓库目录里的行，用 agentpkg.catalog_rows 造；已有的换成新的。"""
        for row in rows:
            if isinstance(row, StorePackageTable):
                self.store_packages[row.id] = row
            else:
                self.store_versions[(row.package_id, row.version)] = row

    def topics(self) -> list[str]:
        return [topic for topic, _ in self.events]

    def binding_links(self, binding_id: str) -> dict[str, str]:
        """操作名 → 函数名。"""
        return {
            link.operation: link.function_name
            for (owner, _), link in self.links.items()
            if owner == binding_id
        }

    def snapshot(self) -> MemorySnapshot:
        tables = {name: copy(getattr(self, name)) for name in _TABLES}
        rows = [
            (row, {item.key: getattr(row, item.key) for item in inspect(type(row)).column_attrs})
            for name, table in tables.items()
            if name != "events"
            for row in (table.values() if isinstance(table, dict) else table)
        ]
        return MemorySnapshot(tables, rows)

    def restore(self, snapshot: MemorySnapshot) -> None:
        for name, table in snapshot.tables.items():
            setattr(self, name, copy(table))
        for row, columns in snapshot.rows:
            for key, value in columns.items():
                setattr(row, key, value)


class MemoryOperationStore:
    def __init__(self, memory: ToolhubMemory) -> None:
        self._m = memory

    async def get_tool(self, tool_id: str) -> InstalledToolTable | None:
        return self._m.tools.get(tool_id)

    async def get_tools(self, tool_ids: Collection[str]) -> dict[str, InstalledToolTable]:
        return {key: self._m.tools[key] for key in tool_ids if key in self._m.tools}

    async def list_operations(self, tool_ids: Collection[str]) -> list[ToolOperationTable]:
        wanted = set(tool_ids)
        rows = [row for row in self._m.operations if row.tool_id in wanted]
        return sorted(rows, key=lambda row: (row.tool_id, row.position, row.name))

    async def lock_operation(self, tool_id: str, name: str) -> ToolOperationTable | None:
        return next(
            (row for row in self._m.operations if row.tool_id == tool_id and row.name == name),
            None,
        )


class MemoryBindingStore:
    def __init__(self, memory: ToolhubMemory) -> None:
        self._m = memory

    def _of(self, agent_id: uuid.UUID) -> list[ToolBindingTable]:
        return [row for row in self._m.bindings.values() if row.agent_id == agent_id]

    async def hold_tool(self, tool_id: str) -> InstalledToolTable | None:
        return self._m.tools.get(tool_id)

    async def hold_tool_of(self, agent_id: uuid.UUID, binding_id: str) -> InstalledToolTable | None:
        row = await self.lock_binding(agent_id, binding_id)
        return self._m.tools.get(row.tool_id) if row is not None else None

    async def lock_agent_bindings(self, agent_id: uuid.UUID) -> None:
        self._m.agent_locks.append(agent_id)

    async def list_bindings(self, agent_id: uuid.UUID) -> list[ToolBindingTable]:
        return sorted(self._of(agent_id), key=lambda row: (row.created_at, row.id))

    async def lock_binding(self, agent_id: uuid.UUID, binding_id: str) -> ToolBindingTable | None:
        row = self._m.bindings.get(binding_id)
        return row if row is not None and row.agent_id == agent_id else None

    async def count_bindings(self, agent_id: uuid.UUID) -> int:
        return len(self._of(agent_id))

    async def list_aliases(self, agent_id: uuid.UUID) -> set[str]:
        return {row.alias for row in self._of(agent_id)}

    async def list_function_names(self, agent_id: uuid.UUID) -> set[str]:
        return {link.function_name for link in self._m.links.values() if link.agent_id == agent_id}

    async def list_binding_operations(
        self, binding_ids: Collection[str]
    ) -> list[ToolBindingOperationTable]:
        wanted = set(binding_ids)
        rows = [link for link in self._m.links.values() if link.binding_id in wanted]
        return sorted(rows, key=lambda link: (link.binding_id, link.operation))

    async def list_binding_ids_with_operation(self, tool_id: str, operation: str) -> list[str]:
        return sorted(
            row.id
            for row in self._m.bindings.values()
            if row.tool_id == tool_id and (row.id, operation) in self._m.links
        )

    async def add_binding(
        self, row: ToolBindingTable, operations: Sequence[ToolBindingOperationTable]
    ) -> None:
        if row.alias in {other.alias for other in self._of(row.agent_id)}:
            raise binding_alias_duplicate()
        self._m.bindings[row.id] = row
        await self.add_operations(operations)

    async def add_operations(self, rows: Sequence[ToolBindingOperationTable]) -> None:
        for link in rows:
            taken = await self.list_function_names(link.agent_id)
            assert link.function_name not in taken, f"函数名重复：{link.function_name}"
            assert (link.binding_id, link.operation) not in self._m.links
            self._m.links[(link.binding_id, link.operation)] = link

    async def remove_operations(self, binding_id: str, operations: Collection[str]) -> None:
        for operation in operations:
            self._m.links.pop((binding_id, operation), None)

    async def delete_binding(self, row: ToolBindingTable) -> None:
        self._m.bindings.pop(row.id, None)
        for key in [key for key in self._m.links if key[0] == row.id]:
            del self._m.links[key]


class MemoryCredentialStore:
    def __init__(self, memory: ToolhubMemory) -> None:
        self._m = memory

    async def list_credentials(self, agent_id: uuid.UUID) -> list[HttpCredentialTable]:
        rows = [row for row in self._m.credentials.values() if row.agent_id == agent_id]
        return sorted(rows, key=lambda row: (row.name, row.id))

    async def lock_credential(
        self, agent_id: uuid.UUID, credential_id: str
    ) -> HttpCredentialTable | None:
        row = self._m.credentials.get(credential_id)
        return row if row is not None and row.agent_id == agent_id else None

    def _check_name(self, row: HttpCredentialTable) -> None:
        for other in self._m.credentials.values():
            if other.id != row.id and other.agent_id == row.agent_id and other.name == row.name:
                raise http_credential_name_duplicate()

    async def add_credential(self, row: HttpCredentialTable) -> None:
        self._check_name(row)
        self._m.credentials[row.id] = row

    async def save_credential(self, row: HttpCredentialTable) -> None:
        self._check_name(row)

    async def delete_credential(self, row: HttpCredentialTable) -> None:
        self._m.credentials.pop(row.id, None)


def _target(row: EgressRuleTable) -> tuple[str, str, int, str]:
    return (row.scheme, row.host, row.port, row.path_prefix)


class MemoryEgressStore:
    def __init__(self, memory: ToolhubMemory) -> None:
        self._m = memory

    async def lock_rules(self) -> None:
        return None

    async def list_rules(self) -> list[EgressRuleTable]:
        rows = self._m.rules.values()
        return sorted(rows, key=lambda row: (row.host, row.scheme, row.port, row.path_prefix))

    async def count_rules(self) -> int:
        return len(self._m.rules)

    async def lock_rule(self, rule_id: str) -> EgressRuleTable | None:
        return self._m.rules.get(rule_id)

    def _check_target(self, row: EgressRuleTable) -> None:
        for other in self._m.rules.values():
            if other.id != row.id and _target(other) == _target(row):
                raise egress_rule_duplicate()

    async def add_rule(self, row: EgressRuleTable) -> None:
        self._check_target(row)
        self._m.rules[row.id] = row

    async def save_rule(self, row: EgressRuleTable) -> None:
        self._check_target(row)

    async def delete_rule(self, row: EgressRuleTable) -> None:
        self._m.rules.pop(row.id, None)


class MemoryFunctionStore:
    """草稿、版本存在 ToolhubMemory.drafts、versions 里；版本号的唯一约束在这里直接断言。"""

    def __init__(self, memory: ToolhubMemory) -> None:
        self._m = memory

    def _versions(self, tool_id: str) -> list[ToolFunctionVersionTable]:
        return [row for row in self._m.versions.values() if row.tool_id == tool_id]

    async def lock_tool(self, tool_id: str) -> InstalledToolTable | None:
        return self._m.tools.get(tool_id)

    async def is_name_taken(self, name: str) -> bool:
        return any(tool.name == name for tool in self._m.tools.values())

    async def add_tool(self, tool: InstalledToolTable, draft: ToolFunctionDraftTable) -> None:
        if await self.is_name_taken(tool.name):
            raise tool_name_duplicate()
        self._m.tools[tool.id] = tool
        self._m.drafts[draft.tool_id] = draft

    async def get_draft(self, tool_id: str) -> ToolFunctionDraftTable | None:
        return self._m.drafts.get(tool_id)

    async def lock_draft(self, tool_id: str) -> ToolFunctionDraftTable | None:
        return self._m.drafts.get(tool_id)

    async def get_version(self, tool_id: str, version_id: str) -> ToolFunctionVersionTable | None:
        row = self._m.versions.get(version_id)
        return row if row is not None and row.tool_id == tool_id else None

    async def get_versions(
        self, version_ids: Collection[str]
    ) -> dict[str, ToolFunctionVersionTable]:
        return {key: self._m.versions[key] for key in version_ids if key in self._m.versions}

    async def list_versions(
        self, tool_id: str, *, before_number: int | None, limit: int
    ) -> list[ToolFunctionVersionTable]:
        rows = [
            row
            for row in self._versions(tool_id)
            if before_number is None or row.number < before_number
        ]
        return sorted(rows, key=lambda row: row.number, reverse=True)[:limit]

    async def count_versions(self, tool_id: str) -> int:
        return len(self._versions(tool_id))

    async def last_version_number(self, tool_id: str) -> int:
        return max((row.number for row in self._versions(tool_id)), default=0)

    async def add_version(self, row: ToolFunctionVersionTable) -> None:
        numbers = {other.number for other in self._versions(row.tool_id)}
        assert row.number not in numbers, f"版本号重复：{row.number}"
        self._m.versions[row.id] = row

    async def add_operation(self, row: ToolOperationTable) -> None:
        taken = {(op.tool_id, op.name) for op in self._m.operations}
        assert (row.tool_id, row.name) not in taken, f"操作重复：{row.name}"
        self._m.operations.append(row)


class MemoryAdminStores:
    """一次请求的工作单元；flush 什么也不做。"""

    def __init__(self, memory: ToolhubMemory) -> None:
        self._m = memory
        self._saved = memory.snapshot()
        self.operations = MemoryOperationStore(memory)
        self.bindings = MemoryBindingStore(memory)
        self.credentials = MemoryCredentialStore(memory)
        self.egress = MemoryEgressStore(memory)
        self.functions = MemoryFunctionStore(memory)
        self.packages = MemoryPackageStore(memory)

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        self._m.commits += 1
        self._saved = self._m.snapshot()

    async def rollback(self) -> None:
        self._m.restore(self._saved)

    async def enqueue_event(self, topic: str, payload: dict[str, Any]) -> None:
        self._m.events.append((topic, payload))
