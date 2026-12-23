from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class ExecutionKind(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    EXECUTION_KIND_UNSPECIFIED: _ClassVar[ExecutionKind]
    EXECUTION_KIND_CODE: _ClassVar[ExecutionKind]
    EXECUTION_KIND_FUNCTION: _ClassVar[ExecutionKind]
    EXECUTION_KIND_ANALYZE: _ClassVar[ExecutionKind]
    EXECUTION_KIND_SCRIPT: _ClassVar[ExecutionKind]

class Isolation(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    ISOLATION_UNSPECIFIED: _ClassVar[Isolation]
    ISOLATION_SANDBOX: _ClassVar[Isolation]
    ISOLATION_MICROVM: _ClassVar[Isolation]

class ExecutionStatus(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    EXECUTION_STATUS_UNSPECIFIED: _ClassVar[ExecutionStatus]
    EXECUTION_STATUS_SUCCEEDED: _ClassVar[ExecutionStatus]
    EXECUTION_STATUS_FAILED: _ClassVar[ExecutionStatus]
EXECUTION_KIND_UNSPECIFIED: ExecutionKind
EXECUTION_KIND_CODE: ExecutionKind
EXECUTION_KIND_FUNCTION: ExecutionKind
EXECUTION_KIND_ANALYZE: ExecutionKind
EXECUTION_KIND_SCRIPT: ExecutionKind
ISOLATION_UNSPECIFIED: Isolation
ISOLATION_SANDBOX: Isolation
ISOLATION_MICROVM: Isolation
EXECUTION_STATUS_UNSPECIFIED: ExecutionStatus
EXECUTION_STATUS_SUCCEEDED: ExecutionStatus
EXECUTION_STATUS_FAILED: ExecutionStatus

class ExecutionLimits(_message.Message):
    __slots__ = ("timeout_ms", "memory_mb")
    TIMEOUT_MS_FIELD_NUMBER: _ClassVar[int]
    MEMORY_MB_FIELD_NUMBER: _ClassVar[int]
    timeout_ms: int
    memory_mb: int
    def __init__(self, timeout_ms: _Optional[int] = ..., memory_mb: _Optional[int] = ...) -> None: ...

class ExecuteRequest(_message.Message):
    __slots__ = ("request_id", "run_id", "kind", "isolation", "source", "entry", "arguments_json", "config_json", "secrets", "allowed_domains", "limits", "package", "package_sha256", "script", "args", "workspace", "runtime")
    class SecretsEntry(_message.Message):
        __slots__ = ("key", "value")
        KEY_FIELD_NUMBER: _ClassVar[int]
        VALUE_FIELD_NUMBER: _ClassVar[int]
        key: str
        value: str
        def __init__(self, key: _Optional[str] = ..., value: _Optional[str] = ...) -> None: ...
    REQUEST_ID_FIELD_NUMBER: _ClassVar[int]
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    KIND_FIELD_NUMBER: _ClassVar[int]
    ISOLATION_FIELD_NUMBER: _ClassVar[int]
    SOURCE_FIELD_NUMBER: _ClassVar[int]
    ENTRY_FIELD_NUMBER: _ClassVar[int]
    ARGUMENTS_JSON_FIELD_NUMBER: _ClassVar[int]
    CONFIG_JSON_FIELD_NUMBER: _ClassVar[int]
    SECRETS_FIELD_NUMBER: _ClassVar[int]
    ALLOWED_DOMAINS_FIELD_NUMBER: _ClassVar[int]
    LIMITS_FIELD_NUMBER: _ClassVar[int]
    PACKAGE_FIELD_NUMBER: _ClassVar[int]
    PACKAGE_SHA256_FIELD_NUMBER: _ClassVar[int]
    SCRIPT_FIELD_NUMBER: _ClassVar[int]
    ARGS_FIELD_NUMBER: _ClassVar[int]
    WORKSPACE_FIELD_NUMBER: _ClassVar[int]
    RUNTIME_FIELD_NUMBER: _ClassVar[int]
    request_id: str
    run_id: str
    kind: ExecutionKind
    isolation: Isolation
    source: str
    entry: str
    arguments_json: bytes
    config_json: bytes
    secrets: _containers.ScalarMap[str, str]
    allowed_domains: _containers.RepeatedScalarFieldContainer[str]
    limits: ExecutionLimits
    package: bytes
    package_sha256: str
    script: str
    args: _containers.RepeatedScalarFieldContainer[str]
    workspace: bytes
    runtime: str
    def __init__(self, request_id: _Optional[str] = ..., run_id: _Optional[str] = ..., kind: _Optional[_Union[ExecutionKind, str]] = ..., isolation: _Optional[_Union[Isolation, str]] = ..., source: _Optional[str] = ..., entry: _Optional[str] = ..., arguments_json: _Optional[bytes] = ..., config_json: _Optional[bytes] = ..., secrets: _Optional[_Mapping[str, str]] = ..., allowed_domains: _Optional[_Iterable[str]] = ..., limits: _Optional[_Union[ExecutionLimits, _Mapping]] = ..., package: _Optional[bytes] = ..., package_sha256: _Optional[str] = ..., script: _Optional[str] = ..., args: _Optional[_Iterable[str]] = ..., workspace: _Optional[bytes] = ..., runtime: _Optional[str] = ...) -> None: ...

class StreamPreview(_message.Message):
    __slots__ = ("text", "truncated", "total_bytes")
    TEXT_FIELD_NUMBER: _ClassVar[int]
    TRUNCATED_FIELD_NUMBER: _ClassVar[int]
    TOTAL_BYTES_FIELD_NUMBER: _ClassVar[int]
    text: str
    truncated: bool
    total_bytes: int
    def __init__(self, text: _Optional[str] = ..., truncated: _Optional[bool] = ..., total_bytes: _Optional[int] = ...) -> None: ...

class Parameter(_message.Message):
    __slots__ = ("name", "keyword_only", "has_default", "default_json", "schema_json", "description")
    NAME_FIELD_NUMBER: _ClassVar[int]
    KEYWORD_ONLY_FIELD_NUMBER: _ClassVar[int]
    HAS_DEFAULT_FIELD_NUMBER: _ClassVar[int]
    DEFAULT_JSON_FIELD_NUMBER: _ClassVar[int]
    SCHEMA_JSON_FIELD_NUMBER: _ClassVar[int]
    DESCRIPTION_FIELD_NUMBER: _ClassVar[int]
    name: str
    keyword_only: bool
    has_default: bool
    default_json: bytes
    schema_json: bytes
    description: str
    def __init__(self, name: _Optional[str] = ..., keyword_only: _Optional[bool] = ..., has_default: _Optional[bool] = ..., default_json: _Optional[bytes] = ..., schema_json: _Optional[bytes] = ..., description: _Optional[str] = ...) -> None: ...

class Analysis(_message.Message):
    __slots__ = ("found", "is_async", "parameters", "takes_ctx", "has_var_args", "has_positional_only", "summary")
    FOUND_FIELD_NUMBER: _ClassVar[int]
    IS_ASYNC_FIELD_NUMBER: _ClassVar[int]
    PARAMETERS_FIELD_NUMBER: _ClassVar[int]
    TAKES_CTX_FIELD_NUMBER: _ClassVar[int]
    HAS_VAR_ARGS_FIELD_NUMBER: _ClassVar[int]
    HAS_POSITIONAL_ONLY_FIELD_NUMBER: _ClassVar[int]
    SUMMARY_FIELD_NUMBER: _ClassVar[int]
    found: bool
    is_async: bool
    parameters: _containers.RepeatedCompositeFieldContainer[Parameter]
    takes_ctx: bool
    has_var_args: bool
    has_positional_only: bool
    summary: str
    def __init__(self, found: _Optional[bool] = ..., is_async: _Optional[bool] = ..., parameters: _Optional[_Iterable[_Union[Parameter, _Mapping]]] = ..., takes_ctx: _Optional[bool] = ..., has_var_args: _Optional[bool] = ..., has_positional_only: _Optional[bool] = ..., summary: _Optional[str] = ...) -> None: ...

class WorkspaceChange(_message.Message):
    __slots__ = ("path", "size", "kind")
    PATH_FIELD_NUMBER: _ClassVar[int]
    SIZE_FIELD_NUMBER: _ClassVar[int]
    KIND_FIELD_NUMBER: _ClassVar[int]
    path: str
    size: int
    kind: str
    def __init__(self, path: _Optional[str] = ..., size: _Optional[int] = ..., kind: _Optional[str] = ...) -> None: ...

class ExecuteResponse(_message.Message):
    __slots__ = ("status", "output_json", "error_code", "error_message", "error_traceback", "stdout", "stderr", "duration_ms", "analysis", "error_type", "exit_code", "workspace", "changes")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    OUTPUT_JSON_FIELD_NUMBER: _ClassVar[int]
    ERROR_CODE_FIELD_NUMBER: _ClassVar[int]
    ERROR_MESSAGE_FIELD_NUMBER: _ClassVar[int]
    ERROR_TRACEBACK_FIELD_NUMBER: _ClassVar[int]
    STDOUT_FIELD_NUMBER: _ClassVar[int]
    STDERR_FIELD_NUMBER: _ClassVar[int]
    DURATION_MS_FIELD_NUMBER: _ClassVar[int]
    ANALYSIS_FIELD_NUMBER: _ClassVar[int]
    ERROR_TYPE_FIELD_NUMBER: _ClassVar[int]
    EXIT_CODE_FIELD_NUMBER: _ClassVar[int]
    WORKSPACE_FIELD_NUMBER: _ClassVar[int]
    CHANGES_FIELD_NUMBER: _ClassVar[int]
    status: ExecutionStatus
    output_json: bytes
    error_code: str
    error_message: str
    error_traceback: str
    stdout: StreamPreview
    stderr: StreamPreview
    duration_ms: int
    analysis: Analysis
    error_type: str
    exit_code: int
    workspace: bytes
    changes: _containers.RepeatedCompositeFieldContainer[WorkspaceChange]
    def __init__(self, status: _Optional[_Union[ExecutionStatus, str]] = ..., output_json: _Optional[bytes] = ..., error_code: _Optional[str] = ..., error_message: _Optional[str] = ..., error_traceback: _Optional[str] = ..., stdout: _Optional[_Union[StreamPreview, _Mapping]] = ..., stderr: _Optional[_Union[StreamPreview, _Mapping]] = ..., duration_ms: _Optional[int] = ..., analysis: _Optional[_Union[Analysis, _Mapping]] = ..., error_type: _Optional[str] = ..., exit_code: _Optional[int] = ..., workspace: _Optional[bytes] = ..., changes: _Optional[_Iterable[_Union[WorkspaceChange, _Mapping]]] = ...) -> None: ...

class PoolStatus(_message.Message):
    __slots__ = ("key", "idle")
    KEY_FIELD_NUMBER: _ClassVar[int]
    IDLE_FIELD_NUMBER: _ClassVar[int]
    key: str
    idle: int
    def __init__(self, key: _Optional[str] = ..., idle: _Optional[int] = ...) -> None: ...

class HealthCheckResponse(_message.Message):
    __slots__ = ("status", "service", "version", "runtime", "problems", "pools")
    STATUS_FIELD_NUMBER: _ClassVar[int]
    SERVICE_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    RUNTIME_FIELD_NUMBER: _ClassVar[int]
    PROBLEMS_FIELD_NUMBER: _ClassVar[int]
    POOLS_FIELD_NUMBER: _ClassVar[int]
    status: str
    service: str
    version: str
    runtime: str
    problems: _containers.RepeatedScalarFieldContainer[str]
    pools: _containers.RepeatedCompositeFieldContainer[PoolStatus]
    def __init__(self, status: _Optional[str] = ..., service: _Optional[str] = ..., version: _Optional[str] = ..., runtime: _Optional[str] = ..., problems: _Optional[_Iterable[str]] = ..., pools: _Optional[_Iterable[_Union[PoolStatus, _Mapping]]] = ...) -> None: ...

class Distribution(_message.Message):
    __slots__ = ("name", "version")
    NAME_FIELD_NUMBER: _ClassVar[int]
    VERSION_FIELD_NUMBER: _ClassVar[int]
    name: str
    version: str
    def __init__(self, name: _Optional[str] = ..., version: _Optional[str] = ...) -> None: ...

class Runtime(_message.Message):
    __slots__ = ("name", "python_version", "distributions")
    NAME_FIELD_NUMBER: _ClassVar[int]
    PYTHON_VERSION_FIELD_NUMBER: _ClassVar[int]
    DISTRIBUTIONS_FIELD_NUMBER: _ClassVar[int]
    name: str
    python_version: str
    distributions: _containers.RepeatedCompositeFieldContainer[Distribution]
    def __init__(self, name: _Optional[str] = ..., python_version: _Optional[str] = ..., distributions: _Optional[_Iterable[_Union[Distribution, _Mapping]]] = ...) -> None: ...

class ListRuntimesResponse(_message.Message):
    __slots__ = ("runtimes",)
    RUNTIMES_FIELD_NUMBER: _ClassVar[int]
    runtimes: _containers.RepeatedCompositeFieldContainer[Runtime]
    def __init__(self, runtimes: _Optional[_Iterable[_Union[Runtime, _Mapping]]] = ...) -> None: ...
