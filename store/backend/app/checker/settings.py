"""store-checker 自己的设置（docs/design/store-v1.md 4.6）。

store-checker 没有数据库和密钥，所以不用 StoreSettings；前缀一样是 STORE_。
"""

from __future__ import annotations

from typing import Literal, Self

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_LICENSE_ALLOWLIST = (
    "0BSD,Apache-2.0,BSD-2-Clause,BSD-3-Clause,CC0-1.0,ISC,MIT,MIT-0,MPL-2.0,PSF-2.0,Unlicense,Zlib"
)


def _csv(raw: str) -> frozenset[str]:
    return frozenset(item.strip() for item in raw.split(",") if item.strip())


class CheckerSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="STORE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: Literal["dev", "staging", "prod"] = "dev"
    checker_tool_timeout_seconds: int = Field(
        default=60, ge=1, le=600, description="一个外部扫描器最多跑多久"
    )
    checker_run_timeout_seconds: int = Field(
        default=240,
        ge=10,
        le=3600,
        description="一次检查最多跑多久；要小于 store-worker 的 STORE_CHECKER_TIMEOUT_SECONDS",
    )
    checker_skip: str = Field(
        default="", description="开发环境里没装、要跳过的外部扫描器（逗号分隔），prod 不允许"
    )
    runtimes_file: str | None = Field(
        default=None, description="运行环境清单，和 executor 镜像里的 runtime.json 相同（8.3）"
    )
    license_allowlist: str = DEFAULT_LICENSE_ALLOWLIST

    @field_validator("runtimes_file", mode="before")
    @classmethod
    def _blank_to_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def _validate_prod(self) -> Self:
        if self.app_env == "prod" and self.checker_skip_set():
            raise ValueError("生产环境不能设 STORE_CHECKER_SKIP：每个检查器都要跑")
        return self

    def checker_skip_set(self) -> frozenset[str]:
        return _csv(self.checker_skip)

    def license_allow_set(self) -> frozenset[str]:
        return _csv(self.license_allowlist)
