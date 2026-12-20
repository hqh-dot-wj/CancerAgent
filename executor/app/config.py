"""工具执行服务（executor）环境变量配置与安全基线校验。

对齐 docs/architecture.md 第 11.3 节：
- 独立主机部署，绝不持有业务数据库连接配置；
- 资源上限（超时、内存、进程数）受平台硬上限兜底。
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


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

    sandbox_runtime: Literal["runsc", "kata", "firecracker"] = "runsc"
    high_risk_runtime: Literal["kata", "firecracker"] = "kata"
    egress_proxy_url: str = Field(default="http://egress:3128")
    max_timeout_seconds: int = Field(default=300, ge=5, le=1800)
    max_memory_mb: int = Field(default=1024, ge=128, le=8192)
    max_pids: int = Field(default=64, ge=8, le=512)
    warm_pool_size: int = Field(default=2, ge=0, le=50)
    require_mtls: bool = True


@lru_cache(maxsize=1)
def get_settings() -> ExecutorSettings:
    return ExecutorSettings()
