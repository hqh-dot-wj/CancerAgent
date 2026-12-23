"""5.2 的容器参数：按池键生成 Engine API 的创建参数。

- 创建参数里没有任何租户数据：密钥、令牌、代码、参数、包、工作区都随 stdin 上的请求进沙箱
  （第 7 节，store-v1.md 8.2）。所以同一个池里的容器可以预先起好，谁取走都一样。
- 每个容器都有两个 tmpfs：/workspace 是当前目录，/pkg 放解开的包，不带包的执行里是空的。
- 不覆盖镜像的 Entrypoint 和 Cmd：运行器就是镜像的 ENTRYPOINT（5.3）。
- 不开 AutoRemove：容器一退出就删的话拿不到 OOMKilled；执行完先 inspect 再强删。
- 不加 --init：运行器是 1 号进程，自己回收子进程。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from app.sandbox.driver import POOL_LABEL, JsonValue
from runner.protocol import PACKAGE_DIR

RUNC = "runc"
RUNSC = "runsc"
RUNSC_EGRESS = "runsc-egress"
EGRESS_SUFFIX = "-egress"
EGRESS_MOUNT = "/run/egress.sock"

SANDBOX_UID = 65534  # nobody
SANDBOX_USER = f"{SANDBOX_UID}:{SANDBOX_UID}"
WORKSPACE_DIR = "/workspace"
PACKAGE_MB = 40  # /pkg 的大小：包解开后最多 32 MiB，留出目录和按页取整的余地
TMPFS_MODE = "0700"
BASE_ENV = ("HOME=/workspace", "TMPDIR=/workspace/tmp", "PYTHONDONTWRITEBYTECODE=1")
SANDBOX_HOSTNAME = "sandbox"
CPU_NANOS = 1_000_000_000  # 固定 1 核
PIDS_LIMIT = 64
MIB = 1024 * 1024


@dataclass(frozen=True, slots=True)
class PoolKey:
    """池键（5.5）：镜像、运行时、网络方式、资源档。"""

    image: str  # 本地镜像 ID，自检时按 RUNTIME_IMAGE 解析
    runtime: str  # HostConfig.Runtime：runsc、runsc-egress；开发模式都是 runc
    egress: bool  # 声明了域名的执行用的池，挂出口代理的 socket
    tier_mb: int

    @property
    def name(self) -> str:
        """日志、标签和 /readyz 里的写法，如 runsc/256；开发模式的出网池写成 runc-egress/256。"""
        mode = self.runtime
        if self.egress and not mode.endswith(EGRESS_SUFFIX):
            mode = f"{mode}{EGRESS_SUFFIX}"
        return f"{mode}/{self.tier_mb}"


def runtime_for(sandbox_runtime: str, *, egress: bool) -> str:
    """断网的用 runsc，声明了域名的用 runsc-egress；开发模式两种都用 runc（第 12 节）。"""
    if sandbox_runtime == RUNC:
        return RUNC
    return RUNSC_EGRESS if egress else RUNSC


def workspace_tmpfs(size_mb: int) -> str:
    """/workspace 和 /pkg 的挂载选项，只有大小不一样。"""
    return (
        f"rw,size={size_mb}m,noexec,nosuid,nodev,"
        f"uid={SANDBOX_UID},gid={SANDBOX_UID},mode={TMPFS_MODE}"
    )


def _host_config(key: PoolKey, *, workspace_mb: int, egress_socket: str) -> dict[str, JsonValue]:
    memory = key.tier_mb * MIB
    host: dict[str, JsonValue] = {
        "Runtime": key.runtime,
        "NetworkMode": "none",
        "IpcMode": "private",
        "ReadonlyRootfs": True,
        "Tmpfs": {
            WORKSPACE_DIR: workspace_tmpfs(workspace_mb),
            PACKAGE_DIR: workspace_tmpfs(PACKAGE_MB),
        },
        "Memory": memory,
        "MemorySwap": memory,  # 和 Memory 相等：不用 swap，tmpfs 也计入限额
        "NanoCpus": CPU_NANOS,
        "PidsLimit": PIDS_LIMIT,
        "CapDrop": ["ALL"],
        "SecurityOpt": ["no-new-privileges"],
        "Privileged": False,
        "Init": False,
        "AutoRemove": False,
        "LogConfig": {"Type": "none", "Config": {}},
    }
    if key.egress:
        # 只读挂出口代理的 socket，不挂别的宿主路径（M3.2 才会用到）
        host["Binds"] = [f"{egress_socket}:{EGRESS_MOUNT}:ro"]
    return host


def container_config(
    key: PoolKey, *, workspace_mb: int, egress_socket: str, labels: Mapping[str, str]
) -> dict[str, JsonValue]:
    """docker create 的参数。labels 是 managed_labels(...) 的结果，这里补上池键。"""
    return {
        "Image": key.image,
        "User": SANDBOX_USER,
        "Hostname": SANDBOX_HOSTNAME,
        "Env": list(BASE_ENV),
        "Labels": {**labels, POOL_LABEL: key.name},
        # 只开 stdin，不开 TTY；StdinOnce：attach 断开时关掉容器的 stdin
        "OpenStdin": True,
        "StdinOnce": True,
        "AttachStdin": False,
        "AttachStdout": False,
        "AttachStderr": False,
        "Tty": False,
        "HostConfig": _host_config(key, workspace_mb=workspace_mb, egress_socket=egress_socket),
    }
