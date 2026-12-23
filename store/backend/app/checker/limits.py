"""检查进程给自己设的限额（docs/design/store-v1.md 4.6）：内存、CPU 时间、单个文件的大小。

外部扫描器由检查进程启动，继承同样的限额，每个进程各算各的；整个容器的总量由部署时的限制管。

内存限的是 RLIMIT_DATA，不是 RLIMIT_AS：gitleaks 是 Go 程序，启动时先预留几 GiB 的地址空间，限 AS
它起不来。DATA 只算可写的私有内存，正好是真正会用掉的部分。
"""

from __future__ import annotations

import sys

if sys.platform == "linux":
    import resource

MEMORY_MAX_BYTES = 1024 * 1024 * 1024
# 包解开后单个文件不超过 8 MiB，扫描器的报告也远小于这个数
FILE_MAX_BYTES = 64 * 1024 * 1024


def apply_limits(cpu_seconds: int) -> None:
    """只在 Linux 上有效；开发用的 Windows、macOS 上靠总时限兜底。"""
    if sys.platform == "linux":
        wanted = {
            resource.RLIMIT_DATA: MEMORY_MAX_BYTES,
            resource.RLIMIT_CPU: cpu_seconds,
            resource.RLIMIT_FSIZE: FILE_MAX_BYTES,
        }
        for kind, value in wanted.items():
            _, hard = resource.getrlimit(kind)
            # 环境里的硬上限更低时用它的：普通用户提不回去
            limit = value if hard == resource.RLIM_INFINITY else min(value, hard)
            resource.setrlimit(kind, (limit, limit))
