"""子进程里跑用户代码的部分（5.4）：导入、取入口、调用，把返回值或异常整理成结果通道上的消息。

- code：调 main(**arguments)；
- function：签名里有仅关键字参数 ctx 时，调 main(**arguments, ctx=ctx)；
  带包的（store-v1.md 8.2）从包的 src/ 里导入「模块:函数」，调法一样；
- analyze：只导入模块、分析入口，不调用；
- 入口可以是 async def，返回值是可等待对象时用 asyncio.run 等它。
错误码：MemoryError 是 MEMORY_LIMIT；写文件超限、进程数或文件数超限是 RESOURCE_LIMIT；
其余异常（含语法错、导入失败、没有入口、参数对不上）是 CODE_ERROR。
错误信息和 traceback 在这里就要截断（结果通道有上限），所以先按任务里的名单脱敏再截（第 7 节）。
"""

from __future__ import annotations

import asyncio
import errno
import importlib
import importlib.machinery
import importlib.util
import inspect
import os
import sys
import traceback
import types
from collections.abc import Awaitable, Callable, Mapping
from types import MappingProxyType

from runner import analyze, tracebacks
from runner.channel import STATUS_FAILED, STATUS_SUCCEEDED, ChildJob
from runner.jsonsafe import ValueProblem, clean_text, dumps_compact, encode_output
from runner.protocol import (
    CODE_ERROR,
    CTX_PARAMETER,
    ERROR_MESSAGE_MAX_CHARS,
    KIND_ANALYZE,
    KIND_FUNCTION,
    MEMORY_LIMIT,
    OUTPUT_INVALID,
    RESOURCE_LIMIT,
    secret_name_allowed,
)
from runner.redact import NO_REDACTION, Redactor

USER_MODULE = "main"
RUNNER_PACKAGE = "runner"
# 直接跑 python 脚本时，脚本开始之前就已经载入的：脚本自己，和解码用的 encodings。启动时载入的
# 别的标准库模块都是内建的或者冻结的，本来就先于 sys.path
LOADED_AT_STARTUP = frozenset({"__main__", "encodings"})
BEFORE_PATH = (importlib.machinery.BuiltinImporter, importlib.machinery.FrozenImporter)
# 写文件超限（RLIMIT_FSIZE、/workspace 写满）、文件数超限（RLIMIT_NOFILE）、
# 进程数超限（RLIMIT_NPROC、pids 上限，fork 报 EAGAIN）
RESOURCE_ERRNOS = frozenset(
    {errno.EFBIG, errno.ENOSPC, errno.EDQUOT, errno.EMFILE, errno.ENFILE, errno.EAGAIN}
)
THREAD_LIMIT_MESSAGE = "can't start new thread"  # 线程数超限时 threading 抛的 RuntimeError
RESERVE_BYTES = 1024 * 1024  # 内存用尽时先放掉这块，留出整理错误信息的余地
_RESERVE: list[bytearray] = []


class Context:
    """函数工具入口的 ctx（10.4）：config、secret(name)、idempotency_key。"""

    __slots__ = ("config", "idempotency_key")

    def __init__(self, config: Mapping[str, object], idempotency_key: str) -> None:
        self.config: Mapping[str, object] = MappingProxyType(dict(config))
        self.idempotency_key = idempotency_key

    def secret(self, name: str) -> str:
        """读密钥：配置项名转大写就是环境变量名；没有这项密钥时抛 KeyError。"""
        env_name = name.upper()
        value = os.environ.get(env_name) if secret_name_allowed(env_name) else None
        if value is None:
            raise KeyError(f"没有名为 {name} 的密钥")
        return value

    def __repr__(self) -> str:
        return f"Context(config={dict(self.config)!r}, idempotency_key={self.idempotency_key!r})"


