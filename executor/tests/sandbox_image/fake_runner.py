"""sandbox 测试用的假运行器，是测试镜像的 ENTRYPOINT。

只为测 executor 的容器管理（创建、attach、超时、OOM、清理）和容器参数是否生效：
从 stdin 读一行请求，把源码写进 /workspace 再按模块加载，调入口函数，
往 stdout 写一个结果帧，退出 0。
真运行器（executor/runner）的子进程隔离、限额和脱敏这里都不做。
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import select
import sys
from typing import Any

REQUEST_MAX_BYTES = 1024 * 1024
WAIT_SECONDS = 600
SOURCE_FILE = "/workspace/fake_runner_source.py"
TMP_DIR = "/workspace/tmp"
MESSAGE_MAX_CHARS = 2000


def _stream(text: str) -> dict[str, Any]:
    size = len(text.encode("utf-8", "replace"))
    return {"text": text, "truncated": False, "total_bytes": size}


def _read_request() -> dict[str, Any]:
    ready, _, _ = select.select([sys.stdin.buffer], [], [], WAIT_SECONDS)
    if not ready:
        sys.exit(0)  # 空等超时，自己退出
    line = sys.stdin.buffer.readline(REQUEST_MAX_BYTES + 1)
    if not line.endswith(b"\n"):
        sys.exit(2)
    request: dict[str, Any] = json.loads(line)
    return request


def _call(request: dict[str, Any]) -> Any:
    with open(SOURCE_FILE, "w", encoding="utf-8") as handle:
        handle.write(request["source"])
    spec = importlib.util.spec_from_file_location("user_code", SOURCE_FILE)
    if spec is None or spec.loader is None:
        raise ImportError("加载不了源码")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return getattr(module, request["entry"])(**request["arguments"])


def main() -> None:
    os.makedirs(TMP_DIR, exist_ok=True)
    request = _read_request()
    os.environ.update(request["env"])
    out, err = io.StringIO(), io.StringIO()
    output: Any = None
    error: dict[str, str] | None = None
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            output = _call(request)
    except Exception as exc:  # 用户代码的异常都算 CODE_ERROR
        message = str(exc)[:MESSAGE_MAX_CHARS]
        error = {"code": "CODE_ERROR", "type": type(exc).__name__, "message": message}
        error["traceback"] = ""
    frame = {
        "v": 1,
        "status": "failed" if error else "succeeded",
        "output": None if error else output,
        "error": error,
        "stdout": _stream(out.getvalue()),
        "stderr": _stream(err.getvalue()),
        "analysis": None,
    }
    sys.stdout.buffer.write(json.dumps(frame, ensure_ascii=False).encode("utf-8"))
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
