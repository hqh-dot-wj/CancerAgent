"""子进程里跑技能脚本（docs/design/store-v1.md 8.2）。

和 python scripts/x.py 一样：sys.argv 是脚本路径加参数，脚本所在的目录在 sys.path 最前面，
以 __main__ 运行。跑完由解释器照常收尾（atexit、等非守护线程、冲缓冲），退出码就是进程的退出码：
SystemExit 按 Python 的规则换算；没接住的异常把 traceback 写进 stderr，退出码是 1。
不用 runpy.run_path：它运行时才导入 pkgutil，脚本旁边有同名的文件就导入错了；它跑完还会把
__main__ 换回来，之后才跑的 atexit 和线程看到的就不是这个脚本。
"""

from __future__ import annotations

import builtins
import contextlib
import importlib.machinery
import sys
import traceback
import types

from runner import tracebacks
from runner.channel import ChildJob
from runner.redact import Redactor
from runner.usercode import put_first_on_path

FAILED_EXIT = 1
MAIN_MODULE = "__main__"
RESERVE_BYTES = 1024 * 1024  # 内存用尽时先放掉这块，留出整理 traceback 的余地


class _SourceLoader(importlib.machinery.SourceFileLoader):
    """每次都从源码编译：直接跑脚本时，解释器不看 __pycache__。"""

    def get_code(self, fullname: str) -> types.CodeType:
        return self.source_to_code(self.get_data(self.path), self.path)


def _report(exc: BaseException, job: ChildJob, redactor: Redactor) -> None:
    """把 traceback 写进 stderr：只留包里的帧，先脱敏后截断。"""
    try:
        text = tracebacks.format_user_traceback(
            exc, job["source_path"], redactor, package_dir=job.get("package_dir", "")
        )
    except Exception:  # 整理 traceback 本身失败时只报异常类型
        text = f"{type(exc).__name__}\n"
    with contextlib.suppress(Exception):  # 脚本可能换掉或关掉了 stderr
        print(text, end="", file=sys.stderr, flush=True)


def _run_as_main(path: str) -> None:
    """放进一个新的 __main__ 模块里跑，里面一开始有的名字和直接跑脚本时一样。"""
    loader = _SourceLoader(MAIN_MODULE, path)
    module = types.ModuleType(MAIN_MODULE)
    vars(module).update(
        __file__=path, __cached__=None, __loader__=loader, __builtins__=builtins, __annotations__={}
    )
    sys.modules[MAIN_MODULE] = module
    loader.exec_module(module)


def run(job: ChildJob) -> None:
    """跑完返回，或者抛 SystemExit；之后由解释器收尾。"""
    redactor = Redactor(job["redact"])
    reserve = [bytearray(RESERVE_BYTES)]
    script = job["source_path"]
    sys.argv = [script, *job.get("args", [])]
    put_first_on_path(job.get("import_dir", ""))
    try:
        _run_as_main(script)
    except SystemExit:
        raise
    except BaseException as exc:  # 含 KeyboardInterrupt、MemoryError
        reserve.clear()
        if isinstance(exc, MemoryError):
            traceback.clear_frames(exc.__traceback__)  # 先回收各帧的局部变量占的内存
        _report(exc, job, redactor)
        raise SystemExit(FAILED_EXIT) from None
