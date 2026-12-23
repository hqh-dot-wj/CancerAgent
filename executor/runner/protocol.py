"""运行器和 executor 之间的协议（docs/design/executor-v1.md 5.4、5.7，store-v1.md 第 8 节）。

两边共用这里的常量和数据形状：运行器在沙箱里只用标准库，executor 在沙箱外读同一份。
- 请求：executor attach 之后在 stdin 上写一行 JSON，以 \\n 结尾。协议不依赖 stdin 的 EOF。
  带包、带工作区的执行，这一行里的 blocks 写着后面两块原始字节的长度，先包后工作区。
- 结果：运行器在 stdout 上写一个结果帧（一行 JSON）后退出；stderr 只放运行器自己的诊断。
  脚本的结果帧后面可以跟一块工作区快照，长度也写在 blocks 里。
- executor 不信结果帧：退出码、是否 OOM、耗时都以沙箱外看到的为准。帧缺失或不合协议记为
  RUNNER_ERROR。用户代码伪造结果帧，最多只能改自己这次执行的输出，而输出本来就由它决定。
"""

from __future__ import annotations

import re
from typing import Literal, NotRequired, TypedDict

PROTOCOL_VERSION = 1

RunnerKind = Literal["code", "function", "analyze", "script"]
KIND_CODE: RunnerKind = "code"
KIND_FUNCTION: RunnerKind = "function"
KIND_ANALYZE: RunnerKind = "analyze"
KIND_SCRIPT: RunnerKind = "script"  # 技能包里的脚本

DEFAULT_ENTRY = "main"
CTX_PARAMETER = "ctx"  # 函数工具入口的仅关键字参数，不进 schema

# 上限（5.4）
REQUEST_MAX_BYTES = 1024 * 1024  # 请求那一行连换行最多这么多个字节
REQUEST_WAIT_SECONDS = 600  # 运行器等请求最多 10 分钟，到点自己退出，由池补一个
OUTPUT_MAX_BYTES = 1024 * 1024  # 返回值序列化后的上限
STREAM_PREVIEW_BYTES = 64 * 1024  # stdout、stderr 各留的前缀
STREAM_TOTAL_MAX_BYTES = 8 * 1024 * 1024  # stdout、stderr 合计，超过就杀掉进程组
OUTPUT_MAX_DEPTH = 32
MAX_SAFE_INTEGER = 2**53 - 1  # 返回值里的整数在 ±(2^53−1) 之内
TRACEBACK_MAX_BYTES = 8 * 1024
ERROR_MESSAGE_MAX_CHARS = 2000
ERROR_TYPE_MAX_CHARS = 200  # 异常类名
KILL_GRACE_MS = 3000  # executor 在截止时间之后再等这么久，还没读完结果就 docker kill
SOURCE_MAX_BYTES = 256 * 1024  # 用户代码按 UTF-8 编码后的上限（4.3），运行器再查一次

# 包和工作区的上限（store-v1.md 3.5、8.4）
MIB = 1024 * 1024
PACKAGE_MAX_BYTES = 8 * MIB  # 制品（zip）
PACKAGE_UNPACKED_MAX_BYTES = 32 * MIB
PACKAGE_FILE_MAX_BYTES = 8 * MIB
PACKAGE_MAX_ENTRIES = 500  # 含目录
PACKAGE_MAX_RATIO = 100  # 每个条目的压缩比
SNAPSHOT_MAX_BYTES = 16 * MIB  # 工作区快照（tar.gz）
WORKSPACE_MAX_BYTES = 64 * MIB  # 工作区里全部文件的合计
WORKSPACE_MAX_FILES = 1000
WORKSPACE_MAX_DIRS = 1000
SCRIPT_MAX_ARGS = 64
SCRIPT_ARG_MAX_BYTES = 4 * 1024
SCRIPT_PATH_MAX_CHARS = 255

# 沙箱里的路径和结果描述符
WORKSPACE_DIR = "/workspace"
SOURCE_PATH = "/workspace/main.py"
PACKAGE_DIR = "/pkg"  # 包解开的地方；每次执行都重新解开
RESULT_FD = 3  # 子进程把结果写进这个描述符，不和用户的 stdout 混在一起

