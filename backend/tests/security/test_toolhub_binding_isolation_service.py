"""ToolhubService 按智能体隔离绑定和 HTTP 凭据（docs/design/toolhub-v1.md 第 6、7、8 节）。

别的智能体的绑定、凭据：描述里没有，发布校验报 TOOL_BINDING_NOT_FOUND、CREDENTIAL_NOT_FOUND，
运行时报 REPUBLISH_REQUIRED，不会被调用或注入。仓储漏了按 agent_id 过滤（leaky）时，
执行侧拿到行以后自己再核对一遍，结果照旧。agent_id 不是 uuid 时一律查不到。
"""

from __future__ import annotations

import httpx
import pytest

from app.core.config import Settings
from app.iam.permissions import Level
from app.toolhub.service import HttpCall
from tests.helpers.toolhub_execution_fakes import (
    AGENT_A,
    AGENT_B,
    PUBLIC_IP,
    PUBLISHER,
    Harness,
    build_harness,
    resolving,
)

pytestmark = pytest.mark.security


def _scene(harness: Harness) -> str:
    """AGENT_A 有一个绑定；返回它的 id。"""
    tool = harness.world.add_tool()
    harness.world.add_operation(tool, "op", side_effect=True)
    binding = harness.world.add_binding(tool, agent_id=AGENT_A, operations=["op"])
    harness.grants.levels[tool.id] = Level.USE
    return binding.id


@pytest.mark.parametrize("leaky", [False, True])
async def test_other_agent_cannot_use_binding(test_settings: Settings, leaky: bool) -> None:
    harness = build_harness(test_settings, leaky=leaky)
    binding_id = _scene(harness)

    described = await harness.service.describe_bindings(str(AGENT_B), [binding_id])
    issues = await harness.service.check_bindings(str(AGENT_B), [(binding_id, "op")], PUBLISHER)
    result = await harness.service.call_operation(
        binding_id, "op", {}, harness.ctx(agent_id=AGENT_B)
    )

    assert described == {}
    assert [issue.code for issue in issues] == ["TOOL_BINDING_NOT_FOUND"]
    assert result.error_code == "REPUBLISH_REQUIRED"
    assert harness.caller.calls == []
    assert harness.audit.detached_rows == []


@pytest.mark.parametrize("agent_id", ["", "not-a-uuid", "../" + str(AGENT_A), "%" + str(AGENT_A)])
async def test_malformed_agent_ids_find_nothing(test_settings: Settings, agent_id: str) -> None:
    harness = build_harness(test_settings, leaky=True)
    binding_id = _scene(harness)

    described = await harness.service.describe_bindings(agent_id, [binding_id])
    issues = await harness.service.check_bindings(agent_id, [(binding_id, None)], PUBLISHER)
    result = await harness.service.call_operation(
        binding_id, "op", {}, harness.ctx(agent_id=agent_id)
    )

    assert described == {}
    assert [issue.code for issue in issues] == ["TOOL_BINDING_NOT_FOUND"]
    assert result.error_code == "REPUBLISH_REQUIRED"
    assert harness.caller.calls == []


async def test_owner_still_works_with_canonical_forms(test_settings: Settings) -> None:
    harness = build_harness(test_settings)
    binding_id = _scene(harness)

    for agent_id in (str(AGENT_A), str(AGENT_A).upper(), AGENT_A.hex):
        result = await harness.service.call_operation(
            binding_id, "op", {}, harness.ctx(agent_id=agent_id, confirmed=True)
        )
        assert result.status == "succeeded"


@pytest.mark.parametrize("leaky", [False, True])
async def test_other_agents_http_credential(test_settings: Settings, leaky: bool) -> None:
    requests: list[httpx.Request] = []
    harness = build_harness(
        test_settings,
        transport=httpx.MockTransport(lambda r: requests.append(r) or httpx.Response(200)),
        target_check=resolving({"api.example.com": [PUBLIC_IP]}),
        leaky=leaky,
    )
    harness.world.add_rule("api.example.com")
    theirs = harness.world.add_credential(agent_id=AGENT_B)
    call = HttpCall(
        method="GET",
        url="https://api.example.com/x",
        query=(),
        headers=(),
        body=None,
        body_kind="none",
        credential_id=theirs.id,
        timeout_ms=10_000,
    )

    published = await harness.service.check_http_target(
        "https://api.example.com/", agent_id=str(AGENT_A), credential_id=theirs.id
    )
    result = await harness.service.http_request(call, harness.ctx(agent_id=AGENT_A))

    assert published == "CREDENTIAL_NOT_FOUND"
    assert result.error_code == "REPUBLISH_REQUIRED"
    assert requests == []


async def test_credential_without_agent_is_not_checked_against_anyone(
    test_settings: Settings,
) -> None:
    harness = build_harness(test_settings, leaky=True)
    harness.world.add_rule("api.example.com")
    credential = harness.world.add_credential(agent_id=AGENT_A)

    found = await harness.service.check_http_target(
        "https://api.example.com/", agent_id=None, credential_id=credential.id
    )

    assert found == "CREDENTIAL_NOT_FOUND"
