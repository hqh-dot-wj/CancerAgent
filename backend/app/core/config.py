"""环境变量配置加载与启动必填项校验。

对齐 docs/architecture.md 第 8.6、12.1、14.2 节与附录 A：
- 所有配置来自环境变量；
- 缺少加密主密钥、会话密钥、数据库或 Redis 地址等必填项时，拒绝启动，绝不随机生成兜底密钥；
- 支持多版本主密钥（ENCRYPTION_PREVIOUS_KEYS_JSON），便于后台平滑轮换密文。
"""

from __future__ import annotations

import ipaddress
import json
from functools import lru_cache
from typing import Literal
from urllib.parse import SplitResult, urlsplit

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import SettingsConfigDict

from app.core.config_toolhub import ToolhubSettings

_PLACEHOLDER_MARKERS: tuple[str, ...] = (
    "dev-only",
    "replace-with",
    "changeme",
    "change-me",
    "placeholder",
    "example-key",
    "your-secret",
)


# 图上的 limits 可以在平台默认值的这个倍数以内调高（docs/design/agent-v1.md 第 20 节）
RUNTIME_GRAPH_LIMIT_FACTOR = 2


def _is_weak_or_placeholder_secret(raw: str) -> bool:
    cleaned = raw.strip()
    lowered = cleaned.lower()
    if any(marker in lowered for marker in _PLACEHOLDER_MARKERS):
        return True
    # 拒绝全同字符或极低信息熵密钥（如 "aaaa...aaaa"）
    return len(set(cleaned)) < 8


def _http_origin(raw: str, name: str) -> SplitResult:
    """只能是 http(s)://主机[:端口]：不带用户名密码、路径和查询串。报错不回显原值。"""
    parts = urlsplit(raw.strip())
    try:
        _ = parts.port
    except ValueError:
        raise ValueError(f"{name} 的端口不合法") from None
    bare = parts.path in ("", "/") and not (parts.query or parts.fragment or "@" in parts.netloc)
    if parts.scheme not in {"http", "https"} or not parts.hostname or not bare:
        raise ValueError(f"{name} 要写成 http://主机:端口 或 https://主机:端口")
    return parts


