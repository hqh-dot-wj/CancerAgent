"""工具中心后台仓储的行为契约：内存实现（单测）和 SQL 实现（集成测试）都要过。

每一项是一个 async 函数，参数是 ContractHarness：stores 是被测的工作单元，seed 直接写入数据
（不经仓储）。用法：

    @pytest.mark.parametrize("case", CONTRACT, ids=lambda case: case.__name__)
    async def test_contract(case, harness): await case(harness)
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Protocol

import pytest

from app.core.errors import AppError
from app.core.utils import new_prefixed_id, utcnow
from app.toolhub.admin.context import AdminStores
from app.toolhub.tables import EgressRuleTable, HttpCredentialTable
from tests.helpers.toolhub_admin_seed import (
    ADMIN_ID,
    make_binding,
    make_link,
    make_operation,
    make_tool,
)


class ContractHarness(Protocol):
    @property
    def stores(self) -> AdminStores: ...

    async def seed(self, *rows: object) -> None:
        """按给出的顺序写入（先写被外键引用的行）。"""
        ...


type ContractCase = Callable[[ContractHarness], Awaitable[None]]


def credential(agent_id: uuid.UUID, name: str) -> HttpCredentialTable:
    now = utcnow()
    return HttpCredentialTable(
        id=new_prefixed_id("hcred"),
        agent_id=agent_id,
        name=name,
        kind="bearer",
        header_name=None,
        secret_enc="v1:enc",
        secret_hint="Bearer tok...123",
        allowed_origin="https://api.example.com:443",
        created_by=ADMIN_ID,
        version=1,
        created_at=now,
        updated_at=now,
    )


def rule(host: str, port: int = 443, path_prefix: str = "/") -> EgressRuleTable:
    now = utcnow()
    return EgressRuleTable(
        id=new_prefixed_id("egr"),
        scheme="https",
        host=host,
        port=port,
        path_prefix=path_prefix,
        enabled=True,
        note=None,
        created_by=ADMIN_ID,
        version=1,
        created_at=now,
        updated_at=now,
    )


async def _conflict(code: str, call: Awaitable[None]) -> None:
    with pytest.raises(AppError) as exc_info:
        await call
    assert exc_info.value.code == code


# ---------------------------------------------------------------- 操作


async def operations_follow_the_server_order(h: ContractHarness) -> None:
    tool, other = make_tool(), make_tool()
    await h.seed(tool, other)
    await h.seed(
        make_operation(tool, "b", position=1),
        make_operation(tool, "a", position=0),
        make_operation(other, "z", position=0),
    )
    rows = await h.stores.operations.list_operations([tool.id])
    assert [row.name for row in rows] == ["a", "b"]
    locked = await h.stores.operations.lock_operation(tool.id, "b")
    assert locked is not None
    assert locked.position == 1
    assert await h.stores.operations.lock_operation(other.id, "b") is None
    found = await h.stores.operations.get_tools([tool.id, "tool_missing"])
    assert list(found) == [tool.id]
    assert await h.stores.operations.list_operations([]) == []


# ---------------------------------------------------------------- 绑定


async def bindings_belong_to_their_agent(h: ContractHarness) -> None:
    tool = make_tool()
    mine, theirs = uuid.uuid4(), uuid.uuid4()
    later = make_binding(tool, mine, "later")
    earlier = make_binding(
        tool, mine, "earlier", created_at=later.created_at - timedelta(minutes=1)
    )
    foreign = make_binding(tool, theirs, "foreign")
    await h.seed(tool)
    await h.seed(later, earlier, foreign)
    await h.seed(make_link(later, "search", "later__search"))
    bindings = h.stores.bindings
    assert [row.alias for row in await bindings.list_bindings(mine)] == ["earlier", "later"]
    assert await bindings.lock_binding(mine, foreign.id) is None
    locked = await bindings.lock_binding(theirs, foreign.id)
    assert locked is not None
    assert locked.alias == "foreign"
    assert await bindings.count_bindings(mine) == 2
    assert await bindings.list_aliases(mine) == {"earlier", "later"}
    assert await bindings.list_function_names(mine) == {"later__search"}
    assert await bindings.list_function_names(theirs) == set()


async def the_tool_is_found_through_its_binding(h: ContractHarness) -> None:
    tool, other = make_tool(), make_tool()
    mine, theirs = uuid.uuid4(), uuid.uuid4()
    binding, foreign = make_binding(tool, mine, "mine"), make_binding(other, theirs, "foreign")
    await h.seed(tool, other)
    await h.seed(binding, foreign)
    bindings = h.stores.bindings
    held = await bindings.hold_tool(other.id)
    assert held is not None
    assert held.id == other.id
    assert await bindings.hold_tool("tool_missing") is None
    held = await bindings.hold_tool_of(mine, binding.id)
    assert held is not None
    assert held.id == tool.id
    assert await bindings.hold_tool_of(mine, foreign.id) is None
    assert await bindings.hold_tool_of(mine, "bind_missing") is None


async def alias_conflicts_are_409(h: ContractHarness) -> None:
    tool = make_tool()
    agent_id = uuid.uuid4()
    await h.seed(tool)
    first = make_binding(tool, agent_id, "crm")
    await h.stores.bindings.add_binding(first, [make_link(first, "search", "crm__search")])
    second = make_binding(tool, agent_id, "crm")
    await _conflict(
        "BINDING_ALIAS_DUPLICATE",
        h.stores.bindings.add_binding(second, [make_link(second, "search", "crm2__search")]),
    )
    # 冲突之后照样能用：别的智能体可以用同一个别名
    other = make_binding(tool, uuid.uuid4(), "crm")
    await h.stores.bindings.add_binding(other, [make_link(other, "search", "crm__search")])
    assert await h.stores.bindings.count_bindings(agent_id) == 1


async def binding_operations_come_and_go(h: ContractHarness) -> None:
    tool = make_tool()
    agent_id = uuid.uuid4()
    binding = make_binding(tool, agent_id, "crm")
    await h.seed(tool)
    await h.stores.bindings.add_binding(binding, [make_link(binding, "b", "crm__b")])
    await h.stores.bindings.add_operations([make_link(binding, "a", "crm__a")])
    links = await h.stores.bindings.list_binding_operations([binding.id])
    assert [link.operation for link in links] == ["a", "b"]
    assert await h.stores.bindings.list_binding_ids_with_operation(tool.id, "a") == [binding.id]
    await h.stores.bindings.remove_operations(binding.id, ["b"])
    # 删掉的函数名可以再分出去
    await h.stores.bindings.add_operations([make_link(binding, "c", "crm__b")])
    names = await h.stores.bindings.list_function_names(agent_id)
    assert names == {"crm__a", "crm__b"}
    assert await h.stores.bindings.list_binding_ids_with_operation(tool.id, "b") == []


async def deleting_a_binding_removes_its_operations(h: ContractHarness) -> None:
    tool = make_tool()
    agent_id = uuid.uuid4()
    keep, drop = make_binding(tool, agent_id, "keep"), make_binding(tool, agent_id, "drop")
    await h.seed(tool)
    await h.stores.bindings.add_binding(keep, [make_link(keep, "search", "keep__search")])
    await h.stores.bindings.add_binding(drop, [make_link(drop, "search", "drop__search")])
    await h.stores.bindings.delete_binding(drop)
    assert await h.stores.bindings.lock_binding(agent_id, drop.id) is None
    remaining = await h.stores.bindings.list_binding_operations([keep.id, drop.id])
    assert [link.binding_id for link in remaining] == [keep.id]
    assert await h.stores.bindings.list_function_names(agent_id) == {"keep__search"}


# ---------------------------------------------------------------- HTTP 凭据


async def credential_names_are_unique_per_agent(h: ContractHarness) -> None:
    agent_id = uuid.uuid4()
    store = h.stores.credentials
    first, second = credential(agent_id, "b 凭据"), credential(agent_id, "a 凭据")
    await store.add_credential(first)
    await store.add_credential(second)
    await _conflict(
        "HTTP_CREDENTIAL_NAME_DUPLICATE", store.add_credential(credential(agent_id, "a 凭据"))
    )
    await store.add_credential(credential(uuid.uuid4(), "a 凭据"))
    assert [row.name for row in await store.list_credentials(agent_id)] == ["a 凭据", "b 凭据"]
    locked = await store.lock_credential(agent_id, first.id)
    assert locked is not None
    locked.name = "a 凭据"
    await _conflict("HTTP_CREDENTIAL_NAME_DUPLICATE", store.save_credential(locked))


async def credentials_belong_to_their_agent(h: ContractHarness) -> None:
    agent_id = uuid.uuid4()
    row = credential(agent_id, "凭据")
    await h.stores.credentials.add_credential(row)
    assert await h.stores.credentials.lock_credential(uuid.uuid4(), row.id) is None
    await h.stores.credentials.delete_credential(row)
    assert await h.stores.credentials.list_credentials(agent_id) == []


# ---------------------------------------------------------------- 白名单


async def egress_targets_are_unique(h: ContractHarness) -> None:
    store = h.stores.egress
    await store.add_rule(rule("b.example.com"))
    await store.add_rule(rule("a.example.com", port=8443))
    first = rule("a.example.com")
    await store.add_rule(first)
    await _conflict("EGRESS_RULE_DUPLICATE", store.add_rule(rule("a.example.com")))
    await store.add_rule(rule("a.example.com", path_prefix="/v1"))
    rows = await store.list_rules()
    assert [(row.host, row.port, row.path_prefix) for row in rows] == [
        ("a.example.com", 443, "/"),
        ("a.example.com", 443, "/v1"),
        ("a.example.com", 8443, "/"),
        ("b.example.com", 443, "/"),
    ]
    assert await store.count_rules() == len(rows)
    locked = await store.lock_rule(first.id)
    assert locked is not None
    locked.path_prefix = "/v1"
    await _conflict("EGRESS_RULE_DUPLICATE", store.save_rule(locked))


async def egress_rules_can_be_deleted(h: ContractHarness) -> None:
    row = rule("a.example.com")
    await h.stores.egress.add_rule(row)
    await h.stores.egress.delete_rule(row)
    assert await h.stores.egress.lock_rule(row.id) is None
    assert await h.stores.egress.count_rules() == 0


CONTRACT: tuple[ContractCase, ...] = (
    operations_follow_the_server_order,
    bindings_belong_to_their_agent,
    the_tool_is_found_through_its_binding,
    alias_conflicts_are_409,
    binding_operations_come_and_go,
    deleting_a_binding_removes_its_operations,
    credential_names_are_unique_per_agent,
    credentials_belong_to_their_agent,
    egress_targets_are_unique,
    egress_rules_can_be_deleted,
)
