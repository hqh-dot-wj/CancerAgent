"""executor 的配置（docs/design/executor-v1.md 第 3 节），环境变量前缀 EXECUTOR_。

executor 部署在独立主机上，不持有任何业务数据库的连接配置。
构造配置不做安全基线校验；启动时调 baseline_problems，有一项不满足就拒绝启动：
- 生产和预发只能用 docker 驱动和 runsc，运行镜像按摘要引用，不能关 mTLS；
- runc 只在开发环境可用（第 12 节），不会自动回退；
- 开着 mTLS 时，证书、私钥、客户端 CA 三项都要填。
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

DEFAULT_MEMORY_TIERS_MB = (256, 512, 1024)
DIGEST_MARKER = "@sha256:"
PRODUCTION_ENVS = frozenset({"staging", "prod"})
# 附加标签写成 key=value；agentplatform.managed、agentplatform.pool 由 executor 自己打
EXTRA_LABEL_PATTERN = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}=[A-Za-z0-9._-]{1,63}")
RESERVED_LABEL_KEYS = frozenset({"agentplatform.managed", "agentplatform.pool"})

SandboxDriver = Literal["docker", "fake"]
SandboxRuntime = Literal["runsc", "runc"]


class ExecutorSettings(BaseSettings):
    """executor 运行时配置。"""

    model_config = SettingsConfigDict(
        env_prefix="EXECUTOR_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: Literal["dev", "staging", "prod"] = "dev"
    app_version: str = "0.1.0"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_json: bool = False

    # 沙箱：docker 经 Docker Engine API 管容器；fake 只给单元测试用
    sandbox_driver: SandboxDriver = "docker"
    sandbox_runtime: SandboxRuntime = "runsc"
    docker_url: str = Field(
        default="", description="Docker Engine 的地址；空时按 aiodocker 的默认（DOCKER_HOST）"
    )
    runtime_image: str = Field(default="", description="运行镜像；生产和预发写成 …@sha256:…")
    memory_tiers_mb: Annotated[tuple[int, ...], NoDecode] = Field(
        default=DEFAULT_MEMORY_TIERS_MB, description="资源档，逗号分隔，从小到大"
    )
    warm_pool_size: int = Field(default=2, ge=0, le=50, description="每个池保持的空闲容器数")
    max_concurrency: int = Field(default=16, ge=1, le=256, description="同时在跑的执行数")
    queue_wait_ms: int = Field(default=2000, ge=0, le=60000, description="排队最多等多久")
    max_large_bodies: int = Field(
        default=4,
        ge=1,
        le=64,
        description="同时占着内存的大请求（超过 1 MiB，带包或工作区）数，从开始读算到写进沙箱",
    )
    max_timeout_ms: int = Field(default=300000, ge=1000, le=1800000, description="单次执行的上限")
    # 比工作区的上限（合计 64 MiB，runner/protocol.py）多留 8 MiB：文件按页占空间，零碎的文件一多，
    # 合计没超过上限的工作区，下一次也可能放不回去
    workspace_mb: int = Field(default=72, ge=8, le=1024, description="/workspace 的大小")
    extra_labels: Annotated[tuple[str, ...], NoDecode] = Field(
        default=(),
        description=(
            "给沙箱容器另打的标签，逗号分隔的 key=value；启动清理和清扫也只认带这些标签的容器。"
            "生产留空；测试用它把自己的容器和别人的分开"
        ),
    )

    # runsc 钉住的发布日期（第 3 节）：自检要求 runsc --version 不早于它，格式 YYYYMMDD
    runsc_path: str = "/usr/local/bin/runsc"
    runsc_min_release: str = Field(default="", pattern=r"^(\d{8})?$")

    # 监听地址（serve.py）。容器里跑时设成 0.0.0.0
    host: str = "127.0.0.1"
    port: int = Field(default=8001, ge=1, le=65535)

    # 沙箱出口代理（第 6 节）。关掉、或者 control.sock 探活不通时，不预热出网池，
    # 声明了域名的执行返回 SANDBOX_ERROR（app/egress_client.py）
    egress_enabled: bool = True
    egress_sandbox_socket: str = "/run/agent-egress/sandbox.sock"
    egress_control_socket: str = "/run/agent-egress/control.sock"

    # 平台到 executor 的 mTLS：uvicorn 终结 TLS，要求客户端证书
    require_mtls: bool = True
    tls_cert_file: str = ""
    tls_key_file: str = ""
    tls_client_ca_file: str = ""

    @field_validator("memory_tiers_mb", mode="before")
    @classmethod
    def _split_tiers(cls, value: object) -> object:
        """环境变量写成 256,512,1024。"""
        if isinstance(value, str):
            return tuple(int(item) for item in value.split(",") if item.strip())
        return value

    @field_validator("memory_tiers_mb")
    @classmethod
    def _check_tiers(cls, value: tuple[int, ...]) -> tuple[int, ...]:
        if not value or min(value) <= 0 or list(value) != sorted(set(value)):
            raise ValueError("资源档要是从小到大、不重复的正整数")
        return value

    @field_validator("extra_labels", mode="before")
    @classmethod
    def _split_labels(cls, value: object) -> object:
        """环境变量写成 agentplatform.test=x1,team=a。"""
        if isinstance(value, str):
            return tuple(item.strip() for item in value.split(",") if item.strip())
        return value

    @field_validator("extra_labels")
    @classmethod
    def _check_labels(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        for item in value:
            if EXTRA_LABEL_PATTERN.fullmatch(item) is None:
                raise ValueError("附加标签要写成 key=value，只用小写字母、数字和 . _ -")
            if item.split("=", 1)[0] in RESERVED_LABEL_KEYS:
                raise ValueError("agentplatform.managed、agentplatform.pool 由 executor 自己打")
        return value

    @property
    def extra_label_map(self) -> dict[str, str]:
        return dict(item.split("=", 1) for item in self.extra_labels)

    @property
    def is_production(self) -> bool:
        return self.app_env in PRODUCTION_ENVS

    @property
    def largest_tier_mb(self) -> int:
        return self.memory_tiers_mb[-1]


def _production_problems(settings: ExecutorSettings) -> list[str]:
    problems: list[str] = []
    if settings.sandbox_driver != "docker":
        problems.append("生产和预发只能用 docker 驱动")
    if settings.sandbox_runtime != "runsc":
        problems.append("生产和预发只能用 runsc，runc 只在开发环境可用")
    if DIGEST_MARKER not in settings.runtime_image:
        problems.append("生产和预发的运行镜像要按摘要引用（…@sha256:…）")
    if not settings.require_mtls:
        problems.append("生产和预发不能关掉 mTLS")
    return problems


def baseline_problems(settings: ExecutorSettings) -> list[str]:
    """不满足安全基线的项；为空才能启动。"""
    problems = _production_problems(settings) if settings.is_production else []
    certs = (settings.tls_cert_file, settings.tls_key_file, settings.tls_client_ca_file)
    if settings.require_mtls and not all(certs):
        problems.append("开了 mTLS，证书、私钥、客户端 CA 三项都要填")
    if settings.sandbox_driver == "docker" and not settings.runtime_image:
        problems.append("没有配置运行镜像（EXECUTOR_RUNTIME_IMAGE）")
    return problems


@lru_cache(maxsize=1)
def get_settings() -> ExecutorSettings:
    return ExecutorSettings()
