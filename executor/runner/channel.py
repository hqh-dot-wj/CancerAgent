"""运行器和子进程之间的内部约定（5.4），不归 executor 管，executor 只读 protocol.py。

- 任务：运行器把 ChildJob 写进内存里的匿名文件，子进程从命令行拿到它的描述符，读完就关；
- 结果：子进程把结果通道的描述符挪到 RESULT_FD，写一个 JSON 对象后退出：
  - {"status": "succeeded", "output": {...}}；analyze 是 {"status": "succeeded", "analysis": {...}}
  - {"status": "failed", "error": {"code": ..., "type": ..., "message": ..., "traceback": ...}}
  - {"status": "setup_failed", "message": ...}：隔离设不上，用户代码一行都没跑
  - {"status": "started"}：脚本在用户代码运行之前写，写完就关掉通道；结果看它的退出码
- 用户代码和写结果的代码在同一个进程里，能伪造这条消息，所以运行器收到后要按协议重查。
"""

from __future__ import annotations

import os
from typing import NotRequired, TypedDict

from runner.protocol import RunnerKind

CHILD_MODULE = "runner.child"
STATUS_SUCCEEDED = "succeeded"
STATUS_FAILED = "failed"
STATUS_SETUP_FAILED = "setup_failed"
STATUS_STARTED = "started"


class SetupError(Exception):
    """隔离或工作目录设不起来：不写结果帧，运行器以 EXIT_SETUP_FAILED 退出。"""


class ChildJob(TypedDict):
    kind: RunnerKind
    entry: str  # 带包的函数是 模块:函数
    source_path: str  # 用户代码的文件；带包的函数为空
    arguments: dict[str, object]
    config: dict[str, object]
    idempotency_key: str
    timeout_ms: int
    memory_mb: int
    output_bytes: int
    fsize_bytes: int  # RLIMIT_FSIZE：取 /workspace 的大小
    # 脱敏名单（第 7 节）：子进程截断错误信息和 traceback 之前先脱敏。这些值本来就在子进程的环境里
    redact: list[str]
    # 下面三项只有带包的执行才有
    package_dir: NotRequired[str]  # 包解开的目录，traceback 只留它里面的帧
    import_dir: NotRequired[str]  # 放在 sys.path 最前面：函数包的 src/，或者脚本所在的目录
    args: NotRequired[list[str]]  # 脚本的命令行参数


def write_all(fd: int, data: bytes) -> None:
    """把 data 全部写进 fd，处理部分写入。"""
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]