class Settings(ToolhubSettings):
    """平台服务运行时配置。工具中心的设置项在 config_toolhub.py。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        # 校验失败的报错里不带输入值：密钥、带账号密码的地址不会进启动日志
        hide_input_in_errors=True,
    )

    # 基础运行配置
    app_env: Literal["dev", "staging", "prod"] = "dev"
    app_name: str = "agent-platform"
    app_version: str = "0.1.0"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_json: bool = False
    cors_allow_origins: str = "http://localhost:5173,http://localhost:5174"

    # PostgreSQL + pgvector
    database_url: str = Field(min_length=1, description="PostgreSQL 连接串（含 pgvector）")
    db_pool_size: int = Field(default=20, ge=1, le=200)
    db_max_overflow: int = Field(default=20, ge=0, le=200)
    db_pool_recycle_seconds: int = Field(default=1800, ge=60)
    db_connect_timeout_seconds: int = Field(default=5, ge=1, le=60)
    db_statement_timeout_ms: int = Field(default=30000, ge=1000, le=600000)
    db_echo: bool = False

    # Redis（缓存 / 限流 / SSE 流 / 取消标记 / 分布式状态）
    redis_url: str = Field(min_length=1, description="Redis 连接串")
    redis_max_connections: int = Field(default=50, ge=5, le=500)
    redis_connect_timeout_seconds: float = Field(default=5.0, ge=0.5, le=60.0)
    redis_socket_timeout_seconds: float = Field(default=5.0, ge=0.5, le=60.0)
    sse_stream_ttl_seconds: int = Field(default=3600, ge=60)
    sse_stream_maxlen: int = Field(default=2000, ge=100)
    idempotency_in_progress_ttl_seconds: int = Field(default=300, ge=30, le=3600)

    # 信封加密主密钥与会话密钥
    encryption_master_key: SecretStr = Field(
        description="当前活跃主密钥（至少 32 字符，缺省拒绝启动）"
    )
    encryption_master_key_version: int = Field(default=1, ge=1)
    encryption_previous_keys_json: SecretStr = Field(
        default=SecretStr("{}"),
        description="历史主密钥映射 JSON，例如 {'1': '<old-secret>'}，用于平滑轮换解密",
    )
    session_secret_key: SecretStr = Field(description="平台会话签名密钥（至少 32 字符）")
    session_cookie_name: str = Field(default="ap_session", pattern=r"^[A-Za-z0-9_]{1,32}$")
    session_ttl_seconds: int = Field(default=86400, ge=300, description="会话绝对有效期（秒）")
    session_idle_seconds: int = Field(default=3600, ge=300, description="会话闲置超时（秒）")
    session_cookie_secure: bool | None = Field(
        default=None,
        description="会话 Cookie 是否只走 HTTPS；留空时 dev 为 false，staging/prod 为 true",
    )
    forwarded_allow_ips: str | None = Field(
        default=None,
        description=(
            "uvicorn 只信任这些反向代理转发来的 X-Forwarded-For（逗号分隔的地址或网段，"
            "uvicorn 读同名环境变量）；staging/prod 必须显式配置且不能是 *"
        ),
    )
    password_min_length: int = Field(default=15, ge=8, le=64)
    login_max_failures: int = Field(default=10, ge=3, le=100)
    login_lockout_seconds: int = Field(default=900, ge=60, le=86400)

    # S3 兼容对象存储
    s3_endpoint_url: str = Field(default="http://localhost:9000")
    # 浏览器访问存储用的地址（直传上传、下载链接）；为空时用 s3_endpoint_url。
    # 正式环境里存储多半在内网，预签名必须按浏览器能到达的地址生成
    s3_public_endpoint_url: str | None = None
    s3_region: str = Field(default="us-east-1")
    s3_bucket: str = Field(default="agent-platform", min_length=1)
    s3_access_key: str = Field(default="")
    s3_secret_key: SecretStr = Field(default=SecretStr(""))
    s3_presign_expires_seconds: int = Field(default=900, ge=60, le=86400)

    # 出网安全与内部依赖地址
    egress_proxy_url: str | None = Field(
        default=None,
        description="出口代理（Smokescreen），工具和网页抓取都经它出网；staging/prod 必填",
    )
    allow_private_egress_in_dev: bool = False
    self_hosted_allowed_cidrs: str = Field(
        default="",
        description="自建推理节点允许接入的内网 CIDR 白名单（逗号分隔）",
    )

    # 工具执行服务（docs/design/executor-v1.md 8.1）：直连、不走出口代理，staging/prod 用 mTLS
    executor_base_url: str = Field(
        default="http://localhost:8001", description="executor 的地址；staging/prod 必须是 https"
    )
    executor_client_cert: str | None = Field(
        default=None, description="连 executor 的客户端证书文件；staging/prod 必填"
    )
    executor_client_key: str | None = Field(
        default=None, description="客户端证书的私钥文件；staging/prod 必填"
    )
    executor_ca_bundle: str | None = Field(
        default=None, description="签发 executor 服务端证书的 CA 文件；不填用系统的 CA"
    )
    executor_connect_timeout_ms: int = Field(default=2000, ge=100, le=60000)

    # Celery 任务队列
    celery_broker_url: str | None = None
    celery_result_backend: str | None = None
    celery_worker_max_tasks_per_child: int = Field(default=200, ge=10)
    celery_task_soft_time_limit_seconds: int = Field(default=300, ge=10, le=7200)
    celery_task_time_limit_seconds: int = Field(default=360, ge=20, le=7500)

    # 知识库（docs/design/knowledge-v1.md 第 14 节）
    knowledge_upload_max_bytes: int = Field(default=200 * 1024 * 1024, ge=1024)
    knowledge_upload_url_ttl_seconds: int = Field(default=900, ge=60, le=86400)
    knowledge_parse_max_pages: int = Field(default=2000, ge=1, le=100000)
    knowledge_parse_max_chars: int = Field(default=10_000_000, ge=1000)
    knowledge_parse_max_unzipped_bytes: int = Field(default=512 * 1024 * 1024, ge=1024 * 1024)
    knowledge_default_allow_external_parse: bool = False
    knowledge_ocr_default_route: str = Field(default="", max_length=128)
    knowledge_ocr_pages_per_job: int = Field(default=100, ge=1, le=500)
    knowledge_ocr_poll_seconds: int = Field(default=10, ge=1, le=600)
    knowledge_ocr_timeout_seconds: int = Field(default=3600, ge=60, le=86400)
    knowledge_rerank_default_route: str = Field(default="", max_length=128)
    # 知识库没填图片理解模型时用它（knowledge-figures-v1.md 第 9 节）；为空时开启图片理解必须填模型
    knowledge_figure_default_route: str = Field(default="", max_length=128)
    # 图片的安全上限与图片理解阶段（knowledge-figures-v1.md 第 3.2、5、9 节）
    knowledge_figure_max_pixels: int = Field(default=40_000_000, ge=1_000_000, le=200_000_000)
    knowledge_figure_max_bytes: int = Field(default=10 * 1024 * 1024, ge=64 * 1024)
    knowledge_figure_max_extract: int = Field(default=500, ge=1, le=5000)
    knowledge_figure_timeout_seconds: int = Field(default=1800, ge=60, le=86400)
    knowledge_figure_concurrency: int = Field(default=4, ge=1, le=16)
    knowledge_lease_seconds: int = Field(default=300, ge=30, le=3600)
    knowledge_space_retention_days: int = Field(default=7, ge=0, le=90)
    knowledge_exact_scan_threshold: int = Field(default=10000, ge=0)
    knowledge_hnsw_ef_search: int = Field(default=100, ge=1, le=1000)
    knowledge_hnsw_max_scan_tuples: int = Field(default=20000, ge=1000)

    # 智能体运行时（docs/design/agent-v1.md 第 20 节）。图上的 limits 最多调到默认值的
    # RUNTIME_GRAPH_LIMIT_FACTOR 倍；超时不含暂停等待的时间
    runtime_max_parallel_nodes: int = Field(default=4, ge=1, le=32)
    runtime_chat_max_node_executions: int = Field(default=100, ge=1, le=10000)
    runtime_task_max_node_executions: int = Field(default=500, ge=1, le=10000)
    runtime_chat_timeout_seconds: int = Field(default=300, ge=10, le=1800)
    runtime_task_timeout_seconds: int = Field(default=1200, ge=10, le=3600)
    runtime_chat_max_run_tokens: int = Field(default=200_000, ge=1000, le=10_000_000)
    runtime_task_max_run_tokens: int = Field(default=1_000_000, ge=1000, le=10_000_000)
    runtime_heartbeat_interval_seconds: int = Field(default=10, ge=1, le=60)
    # 进程被杀后，最晚「心跳超时 + 巡检间隔」秒内运行被标为中断，M2.1 验收要求 60 秒内
    runtime_heartbeat_timeout_seconds: int = Field(default=30, ge=10, le=600)
    runtime_debug_concurrency_per_user: int = Field(default=3, ge=1, le=20)
    # 调试运行和任务型运行的保留天数；对话型正式运行跟随会话（M5）
    runtime_run_retention_days: int = Field(default=30, ge=1, le=365)
    runtime_debug_runs_kept_per_agent: int = Field(default=200, ge=1, le=10000)
    # 运行产出的文件的保留天数（store-v1.md 10.5），到期删对象，之后下载返回 410
    runtime_run_file_retention_days: int = Field(default=30, ge=1, le=365)
    # 工具确认和人工输入的等待时间：默认值，和节点上能填的最大值
    runtime_pending_timeout_minutes: int = Field(default=30, ge=1, le=10080)
    runtime_pending_timeout_max_minutes: int = Field(default=10080, ge=1, le=43200)
    # run_step 的 input、output 各自的上限，超出截断
    runtime_step_io_max_bytes: int = Field(default=65536, ge=1024, le=1024 * 1024)

    # 可观测性
    otel_enabled: bool = False
    otel_service_name: str = "agent-platform-backend"
    otel_exporter_otlp_endpoint: str | None = None
    metrics_enabled: bool = True

    @field_validator("encryption_master_key", "session_secret_key")
    @classmethod
    def _validate_secret_length(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value().strip()) < 32:
            raise ValueError("密钥长度不得少于 32 个字符")
        return value

    @field_validator(
        "egress_proxy_url",
        "otel_exporter_otlp_endpoint",
        "session_cookie_secure",
        "forwarded_allow_ips",
        "executor_client_cert",
        "executor_client_key",
        "executor_ca_bundle",
        mode="before",
    )
    @classmethod
    def _empty_str_to_none(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @model_validator(mode="after")
    def _validate_production_safety(self) -> Settings:
        # 解析并校验历史主密钥 JSON 与自建 CIDR 配置语法
        ring = self.master_key_ring()
        _ = self.self_hosted_cidr_list()
        if self.celery_task_time_limit_seconds <= self.celery_task_soft_time_limit_seconds:
            raise ValueError("CELERY_TASK_TIME_LIMIT_SECONDS 必须大于软超时时间")

        if self.app_env == "prod":
            if self.allow_private_egress_in_dev:
                raise ValueError("生产环境禁止开启 allow_private_egress_in_dev")
            if self.s3_access_key == "minioadmin" or (
                self.s3_secret_key.get_secret_value() == "minioadmin"
            ):
                raise ValueError("生产环境禁止使用默认 MinIO 凭据")
            if _is_weak_or_placeholder_secret(self.encryption_master_key.get_secret_value()):
                raise ValueError("生产环境禁止使用示例占位或低熵 ENCRYPTION_MASTER_KEY")
            if _is_weak_or_placeholder_secret(self.session_secret_key.get_secret_value()):
                raise ValueError("生产环境禁止使用示例占位或低熵 SESSION_SECRET_KEY")
            for ver, key_val in ring.items():
                if _is_weak_or_placeholder_secret(key_val):
                    raise ValueError(f"生产环境禁止使用示例占位或低熵历史主密钥 (version={ver})")
        return self

    @model_validator(mode="after")
    def _validate_session_cookie(self) -> Settings:
        if self.app_env != "dev" and self.session_cookie_secure is False:
            raise ValueError("staging/prod 环境的会话 Cookie 必须开启 Secure")
        if self.session_idle_seconds > self.session_ttl_seconds:
            raise ValueError("SESSION_IDLE_SECONDS 不能大于 SESSION_TTL_SECONDS")
        return self

    @model_validator(mode="after")
    def _validate_runtime(self) -> Settings:
        # 心跳超时不大于心跳间隔时，好好跑着的运行也会在两次心跳之间被巡检标为中断
        if self.runtime_heartbeat_timeout_seconds <= self.runtime_heartbeat_interval_seconds:
            raise ValueError(
                "RUNTIME_HEARTBEAT_TIMEOUT_SECONDS 必须大于 RUNTIME_HEARTBEAT_INTERVAL_SECONDS"
            )
        if self.runtime_pending_timeout_minutes > self.runtime_pending_timeout_max_minutes:
            raise ValueError(
                "RUNTIME_PENDING_TIMEOUT_MINUTES 不能大于 RUNTIME_PENDING_TIMEOUT_MAX_MINUTES"
            )
        return self

    @model_validator(mode="after")
    def _validate_public_exposure(self) -> Settings:
        """staging/prod 对外前的两道检查：信任哪个代理、允许哪些跨域来源，都必须显式且收紧。

        代理没配对时，uvicorn 把所有请求的来源都记成代理自己的地址：审计 IP 失真，
        按 IP 的登录限流也变成全站共用一个桶。允许 * 则任何人都能伪造 X-Forwarded-For。
        """
        if self.app_env == "dev":
            return self
        trusted = [ip.strip() for ip in (self.forwarded_allow_ips or "").split(",") if ip.strip()]
        if not trusted or "*" in trusted:
            raise ValueError(
                "staging/prod 必须把 FORWARDED_ALLOW_IPS 设为反向代理的地址或网段，不能为空或 *"
            )
        insecure = [o for o in self.cors_origin_list() if not o.startswith("https://")]
        if insecure:
            raise ValueError(f"staging/prod 的 CORS_ALLOW_ORIGINS 只能是 https 来源：{insecure}")
        return self

    @model_validator(mode="after")
    def _validate_egress_proxy(self) -> Settings:
        """staging/prod 只经出口代理出网（toolhub-v1.md 5.1），只有 dev 可以不配、直连并钉住
        校验过的 IP（4.1）。地址里可能带代理的账号密码，报错不回显原值。"""
        if self.egress_proxy_url is None:
            if self.app_env != "dev":
                raise ValueError("staging/prod 必须配置 EGRESS_PROXY_URL（出口代理）")
            return self
        parts = urlsplit(self.egress_proxy_url.strip())
        try:
            _ = parts.port
        except ValueError:
            raise ValueError("EGRESS_PROXY_URL 的端口不合法") from None
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            raise ValueError("EGRESS_PROXY_URL 要写成 http://主机:端口 或 https://主机:端口")
        return self

    @model_validator(mode="after")
    def _validate_executor(self) -> Settings:
        """平台直连 executor（executor-v1.md 8.1）：staging/prod 只走 https，带客户端证书（mTLS）。

        做法同 EGRESS_PROXY_URL，启动时就拒绝；证书文件到第一次执行时才读。
        """
        scheme = _http_origin(self.executor_base_url, "EXECUTOR_BASE_URL").scheme
        if (self.executor_client_cert is None) != (self.executor_client_key is None):
            raise ValueError("EXECUTOR_CLIENT_CERT 和 EXECUTOR_CLIENT_KEY 要一起配")
        if self.app_env == "dev":
            return self
        if scheme != "https":
            raise ValueError("staging/prod 的 EXECUTOR_BASE_URL 必须是 https://")
        if self.executor_client_cert is None:
            raise ValueError("staging/prod 必须配置 EXECUTOR_CLIENT_CERT 和 EXECUTOR_CLIENT_KEY")
        return self

    def session_cookie_is_secure(self) -> bool:
        if self.session_cookie_secure is None:
            return self.app_env != "dev"
        return self.session_cookie_secure

    def resolved_session_cookie_name(self) -> str:
        """Secure Cookie 用 __Host- 前缀（浏览器强制 Secure、Path=/、不带 Domain）。

        dev 环境走 http，不能用这个前缀，直接用原名。
        """
        if self.session_cookie_is_secure():
            return f"__Host-{self.session_cookie_name}"
        return self.session_cookie_name

    def self_hosted_cidr_list(
        self,
    ) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
        """解析自建节点允许接入的 CIDR 网段列表，拒绝非法网段或危险网段。"""
        networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
        for raw in self.self_hosted_allowed_cidrs.split(","):
            item = raw.strip()
            if not item:
                continue
            try:
                net = ipaddress.ip_network(item, strict=False)
            except ValueError as exc:
                raise ValueError(f"SELF_HOSTED_ALLOWED_CIDRS 包含非法网段: {item}") from exc
            if net.is_loopback or net.is_link_local or net.is_multicast or net.is_unspecified:
                raise ValueError(
                    f"SELF_HOSTED_ALLOWED_CIDRS 严禁包含环回/链路本地/保留网段: {item}"
                )
            networks.append(net)
        return networks

    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_allow_origins.split(",") if o.strip()]

    def resolved_celery_broker_url(self) -> str:
        return self.celery_broker_url or self.redis_url

    def resolved_celery_result_backend(self) -> str:
        return self.celery_result_backend or self.redis_url

    def master_key_ring(self) -> dict[int, str]:
        """返回 {版本号: 主密钥} 字典，确保包含当前活跃版本且每个密钥 >= 32 字符。"""
        raw = self.encryption_previous_keys_json.get_secret_value().strip() or "{}"
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"ENCRYPTION_PREVIOUS_KEYS_JSON 不是合法 JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError("ENCRYPTION_PREVIOUS_KEYS_JSON 必须是 JSON 对象")

        ring: dict[int, str] = {}
        for k, v in parsed.items():
            ver = int(k)
            if not isinstance(v, str) or len(v.strip()) < 32:
                raise ValueError(f"历史主密钥版本 {ver} 长度不得少于 32 个字符")
            ring[ver] = v

        ring[self.encryption_master_key_version] = self.encryption_master_key.get_secret_value()
        return ring

    def log_redaction_secrets(self) -> list[str]:
        """日志里要抹掉的密钥原文：API 与 worker 共用一份，加新密钥只改这里。"""
        return [
            self.session_secret_key.get_secret_value(),
            self.s3_secret_key.get_secret_value(),
            *self.master_key_ring().values(),
        ]

    def log_json_output(self) -> bool:
        return self.log_json or self.app_env == "prod"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """加载并校验环境变量配置，缺失必填项直接抛出 ValidationError。"""
    return Settings()  # type: ignore[call-arg]
