"""技能的测试用的造数据函数（docs/design/store-v1.md 第 10、11 节），agent-loop/2、技能节点的单测和
集成测试共用。

- weekly()：带两个脚本的技能，render 没有副作用、publish 有；style()：只有说明，没有脚本；
- recorded_skill()：快照里的一个技能绑定；
- skill_call()、tool_turn()、scripted_hub()：模型按顺序给的回包；tool_results()：交回模型的结果；
- script_result()：脚本跑完的结果，字段同 toolhub 给的（service.py 的 call_operation）。
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from typing import Any

from app.agent.dsl import SnapshotBinding, SnapshotBindingOperation
from app.model_hub.domain import ChatRequest, ChatResponse, ToolCallPart, ToolResultPart
from app.toolhub.service import RUN_SKILL_SCRIPT, SkillDescriptor, ToolCallResult
from tests.helpers.knowledge_fakes import FakeModelHub
from tests.helpers.runtime_harness_fakes import routed_response
from tests.helpers.toolhub_fakes import skill, skill_script, tool_result

WEEKLY, STYLE = "bind_weekly", "bind_style"
RENDER, PUBLISH = "render", "publish"


def weekly() -> SkillDescriptor:
    scripts = (skill_script(WEEKLY, RENDER), skill_script(WEEKLY, PUBLISH, side_effect=True))
    return skill(WEEKLY, "weekly", *scripts)


def style() -> SkillDescriptor:
    return skill(STYLE, "style")


def recorded_skill(
    descriptor: SkillDescriptor, *, confirm: Iterable[str] | None = None
) -> dict[str, SnapshotBinding]:
    """发布时记的脚本，函数名一律是 run_skill_script；confirm 不给时同现在的描述。"""
    scripts = [script.descriptor for script in descriptor.scripts]
    default = {item.operation for item in scripts if item.requires_confirmation}
    needs = default if confirm is None else set(confirm)
    items = [
        SnapshotBindingOperation(
            operation=item.operation,
            function_name=RUN_SKILL_SCRIPT,
            requires_confirmation=item.operation in needs,
        )
        for item in scripts
    ]
    return {descriptor.binding_id: SnapshotBinding(operations=items)}


def skill_call(call_id: str, function: str, **arguments: Any) -> ToolCallPart:
    raw = json.dumps(arguments, ensure_ascii=False)
    return ToolCallPart(id=call_id, name=function, arguments_json=raw)


def run_script(call_id: str, script: str, **inputs: Any) -> ToolCallPart:
    """跑 weekly 的一个脚本；inputs 是 args、files。"""
    return skill_call(call_id, RUN_SKILL_SCRIPT, skill="weekly", script=script, **inputs)


def tool_turn(*calls: ToolCallPart, text: str = "") -> ChatResponse:
    return routed_response(text, tool_calls=calls, finish_reason="tool_calls", tokens_in=10)


def scripted_hub(*responses: ChatResponse) -> FakeModelHub:
    """按顺序回包；用完以后回「好了」。"""
    queue = list(responses)

    def reply(_request: ChatRequest) -> ChatResponse:
        return queue.pop(0) if queue else routed_response("好了", tokens_in=30, tokens_out=5)

    return FakeModelHub(chat_handler=reply)


def tool_results(request: ChatRequest) -> list[ToolResultPart]:
    """请求末尾那一轮交回的结果，按顺序。"""
    parts: list[ToolResultPart] = []
    for message in reversed(request.messages):
        if message.role != "tool":
            break
        (part,) = message.parts
        assert isinstance(part, ToolResultPart)
        parts.insert(0, part)
    return parts


def script_result(
    stdout: str = "",
    *,
    exit_code: int = 0,
    stderr: str = "",
    changes: Sequence[dict[str, Any]] = (),
) -> ToolCallResult:
    data = {
        "exit_code": exit_code,
        "stdout": stdout,
        "stderr": stderr,
        "stdout_truncated": False,
        "stderr_truncated": False,
        "changes": list(changes),
        "changes_truncated": False,
    }
    return tool_result(f"退出码：{exit_code}\n标准输出：\n{stdout}", data=data)
