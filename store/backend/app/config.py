"""仓库服务的环境变量配置与校验（docs/design/store-v1.md 第 4、5 节）。

store-api、store-worker、store-cli 共用这一份，前缀 STORE_；store-checker 用自己的（app/checker/）。
生产环境（STORE_APP_ENV=prod）拒绝开发用的写法：本地签名密钥文件、不走 HTTPS 的 Cookie。
"""

from __future__ import annotations

from datetime import timedelta
from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

SECRET_MIN_LENGTH = 32
# 生产环境只允许这几种签名器：AWS、GCP、Azure 的 KMS，Vault Transit，HSM（PKCS#11）
PROD_SIGNER_SCHEMES = ("awskms:", "gcpkms:", "azurekms:", "hv:", "hsm:")
# timestamp 的有效期至少是重签间隔的几倍：有一次没签成，离过期也还有一整个间隔
TIMESTAMP_TTL_MIN_RESIGNS = 3


def _csv(raw: str) -> list[str]:
    return [item.strip() for item in raw.split(",") if item.strip()]


class StoreSettings(BaseSettings):
    """仓库服务的运行配置（独立的数据库、对象存储和签名密钥）。"""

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
    web_base_url: str = Field(
        default="http://localhost:5175", description="store-web 的地址，用来拼邀请和设置密码的链接"
    )

    database_url: str = Field(min_length=1, description="仓库独立 PostgreSQL 连接串")
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_max_overflow: int = Field(default=10, ge=0, le=100)

    # 账号与会话（4.2）
    session_secret_key: SecretStr = Field(description="加密 TOTP 密钥用的主密钥（至少 32 字符）")
    session_cookie_name: str = "store_session"
    session_ttl_seconds: int = Field(default=12 * 3600, ge=300, le=86400)
    session_idle_seconds: int = Field(default=2 * 3600, ge=60, le=86400)
    session_cookie_secure: bool | None = Field(
        default=None, description="留空时 dev 为 false，其余为 true"
    )
    login_max_failures: int = Field(default=5, ge=1, le=100)
    login_lockout_seconds: int = Field(default=900, ge=60, le=86400)
    login_ip_per_minute: int = Field(default=20, ge=1, le=1000)
    link_ttl_days: int = Field(default=7, ge=1, le=30, description="邀请、设置密码链接的有效期")
    totp_issuer: str = Field(default="Agent Store", min_length=1, max_length=64)

    # 对象存储（4.1）：私有桶放上传和归档的制品，公开桶放签过名的元数据和目标文件
    s3_endpoint_url: str = "http://localhost:9000"
    s3_region: str = "us-east-1"
    s3_access_key: str = ""
    s3_secret_key: SecretStr = SecretStr("")
    s3_private_bucket: str = Field(default="store-private", min_length=1)
    s3_public_bucket: str = Field(default="store-public", min_length=1)

    # 命名空间（4.3）
    dns_resolvers: str = Field(default="", description="DNS 服务器（逗号分隔），留空用系统的")
    dns_timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    namespace_claim_ttl_days: int = Field(default=7, ge=1, le=90)
    reserved_namespaces: str = Field(default="", description="只能由仓库管理员分配的命名空间")

    # 上传、检查与审核（4.5–4.7）
    upload_per_hour: int = Field(default=30, ge=1, le=10000, description="每个发布者每小时的上传数")
    versions_in_progress_max: int = Field(default=3, ge=1, le=50)
    review_policy: Literal["all", "risk"] = "all"
    review_l1_sample_percent: int = Field(default=10, ge=0, le=100)
    review_claim_minutes: int = Field(default=30, ge=1, le=1440)
    checker_url: str | None = Field(
        default=None, description="store-checker 的地址；留空时在本机起进程（只用于开发）"
    )
    checker_timeout_seconds: int = Field(default=300, ge=10, le=3600)

    # 签名索引（第 5 节）
    tuf_targets_signer: str | None = Field(default=None, description="签名器 URI（5.6）")
    tuf_snapshot_signer: str | None = Field(default=None, description="签名器 URI（5.6）")
    tuf_timestamp_signer: str | None = Field(default=None, description="签名器 URI（5.6）")
    tuf_hsm_pin: SecretStr = Field(default=SecretStr(""), description="在线签名器用 hsm: 时的 PIN")
    tuf_root_ttl_days: int = Field(default=365, ge=1, le=730)
    tuf_targets_ttl_days: int = Field(default=30, ge=1, le=365)
    tuf_snapshot_ttl_days: int = Field(default=7, ge=1, le=90)
    tuf_timestamp_ttl_hours: int = Field(default=24, ge=1, le=168)
    tuf_resign_minutes: int = Field(default=60, ge=5, le=720, description="定时重签的间隔")
    metadata_retention_days: int = Field(
        default=7, ge=1, le=365, description="旧的元数据、目录和吊销清单在公开桶里保留的天数"
    )

    # 后台任务（4.1）
    worker_poll_seconds: float = Field(default=1.0, gt=0, le=60)
    job_max_attempts: int = Field(default=3, ge=1, le=20)
    publish_max_attempts: int = Field(
        default=8, ge=1, le=20, description="发布任务单独算：默认的次数能撑过一小时的故障"
    )
    job_lease_seconds: int = Field(default=900, ge=30, le=7200)

    @field_validator("session_secret_key")
    @classmethod
    def _validate_secret(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value().strip()) < SECRET_MIN_LENGTH:
            raise ValueError("STORE_SESSION_SECRET_KEY 长度不得少于 32 个字符")
        return value

    @field_validator(
        "session_cookie_secure",
        "checker_url",
        "tuf_targets_signer",
        "tuf_snapshot_signer",
        "tuf_timestamp_signer",
        mode="before",
    )
    @classmethod
    def _blank_to_none(cls, value: object) -> object:
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def _validate_store(self) -> Self:
        if self.session_idle_seconds > self.session_ttl_seconds:
            raise ValueError("STORE_SESSION_IDLE_SECONDS 不能大于 STORE_SESSION_TTL_SECONDS")
        shortest = timedelta(minutes=self.tuf_resign_minutes) * TIMESTAMP_TTL_MIN_RESIGNS
        if timedelta(hours=self.tuf_timestamp_ttl_hours) < shortest:
            raise ValueError(
                "STORE_TUF_TIMESTAMP_TTL_HOURS 太短：至少要是 STORE_TUF_RESIGN_MINUTES 的 "
                f"{TIMESTAMP_TTL_MIN_RESIGNS} 倍，不然一次没签成就会过期"
            )
        if self.app_env == "prod":
            self._validate_prod()
        return self

    def _validate_prod(self) -> None:
        uris = self.signer_uris().values()
        if not all(uri.startswith(PROD_SIGNER_SCHEMES) for uri in uris):
            raise ValueError("生产环境的签名密钥要放在 KMS、Vault 或 HSM 里，不能用本地文件")
        if self.session_cookie_secure is False:
            raise ValueError("生产环境的会话 Cookie 只能走 HTTPS")

    def worker_problems(self) -> list[str]:
        """store-worker 启动前要配齐的；store-api 不需要，也不该拿到签名密钥的权限。"""
        problems = []
        if self.app_env == "prod" and self.checker_url is None:
            problems.append("生产环境必须配置 STORE_CHECKER_URL")
        missing = {"targets", "snapshot", "timestamp"} - self.signer_uris().keys()
        problems += [f"缺少 STORE_TUF_{role.upper()}_SIGNER" for role in sorted(missing)]
        return problems

    def signer_uris(self) -> dict[str, str]:
        """配了的在线签名器：角色 → URI。"""
        uris = {
            "targets": self.tuf_targets_signer,
            "snapshot": self.tuf_snapshot_signer,
            "timestamp": self.tuf_timestamp_signer,
        }
        return {role: uri for role, uri in uris.items() if uri is not None}

    def cookie_secure(self) -> bool:
        if self.session_cookie_secure is not None:
            return self.session_cookie_secure
        return self.app_env != "dev"

    def dns_resolver_list(self) -> list[str]:
        return _csv(self.dns_resolvers)

    def reserved_namespace_set(self) -> frozenset[str]:
        return frozenset(_csv(self.reserved_namespaces))


@lru_cache(maxsize=1)
def get_settings() -> StoreSettings:
    return StoreSettings()  # type: ignore[call-arg]


def settings_problem(error: ValidationError) -> str:
    """设置的校验错误写成一行，命令行用。不带填的值，里面有密钥。"""
    items = error.errors(include_input=False, include_url=False, include_context=False)
    return "；".join(
        f"{'.'.join(map(str, item['loc'])) or '设置'}：{item['msg']}" for item in items
    )
