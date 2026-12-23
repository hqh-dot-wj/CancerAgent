"""沙箱出口代理的进程（docs/design/executor-v1.md 第 3 节、6.2）：python -m app.egress_proxy。

- 启动时建两个 Unix socket，路径上已有的 socket 文件先删掉，是别的文件就拒绝启动：
  - sandbox.sock 权限 0666：沙箱里的用户要能连，每个请求都要有效令牌；
  - control.sock 权限 0660，只有 executor 能连；配了 EGRESS_CONTROL_GROUP 才 chown 属组；
  - bind 时 umask 设成 0177，chmod 之前别人连不上；
- 收到 SIGTERM（或 SIGINT）：停止接新连接，关掉在途隧道，删掉两个 socket 文件，然后退出。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import socket
import stat
from collections.abc import Awaitable, Callable

from app.egress_proxy.config import ConfigError, ProxyConfig
from app.egress_proxy.control import ControlHandler
from app.egress_proxy.logs import SHUTDOWN, configure_logging
from app.egress_proxy.policy import AddressPolicy
from app.egress_proxy.protocol import CONTROL_LINE_MAX_BYTES
from app.egress_proxy.proxy import SandboxProxy
from app.egress_proxy.registry import Limits, Registry
from app.egress_proxy.request import HEAD_MAX_BYTES

logger = logging.getLogger(__name__)

type Handler = Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]

SANDBOX_SOCKET_MODE = 0o666
CONTROL_SOCKET_MODE = 0o660
BIND_UMASK = 0o177  # bind 出来先是 0600
STOP_GRACE_SECONDS = 5.0
STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT)
EXIT_STARTUP_FAILED = 1
EXIT_CONFIG_INVALID = 2


class StartupError(RuntimeError):
    """起不来：socket 路径上是别的文件、属组不存在。"""


def control_gid(group: str) -> int | None:
    """EGRESS_CONTROL_GROUP：空时不 chown；纯数字按 GID，否则按组名查。"""
    if not group:
        return None
    if group.isdigit():
        return int(group)
    import grp  # 只有 Unix 上有；纯函数的测试要在 Windows 上也能导入这个模块

    try:
        return grp.getgrnam(group).gr_gid
    except KeyError:
        raise StartupError(f"找不到组 {group}") from None


def remove_stale(path: str) -> None:
    """路径上已有的 socket 文件先删掉；是别的东西就不碰，拒绝启动。"""
    try:
        mode = os.lstat(path).st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(mode):
        raise StartupError(f"{path} 已存在，但不是 socket")
    os.unlink(path)


def bind_unix(path: str, mode: int, gid: int | None) -> socket.socket:
    remove_stale(path)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    previous = os.umask(BIND_UMASK)
    try:
        sock.bind(path)
    except OSError:
        sock.close()
        raise
    finally:
        os.umask(previous)
    try:
        if gid is not None:
            os.chown(path, -1, gid)
        os.chmod(path, mode)
    except OSError:
        sock.close()
        with contextlib.suppress(OSError):
            os.unlink(path)
        raise
    return sock


def remove_socket(path: str, inode: int) -> None:
    """只删自己建的那个 socket 文件。"""
    with contextlib.suppress(FileNotFoundError):
        info = os.lstat(path)
        if stat.S_ISSOCK(info.st_mode) and info.st_ino == inode:
            os.unlink(path)


class EgressProxy:
    """两个 Unix server 和它们共用的授权表。"""

    def __init__(
        self,
        config: ProxyConfig,
        *,
        registry: Registry,
        sandbox: SandboxProxy,
        control: ControlHandler | None = None,
    ) -> None:
        self.config = config
        self.registry = registry
        self._sandbox = sandbox
        self._control = control if control is not None else ControlHandler(registry)
        self._servers: list[asyncio.Server] = []
        self._sockets: list[tuple[str, int]] = []  # 路径和 inode

    async def start(self) -> None:
        gid = control_gid(self.config.control_group)
        try:
            await self._listen(
                self.config.sandbox_socket,
                self._sandbox.handle,
                mode=SANDBOX_SOCKET_MODE,
                limit=HEAD_MAX_BYTES,
            )
            await self._listen(
                self.config.control_socket,
                self._control.handle,
                mode=CONTROL_SOCKET_MODE,
                limit=CONTROL_LINE_MAX_BYTES,
                gid=gid,
            )
        except BaseException:
            await self.stop()
            raise

    async def _listen(
        self, path: str, handler: Handler, *, mode: int, limit: int, gid: int | None = None
    ) -> None:
        sock = bind_unix(path, mode, gid)
        self._sockets.append((path, os.lstat(path).st_ino))
        try:
            server = await asyncio.start_unix_server(handler, sock=sock, limit=limit)
        except BaseException:
            sock.close()
            raise
        self._servers.append(server)

    async def stop(self) -> None:
        """停止接新连接，关掉在途隧道和还没成隧道的连接，删掉 socket 文件。可以重复调。

        刚被内核接受、asyncio 还没来得及建传输的连接不归 server 管，随进程退出关掉。
        """
        servers, self._servers = self._servers, []
        for server in servers:
            server.close()
        self.registry.close_all(SHUTDOWN)
        for server in servers:
            server.close_clients()
        try:
            async with asyncio.timeout(STOP_GRACE_SECONDS):
                await asyncio.gather(*(server.wait_closed() for server in servers))
        except TimeoutError:
            for server in servers:
                server.abort_clients()
        sockets, self._sockets = self._sockets, []
        for path, inode in sockets:
            remove_socket(path, inode)


def build_proxy(config: ProxyConfig) -> EgressProxy:
    """生产的装配：系统解析器、直接连 TCP、默认的拒绝名单加 EGRESS_EXTRA_DENY_CIDRS。"""
    registry = Registry(Limits(tunnels_total=config.tunnels_total))
    policy = AddressPolicy(extra_deny=config.extra_deny_cidrs)
    return EgressProxy(config, registry=registry, sandbox=SandboxProxy(registry, policy=policy))


async def serve(proxy: EgressProxy) -> None:
    """起两个 server，等到 SIGTERM 或 SIGINT 再收尾。"""
    await proxy.start()
    stopping = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in STOP_SIGNALS:
        loop.add_signal_handler(signum, stopping.set)
    config = proxy.config
    logger.info(
        "沙箱出口代理已启动 sandbox=%s control=%s tunnels_total=%d extra_deny=%d",
        config.sandbox_socket,
        config.control_socket,
        config.tunnels_total,
        len(config.extra_deny_cidrs),
    )
    try:
        await stopping.wait()
    finally:
        await proxy.stop()
        for signum in STOP_SIGNALS:
            loop.remove_signal_handler(signum)
    logger.info("沙箱出口代理已停止")


def main() -> int:
    try:
        config = ProxyConfig.from_env(os.environ)
    except ConfigError as exc:
        configure_logging("INFO", json_output=False)
        logger.error("沙箱出口代理的配置不合规：%s", exc)
        return EXIT_CONFIG_INVALID
    configure_logging(config.log_level, json_output=config.log_json)
    try:
        asyncio.run(serve(build_proxy(config)))
    except (StartupError, OSError) as exc:
        logger.error("沙箱出口代理起不来：%s", exc)
        return EXIT_STARTUP_FAILED
    return 0
