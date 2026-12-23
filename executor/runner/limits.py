"""子进程的限额与隔离（5.4）：rlimit、seccomp、prctl。只在 Linux 上导入。

- rlimit：AS 取内存档的 80%，CPU 取超时加 1 秒，FSIZE 取 /workspace 的大小，
  NOFILE 256，NPROC 64，CORE 0。环境里的硬上限本来就更低时，取更低的那个；
- seccomp：装一个 BPF 过滤，execve、execveat 返回 EPERM；系统调用的架构和本机不一致时
  （比如 x86_64 上走 int 0x80 的 32 位调用）一律 EPERM，x86_64 上 x32 ABI 的调用也一样。
  只认 x86_64 和 aarch64，别的架构抛 LimitError，不跑用户代码；
- prctl：运行器把自己设成不可转储，子进程打不开它的 /proc/1/fd、/proc/1/mem。
"""

from __future__ import annotations

import ctypes
import errno
import math
import os
import resource
from dataclasses import dataclass

MIB = 1024 * 1024
AS_PERCENT = 80
PERCENT = 100
MS_PER_SECOND = 1000
CPU_GRACE_SECONDS = 1
NOFILE_LIMIT = 256
NPROC_LIMIT = 64

PR_SET_DUMPABLE = 4
PR_SET_SECCOMP = 22
PR_SET_NO_NEW_PRIVS = 38
SECCOMP_MODE_FILTER = 2

# classic BPF 的指令和 seccomp 的返回值（linux/filter.h、linux/seccomp.h）
BPF_LD_W_ABS = 0x20
BPF_JEQ_K = 0x15
BPF_JGE_K = 0x35
BPF_RET_K = 0x06
SECCOMP_RET_ALLOW = 0x7FFF0000
SECCOMP_RET_ERRNO = 0x00050000
SECCOMP_DATA_NR = 0  # struct seccomp_data 里 nr、arch 的偏移
SECCOMP_DATA_ARCH = 4
X32_SYSCALL_BIT = 0x40000000

Instruction = tuple[int, int, int, int]


class LimitError(Exception):
    """限额或隔离设不上。"""


@dataclass(frozen=True, slots=True)
class SyscallTable:
    audit_arch: int  # AUDIT_ARCH_*
    execve: int
    execveat: int
    has_x32: bool


SYSCALL_TABLES = {
    "x86_64": SyscallTable(audit_arch=0xC000003E, execve=59, execveat=322, has_x32=True),
    "aarch64": SyscallTable(audit_arch=0xC00000B7, execve=221, execveat=281, has_x32=False),
}


class SockFilter(ctypes.Structure):
    _fields_ = (
        ("code", ctypes.c_ushort),
        ("jt", ctypes.c_ubyte),
        ("jf", ctypes.c_ubyte),
        ("k", ctypes.c_uint),
    )


class SockFprog(ctypes.Structure):
    _fields_ = (("len", ctypes.c_ushort), ("filter", ctypes.POINTER(SockFilter)))


# ---------------------------------------------------------------- rlimit


def cpu_seconds(timeout_ms: int) -> int:
    """RLIMIT_CPU 的软上限：超时向上取整到秒，再加 1 秒。到了硬上限（再加 1 秒）就是 SIGKILL。"""
    return math.ceil(timeout_ms / MS_PER_SECOND) + CPU_GRACE_SECONDS


def rlimit_values(memory_mb: int, timeout_ms: int, fsize_bytes: int) -> dict[int, tuple[int, int]]:
    """各项 rlimit 的（软，硬）上限。"""
    cpu = cpu_seconds(timeout_ms)
    address_space = memory_mb * MIB * AS_PERCENT // PERCENT
    return {
        resource.RLIMIT_AS: (address_space, address_space),
        resource.RLIMIT_CPU: (cpu, cpu + 1),
        resource.RLIMIT_FSIZE: (fsize_bytes, fsize_bytes),
        resource.RLIMIT_NOFILE: (NOFILE_LIMIT, NOFILE_LIMIT),
        resource.RLIMIT_NPROC: (NPROC_LIMIT, NPROC_LIMIT),
        resource.RLIMIT_CORE: (0, 0),
    }