def load_module(path: str) -> types.ModuleType:
    """按路径导入用户代码，模块名是 main。"""
    spec = importlib.util.spec_from_file_location(USER_MODULE, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"导入不了 {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[USER_MODULE] = module
    spec.loader.exec_module(module)
    return module


def _found_first(name: str, directory: str) -> bool:
    """directory 在 sys.path 最前面，直接跑 python 脚本时，import name 找到的是不是它里面的。"""
    if name in LOADED_AT_STARTUP or any(finder.find_spec(name) for finder in BEFORE_PATH):
        return False
    spec = importlib.machinery.PathFinder.find_spec(name, [directory])
    return spec is not None and spec.origin is not None  # 没有 __init__.py 的目录让给后面的标准库


def put_first_on_path(directory: str) -> None:
    """把包里的目录放在 sys.path 最前面，import 找到的和直接跑 python 脚本一样。

    运行器在用户代码之前就载入了自己和几十个标准库模块，import 见到载入过的就不再去找。所以运行器
    自己的，和 directory 里有同名模块的，都从 sys.modules 里拿掉。运行器的代码已经导入过它们，
    照常能用。
    """
    loaded = {name.partition(".")[0] for name in sys.modules}
    dropped = {name for name in loaded if name == RUNNER_PACKAGE or _found_first(name, directory)}
    for name in list(sys.modules):
        if name.partition(".")[0] in dropped:
            del sys.modules[name]
    sys.path.insert(0, directory)


def load_entry(job: ChildJob) -> tuple[str, object]:
    """导入用户代码，返回入口的名字和入口；没有这个名字时入口为 None。"""
    import_dir = job.get("import_dir")
    if not import_dir:
        return job["entry"], getattr(load_module(job["source_path"]), job["entry"], None)
    module_name, _, name = job["entry"].partition(":")
    put_first_on_path(import_dir)
    return name, getattr(importlib.import_module(module_name), name, None)


def takes_ctx(entry: Callable[..., object]) -> bool:
    """签名里有仅关键字参数 ctx。"""
    try:
        parameters = inspect.signature(entry).parameters
    except (TypeError, ValueError):
        return False
    parameter = parameters.get(CTX_PARAMETER)
    return parameter is not None and parameter.kind is inspect.Parameter.KEYWORD_ONLY


async def _wait(awaitable: Awaitable[object]) -> object:
    return await awaitable


def call_entry(entry: Callable[..., object], job: ChildJob) -> object:
    """按 kind 调入口；返回值是可等待对象时等它的结果。"""
    kwargs = dict(job["arguments"])
    if job["kind"] == KIND_FUNCTION and takes_ctx(entry):
        if CTX_PARAMETER in kwargs:
            raise TypeError("ctx 是保留的参数名，参数里不能有它")
        kwargs[CTX_PARAMETER] = Context(job["config"], job["idempotency_key"])
    result = entry(**kwargs)
    if inspect.isawaitable(result):
        return asyncio.run(_wait(result))
    return result


def classify(exc: BaseException) -> str:
    """用户代码抛出的异常对应的错误码。"""
    if isinstance(exc, MemoryError):
        return MEMORY_LIMIT
    if isinstance(exc, OSError) and exc.errno in RESOURCE_ERRNOS:
        return RESOURCE_LIMIT
    if isinstance(exc, RuntimeError) and exc.args[:1] == (THREAD_LIMIT_MESSAGE,):
        return RESOURCE_LIMIT
    return CODE_ERROR


def _safe_str(exc: BaseException) -> str:
    try:
        return str(exc)
    except Exception:  # 用户自定义的 __str__ 出错
        return f"<{type(exc).__name__} 的消息显示不出来>"


def failure_message(
    code: str,
    error_type: str,
    message: str,
    traceback_text: str,
    *,
    redactor: Redactor = NO_REDACTION,
) -> bytes:
    """失败的消息。消息在这里截断，先脱敏；traceback 由调用方脱敏、截断好了再传进来。"""
    error = {
        "code": code,
        "type": error_type,
        "message": redactor.clip(clean_text(message), ERROR_MESSAGE_MAX_CHARS),
        "traceback": traceback_text,
    }
    return dumps_compact({"status": STATUS_FAILED, "error": error}).encode("utf-8")


MEMORY_FALLBACK = failure_message(MEMORY_LIMIT, MemoryError.__name__, "", "")


def _free_memory(exc: BaseException | None) -> None:
    """放掉预留的内存；清掉 traceback 里各帧的局部变量，让用户代码占的内存先回收。"""
    _RESERVE.clear()
    if exc is not None:
        traceback.clear_frames(exc.__traceback__)


def exception_message(
    exc: BaseException, job: ChildJob, redactor: Redactor = NO_REDACTION
) -> bytes:
    """用户代码抛出的异常整理成的消息。"""
    code = classify(exc)
    if code == MEMORY_LIMIT:
        _free_memory(exc)
    package_dir = job.get("package_dir", "")
    try:
        text = tracebacks.format_user_traceback(
            exc, job["source_path"], redactor, package_dir=package_dir
        )
    except Exception:  # 整理 traceback 本身失败时只报异常类型和消息
        text = ""
    return failure_message(code, type(exc).__name__, _safe_str(exc), text, redactor=redactor)


def value_message(value: object, job: ChildJob, redactor: Redactor = NO_REDACTION) -> bytes:
    """返回值（analyze 是分析结果）检查后整理成的消息。"""
    key = "analysis" if job["kind"] == KIND_ANALYZE else "output"
    try:
        text = encode_output(value, job["output_bytes"])
    except ValueProblem as problem:
        return failure_message(problem.code, "", problem.message, "", redactor=redactor)
    except MemoryError:
        _free_memory(None)
        return failure_message(MEMORY_LIMIT, MemoryError.__name__, "序列化返回值时内存用尽", "")
    except Exception as exc:  # 返回值里用户自定义的对象在序列化时出错
        message = f"返回值不能转成 JSON：{_safe_str(exc)}"
        return failure_message(OUTPUT_INVALID, type(exc).__name__, message, "", redactor=redactor)
    # text 已经是检查过的 JSON 文本，直接拼进消息，不再序列化一遍
    return f'{{"status":"{STATUS_SUCCEEDED}","{key}":{text}}}'.encode()


def invoke(job: ChildJob) -> object:
    """导入用户代码，按 kind 调入口或者分析入口。"""
    name, entry = load_entry(job)
    if job["kind"] == KIND_ANALYZE:
        return analyze.analyze(entry)
    if entry is None:
        raise AttributeError(f"代码里没有入口函数 {name}")
    if not callable(entry):
        raise TypeError(f"{name} 不是函数")
    return call_entry(entry, job)


def run_job(job: ChildJob) -> bytes:
    """跑一次任务，返回结果通道上的消息；不抛异常。脱敏名单在用户代码运行之前就备好。"""
    redactor = Redactor(job["redact"])
    _RESERVE.append(bytearray(RESERVE_BYTES))
    try:
        value = invoke(job)
    except BaseException as exc:  # 用户代码的一切异常，含 SystemExit、KeyboardInterrupt
        try:
            return exception_message(exc, job, redactor)
        except MemoryError:
            return MEMORY_FALLBACK
    finally:
        _RESERVE.clear()
    return value_message(value, job, redactor)
