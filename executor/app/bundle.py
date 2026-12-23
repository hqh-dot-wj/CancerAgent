"""带包的执行请求（docs/design/store-v1.md 8.1）：包、脚本、参数、工作区、运行环境几个字段的检查。

- package 只有 FUNCTION、SCRIPT 能带，SCRIPT 一定要带；带了包的 source 为空，
  FUNCTION 的 entry 写成 模块:函数；script、args、workspace 只有 SCRIPT 能带；
- 写法不对是 422。package 的内容和 package_sha256 对不上、runtime 不认识，请求本身没写错，
  留到执行时返回 PACKAGE_INVALID、RUNTIME_UNAVAILABLE（execution.py）；
- 脚本没有 ctx：配置和密钥一样，按属性名转大写放进环境变量（executor-v1.md 10.4）。
错误说明里不回显字段的值。包里的内容由运行器解包时再查（runner/package.py）。
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from app.errors import ExecutorError
from app.generated.executor.v1 import executor_pb2
from app.jsonsafe import dumps_compact
from app.plan import Payload
from runner.jsonsafe import UNSTORABLE, utf8_size
from runner.protocol import (
    KIND_FUNCTION,
    KIND_SCRIPT,
    PACKAGE_MAX_BYTES,
    SCRIPT_ENV_PREFIX,
    SCRIPT_MAX_ARGS,
    SNAPSHOT_MAX_BYTES,
    RunnerKind,
    secret_name_allowed,
)
from runner.request import (
    PACKAGE_ENTRY,
    PACKAGE_ENTRY_MAX_CHARS,
    arg_problem,
    script_problem,
)

INVALID_CODE = "EXECUTION_REQUEST_INVALID"
UNPROCESSABLE = 422
SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")
CONFIG_NAME_PATTERN = re.compile(r"[a-z][a-z0-9_]{0,63}")
# 单个环境变量的上限。Linux 限制一项连名字不超过 128 KiB，超了子进程起不来
ENV_VALUE_MAX_KIB = 64
ENV_VALUE_MAX_BYTES = ENV_VALUE_MAX_KIB * 1024


def invalid(detail: str) -> ExecutorError:
    return ExecutorError(
        status_code=UNPROCESSABLE, code=INVALID_CODE, title="执行请求不合规", detail=detail
    )


@dataclass(frozen=True, slots=True)
class Program:
    """带包的执行跑什么：FUNCTION 是包里的入口，SCRIPT 是脚本和它的参数。"""

    payload: Payload
    entry: str = ""
    script: str = ""
    args: tuple[str, ...] = field(default=(), repr=False)


def _payload(message: executor_pb2.ExecuteRequest) -> Payload:
    package, workspace = message.package, message.workspace
    if len(package) > PACKAGE_MAX_BYTES:
        raise invalid(f"package 超过 {PACKAGE_MAX_BYTES} 字节")
    if len(workspace) > SNAPSHOT_MAX_BYTES:
        raise invalid(f"workspace 超过 {SNAPSHOT_MAX_BYTES} 字节")
    if SHA256_PATTERN.fullmatch(message.package_sha256) is None:
        raise invalid("package_sha256 要是 64 位小写十六进制")
    return Payload(package=package, sha256=message.package_sha256, workspace=workspace)


def _package_entry(entry: str) -> str:
    if len(entry) > PACKAGE_ENTRY_MAX_CHARS or PACKAGE_ENTRY.fullmatch(entry) is None:
        raise invalid("带 package 的函数，entry 要写成 模块:函数")
    return entry


def _args(args: Sequence[str]) -> tuple[str, ...]:
    if len(args) > SCRIPT_MAX_ARGS:
        raise invalid(f"args 超过 {SCRIPT_MAX_ARGS} 个")
    for value in args:
        problem = arg_problem(value)
        if problem is not None:
            raise invalid(f"args 里有一项{problem}")
    return tuple(args)


def _env_text_problem(text: str) -> str | None:
    if UNSTORABLE.search(text):
        return "有 NUL 或单独的代理字符"
    if utf8_size(text) > ENV_VALUE_MAX_BYTES:
        return f"超过 {ENV_VALUE_MAX_KIB} KiB"
    return None


def _script(message: executor_pb2.ExecuteRequest, payload: Payload) -> Program:
    if message.entry:
        raise invalid("脚本的 entry 要为空")
    if message.arguments_json not in (b"", b"{}"):
        raise invalid("脚本没有 arguments_json，参数放在 args 里")
    problem = _env_text_problem(message.request_id)
    if problem is not None:  # 幂等键要放进环境变量
        raise invalid(f"脚本的 request_id {problem}")
    problem = script_problem(message.script)
    if problem is not None:
        raise invalid(f"script {problem}")
    return Program(payload=payload, script=message.script, args=_args(message.args))


def _no_script_fields(message: executor_pb2.ExecuteRequest) -> None:
    if message.script or message.args or message.workspace:
        raise invalid("只有脚本能带 script、args、workspace")


def read_program(message: executor_pb2.ExecuteRequest, kind: RunnerKind) -> Program | None:
    """带包的请求跑什么；不带包的返回 None，照旧跑 source。"""
    if kind != KIND_SCRIPT:
        _no_script_fields(message)
    if not message.package:
        if kind == KIND_SCRIPT:
            raise invalid("脚本要带 package")
        if message.package_sha256:
            raise invalid("给了 package_sha256，但没有 package")
        return None
    if kind not in (KIND_FUNCTION, KIND_SCRIPT):
        raise invalid("只有函数工具和技能脚本能带 package")
    if message.source:
        raise invalid("带 package 时 source 要为空")
    payload = _payload(message)
    if kind == KIND_SCRIPT:
        return _script(message, payload)
    return Program(payload=payload, entry=_package_entry(message.entry))


def _env_text(value: object) -> str | None:
    """配置项写成环境变量的样子：字符串原样，数和布尔按 JSON 写，空值不设。"""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, bool | int | float):
        return dumps_compact(value).decode("ascii")
    raise invalid("脚本的 config_json 里只能有字符串、数和布尔值")


def script_env(config: Mapping[str, object], secrets: Mapping[str, str]) -> dict[str, str]:
    """脚本的配置对应的环境变量；不能和密钥、运行器自己的变量重名。"""
    if any(name.startswith(SCRIPT_ENV_PREFIX) for name in secrets):
        raise invalid("secrets 里有不合规的名字")
    env: dict[str, str] = {}
    for name, value in config.items():
        env_name = name.upper()
        allowed = CONFIG_NAME_PATTERN.fullmatch(name) and secret_name_allowed(env_name)
        if not allowed or env_name.startswith(SCRIPT_ENV_PREFIX):
            raise invalid("脚本的 config_json 里有不能用作环境变量的名字")
        if env_name in secrets:
            raise invalid("config_json 和 secrets 里有同名的项")
        text = _env_text(value)
        if text is None:
            continue
        problem = _env_text_problem(text)
        if problem is not None:
            raise invalid(f"config_json 里有一项{problem}")
        env[env_name] = text
    return env
