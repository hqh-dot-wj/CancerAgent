"""工具的 IAM 解析器（docs/design/toolhub-v1.md 第 9.1 节）：四个方法和注册。

- get_resource 只按 ID 查名称，停用、吊销的照样返回；查不到返回 None；
- 无所有者：owner_id 为空，count_owned 为 0，转移是空操作、不碰数据库；
- 同一类型只能注册一次，绑定会话后拿到的是 ToolResolver。

真实库上的查询和默认授权在 tests/integration/test_toolhub_pg.py。
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.iam.permissions import ResourceType
from app.iam.resources import ResourceRef, ResourceRegistry
from app.toolhub.resources import ToolResolver, register_toolhub_resources

pytestmark = pytest.mark.unit


class _Result:
    def __init__(self, value: str | None) -> None:
        self._value = value

    def scalar_one_or_none(self) -> str | None:
        return self._value


class _Session:
    """只记下执行过的语句；按 ID 从 names 里取名称。"""

    def __init__(self, names: dict[str, str]) -> None:
        self.names = names
        self.statements: list[Any] = []

    async def execute(self, stmt: Any) -> _Result:
        self.statements.append(stmt)
        tool_id = stmt.compile().params["id_1"]
        return _Result(self.names.get(tool_id))


def _resolver(names: dict[str, str] | None = None) -> tuple[ToolResolver, _Session]:
    session = _Session(names or {})
    return ToolResolver(cast(AsyncSession, session)), session


async def test_get_resource_returns_ownerless_ref() -> None:
    resolver, session = _resolver({"tool_0193": "工单系统"})
    assert await resolver.get_resource("tool_0193") == ResourceRef(
        ResourceType.TOOL, "tool_0193", owner_id=None, name="工单系统"
    )
    sql = str(session.statements[0])
    assert "installed_tool.name" in sql
    assert "installed_tool.status" not in sql


@pytest.mark.parametrize("tool_id", ["tool_missing", "", "mdl_0193"])
async def test_get_resource_missing_returns_none(tool_id: str) -> None:
    resolver, _ = _resolver({"tool_0193": "工单系统"})
    assert await resolver.get_resource(tool_id) is None


async def test_ownerless_methods_do_not_touch_database() -> None:
    resolver, session = _resolver({"tool_0193": "工单系统"})
    assert await resolver.count_owned("usr_1") == 0
    assert await resolver.transfer_all_owned("usr_1", "usr_2") == []
    await resolver.transfer_owner("tool_0193", "usr_2")
    assert session.statements == []


def test_register_binds_tool_resolver() -> None:
    registry = ResourceRegistry()
    register_toolhub_resources(registry)
    assert registry.types() == (ResourceType.TOOL,)
    bound = registry.bind(cast(AsyncSession, _Session({}))).resolver(ResourceType.TOOL)
    assert isinstance(bound, ToolResolver)
    with pytest.raises(ValueError, match="tool"):
        register_toolhub_resources(registry)
