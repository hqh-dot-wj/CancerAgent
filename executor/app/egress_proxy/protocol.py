"""沙箱出口代理和 executor 之间的约定（docs/design/executor-v1.md 6.1–6.3）。

代理（本包）和 executor（app/egress_client.py、组 env 的地方）都按这里的常量和数据形状来。
两个 Unix socket，路径在 ExecutorSettings 里：

- 沙箱侧 egress_sandbox_socket：挂进出网沙箱的 /run/egress.sock。沙箱里运行器的转发
  （runner/forward.py）监听 127.0.0.1:3128，把每个 TCP 连接原样接到这个 socket；代理在上面
  说 HTTP/1.1，只接受 CONNECT host:443，令牌在 Proxy-Authorization 里；
- 控制侧 egress_control_socket：只有 executor 能连（属主 egress、属组 executor、权限 0660）。
  一个连接一条命令：executor 写一行 JSON（以 \\n 结尾），代理回一行 JSON 后关掉连接。

命令：
- register：登记一次执行的授权。代理只存令牌的哈希；同一个 execution_id 再登记就整份替换；
  expires_at 已过的拒绝；
- revoke：撤销授权，关掉这次执行的所有在途隧道；没登记过的也回 ok；
- ping：代理活着就回 ok。executor 据此决定出网可不可用、要不要预热出网池。
"""

from __future__ import annotations

from typing import Literal, NotRequired, TypedDict

# 沙箱里的代理变量写成 http://exec:<令牌>@127.0.0.1:3128，大小写两套，NO_PROXY 置空（6.1）
PROXY_USER = "exec"
SANDBOX_PROXY_HOST = "127.0.0.1"
SANDBOX_PROXY_PORT = 3128
ALLOWED_PORT = 443  # 只接受 CONNECT host:443，别的端口 403

# 控制命令
CONTROL_LINE_MAX_BYTES = 64 * 1024  # 一行命令或回复连换行的上限
CONTROL_TIMEOUT_SECONDS = 2.0  # executor 连上、写完、读到回复的总时限

# 限额（6.2）
TUNNELS_PER_TOKEN = 8  # 每个令牌同时开着的隧道
BYTES_PER_TOKEN = 100 * 1024 * 1024  # 每个令牌两个方向合计的流量
IDLE_SECONDS = 30  # 隧道两个方向都没有数据这么久就断开
TUNNELS_TOTAL_DEFAULT = 256  # 全局隧道上限的默认值，代理的配置可以改


class RegisterCommand(TypedDict):
    op: Literal["register"]
    token_sha256: str  # 令牌按 ASCII 编码后的 SHA-256，小写 hex（EgressGrant.token_sha256）
    execution_id: str
    domains: list[str]  # 已按 6.3 规范化：小写 punycode 的主机名，或 *. 开头的一级通配
    expires_at: float  # Unix 时间：执行截止加 KILL_GRACE；到点代理自己作废，并关掉在途隧道


class RevokeCommand(TypedDict):
    op: Literal["revoke"]
    execution_id: str


class PingCommand(TypedDict):
    op: Literal["ping"]


type ControlCommand = RegisterCommand | RevokeCommand | PingCommand


class ControlReply(TypedDict):
    ok: bool
    error: NotRequired[str]  # 失败的原因，给 executor 记日志；不带令牌和哈希