# 出网（6.1）：出口代理的 socket 只读挂在 EGRESS_SOCKET_PATH
# （app/sandbox/spec.py 的 EGRESS_MOUNT）；
# 运行器在 PROXY_HOST:PROXY_PORT 上转发（runner/forward.py），代理变量指向这里
# （和 app/egress_proxy/protocol.py 的 SANDBOX_PROXY_HOST、SANDBOX_PROXY_PORT 一致）
EGRESS_SOCKET_PATH = "/run/egress.sock"
PROXY_HOST = "127.0.0.1"
PROXY_PORT = 3128

# 运行器的退出码。只有 EXIT_FRAME 写了结果帧（帧后面跟一个 \n）；
# 其余都没有帧，executor 记为 RUNNER_ERROR，退出码只用来记日志
EXIT_FRAME = 0
EXIT_IDLE = 10  # 等请求超时，或者请求到来之前 stdin 就关了；由池补一个新的
EXIT_BAD_REQUEST = 11  # 请求不合协议
EXIT_SETUP_FAILED = 12  # 隔离或工作目录设不起来（prctl、rlimit、seccomp），拒绝执行

# 错误码（5.7，store-v1.md 8.1）。前六个由运行器判定，executor 也可能给出 TIMEOUT、MEMORY_LIMIT；
# PACKAGE_INVALID（发来的包、工作区不合规或者超限，用户代码没有运行）、WORKSPACE_TOO_LARGE
# （脚本跑完以后工作区超限）由运行器判定，子进程报不出来，sha256 不符的 PACKAGE_INVALID 由
# executor 给；其余只由 executor 给
CODE_ERROR = "CODE_ERROR"
TIMEOUT = "TIMEOUT"
MEMORY_LIMIT = "MEMORY_LIMIT"
RESOURCE_LIMIT = "RESOURCE_LIMIT"
OUTPUT_TOO_LARGE = "OUTPUT_TOO_LARGE"
OUTPUT_INVALID = "OUTPUT_INVALID"
SANDBOX_BUSY = "SANDBOX_BUSY"
SANDBOX_ERROR = "SANDBOX_ERROR"
RUNNER_ERROR = "RUNNER_ERROR"
ISOLATION_UNAVAILABLE = "ISOLATION_UNAVAILABLE"
PACKAGE_INVALID = "PACKAGE_INVALID"
WORKSPACE_TOO_LARGE = "WORKSPACE_TOO_LARGE"
RUNTIME_UNAVAILABLE = "RUNTIME_UNAVAILABLE"
RUNNER_ERROR_CODES = frozenset(
    {CODE_ERROR, TIMEOUT, MEMORY_LIMIT, RESOURCE_LIMIT, OUTPUT_TOO_LARGE, OUTPUT_INVALID}
)
BUNDLE_ERROR_CODES = frozenset({PACKAGE_INVALID, WORKSPACE_TOO_LARGE})
RETRYABLE_ERROR_CODES = frozenset({SANDBOX_BUSY, SANDBOX_ERROR})

# 密钥名（第 7 节）：大写，不能和基础变量重名。函数工具的配置项名转大写后就是它
SECRET_NAME_PATTERN = re.compile(r"[A-Z][A-Z0-9_]{0,63}")
SECRET_MIN_LENGTH = 8
RESERVED_ENV_NAMES = frozenset(
    {
        "HOME",
        "PATH",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "NO_PROXY",
        "ALL_PROXY",
        "OPENBLAS_NUM_THREADS",
        "OMP_NUM_THREADS",
        "GLIBC_TUNABLES",  # 同 LD_*，子进程启动时影响动态链接器
    }
)
# PYTHON*：解释器的开关；LD_*：动态链接器的开关（LD_PRELOAD、LD_LIBRARY_PATH），子进程启动时就生效
RESERVED_ENV_PREFIXES = ("PYTHON", "LD_")


def secret_name_allowed(name: str) -> bool:
    """密钥名合规：符合 SECRET_NAME_PATTERN，不是基础变量，不以 PYTHON、LD_ 开头。

    代理变量按大写比较。
    """
    if SECRET_NAME_PATTERN.fullmatch(name) is None:
        return False
    return name not in RESERVED_ENV_NAMES and not name.startswith(RESERVED_ENV_PREFIXES)


# 代理变量（6.1，M3.2 用）：executor 组 env 时和密钥放在一起，大小写两套
PROXY_ENV_NAMES = frozenset(
    {"HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy"}
)


