"""runtime 测试用的 ToolhubService 替身（docs/design/agent-v1.md 第 7 节）。

- UnusedToolhub：不该调工具的测试用它占位，调到就失败；
- FakeToolhub：按绑定给出操作，按 (binding_id, operation) 给出调用结果，
  HTTP 请求和代码执行按顺序给出结果，每次调用都记下来；没配结果的调用返回成功的空结果。
  要确认的操作没带 confirmed 时和真的实现一样不执行：记进 unconfirmed，不进 calls。
  各组可以往里加需要的能力；
- 技能（store-v1.md 第 10 节）：skills 按绑定给出技能（skill() 造），activations、skill_files
  给出说明和文件，脚本的结果同样放在 results 里，exports 按顺序给出产出的文件。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from app.iam.principal import Principal
from app.toolhub.packages.operations import SCRIPT_INPUT_SCHEMA
from app.toolhub.service import (
    CONFIRMATION_REQUIRED,
    RUN_SKILL_SCRIPT,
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
)

DEFAULT_TIMEOUT_MS = 30000


class UnusedToolhub:
    """不该调工具的测试用它占位。"""

    async def describe_bindings(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, tuple[OperationDescriptor, ...]]:
        raise AssertionError("这个测试不该调用 toolhub")

    async def check_bindings(
        self, agent_id: str, refs: Sequence[tuple[str, str | None]], principal: Principal
    ) -> list[BindingIssue]:
        raise AssertionError("这个测试不该调用 toolhub")

    async def call_operation(
        self, binding_id: str, operation: str, arguments: Mapping[str, Any], ctx: ToolCallContext
    ) -> ToolCallResult:
        raise AssertionError("这个测试不该调用 toolhub")

    async def check_http_target(
        self, url: str, *, agent_id: str | None = None, credential_id: str | None = None
    ) -> str | None:
        raise AssertionError("这个测试不该调用 toolhub")

    async def http_request(self, call: HttpCall, ctx: ToolCallContext) -> HttpCallResult:
        raise AssertionError("这个测试不该调用 toolhub")

    async def run_code(self, call: CodeCall, ctx: ToolCallContext) -> CodeCallResult:
        raise AssertionError("这个测试不该调用 toolhub")

    async def describe_skills(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, SkillDescriptor]:
        raise AssertionError("这个测试不该调用 toolhub")

    async def activate_skill(self, binding_id: str, ctx: ToolCallContext) -> ToolCallResult:
        raise AssertionError("这个测试不该调用 toolhub")

    async def read_skill_file(
        self, binding_id: str, path: str, ctx: ToolCallContext
    ) -> ToolCallResult:
        raise AssertionError("这个测试不该调用 toolhub")

    async def import_skill_files(
        self, files: Sequence[SkillInputFile], ctx: ToolCallContext
    ) -> SkillImport:
        raise AssertionError("这个测试不该调用 toolhub")

    async def export_skill_files(self, ctx: ToolCallContext) -> SkillExport:
        raise AssertionError("这个测试不该调用 toolhub")

    async def release_skill_sessions(self, run_id: str) -> None:
        raise AssertionError("这个测试不该调用 toolhub")


def operation(
    binding_id: str,
    name: str,
    *,
    side_effect: bool = False,
    requires_confirmation: bool | None = None,
    input_schema: Mapping[str, Any] | None = None,
    output_schema: Mapping[str, Any] | None = None,
    tool_name: str = "",
) -> OperationDescriptor:
    """造一个可调用的操作；函数名按 别名__操作 的写法取 binding_id 当别名。"""
    confirm = side_effect if requires_confirmation is None else requires_confirmation
    return OperationDescriptor(
        binding_id=binding_id,
        operation=name,
        function_name=f"{binding_id}__{name}",
        title=name,
        description=f"{name} 的说明",
        input_schema=input_schema or {"type": "object", "properties": {}},
        output_schema=output_schema,
        side_effect=side_effect,
        requires_confirmation=confirm,
        timeout_ms=DEFAULT_TIMEOUT_MS,
        tool_name=tool_name,
    )


def skill_script(binding_id: str, name: str, *, side_effect: bool = False) -> SkillScript:
    """技能的一个脚本：路径取 scripts/{name}.py，函数名一律是 run_skill_script，
    输入结构同装好的包。"""
    descriptor = operation(
        binding_id, name, side_effect=side_effect, input_schema=SCRIPT_INPUT_SCHEMA
    )
    return SkillScript(
        path=f"scripts/{name}.py",
        descriptor=replace(descriptor, function_name=RUN_SKILL_SCRIPT),
    )


def skill(binding_id: str, name: str, *scripts: SkillScript) -> SkillDescriptor:
    """造一个技能绑定；脚本用 skill_script() 造。"""
    return SkillDescriptor(
        binding_id=binding_id,
        name=name,
        description=f"{name} 的说明",
        package_id=f"acme/{name}",
        version="1.0.0",
        tool_name=name,
        scripts=scripts,
    )


def output_file(
    file_id: str = "rf_1", name: str = "report.pdf", *, mime_type: str = "application/pdf"
) -> SkillOutputFile:
    """造一个从工作区取出的文件。"""
    return SkillOutputFile(
        id=file_id,
        name=name,
        mime_type=mime_type,
        size=1024,
        sha256="0" * 64,
        object_key=f"runs/run_1/files/{file_id}",
    )


def tool_result(
    text: str = "",
    *,
    data: Mapping[str, Any] | None = None,
    status: Literal["succeeded", "failed", "timeout"] = "succeeded",
    error_code: str | None = None,
) -> ToolCallResult:
    return ToolCallResult(
        status=status,
        text=text,
        data=data,
        error_code=error_code,
        error_message=error_code,
        elapsed_ms=1,
        truncated=False,
    )


def http_result(
    status_code: int = 200, *, body: str = "", json: Mapping[str, Any] | None = None
) -> HttpCallResult:
    return HttpCallResult(
        status="succeeded",
        status_code=status_code,
        headers={"content-type": "application/json" if json is not None else "text/plain"},
        body=body,
        json=json,
        error_code=None,
        error_message=None,
        elapsed_ms=1,
    )


@dataclass
class FakeToolhub:
    bindings: dict[str, tuple[OperationDescriptor, ...]] = field(default_factory=dict)
    issues: list[BindingIssue] = field(default_factory=list)
    results: dict[tuple[str, str], ToolCallResult] = field(default_factory=dict)
    http_results: list[HttpCallResult] = field(default_factory=list)
    http_target_code: str | None = None
    calls: list[tuple[str, str, dict[str, Any], ToolCallContext]] = field(default_factory=list)
    unconfirmed: list[tuple[str, str]] = field(default_factory=list)
    http_calls: list[tuple[HttpCall, ToolCallContext]] = field(default_factory=list)
    code_results: list[CodeCallResult] = field(default_factory=list)
    code_calls: list[tuple[CodeCall, ToolCallContext]] = field(default_factory=list)
    skills: dict[str, SkillDescriptor] = field(default_factory=dict)
    activations: dict[str, ToolCallResult] = field(default_factory=dict)
    activated: list[tuple[str, ToolCallContext]] = field(default_factory=list)
    skill_files: dict[tuple[str, str], ToolCallResult] = field(default_factory=dict)
    files_read: list[tuple[str, str, ToolCallContext]] = field(default_factory=list)
    imports: list[SkillImport] = field(default_factory=list)
    imported: list[tuple[tuple[SkillInputFile, ...], ToolCallContext]] = field(default_factory=list)
    exports: list[SkillExport] = field(default_factory=list)
    exported: list[ToolCallContext] = field(default_factory=list)
    released: list[str] = field(default_factory=list)

    async def describe_bindings(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, tuple[OperationDescriptor, ...]]:
        """技能的绑定给空元组，和真的实现一样。"""
        known = {**{key: () for key in self.skills}, **self.bindings}
        return {key: known[key] for key in binding_ids if key in known}

    async def check_bindings(
        self, agent_id: str, refs: Sequence[tuple[str, str | None]], principal: Principal
    ) -> list[BindingIssue]:
        return list(self.issues)

    async def call_operation(
        self, binding_id: str, operation: str, arguments: Mapping[str, Any], ctx: ToolCallContext
    ) -> ToolCallResult:
        if not ctx.confirmed and self._must_confirm(binding_id, operation):
            self.unconfirmed.append((binding_id, operation))
            return tool_result(status="failed", error_code=CONFIRMATION_REQUIRED)
        self.calls.append((binding_id, operation, dict(arguments), ctx))
        return self.results.get((binding_id, operation), tool_result())

    def _must_confirm(self, binding_id: str, name: str) -> bool:
        """现在的描述里，这个操作（脚本）要不要确认。"""
        skill = self.skills.get(binding_id)
        scripts = () if skill is None else tuple(item.descriptor for item in skill.scripts)
        items = (*self.bindings.get(binding_id, ()), *scripts)
        return any(item.requires_confirmation for item in items if item.operation == name)

    async def check_http_target(
        self, url: str, *, agent_id: str | None = None, credential_id: str | None = None
    ) -> str | None:
        return self.http_target_code

    async def http_request(self, call: HttpCall, ctx: ToolCallContext) -> HttpCallResult:
        self.http_calls.append((call, ctx))
        return self.http_results.pop(0) if self.http_results else http_result()

    async def run_code(self, call: CodeCall, ctx: ToolCallContext) -> CodeCallResult:
        self.code_calls.append((call, ctx))
        return self.code_results.pop(0) if self.code_results else code_result()

    async def describe_skills(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, SkillDescriptor]:
        return {key: self.skills[key] for key in binding_ids if key in self.skills}

    async def activate_skill(self, binding_id: str, ctx: ToolCallContext) -> ToolCallResult:
        self.activated.append((binding_id, ctx))
        return self.activations.get(binding_id, tool_result("说明", data={"files": []}))

    async def read_skill_file(
        self, binding_id: str, path: str, ctx: ToolCallContext
    ) -> ToolCallResult:
        self.files_read.append((binding_id, path, ctx))
        return self.skill_files.get((binding_id, path), tool_result("内容"))

    async def import_skill_files(
        self, files: Sequence[SkillInputFile], ctx: ToolCallContext
    ) -> SkillImport:
        self.imported.append((tuple(files), ctx))
        paths = tuple(f"inputs/{item.name}" for item in files)
        return self.imports.pop(0) if self.imports else SkillImport("succeeded", paths)

    async def export_skill_files(self, ctx: ToolCallContext) -> SkillExport:
        self.exported.append(ctx)
        return self.exports.pop(0) if self.exports else SkillExport("succeeded", ())

    async def release_skill_sessions(self, run_id: str) -> None:
        self.released.append(run_id)


def stream_text(text: str = "", *, truncated: bool = False) -> StreamText:
    return StreamText(text=text, truncated=truncated, total_bytes=len(text.encode("utf-8")))


def code_result(
    output: Mapping[str, Any] | None = None,
    *,
    status: Literal["succeeded", "failed", "timeout"] = "succeeded",
    error_code: str | None = None,
    error_message: str | None = None,
    traceback: str | None = None,
    stdout: str = "",
    stderr: str = "",
) -> CodeCallResult:
    """代码执行的结果；默认成功，返回空对象。"""
    return CodeCallResult(
        status=status,
        output={} if output is None and status == "succeeded" else output,
        error_code=error_code,
        error_message=error_message,
        traceback=traceback,
        stdout=stream_text(stdout),
        stderr=stream_text(stderr),
        elapsed_ms=1,
    )
