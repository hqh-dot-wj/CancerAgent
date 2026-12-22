"""系统提示词引用不可信的值（docs/design/agent-v1.md 第 2.5、13.2 节）：发布、调试编译一律拒绝。

start.query、start 的输入、会话变量都可能来自用户，放进系统提示词就是提示注入的入口。
发布和调试共用 compile_snapshot：这里报 400 GRAPH_INVALID、问题码 REF_UNTRUSTED，不会编出快照。
不连数据库：资源检查用替身，引用和可信的判断是真实的校验（A1 的 validation/refs.py）。
"""

from __future__ import annotations

import pytest

from app.agent.enums import AgentKind
from app.agent.versions import compile_snapshot
from app.core.config import Settings
from app.core.errors import AppError
from tests.helpers.agent_app import StaticChecker, graph_with_model

pytestmark = pytest.mark.security

CASES = (
    (AgentKind.CHAT, "你是客服。用户原话：{{#start.query#}}"),
    (AgentKind.TASK, "按下面的要求做：{{#start.input#}}"),
    (AgentKind.CHAT, "{{#sys.user_id#}} 上次留下的备注：{{#conv.memo#}}"),
)


@pytest.mark.parametrize(("kind", "prompt"), CASES)
async def test_untrusted_reference_in_system_prompt_blocks_publish(
    kind: AgentKind, prompt: str, test_settings: Settings
) -> None:
    checker = StaticChecker()
    with pytest.raises(AppError) as caught:
        await compile_snapshot(
            graph_with_model(kind, system_prompt=prompt),
            kind=kind,
            settings=test_settings,
            checker=checker,
            published_by="u_publisher",
        )
    error = caught.value
    assert (error.status_code, error.code) == (400, "GRAPH_INVALID")
    untrusted = [item for item in error.extensions["issues"] if item["code"] == "REF_UNTRUSTED"]
    assert [(item["node_id"], item["path"]) for item in untrusted] == [
        ("agent", "/config/system_prompt")
    ]
    assert checker.listed == 0


async def test_sys_variables_are_trusted(test_settings: Settings) -> None:
    graph = graph_with_model(system_prompt="当前用户：{{#sys.user_id#}}")
    snapshot = await compile_snapshot(
        graph,
        kind=AgentKind.CHAT,
        settings=test_settings,
        checker=StaticChecker(),
        published_by="u_publisher",
    )
    assert snapshot.graph == graph
