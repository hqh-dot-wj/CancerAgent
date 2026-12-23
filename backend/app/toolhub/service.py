"""toolhub 对其他模块的唯一接口（docs/design/agent-v1.md 第 7 节；toolhub-v1.md 第 7.3、8 节；
技能见 store-v1.md 第 10 节）。

runtime 和 agent 只经这里调 toolhub：数据类、ToolhubService 协议、构造和关停函数，
代码节点经 run_code 调 executor（executor-v1.md 8.3），runtime 不直接连 executor；
线上版本引用的登记表，步骤详情里显示地址用的 url_hint（去掉查询串、片段和长路径段），
以及请用户确认前校验参数用的 validate_arguments、技能脚本另用的 script_problem（和 call_operation
里用的是同一份规则）。
字段名是约定，改了要同步 agent-v1.md 第 7 节和 tests/contract/test_toolhub_service_contract.py。

实现在 app/toolhub/execution/（B2）：runtime 调用时不在请求事务里，每个方法自己开只读的短会话；
整个过程不抛业务异常，结果都放在返回值里，只有程序错误才抛出去，由 runtime 记成 INTERNAL_ERROR。
后台接口用请求的会话，不经过这个对象。
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.crypto import EnvelopeCipher
from app.core.redis import RedisManager
from app.core.storage import S3StorageClient
from app.core.telemetry import TelemetryManager
from app.iam.ports import GrantStore
from app.iam.principal import Principal
from app.toolhub.enums import CallErrorCode
from app.toolhub.execution.schemas import validate_arguments
from app.toolhub.execution.secrets import url_hint
from app.toolhub.references import (
    ToolhubReference,
    ToolhubReferenceRegistry,
    ToolhubReferenceSource,
)
from app.toolhub.skills.arguments import script_problem
from app.toolhub.skills.names import (
    ACTIVATE_SKILL,
    READ_SKILL_FILE,
    RUN_SKILL_SCRIPT,
    SKILL_FUNCTION_NAMES,
)

__all__ = [
    "ACTIVATE_SKILL",
    "CONFIRMATION_REQUIRED",
    "READ_SKILL_FILE",
    "RUN_SKILL_SCRIPT",
    "SKILL_FUNCTION_NAMES",
    "BindingIssue",
    "CodeCall",
    "CodeCallResult",
    "HttpCall",
    "HttpCallResult",
    "OperationDescriptor",
    "SkillDescriptor",
    "SkillExport",
    "SkillImport",
    "SkillInputFile",
    "SkillOutputFile",
    "SkillScript",
    "StreamText",
    "ToolCallContext",
    "ToolCallResult",
    "ToolhubDeps",
    "ToolhubReference",
    "ToolhubReferenceRegistry",
    "ToolhubReferenceSource",
    "ToolhubService",
    "build_toolhub_service",
    "close_toolhub_service",
    "install_toolhub_service",
    "installed_toolhub_service",
    "script_problem",
    "url_hint",
    "validate_arguments",
]

logger = logging.getLogger(__name__)

HttpMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
HttpBodyKind = Literal["none", "json", "form", "text"]

# 操作没有执行，要先请用户确认（ToolCallContext.confirmed）；runtime 看到它转成待确认，不当失败
CONFIRMATION_REQUIRED: str = CallErrorCode.CONFIRMATION_REQUIRED.value


@dataclass(frozen=True, slots=True)
class OperationDescriptor:
    """绑定里一项可调用的操作，字段都取自已复核的定义（toolhub-v1.md 8.2）。"""

    binding_id: str
    operation: str  # 工具里的名字
    function_name: str  # 给模型的函数名，^[a-zA-Z][a-zA-Z0-9_]{0,63}$，同一个智能体内唯一
    title: str
    description: str
    input_schema: Mapping[str, Any]
    output_schema: Mapping[str, Any] | None  # 根不是对象的已包成 {"value": …}
    side_effect: bool  # 管理员标记的外部副作用
    requires_confirmation: bool  # side_effect 为真，或绑定设了需确认
    timeout_ms: int  # 工具的单次调用上限
    tool_name: str = ""  # 工具的显示名（installed_tool.name），确认卡片上显示「工具名 / 操作名」


@dataclass(frozen=True, slots=True)
class BindingIssue:
    """check_bindings 的一个问题。

    code 是 agent-v1.md 第 4 节资源类里 TOOL_、CREDENTIAL_ 开头的问题码。
    """

    binding_id: str
    operation: str | None
    code: str


@dataclass(frozen=True, slots=True)
class ToolCallContext:
    """一次调用的上下文，runtime 构造。"""

    run_id: str
    step_id: str
    node_path: str  # 节点 id，容器内加序号，如 "loop1/3/fetch"
    call_id: str  # 模型给的调用 id；工具节点固定为 "node"
    idempotency_key: str  # 由 run_id、node_path、call_id 算出，重试沿用同一个
    user_id: str  # 发起运行的人
    agent_id: str
    agent_version_id: str | None  # 调试运行为 None
    deadline: float  # time.monotonic() 的截止时刻：整次运行的剩余时间
    # 技能会话（store-v1.md 10.1）：一个步骤的一次尝试，工作区按它存；不带技能的调用为空串
    session_key: str = ""
    # 用户已经批准了这次调用。要确认的操作没有它不执行，交回 CONFIRMATION_REQUIRED
    confirmed: bool = False


@dataclass(frozen=True, slots=True)
class ToolCallResult:
    status: Literal["succeeded", "failed", "timeout"]
    text: str  # 已截断到平台上限，没有加「工具返回的数据」标记（runtime 加）
    data: Mapping[str, Any] | None  # 结构化内容；根不是对象的已包成 {"value": …}
    error_code: str | None  # 参数不合法时为 TOOL_ARGUMENTS_INVALID
    error_message: str | None
    elapsed_ms: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class HttpCall:
    """HTTP 请求节点渲染后的请求（toolhub-v1.md 8.6）。"""

    method: HttpMethod
    url: str  # 渲染后的地址；模板里写的查询串已编码，留在这里
    # 节点 query 字段的名值对，未编码，可以同名；toolhub 编码后追加
    query: tuple[tuple[str, str], ...]
    headers: tuple[tuple[str, str], ...]  # 渲染后的值；含 CR、LF 的由 toolhub 拒绝（HTTP_FAILED）
    body: bytes | None  # 渲染并编码后的请求体
    body_kind: HttpBodyKind
    credential_id: str | None
    timeout_ms: int  # 节点配置，默认 10000，上限 60000


@dataclass(frozen=True, slots=True)
class HttpCallResult:
    status: Literal["succeeded", "failed", "timeout"]  # 拿到响应就是 succeeded，含非 2xx
    status_code: int | None
    headers: Mapping[str, str]  # 小写名，去掉 set-cookie，多个值用 ", " 合并
    body: str  # 解码后的文本；二进制换成占位
    json: Mapping[str, Any] | None  # 根是对象的 JSON 才有
    error_code: str | None  # HTTP_FAILED、HTTP_TARGET_NOT_ALLOWED、REPUBLISH_REQUIRED
    error_message: str | None
    elapsed_ms: int


@dataclass(frozen=True, slots=True)
class StreamText:
    """代码的 stdout 或 stderr：executor 给的前 64 KiB，已脱敏。"""

    text: str
    truncated: bool
    total_bytes: int  # 用户代码实际写出的字节数


@dataclass(frozen=True, slots=True)
class CodeCall:
    """代码节点的一次执行（executor-v1.md 8.3）。"""

    source: str
    arguments: Mapping[str, Any]  # {输入名: 值}，按 main 的参数传
    timeout_ms: int  # 节点配置；实际取它和 ctx.deadline 剩余时间中较小的那个
    memory_mb: int = 256


@dataclass(frozen=True, slots=True)
class CodeCallResult:
    status: Literal["succeeded", "failed", "timeout"]
    output: Mapping[str, Any] | None  # main 的返回值，成功时是对象
    error_code: str | None  # executor 的错误码（executor-v1.md 5.7），连不上时为 SANDBOX_ERROR
    error_message: str | None
    traceback: str | None  # 只含用户代码的帧
    stdout: StreamText
    stderr: StreamText
    elapsed_ms: int


# ---------------------------------------------------------------- 技能（store-v1.md 第 10 节）


@dataclass(frozen=True, slots=True)
class SkillScript:
    """技能的一个可以运行的脚本：operation 就是 call_operation 的操作名（脚本名）。

    descriptor 的 function_name 一律是 run_skill_script，input_schema 是 {args, files}。
    """

    path: str  # 技能目录下的相对路径，如 scripts/render.py
    descriptor: OperationDescriptor


@dataclass(frozen=True, slots=True)
class SkillDescriptor:
    """一个技能绑定，内容取现在装着的版本。"""

    binding_id: str
    name: str  # SKILL.md 的 name：给模型的枚举，同一个节点里不能重复
    description: str
    package_id: str
    version: str
    tool_name: str  # 工具的显示名
    scripts: tuple[SkillScript, ...]  # 现在能调用的，按清单里的顺序；可以没有


@dataclass(frozen=True, slots=True)
class SkillInputFile:
    """要写进工作区 inputs/ 的文件。runtime 按 run_file 的记录给，不取自用户或模型的输入。"""

    name: str  # 可以带目录，如 reports/a.xlsx
    object_key: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class SkillImport:
    status: Literal["succeeded", "failed"]
    paths: tuple[str, ...]  # 和传入的文件一一对应，工作区里的相对路径，如 inputs/reports/a.xlsx
    error_code: str | None = None
    error_message: str | None = None


@dataclass(frozen=True, slots=True)
class SkillOutputFile:
    """从工作区 outputs/ 取出的一个文件，已经写进对象存储；runtime 据此记 run_file。"""

    id: str  # rf_…
    name: str  # 相对 outputs/ 的路径
    mime_type: str  # 按扩展名定，认不出的是 application/octet-stream
    size: int
    sha256: str
    object_key: str  # runs/{run_id}/files/{id}


@dataclass(frozen=True, slots=True)
class SkillExport:
    status: Literal["succeeded", "failed"]
    files: tuple[SkillOutputFile, ...]  # 按路径排；没跑过脚本、没有产出时为空
    skipped: int = 0  # 超过每个步骤的文件数上限、没有取出的个数
    error_code: str | None = None
    error_message: str | None = None


class ToolhubService(Protocol):
    async def describe_bindings(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, tuple[OperationDescriptor, ...]]:
        """{binding_id: 可调用的操作}；不属于 agent_id 的绑定不出现，调用方当作不存在。

        技能的绑定给空元组：脚本不直接当函数交给模型，见 describe_skills。
        """
        ...

    async def check_bindings(
        self, agent_id: str, refs: Sequence[tuple[str, str | None]], principal: Principal
    ) -> list[BindingIssue]:
        """refs 是 (binding_id, operation)；operation 为 None 时按绑定整体查：智能体节点、技能。"""
        ...

    async def call_operation(
        self, binding_id: str, operation: str, arguments: Mapping[str, Any], ctx: ToolCallContext
    ) -> ToolCallResult:
        """现在的定义要确认（同描述里的 requires_confirmation）、ctx.confirmed 又为假的，不执行，
        error_code 是 CONFIRMATION_REQUIRED；参数不合法的先报 TOOL_ARGUMENTS_INVALID。

        技能的脚本也从这里调：operation 是脚本名，arguments 是 {args, files}，
        ctx 要带 session_key。

        脚本跑完了就是 succeeded，退出码不是 0 也一样。text 是交给模型的结果；data 是 {exit_code,
        stdout, stderr, stdout_truncated, stderr_truncated, changes: [{path, size, kind}],
        changes_truncated}，kind 是 added、modified、deleted。
        """
        ...

    async def check_http_target(
        self, url: str, *, agent_id: str | None = None, credential_id: str | None = None
    ) -> str | None:
        """发布时查 HTTP 请求节点的地址模板（8.5）：只看第一个占位符之前写死的部分，不解析域名。

        返回问题码，None 表示允许；给了 credential_id 时顺带查凭据属于这个智能体、源一致。
        """
        ...

    async def http_request(self, call: HttpCall, ctx: ToolCallContext) -> HttpCallResult: ...

    async def run_code(self, call: CodeCall, ctx: ToolCallContext) -> CodeCallResult:
        """在 executor 的沙箱里跑一次代码节点；不抛业务异常，结果都在返回值里。"""
        ...

    async def describe_skills(
        self, agent_id: str, binding_ids: Sequence[str]
    ) -> Mapping[str, SkillDescriptor]:
        """{binding_id: 技能}：只有指向技能的绑定；别的类型、不属于 agent_id 的不出现。

        停用、吊销、缺配置的也给出，能不能用由 check_bindings 判断。
        """
        ...

    async def activate_skill(self, binding_id: str, ctx: ToolCallContext) -> ToolCallResult:
        """text 是 SKILL.md 去掉 frontmatter 的正文，没有转义、没有加标记（runtime 加）；
        data 是 {files: [技能目录下的相对路径]}。读的是平台存着的版本，不经过 executor。"""
        ...

    async def read_skill_file(
        self, binding_id: str, path: str, ctx: ToolCallContext
    ) -> ToolCallResult:
        """path 是技能目录下的相对路径，或者 /workspace/ 开头的工作区路径。

        text 是文本文件的前 32 KiB，超出时 truncated 为真；二进制文件只写类型和大小。
        路径不合规、文件不存在按 TOOL_ARGUMENTS_INVALID 返回，交回模型。
        """
        ...

    async def import_skill_files(
        self, files: Sequence[SkillInputFile], ctx: ToolCallContext
    ) -> SkillImport:
        """技能节点的输入文件写进工作区的 inputs/，在第一次执行前调一次；重名的加序号。"""
        ...

    async def export_skill_files(self, ctx: ToolCallContext) -> SkillExport:
        """节点成功结束时调一次：取出工作区 outputs/ 下的文件，写进对象存储。"""
        ...

    async def release_skill_sessions(self, run_id: str) -> None:
        """运行到了终态时调：这次运行的工作区再留 24 小时给执行详情看，之后由清理任务删。"""
        ...


type GrantStoreFactory = Callable[[AsyncSession], GrantStore]


@dataclass(frozen=True, slots=True)
class ToolhubDeps:
    """构造 ToolhubService 的依赖。

    api 启动时装配一份挂到 app.state.toolhub_service，worker 各自一份。
    """

    settings: Settings
    session_factory: async_sessionmaker[AsyncSession]
    cipher: EnvelopeCipher
    grant_store_factory: GrantStoreFactory  # 查发布人对工具有没有 use（check_bindings）
    # 限流、去重键，没有时按进程内算；技能会话的锁，没有时技能的工作区用不了
    redis_mgr: RedisManager | None = None
    telemetry: TelemetryManager | None = None
    # 包的制品、技能的工作区和文件；没有时从仓库装的工具用不了
    storage: S3StorageClient | None = None


def build_toolhub_service(deps: ToolhubDeps) -> ToolhubService:
    """装配 runtime 和 agent 用的 ToolhubService。"""
    # 在函数里导入：实现依赖本模块的数据类
    from app.toolhub.execution.service_impl import ToolhubServiceImpl

    return ToolhubServiceImpl(deps)


def install_toolhub_service(state: Any, deps: ToolhubDeps) -> ToolhubService:
    """api 启动时挂到 app.state.toolhub_service：运行时和智能体的发布校验共用这一份。

    函数工具的执行器、装包用的几样依赖另挂到 app.state.toolhub_functions、toolhub_packages，
    给后台接口用。
    """
    service = build_toolhub_service(deps)
    state.toolhub_service = service
    # 后台的试运行、analyze、发布用（executor-v1.md 10.2、10.6）；同一个 executor 客户端
    state.toolhub_functions = getattr(service, "functions", None)
    # 仓库、运行环境和制品（store-v1.md 第 7 节）；和调用共用一份制品缓存
    state.toolhub_packages = getattr(service, "packages", None)
    if deps.telemetry is not None and deps.settings.toolhub_store_enabled:
        # 同步在 worker 里跑，它的指标由 api 在抓取时从库里读（store-v1.md 6.2）
        from app.toolhub.store_client.metrics import install_store_metrics

        install_store_metrics(deps.telemetry, deps.settings, deps.session_factory)
    return service


def installed_toolhub_service(state: Any) -> ToolhubService | None:
    """取 app.state 上的那一份；没装配（不校验配置启动的测试应用）时为 None。"""
    service: ToolhubService | None = getattr(state, "toolhub_service", None)
    return service


async def close_toolhub_service(state: Any) -> None:
    """api 关停时调用：关掉 HTTP 请求节点的客户端和 MCP 连接池。出错只记日志，不挡后面的收尾。"""
    from app.toolhub.execution.service_impl import ToolhubServiceImpl

    service = getattr(state, "toolhub_service", None)
    if not isinstance(service, ToolhubServiceImpl):
        return
    try:
        await service.aclose()
    except Exception:
        logger.warning("关停时没能关掉 toolhub 的连接", exc_info=True)
