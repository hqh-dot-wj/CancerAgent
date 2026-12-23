"""对象存储的两个桶（docs/design/store-v1.md 4.1、5.2）。

- 私有桶：上传的制品和吊销后归档的制品，store-api 和 store-worker 都能读写；store-api 只给它的权限；
- 公开桶：元数据和目标文件，只有 store-worker 写，前面是只读的下载域名。

PackageStorage 是业务用的端口：S3 实现在这里，测试用 tests/support/storage.py 的内存实现。
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Protocol

import anyio
import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import ClientError

from app.config import StoreSettings

CONNECT_TIMEOUT_SECONDS = 5
READ_TIMEOUT_SECONDS = 30
DEFAULT_CONTENT_TYPE = "application/octet-stream"
_NOT_FOUND = frozenset({"404", "NoSuchKey", "NotFound"})


class Bucket(StrEnum):
    PRIVATE = "private"
    PUBLIC = "public"


class ObjectMissingError(LookupError):
    """对象不存在；存储暂时不可用时是别的异常。"""


def upload_key(version_id: str) -> str:
    """上传的制品在私有桶里的键。吊销后也留在这里，就是归档。"""
    return f"uploads/{version_id}.agentpkg"


class PackageStorage(Protocol):
    async def put(
        self,
        bucket: Bucket,
        key: str,
        data: bytes,
        *,
        content_type: str = DEFAULT_CONTENT_TYPE,
        cache_control: str | None = None,
    ) -> None: ...

    async def get(self, bucket: Bucket, key: str) -> bytes:
        """不存在时抛 ObjectMissingError。"""
        ...

    async def delete(self, bucket: Bucket, key: str) -> None:
        """不存在也算成功。"""
        ...

    async def list_keys(self, bucket: Bucket, prefix: str) -> list[str]: ...

    async def check_health(self) -> dict[str, str]:
        """给 store-api 的就绪检查用：只看私有桶，公开桶它没有权限。"""
        ...


class S3PackageStorage:
    def __init__(self, settings: StoreSettings) -> None:
        self._names = {
            Bucket.PRIVATE: settings.s3_private_bucket,
            Bucket.PUBLIC: settings.s3_public_bucket,
        }
        self._client: Any = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            region_name=settings.s3_region,
            aws_access_key_id=settings.s3_access_key or None,
            aws_secret_access_key=settings.s3_secret_key.get_secret_value() or None,
            config=BotoConfig(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                connect_timeout=CONNECT_TIMEOUT_SECONDS,
                read_timeout=READ_TIMEOUT_SECONDS,
            ),
        )

    async def put(
        self,
        bucket: Bucket,
        key: str,
        data: bytes,
        *,
        content_type: str = DEFAULT_CONTENT_TYPE,
        cache_control: str | None = None,
    ) -> None:
        extra = {"CacheControl": cache_control} if cache_control else {}
        await anyio.to_thread.run_sync(
            lambda: self._client.put_object(
                Bucket=self._names[bucket], Key=key, Body=data, ContentType=content_type, **extra
            )
        )

    async def get(self, bucket: Bucket, key: str) -> bytes:
        def _download() -> bytes:
            try:
                response = self._client.get_object(Bucket=self._names[bucket], Key=key)
            except ClientError as exc:
                if str(exc.response.get("Error", {}).get("Code", "")) in _NOT_FOUND:
                    raise ObjectMissingError(key) from exc
                raise
            with response["Body"] as body:
                return bytes(body.read())

        return await anyio.to_thread.run_sync(_download)

    async def delete(self, bucket: Bucket, key: str) -> None:
        await anyio.to_thread.run_sync(
            lambda: self._client.delete_object(Bucket=self._names[bucket], Key=key)
        )

    async def list_keys(self, bucket: Bucket, prefix: str) -> list[str]:
        def _list() -> list[str]:
            pages = self._client.get_paginator("list_objects_v2").paginate(
                Bucket=self._names[bucket], Prefix=prefix
            )
            return [str(item["Key"]) for page in pages for item in page.get("Contents", [])]

        return await anyio.to_thread.run_sync(_list)

    async def check_health(self) -> dict[str, str]:
        await anyio.to_thread.run_sync(
            lambda: self._client.head_bucket(Bucket=self._names[Bucket.PRIVATE])
        )
        return {"status": "ok"}
