"""从仓库装的包在绑定这一层的规则（docs/design/store-v1.md 7.6、10.2）：描述、检查、绑定的响应。

技能整体绑定：绑定里没有操作的行，没有脚本的技能也能绑，脚本不直接当函数交给模型。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest

from app.core.config import Settings
from app.iam.permissions import Level
from app.toolhub.admin.binding_rules import BindingView, binding_out
from app.toolhub.enums import CredentialMode, ToolhubIssueCode
from app.toolhub.schemas.bindings import ToolBindingOut
from app.toolhub.service import BindingIssue
from app.toolhub.tables import InstalledToolTable, ToolBindingTable
from tests.helpers.agentpkg import SamplePackage, config_schema, function_package, skill_package
from tests.helpers.toolhub_admin_seed import make_link
from tests.helpers.toolhub_execution_fakes import AGENT_A, PUBLISHER, Harness
from tests.helpers.toolhub_function_fakes import SECRET_VALUE
from tests.helpers.toolhub_package_fakes import PackageWorld, build_package_harness

pytestmark = pytest.mark.unit


def _bound(
    settings: Settings, package: SamplePackage, **values: Any
) -> tuple[Harness, PackageWorld, ToolBindingTable]:
    """装好、绑定好的包，发布人有使用权。"""
    world = PackageWorld()
    tool = world.install(package, **values)
    harness = build_package_harness(settings, world).harness
    harness.grants.levels[tool.id] = Level.USE
    return harness, world, world.bind(tool)


async def _issues(
    harness: Harness, *refs: tuple[str, str | None]
) -> Sequence[tuple[str | None, str]]:
    found: list[BindingIssue] = await harness.service.check_bindings(str(AGENT_A), refs, PUBLISHER)
    return [(issue.operation, issue.code) for issue in found]


# ---------------------------------------------------------------- 技能


@pytest.mark.parametrize("scripts", [None, ()], ids=["scripts", "no-scripts"])
async def test_a_skill_is_bound_as_a_whole(test_settings: Settings, scripts: Any) -> None:
    harness, _, binding = _bound(test_settings, skill_package(scripts=scripts))

    described = await harness.service.describe_bindings(str(AGENT_A), [binding.id])

    assert described == {binding.id: ()}
    assert await _issues(harness, (binding.id, None)) == []


async def test_scripts_are_not_offered_as_functions(test_settings: Settings) -> None:
    """绑定里就算有操作的行也一样。"""
    harness, world, binding = _bound(test_settings, skill_package())
    issues = await _issues(harness, (binding.id, "check_video"))
    world.links.append(make_link(binding, "check_video", "check_video"))

    described = await harness.service.describe_bindings(str(AGENT_A), [binding.id])

    assert issues == [("check_video", "TOOL_OPERATION_NOT_FOUND")]
    assert described == {binding.id: ()}


async def test_a_function_package_still_needs_a_callable_operation(
    test_settings: Settings,
) -> None:
    harness, world, binding = _bound(test_settings, function_package())
    for row in world.operations:
        row.enabled = False

    assert await _issues(harness, (binding.id, None)) == [(None, "TOOL_OPERATION_NOT_FOUND")]


# ---------------------------------------------------------------- 必填配置和绑定的响应


@pytest.mark.parametrize("make", [function_package, skill_package])
async def test_missing_required_config_is_reported(test_settings: Settings, make: Any) -> None:
    harness, _, binding = _bound(test_settings, make(config=config_schema()))

    assert await _issues(harness, (binding.id, None)) == [(None, "PACKAGE_CONFIG_MISSING")]


def _out(
    world: PackageWorld, tool: InstalledToolTable, binding: ToolBindingTable
) -> ToolBindingOut:
    operations = {row.name: row for row in world.operations if row.tool_id == tool.id}
    return binding_out(BindingView(binding, tool, operations, world.links, config_schema()))


@pytest.mark.parametrize("make", [function_package, skill_package])
def test_values_on_the_binding_are_shown_as_config_not_as_a_credential(make: Any) -> None:
    world = PackageWorld()
    tool = world.install(make(config=config_schema()), mode=CredentialMode.PER_BINDING)
    binding = world.bind(tool, config={"limit": 7}, secrets={"api_key": SECRET_VALUE})

    out = _out(world, tool, binding)

    assert out.credential.model_dump() == {"configured": False, "hint": None}
    assert out.function_config is not None
    assert out.function_config.config == {"limit": 7}
    assert list(out.function_config.secret_hints) == ["api_key"]
    assert out.function_config.missing == []
    assert SECRET_VALUE not in out.model_dump_json()


def test_a_function_package_without_its_config_is_unavailable_on_the_canvas() -> None:
    world = PackageWorld()
    tool = world.install(function_package(config=config_schema()), mode=CredentialMode.PER_BINDING)

    out = _out(world, tool, world.bind(tool))

    assert out.function_config is not None
    assert out.function_config.missing == ["api_key"]
    (item,) = out.operations
    assert (item.available, item.unavailable_code) == (
        False,
        ToolhubIssueCode.PACKAGE_CONFIG_MISSING,
    )