def env_name_allowed(name: str) -> bool:
    """请求里 env 的名字合规：是合规的密钥名，或者是代理变量。"""
    return name in PROXY_ENV_NAMES or secret_name_allowed(name)


# 脚本的环境变量（store-v1.md 8.2），运行器设；配置和密钥不能用这个前缀
SCRIPT_ENV_PREFIX = "AGENTPKG_"
ENV_SKILL_DIR = "AGENTPKG_SKILL_DIR"
ENV_WORKSPACE = "AGENTPKG_WORKSPACE"
ENV_IDEMPOTENCY_KEY = "AGENTPKG_IDEMPOTENCY_KEY"


class RunnerLimits(TypedDict):
    timeout_ms: int
    memory_mb: int
    output_bytes: int  # 下面三项是 executor 的固定值，不由平台传
    stream_bytes: int
    stream_total_bytes: int


class BlockSizes(TypedDict):
    """请求那一行后面两块原始字节的长度，没有的为 0。"""

    package: int
    workspace: int


class RunnerRequest(TypedDict):
    """stdin 上的那一行。env 由 executor 组好：密钥，以及出网的执行的代理变量；脚本再加配置。

    redact、egress 是 M3.2 加的，缺省时分别是空列表和 false（运行器读请求时补上）；
    script、args、blocks 只有带包的执行才写，运行器读请求时补上空值。
    """

    v: int
    kind: RunnerKind
    source: str
    entry: str
    arguments: dict[str, object]
    config: dict[str, object]  # 代码节点为空对象
    idempotency_key: str  # 取 ExecuteRequest.request_id
    env: dict[str, str]
    limits: RunnerLimits
    redact: list[str]  # 脱敏名单：这次的全部密钥值和出网令牌，只随 stdin 走（第 7 节）
    egress: bool  # 声明了域名的执行：运行器起 127.0.0.1:3128 的转发（6.1）
    script: NotRequired[str]  # script：技能目录里的脚本，如 scripts/publish.py
    args: NotRequired[list[str]]  # script：命令行参数
    blocks: NotRequired[BlockSizes]


class StreamCapture(TypedDict):
    text: str  # 前 stream_bytes 个字节，按 UTF-8 解码，坏字节换成 U+FFFD；先脱敏后截断
    truncated: bool
    total_bytes: int  # 用户代码实际写出的字节数


class RunnerFailure(TypedDict):
    code: str  # RUNNER_ERROR_CODES 之一
    type: str  # 异常类名，没有时为空；最多 ERROR_TYPE_MAX_CHARS 个字符
    message: str  # 脱敏后最多 ERROR_MESSAGE_MAX_CHARS 个字符
    traceback: str  # 只含用户代码的帧，脱敏后最多 TRACEBACK_MAX_BYTES


class ParameterInfo(TypedDict):
    name: str
    keyword_only: bool
    has_default: bool
    default: NotRequired[object]  # 默认值能转成 JSON 时才有
    schema: NotRequired[dict[str, object]]  # 按类型注解推出来的，推不出来时没有
    description: str  # docstring 里 Args 一段的说明，没有时为空


class AnalysisInfo(TypedDict):
    found: bool  # 入口存在且可以调用
    is_async: bool
    parameters: list[ParameterInfo]  # 不含 ctx
    takes_ctx: bool
    has_var_args: bool
    has_positional_only: bool
    summary: str  # docstring 的第一段


class ChangeInfo(TypedDict):
    """工作区里变了的一个文件，按执行前后的大小和 sha256 得出。"""

    path: str
    size: int  # 删除的为 0
    kind: Literal["added", "modified", "deleted"]


class ResultBlocks(TypedDict):
    """结果那一行后面的原始字节的长度，没有时为 0。"""

    workspace: int


class RunnerResult(TypedDict):
    """stdout 上的结果帧。后三项只有脚本才有。"""

    v: int
    status: Literal["succeeded", "failed"]
    output: dict[str, object] | None  # 成功时是对象；analyze 为 None
    error: RunnerFailure | None
    stdout: StreamCapture
    stderr: StreamCapture
    analysis: AnalysisInfo | None  # 只有 analyze 才有
    exit_code: NotRequired[int | None]  # 脚本自己退出时的退出码；被杀、没跑起来时为空
    changes: NotRequired[list[ChangeInfo]]  # 按路径排序
    blocks: NotRequired[ResultBlocks]
