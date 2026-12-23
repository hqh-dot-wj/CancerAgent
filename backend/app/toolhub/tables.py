"""工具中心的六张表（docs/design/toolhub-v1.md 第 2 节）。迁移 0011 建表，0012 加函数工具的列，
0013 加仓库装的包，约束名和这里一致。函数工具的草稿、版本两张表在 function_tables.py，仓库目录在
store_tables.py，已安装的版本在 package_tables.py。

- installed_tool：注册的工具。完整地址和凭据都信封加密（server_url_enc、secret_enc，AAD 见 2.6），
  明文只有 server_origin 和脱敏提示。函数工具（executor-v1.md 10.1）没有地址、认证和同步，
  secret_enc 存密钥配置（一个 JSON 对象），提示在 secret_hints；
- tool_operation：工具的操作。current_* 是服务最近一次返回的定义，approved_* 是复核过的，
  模型和画布只看后者；
- tool_binding、tool_binding_operation：把工具挂到智能体上。agent_id 不设外键：toolhub 不认识
  agent 的表；
- http_credential：HTTP 请求节点的凭据，按智能体保存，只附在发往 allowed_origin 的请求上；
- egress_rule：HTTP 请求节点的出网白名单。

外键：操作随工具删（CASCADE），绑定的操作随绑定删（CASCADE）；绑定挡住工具的删除（RESTRICT），
删工具时由服务层先删绑定（7.3：线上版本都没引用时连同绑定一起删）。
枚举列、取值范围、成对出现的列都写成 CHECK 约束，库里不会出现代码不认识的值。
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base, TimestampMixin, VersionedMixin
from app.core.utils import utcnow
from app.core.utils.ids import new_prefixed_id
from app.toolhub.enums import (
    AuthKind,
    CredentialMode,
    EgressScheme,
    HttpCredentialKind,
    ReviewStatus,
    SideEffectSource,
    SyncStatus,
    ToolSource,
    ToolStatus,
    ToolType,
)

# 可空的 JSONB 列：Python 的 None 存成 SQL 的 NULL，不是 JSON 的 null。否则 approved_definition
# 写 None 时撞 ck_tool_operation_approved_pair，「IS NULL」的查询也查不到
NULLABLE_JSONB = JSONB(none_as_null=True)

# ID 前缀（new_prefixed_id 拼成 tool_…、bind_…、hcred_…、egr_…）
TOOL_ID_PREFIX = "tool"
BINDING_ID_PREFIX = "bind"
HTTP_CREDENTIAL_ID_PREFIX = "hcred"
EGRESS_RULE_ID_PREFIX = "egr"

# 列宽，schemas 也按它们限长
ID_MAX_LENGTH = 64
TOOL_NAME_MAX_LENGTH = 50
TOOL_DESCRIPTION_MAX_LENGTH = 500
ORIGIN_MAX_LENGTH = 255
SECRET_HINT_MAX_LENGTH = 128
ERROR_MAX_LENGTH = 512
PROTOCOL_VERSION_MAX_LENGTH = 16
PACKAGE_ID_MAX_LENGTH = 165
PACKAGE_VERSION_MAX_LENGTH = 64
OPERATION_NAME_MAX_LENGTH = 128
DEFINITION_HASH_LENGTH = 64
ALIAS_MAX_LENGTH = 16
FUNCTION_NAME_MAX_LENGTH = 64
HTTP_CREDENTIAL_NAME_MAX_LENGTH = 50
HEADER_NAME_MAX_LENGTH = 64
HOST_MAX_LENGTH = 253
PATH_PREFIX_MAX_LENGTH = 255
NOTE_MAX_LENGTH = 200

# 取值范围（2.1、2.3）
TIMEOUT_MS_DEFAULT = 30_000
TIMEOUT_MS_MIN = 1_000
TIMEOUT_MS_MAX = 300_000
MAX_CONCURRENCY_DEFAULT = 10
MAX_CONCURRENCY_MIN = 1
MAX_CONCURRENCY_MAX = 100
RATE_LIMIT_DEFAULT = 120
RATE_LIMIT_MIN = 1
RATE_LIMIT_MAX = 6_000
AUTH_HEADERS_MAX = 5
PORT_MIN = 1
PORT_MAX = 65_535

# 数量上限：每个服务最多取 200 个操作（3.4）；一个绑定最多启用 50 个操作、一个智能体最多 20 个
# 绑定（7.1）；白名单最多 500 条（9.2）
OPERATIONS_PER_TOOL_MAX = 200
BINDING_OPERATIONS_MAX = 50
BINDINGS_PER_AGENT_MAX = 20
EGRESS_RULES_MAX = 500

# MCP 的 tool name（2.2）；「.」「..」另外拒绝：它们放进 URL 路径会被当成目录
OPERATION_NAME_PATTERN = r"^[A-Za-z0-9_.-]{1,128}$"
RESERVED_OPERATION_NAMES = frozenset({".", ".."})
# 函数名前缀（2.3）：小写字母开头，不以 _ 结尾，最长 16 位
ALIAS_PATTERN = r"^[a-z](?:[a-z0-9_]{0,14}[a-z0-9])?$"
# 给模型的函数名（7.2、agent-v1.md 第 7 节）
FUNCTION_NAME_PATTERN = r"^[a-zA-Z][a-zA-Z0-9_]{0,63}$"


def enum_check(column: str, values: type[StrEnum]) -> str:
    """枚举取值写成 CHECK 约束，库里不会出现代码不认识的值。"""
    quoted = ", ".join(f"'{member.value}'" for member in values)
    return f"{column} IN ({quoted})"


def _between(column: str, low: int, high: int) -> str:
    return f"{column} BETWEEN {low} AND {high}"


# headers 时 1–5 个请求头名，其余为空数组。AND 的求值顺序不固定，不是数组时
# jsonb_array_length 会直接报错，所以用 CASE 先判类型
_AUTH_HEADER_NAMES_CHECK = (
    "CASE WHEN jsonb_typeof(auth_header_names) <> 'array' THEN false "
    "WHEN auth_kind = 'headers' "
    f"THEN jsonb_array_length(auth_header_names) BETWEEN 1 AND {AUTH_HEADERS_MAX} "
    "ELSE jsonb_array_length(auth_header_names) = 0 END"
)
# MCP 工具一定有地址；M3、M4 的包没有
_MCP_SERVER_CHECK = (
    "type <> 'mcp' OR (server_origin IS NOT NULL AND server_url_enc IS NOT NULL "
    "AND server_url_hint IS NOT NULL)"
)
# 复核状态和复核过的定义要对得上（3.4 的比对表）。approved_hash 为空时比较结果是 NULL，
# CHECK 会放行，所以先判 IS NOT NULL
_REVIEW_CHECK = (
    "CASE review_status "
    "WHEN 'approved' THEN approved_hash IS NOT NULL AND approved_hash = current_hash "
    "WHEN 'pending' THEN approved_hash IS NULL "
    "WHEN 'changed' THEN approved_hash IS NOT NULL AND approved_hash <> current_hash "
    "ELSE true END"
)
_APPROVED_PAIR_CHECK = (
    "(approved_definition IS NULL) = (approved_hash IS NULL) "
    "AND (approved_hash IS NULL) = (approved_at IS NULL)"
)
# 密钥和提示成对：MCP 是一个 secret_hint，函数工具是每项一个的 secret_hints，两种不会同时有
_HINT_PAIR_CHECK = (
    "(secret_enc IS NULL) = (secret_hint IS NULL AND secret_hints = '{}'::jsonb) "
    "AND (secret_hint IS NULL OR secret_hints = '{}'::jsonb)"
)
# MCP 工具：none 时没有凭据，bearer、headers 一定有；函数工具的列恒为空
_MCP_CREDENTIAL_CHECK = "type <> 'mcp' OR (auth_kind = 'none') = (secret_enc IS NULL)"
_MCP_FUNCTION_COLUMNS_CHECK = (
    "type <> 'mcp' OR (config = '{}'::jsonb AND current_version_id IS NULL "
    "AND required_config = '[]'::jsonb)"
)
# 函数工具和技能：没有地址、认证、同步；per_binding 时工具上没有配置值；后台编写的函数工具
# 没发布过就没有必填项
_FUNCTION_TOOL_CHECK = (
    "type NOT IN ('function', 'skill') OR (server_origin IS NULL AND server_url_enc IS NULL "
    "AND server_url_hint IS NULL AND auth_kind = 'none' AND secret_hint IS NULL "
    "AND protocol_version IS NULL AND next_sync_at IS NULL "
    "AND (credential_mode = 'shared' OR (config = '{}'::jsonb AND secret_enc IS NULL)) "
    "AND (source = 'store' OR current_version_id IS NOT NULL OR required_config = '[]'::jsonb))"
)
# 仓库装的包：是函数包或技能包，记着当前版本，没有 current_version_id（那是后台编写的函数工具的）；
# 后台注册的没有这几列，也不会是技能
_STORE_TOOL_CHECK = (
    "CASE source WHEN 'store' THEN type IN ('function', 'skill') AND package_id IS NOT NULL "
    "AND package_version IS NOT NULL AND sha256 IS NOT NULL AND manifest IS NOT NULL "
    "AND current_version_id IS NULL "
    "ELSE type <> 'skill' AND package_id IS NULL AND package_version IS NULL "
    "AND sha256 IS NULL AND manifest IS NULL END"
)


class InstalledToolTable(Base, TimestampMixin, VersionedMixin):
    """version 是乐观锁，ETag 由它生成；改设置、换连接、启停都加 1。"""

    __tablename__ = "installed_tool"
    __table_args__ = (
        UniqueConstraint("name", name="uq_installed_tool_name"),
        CheckConstraint(enum_check("type", ToolType), name="type"),
        CheckConstraint(enum_check("source", ToolSource), name="source"),
        CheckConstraint(enum_check("status", ToolStatus), name="status"),
        CheckConstraint(enum_check("auth_kind", AuthKind), name="auth_kind"),
        CheckConstraint(enum_check("credential_mode", CredentialMode), name="credential_mode"),
        CheckConstraint(enum_check("sync_status", SyncStatus), name="sync_status"),
        CheckConstraint(_MCP_SERVER_CHECK, name="mcp_server"),
        CheckConstraint(_AUTH_HEADER_NAMES_CHECK, name="auth_header_names"),
        CheckConstraint(_MCP_CREDENTIAL_CHECK, name="secret"),
        CheckConstraint(_HINT_PAIR_CHECK, name="secret_hint"),
        # MCP 的 per_binding 绑定按工具的认证方式填自己的凭据，工具不能是 none
        CheckConstraint(
            "type <> 'mcp' OR credential_mode = 'shared' OR auth_kind <> 'none'",
            name="credential_mode_auth",
        ),
        CheckConstraint(_MCP_FUNCTION_COLUMNS_CHECK, name="mcp_function_columns"),
        CheckConstraint(_FUNCTION_TOOL_CHECK, name="function_tool"),
        CheckConstraint(_STORE_TOOL_CHECK, name="store_tool"),
        CheckConstraint("jsonb_typeof(config) = 'object'", name="config"),
        CheckConstraint("jsonb_typeof(secret_hints) = 'object'", name="secret_hints"),
        CheckConstraint("jsonb_typeof(required_config) = 'array'", name="required_config"),
        CheckConstraint(_between("timeout_ms", TIMEOUT_MS_MIN, TIMEOUT_MS_MAX), name="timeout_ms"),
        CheckConstraint(
            _between("max_concurrency", MAX_CONCURRENCY_MIN, MAX_CONCURRENCY_MAX),
            name="max_concurrency",
        ),
        CheckConstraint(
            _between("rate_limit_per_minute", RATE_LIMIT_MIN, RATE_LIMIT_MAX),
            name="rate_limit_per_minute",
        ),
        CheckConstraint("sync_failures >= 0", name="sync_failures"),
        CheckConstraint("jsonb_typeof(sync_warnings) = 'array'", name="sync_warnings"),
        Index("ix_installed_tool_status", "status"),
        # 一个包只装一份（store-v1.md 7.2）；NULL 不参与唯一约束
        Index("uq_installed_tool_package_id", "package_id", unique=True),
        # 定时同步取到期的工具（3.4），只看启用的
        Index(
            "ix_installed_tool_next_sync_at",
            "next_sync_at",
            postgresql_where=text("status = 'enabled'"),
        ),
    )

    id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH), primary_key=True, default=lambda: new_prefixed_id(TOOL_ID_PREFIX)
    )
    name: Mapped[str] = mapped_column(String(TOOL_NAME_MAX_LENGTH), nullable=False)
    description: Mapped[str | None] = mapped_column(
        String(TOOL_DESCRIPTION_MAX_LENGTH), nullable=True
    )
    type: Mapped[str] = mapped_column(String(16), nullable=False, default=ToolType.MCP.value)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default=ToolSource.MANUAL.value)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ToolStatus.ENABLED.value
    )
    # 地址：源明文（显示、日志、同源校验），整条地址加密，另存脱敏后的样子
    server_origin: Mapped[str | None] = mapped_column(String(ORIGIN_MAX_LENGTH), nullable=True)
    server_url_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    server_url_hint: Mapped[str | None] = mapped_column(String(ORIGIN_MAX_LENGTH), nullable=True)
    # 认证：请求头名明文，值只在密文里（3.2）
    auth_kind: Mapped[str] = mapped_column(String(16), nullable=False, default=AuthKind.NONE.value)
    auth_header_names: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    secret_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    secret_hint: Mapped[str | None] = mapped_column(String(SECRET_HINT_MAX_LENGTH), nullable=True)
    credential_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default=CredentialMode.SHARED.value
    )
    # 上次同步协商的协议、2026-07-28 服务的 server/discover 响应、服务自报的 name/title/version
    protocol_version: Mapped[str | None] = mapped_column(
        String(PROTOCOL_VERSION_MAX_LENGTH), nullable=True
    )
    server_discovery: Mapped[dict[str, Any] | None] = mapped_column(NULLABLE_JSONB, nullable=True)
    server_info: Mapped[dict[str, Any] | None] = mapped_column(NULLABLE_JSONB, nullable=True)
    timeout_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=TIMEOUT_MS_DEFAULT)
    max_concurrency: Mapped[int] = mapped_column(
        Integer, nullable=False, default=MAX_CONCURRENCY_DEFAULT
    )
    rate_limit_per_minute: Mapped[int] = mapped_column(
        Integer, nullable=False, default=RATE_LIMIT_DEFAULT
    )
    sync_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=SyncStatus.OK.value
    )
    # 工具级的同步提示（超过 200 个操作、定义不合规被跳过），每项 {code, params}
    sync_warnings: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    next_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sync_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_sync_error: Mapped[str | None] = mapped_column(String(ERROR_MAX_LENGTH), nullable=True)
    last_call_error: Mapped[str | None] = mapped_column(String(ERROR_MAX_LENGTH), nullable=True)
    last_call_error_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 仓库装的包：当前版本和校验过的清单原文（store-v1.md 7.1），升级、回滚时一起换；别的来源恒为空
    package_id: Mapped[str | None] = mapped_column(String(PACKAGE_ID_MAX_LENGTH), nullable=True)
    package_version: Mapped[str | None] = mapped_column(
        String(PACKAGE_VERSION_MAX_LENGTH), nullable=True
    )
    sha256: Mapped[str | None] = mapped_column(CHAR(DEFINITION_HASH_LENGTH), nullable=True)
    manifest: Mapped[dict[str, Any] | None] = mapped_column(NULLABLE_JSONB, nullable=True)
    created_by: Mapped[str] = mapped_column(String(ID_MAX_LENGTH), nullable=False)
    # 函数工具和技能（executor-v1.md 10.1、10.4）：工具级的非密钥配置、每项密钥的提示、当前版本
    # （后台编写的才有，还没发布过时为空），以及当前版本里必填的配置项。required_config 随发布、
    # 升级、回滚一起改，判断能不能调用时不用再查版本。MCP 工具这几列恒为空
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    secret_hints: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False, default=dict)
    current_version_id: Mapped[str | None] = mapped_column(String(ID_MAX_LENGTH), nullable=True)
    required_config: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)


class ToolOperationTable(Base):
    """current_definition 是 MCP 原样的字段（title、description、inputSchema、outputSchema、
    annotations）；current_hash 是规范化后的 SHA-256（2.2）。"""

    __tablename__ = "tool_operation"
    __table_args__ = (
        UniqueConstraint("tool_id", "name", name="uq_tool_operation_tool_name"),
        CheckConstraint(
            f"name ~ '{OPERATION_NAME_PATTERN}' AND name NOT IN ('.', '..')", name="name"
        ),
        CheckConstraint(enum_check("review_status", ReviewStatus), name="review_status"),
        CheckConstraint(
            enum_check("side_effect_source", SideEffectSource), name="side_effect_source"
        ),
        CheckConstraint(_APPROVED_PAIR_CHECK, name="approved_pair"),
        CheckConstraint(_REVIEW_CHECK, name="review"),
        CheckConstraint("position >= 0", name="position"),
        CheckConstraint("jsonb_typeof(warnings) = 'array'", name="warnings"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    tool_id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH), ForeignKey("installed_tool.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(OPERATION_NAME_MAX_LENGTH), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    current_definition: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    current_hash: Mapped[str] = mapped_column(CHAR(DEFINITION_HASH_LENGTH), nullable=False)
    approved_definition: Mapped[dict[str, Any] | None] = mapped_column(
        NULLABLE_JSONB, nullable=True
    )
    approved_hash: Mapped[str | None] = mapped_column(CHAR(DEFINITION_HASH_LENGTH), nullable=True)
    review_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ReviewStatus.PENDING.value
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # 没写 annotations 的操作按规范默认有副作用（3.6）
    side_effect: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    side_effect_source: Mapped[str] = mapped_column(
        String(16), nullable=False, default=SideEffectSource.ANNOTATION.value
    )
    # 操作级的同步提示（描述可疑、描述被截断），每项 {code, params}
    warnings: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False, default=list)
    first_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    approved_by: Mapped[str | None] = mapped_column(String(ID_MAX_LENGTH), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ToolBindingTable(Base, TimestampMixin, VersionedMixin):
    """绑定不分版本，version 只是乐观锁。agent_id 的查询走 (agent_id, alias) 唯一约束的索引。"""

    __tablename__ = "tool_binding"
    __table_args__ = (
        UniqueConstraint("agent_id", "alias", name="uq_tool_binding_agent_alias"),
        CheckConstraint(f"alias ~ '{ALIAS_PATTERN}'", name="alias"),
        CheckConstraint(_HINT_PAIR_CHECK, name="secret_hint"),
        CheckConstraint(
            f"rate_limit_per_minute IS NULL OR "
            f"{_between('rate_limit_per_minute', RATE_LIMIT_MIN, RATE_LIMIT_MAX)}",
            name="rate_limit_per_minute",
        ),
        CheckConstraint("jsonb_typeof(config_override) = 'object'", name="config_override"),
        CheckConstraint("jsonb_typeof(secret_hints) = 'object'", name="secret_hints"),
        Index("ix_tool_binding_tool_id", "tool_id"),
    )

    id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH),
        primary_key=True,
        default=lambda: new_prefixed_id(BINDING_ID_PREFIX),
    )
    agent_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    tool_id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH),
        ForeignKey("installed_tool.id", ondelete="RESTRICT"),
        nullable=False,
    )
    alias: Mapped[str] = mapped_column(String(ALIAS_MAX_LENGTH), nullable=False)
    # 只管没有副作用的操作；有副作用的一律要确认
    require_confirmation: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # 绑定自带的凭据，工具是 per_binding 时才有。MCP 工具的提示在 secret_hint；函数工具的
    # secret_enc 是密钥配置（一个 JSON 对象），每项的提示在 secret_hints
    secret_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    secret_hint: Mapped[str | None] = mapped_column(String(SECRET_HINT_MAX_LENGTH), nullable=True)
    secret_hints: Mapped[dict[str, str]] = mapped_column(JSONB, nullable=False, default=dict)
    # 非密钥配置：per_binding 的函数工具的配置值（executor-v1.md 10.4）；MCP 恒为 {}
    config_override: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, default=dict)
    # 为空时只受工具级限流
    rate_limit_per_minute: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[str] = mapped_column(String(ID_MAX_LENGTH), nullable=False)


class ToolBindingOperationTable(Base):
    """绑定启用的操作和分到的函数名（7.2）。函数名生成后不再重算；agent_id 冗余，给唯一约束用。"""

    __tablename__ = "tool_binding_operation"
    __table_args__ = (
        UniqueConstraint(
            "agent_id", "function_name", name="uq_tool_binding_operation_agent_function"
        ),
        CheckConstraint(f"function_name ~ '{FUNCTION_NAME_PATTERN}'", name="function_name"),
    )

    binding_id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH),
        ForeignKey("tool_binding.id", ondelete="CASCADE"),
        primary_key=True,
    )
    operation: Mapped[str] = mapped_column(String(OPERATION_NAME_MAX_LENGTH), primary_key=True)
    agent_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    function_name: Mapped[str] = mapped_column(String(FUNCTION_NAME_MAX_LENGTH), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )


class HttpCredentialTable(Base, TimestampMixin, VersionedMixin):
    """secret_enc：bearer 存令牌，basic 存 {username, password}，header 存请求头的值。"""

    __tablename__ = "http_credential"
    __table_args__ = (
        UniqueConstraint("agent_id", "name", name="uq_http_credential_agent_name"),
        CheckConstraint(enum_check("kind", HttpCredentialKind), name="kind"),
        # 自定义请求头才有请求头名
        CheckConstraint("(kind = 'header') = (header_name IS NOT NULL)", name="header_name"),
    )

    id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH),
        primary_key=True,
        default=lambda: new_prefixed_id(HTTP_CREDENTIAL_ID_PREFIX),
    )
    agent_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(String(HTTP_CREDENTIAL_NAME_MAX_LENGTH), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    header_name: Mapped[str | None] = mapped_column(String(HEADER_NAME_MAX_LENGTH), nullable=True)
    secret_enc: Mapped[str] = mapped_column(Text, nullable=False)
    secret_hint: Mapped[str] = mapped_column(String(SECRET_HINT_MAX_LENGTH), nullable=False)
    # scheme://host:port，凭据只附在发往这个源的请求上
    allowed_origin: Mapped[str] = mapped_column(String(ORIGIN_MAX_LENGTH), nullable=False)
    created_by: Mapped[str] = mapped_column(String(ID_MAX_LENGTH), nullable=False)


class EgressRuleTable(Base, TimestampMixin, VersionedMixin):
    """host 小写、国际化域名存 punycode；*.example.com 只匹配一级子域（5.3）。"""

    __tablename__ = "egress_rule"
    __table_args__ = (
        UniqueConstraint("scheme", "host", "port", "path_prefix", name="uq_egress_rule_target"),
        CheckConstraint(enum_check("scheme", EgressScheme), name="scheme"),
        CheckConstraint(_between("port", PORT_MIN, PORT_MAX), name="port"),
        CheckConstraint("path_prefix LIKE '/%'", name="path_prefix"),
    )

    id: Mapped[str] = mapped_column(
        String(ID_MAX_LENGTH),
        primary_key=True,
        default=lambda: new_prefixed_id(EGRESS_RULE_ID_PREFIX),
    )
    scheme: Mapped[str] = mapped_column(String(8), nullable=False, default=EgressScheme.HTTPS.value)
    host: Mapped[str] = mapped_column(String(HOST_MAX_LENGTH), nullable=False)
    # 没填时服务层按协议取 443 或 80
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    path_prefix: Mapped[str] = mapped_column(
        String(PATH_PREFIX_MAX_LENGTH), nullable=False, default="/"
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    note: Mapped[str | None] = mapped_column(String(NOTE_MAX_LENGTH), nullable=True)
    created_by: Mapped[str] = mapped_column(String(ID_MAX_LENGTH), nullable=False)
