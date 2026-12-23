"""runtime 与 toolhub 之间的约定（docs/design/agent-v1.md 第 7 节，toolhub-v1.md 第 7.3、8 节，
store-v1.md 第 10 节）。

字段名、方法签名是两个模块之间的约定：这里改了，要同步设计文档。实现和测试替身都要满足同一个协议。
"""

from __future__ import annotations

import inspect
from dataclasses import fields

import pytest

from app.runtime.engine.context import (
    TOOL_NODE_CALL_ID,
    Resolution,
    ResumeInput,
    tool_call_context,
)
from app.toolhub.execution.service_impl import ToolhubServiceImpl
from app.toolhub.references import ToolhubReference
from app.toolhub.service import (
    BindingIssue,
    CodeCall,
    CodeCallResult,
    HttpCall,
    HttpCallResult,
    OperationDescriptor,
    SkillDescriptor,
    SkillExport,
    SkillImport,
    SkillInputFile,
    SkillOutputFile,
    SkillScript,
    StreamText,
    ToolCallContext,
    ToolCallResult,
    ToolhubService,
    validate_arguments,
)
from tests.helpers.runtime_fakes import run_meta
from tests.helpers.toolhub_fakes import FakeToolhub, UnusedToolhub

pytestmark = pytest.mark.contract

CONTRACT_FIELDS: dict[type, tuple[str, ...]] = {
    OperationDescriptor: (
        "binding_id",
        "operation",
        "function_name",
        "title",
        "description",
        "input_schema",
        "output_schema",
        "side_effect",
        "requires_confirmation",
        "timeout_ms",
        "tool_name",
    ),
    BindingIssue: ("binding_id", "operation", "code"),
    ToolCallContext: (
        "run_id",
        "step_id",
        "node_path",
        "call_id",
        "idempotency_key",
        "user_id",
        "agent_id",
        "agent_version_id",
        "deadline",
        "session_key",
        "confirmed",
    ),
    ToolCallResult: (
        "status",
        "text",
        "data",
        "error_code",
        "error_message",
        "elapsed_ms",
        "truncated",
    ),
    HttpCall: (
        "method",
        "url",
        "query",
        "headers",
        "body",
        "body_kind",
        "credential_id",
        "timeout_ms",
    ),
    HttpCallResult: (
        "status",
        "status_code",
        "headers",
        "body",
        "json",
        "error_code",
        "error_message",
        "elapsed_ms",
    ),
    StreamText: ("text", "truncated", "total_bytes"),
    CodeCall: ("source", "arguments", "timeout_ms", "memory_mb"),
    CodeCallResult: (
        "status",
        "output",
        "error_code",
        "error_message",
        "traceback",
        "stdout",
        "stderr",
        "elapsed_ms",
    ),
    SkillScript: ("path", "descriptor"),
    SkillDescriptor: (
        "binding_id",
        "name",
        "description",
        "package_id",
        "version",
        "tool_name",
        "scripts",
    ),
    SkillInputFile: ("name", "object_key", "size", "sha256"),
    SkillImport: ("status", "paths", "error_code", "error_message"),
    SkillOutputFile: ("id", "name", "mime_type", "size", "sha256", "object_key"),
    SkillExport: ("status", "files", "skipped", "error_code", "error_message"),
    ToolhubReference: (
        "kind",
        "target_id",
        "agent_id",
        "agent_name",
        "agent_version_id",
        "version",
        "operations",
    ),
    ResumeInput: ("data", "resolutions"),
    Resolution: ("item_id", "approved", "action_id", "values", "timed_out"),
}

SERVICE_METHODS = (
    "describe_bindings",
    "check_bindings",
    "call_operation",
    "check_http_target",
    "http_request",
    "run_code",
    "describe_skills",
    "activate_skill",
    "read_skill_file",
    "import_skill_files",
    "export_skill_files",
    "release_skill_sessions",
)


@pytest.mark.parametrize("model", list(CONTRACT_FIELDS), ids=lambda model: model.__name__)
def test_dataclass_fields_are_the_contract(model: type) -> None:
    assert tuple(item.name for item in fields(model)) == CONTRACT_FIELDS[model]


@pytest.mark.parametrize("impl", [ToolhubServiceImpl, FakeToolhub, UnusedToolhub])
def test_implementations_match_the_protocol_signatures(impl: type) -> None:
    for name in SERVICE_METHODS:
        expected = inspect.signature(getattr(ToolhubService, name))
        actual = inspect.signature(getattr(impl, name))
        assert list(actual.parameters) == list(expected.parameters), name
        assert inspect.iscoroutinefunction(getattr(impl, name)), name


def test_tool_call_context_is_stable_per_call() -> None:
    meta = run_meta()
    first = tool_call_context(
        meta, step_id="step_1", node_path="fetch", call_id=TOOL_NODE_CALL_ID, deadline=1.0
    )
    retried = tool_call_context(
        meta, step_id="step_2", node_path="fetch", call_id=TOOL_NODE_CALL_ID, deadline=2.0
    )
    other = tool_call_context(meta, step_id="step_1", node_path="fetch", call_id="c2", deadline=1)
    # 重试是新的步骤，幂等键不变；换一个调用就换一个键
    assert first.idempotency_key == retried.idempotency_key
    assert first.idempotency_key != other.idempotency_key
    assert first.user_id == meta.principal.user_id
    assert first.agent_version_id == meta.agent_version_id


def test_validate_arguments_is_the_check_before_confirmation() -> None:
    """runtime 请用户确认前先调它（架构文档 9.4）：合法返回 None，不合法返回一句说明。"""
    assert list(inspect.signature(validate_arguments).parameters) == ["input_schema", "arguments"]
    schema = {"type": "object", "properties": {"q": {"type": "string"}}, "required": ["q"]}
    assert validate_arguments(schema, {"q": "台灯"}) is None
    problem = validate_arguments(schema, {})
    assert isinstance(problem, str)
    assert problem
