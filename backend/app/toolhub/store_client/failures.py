"""同步失败的原因（docs/design/store-v1.md 6.2）：三类错误码，和给管理员看的一句说明。

说明里不带仓库的地址和堆栈：python-tuf、httpx 的原始报错里有完整地址，只放在 __cause__ 里进日志。
"""

from __future__ import annotations

from tuf.api.exceptions import (
    BadVersionNumberError,
    DownloadError,
    DownloadHTTPError,
    DownloadLengthMismatchError,
    ExpiredMetadataError,
    LengthOrHashMismatchError,
    RepositoryError,
    SlowRetrievalError,
    UnsignedMetadataError,
)

from app.toolhub.enums import StoreSyncError

__all__ = ["IndexInvalidError", "StoreSyncFailedError", "sync_failure"]

UNREACHABLE = "连不上仓库"

# 按顺序匹配：子类在前
_INVALID_REASONS: tuple[tuple[type[Exception], str], ...] = (
    (BadVersionNumberError, "签名元数据的版本号不对，可能被换成了旧版本"),
    (UnsignedMetadataError, "签名元数据的签名不对"),
    (LengthOrHashMismatchError, "下载的内容和签名元数据里的长度或哈希不符"),
    (DownloadLengthMismatchError, "下载的内容超过了签名元数据里的长度或大小上限"),
    (RepositoryError, "签名元数据不合规"),
)


class StoreSyncFailedError(Exception):
    """一次同步失败。str(exc) 就是给管理员看的说明。"""

    def __init__(self, code: StoreSyncError, message: str) -> None:
        super().__init__(message)
        self.code = code


class IndexInvalidError(StoreSyncFailedError):
    """签名对得上，但目录或吊销清单的内容平台不能用。"""

    def __init__(self, message: str) -> None:
        super().__init__(StoreSyncError.STORE_METADATA_INVALID, message)


def sync_failure(exc: RepositoryError | DownloadError) -> StoreSyncFailedError:
    """python-tuf 的异常分成三类：连不上、元数据过期、校验不过。"""
    if isinstance(exc, ExpiredMetadataError):
        return StoreSyncFailedError(
            StoreSyncError.STORE_METADATA_EXPIRED, "仓库的签名元数据已经过期"
        )
    for kind, message in _INVALID_REASONS:
        if isinstance(exc, kind):
            return StoreSyncFailedError(StoreSyncError.STORE_METADATA_INVALID, message)
    return StoreSyncFailedError(StoreSyncError.STORE_UNREACHABLE, _unreachable_reason(exc))


def _unreachable_reason(exc: Exception) -> str:
    if isinstance(exc, DownloadHTTPError):
        return f"仓库返回 HTTP {exc.status_code}"
    if isinstance(exc, SlowRetrievalError):
        return "连接仓库超时"
    return UNREACHABLE