def _clamped(which: int, soft: int, hard: int) -> tuple[int, int]:
    """不放宽环境里已有的硬上限：已有的更低就取它。"""
    current = resource.getrlimit(which)[1]
    if current != resource.RLIM_INFINITY and current < hard:
        hard = current
    return min(soft, hard), hard


def apply_rlimits(memory_mb: int, timeout_ms: int, fsize_bytes: int) -> None:
    for which, (soft, hard) in rlimit_values(memory_mb, timeout_ms, fsize_bytes).items():
        try:
            resource.setrlimit(which, _clamped(which, soft, hard))
        except (OSError, ValueError) as exc:
            raise LimitError(f"设不上 rlimit {which}：{exc}") from exc


def filesystem_bytes(path: str) -> int:
    """path 所在文件系统的总大小；tmpfs 就是挂载时的 size。"""
    stats = os.statvfs(path)
    return stats.f_blocks * stats.f_frsize


def children_cpu_seconds() -> float:
    """已回收的子进程用掉的 CPU 时间（用户态加内核态）。"""
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


# ---------------------------------------------------------------- seccomp 与 prctl


def syscall_table(machine: str | None = None) -> SyscallTable:
    """本机（或 machine）的系统调用号；不认识的架构抛 LimitError。"""
    name = machine or os.uname().machine
    table = SYSCALL_TABLES.get(name)
    if table is None:
        raise LimitError(f"不认识的架构 {name}，装不了 seccomp 过滤")
    return table


def exec_filter(table: SyscallTable) -> list[Instruction]:
    """拒绝 execve、execveat 的 BPF 程序，每条是 (code, jt, jf, k)。

    0 读架构；1 架构不对就跳到最后一条；2 读调用号；接着逐项比较，命中就跳到最后一条；
    倒数第二条放行，最后一条返回 EPERM。
    """
    checks = [(BPF_JEQ_K, table.execve), (BPF_JEQ_K, table.execveat)]
    if table.has_x32:
        checks.insert(0, (BPF_JGE_K, X32_SYSCALL_BIT))
    program: list[Instruction] = [
        (BPF_LD_W_ABS, 0, 0, SECCOMP_DATA_ARCH),
        (BPF_JEQ_K, 0, len(checks) + 2, table.audit_arch),
        (BPF_LD_W_ABS, 0, 0, SECCOMP_DATA_NR),
    ]
    for done, (code, value) in enumerate(checks):
        program.append((code, len(checks) - done, 0, value))
    program.append((BPF_RET_K, 0, 0, SECCOMP_RET_ALLOW))
    program.append((BPF_RET_K, 0, 0, SECCOMP_RET_ERRNO | errno.EPERM))
    return program


def _prctl(option: int, arg2: int = 0, arg3: int = 0) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    prctl = libc.prctl
    prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
    prctl.restype = ctypes.c_int
    if prctl(option, arg2, arg3, 0, 0) != 0:
        raise LimitError(f"prctl({option}) 失败：{os.strerror(ctypes.get_errno())}")


def install_exec_filter() -> None:
    """给当前进程装上拒绝 execve、execveat 的过滤；之后 fork 出的进程都继承它，撤不掉。"""
    program = exec_filter(syscall_table())
    instructions = (SockFilter * len(program))(*(SockFilter(*item) for item in program))
    fprog = SockFprog(len(program), ctypes.cast(instructions, ctypes.POINTER(SockFilter)))
    _prctl(PR_SET_NO_NEW_PRIVS, 1)
    _prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, ctypes.addressof(fprog))


def set_dumpable(enabled: bool) -> None:
    """PR_SET_DUMPABLE：设成 False 后，同一用户的进程也打不开本进程的 /proc/<pid>/fd、mem。"""
    _prctl(PR_SET_DUMPABLE, int(enabled))
