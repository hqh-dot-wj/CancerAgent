"""工具与技能仓库后端服务（store-api）环境变量配置与校验。"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class StoreSettings(BaseSettings):
    """store-api 运行时配置（独立数据库与签名元数据存储）。"""

    model_config = SettingsConfigDict(
        env_prefix="STORE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: Literal["dev", "staging", "prod"] = "dev"
    app_version: str = "0.1.0"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_json: bool = False
    cors_allow_origins: str = "http://localhost:5175"

    database_url: str = Field(min_length=1, description="仓库独立 PostgreSQL 连接串")
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_max_overflow: int = Field(default=10, ge=0, le=100)

    session_secret_key: SecretStr = Field(description="仓库门户会话签名密钥（至少 32 字符）")
    tuf_timestamp_ttl_hours: int = Field(default=24, ge=1, le=168)

    @field_validator("session_secret_key")
    @classmethod
    def _validate_secret(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value().strip()) < 32:
            raise ValueError("STORE_SESSION_SECRET_KEY 长度不得少于 32 个字符")
        return value

    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_allow_origins.split(",") if o.strip()]


@lru_cache(maxsize=1)
def get_settings() -> StoreSettings:
    return StoreSettings()  # type: ignore[call-arg]
