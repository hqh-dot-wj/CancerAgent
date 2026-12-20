from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class ToolKind(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    TOOL_KIND_UNSPECIFIED: _ClassVar[ToolKind]
    TOOL_KIND_FUNCTION: _ClassVar[ToolKind]
    TOOL_KIND_SKILL: _ClassVar[ToolKind]

class RiskLevel(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    RISK_LEVEL_UNSPECIFIED: _ClassVar[RiskLevel]
    RISK_LEVEL_L0: _ClassVar[RiskLevel]
    RISK_LEVEL_L1: _ClassVar[RiskLevel]
    RISK_LEVEL_L2: _ClassVar[RiskLevel]
    RISK_LEVEL_L3: _ClassVar[RiskLevel]
TOOL_KIND_UNSPECIFIED: ToolKind
TOOL_KIND_FUNCTION: ToolKind
TOOL_KIND_SKILL: ToolKind
RISK_LEVEL_UNSPECIFIED: RiskLevel
RISK_LEVEL_L0: RiskLevel
RISK_LEVEL_L1: RiskLevel
RISK_LEVEL_L2: RiskLevel
RISK_LEVEL_L3: RiskLevel

class ExecutionLimits(_message.Message):
    __slots__ = ("timeout_seconds", "memory_mb", "max_pids")
    TIMEOUT_SECONDS_FIELD_NUMBER: _ClassVar[int]
    MEMORY_MB_FIELD_NUMBER: _ClassVar[int]
    MAX_PIDS_FIELD_NUMBER: _ClassVar[int]
    timeout_seconds: int
    memory_mb: int
    max_pids: int
    def __init__(self, timeout_seconds: _Optional[int] = ..., memory_mb: _Optional[int] = ..., max_pids: _Optional[int] = ...) -> None: ...

class ExecuteToolRequest(_message.Message):
    __slots__ = ("request_id", "run_id", "tool_kind", "package_id", "package_version", "entry", "arguments_json", "limits", "risk_level", "allowed_domains", "env_secrets")
    class EnvSecretsEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: str
        def __init__(self, key: _Optional[str] = ..., value: _Optional[str] = ...) -> None: ...
    REQUEST_ID_FIELD_NUMBER: _ClassVar[int]
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    TOOL_KIND_FIELD_NUMBER: _ClassVar[int]
    PACKAGE_ID_FIELD_NUMBER: _ClassVar[int]
    PACKAGE_VERSION_FIELD_NUMBER: _ClassVar[int]
    ENTRY_FIELD_NUMBER: _ClassVar[int]
    ARGUMENTS_JSON_FIELD_NUMBER: _ClassVar[int]
    LIMITS_FIELD_NUMBER: _ClassVar[int]
    RISK_LEVEL_FIELD_NUMBER: _ClassVar[int]
    ALLOWED_DOMAINS_FIELD_NUMBER: _ClassVar[int]
    ENV_SECRETS_FIELD_NUMBER: _ClassVar[int]
    request_id: str
    run_id: str
    tool_kind: ToolKind
    package_id: str
    package_version: str
    entry: str
    arguments_json: bytes
    limits: ExecutionLimits
    risk_level: RiskLevel
    allowed_domains: _containers.RepeatedScalarFieldContainer[str]
    env_secrets: _containers.ScalarMap[str, str]
    def __init__(self, request_id: _Optional[str] = ..., run_id: _Optional[str] = ..., tool_kind: _Optional[_Union[ToolKind, str]] = ..., package_id: _Optional[str] = ..., package_version: _Optional[str] = ..., entry: _Optional[str] = ..., arguments_json: _Optional[bytes] = ..., limits: _Optional[_Union[ExecutionLimits, _Mapping]] = ..., risk_level: _Optional[_Union[RiskLevel, str]] = ..., allowed_domains: _Optional[_Iterable[str]] = ..., env_secrets: _Optional[_Mapping[str, str]] = ...) -> None: ...

class ExecuteToolResponse(_message.Message):
    __slots__ = ("ok", "output_json", "stderr_summary", "exit_code", "duration_ms", "error_code", "error_message")
    OK_FIELD_NUMBER: _ClassVar[int]
    OUTPUT_JSON_FIELD_NUMBER: _ClassVar[int]
    STDERR_SUMMARY_FIELD_NUMBER: _ClassVar[int]
    EXIT_CODE_FIELD_NUMBER: _ClassVar[int]
    DURATION_MS_FIELD_NUMBER: _ClassVar[int]
    ERROR_CODE_FIELD_NUMBER: _ClassVar[int]
    ERROR_MESSAGE_FIELD_NUMBER: _ClassVar[int]
    ok: bool
    output_json: bytes
    stderr_summary: str
    exit_code: int
    duration_ms: int
    error_code: str
    error_message: str
    def __init__(self, ok: _Optional[bool] = ..., output_json: _Optional[bytes] = ..., stderr_summary: _Optional[str] = ..., exit_code: _Optional[int] = ..., duration_ms: _Optional[int] = ..., error_code: _Optional[str] = ..., error_message: _Optional[str] = ...) -> None: ...

class HealthCheckResponse(_message.Message):
    __slots__ = ("status", "service", "version", "runtime")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    SERVICE_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    RUNTIME_FIELD_NUMBER: _ClassVar[int]
    status: str
    service: str
    version: str
    runtime: str
    def __init__(self, status: _Optional[str] = ..., service: _Optional[str] = ..., version: _Optional[str] = ..., runtime: _Optional[str] = ...) -> None: ...
