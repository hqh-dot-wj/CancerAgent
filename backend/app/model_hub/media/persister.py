"""上游生成媒体安全转存器（将 Base64 或外部短期失效临时 URL 永久持久化至平台自有对象存储）。"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Protocol

import httpx

from app.core.errors import AppError
from app.core.http_safety import HostResolver, IPNetwork, SafeHttpClient
from app.core.storage import generated_media_key
from app.core.utils.ids import new_prefixed_id
from app.model_hub.domain.multimodal_ir import StoredMediaArtifact

DEFAULT_MAX_GENERATED_MEDIA_BYTES = 25 * 1024 * 1024  # 25 MiB

_MIME_TO_EXT: dict[str, str] = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/gif": "gif",
    "audio/mpeg": "mp3",
    "audio/wav": "wav",
    "video/mp4": "mp4",
}


class ObjectStorageWriter(Protocol):
    """对象存储读写最小端口（S3StorageClient 原生满足此协议）。"""

    async def get_bytes(self, key: str) -> bytes: ...
    async def put_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
    ) -> Any: ...


async def persist_generated_media_bytes(
    raw_bytes: bytes,
    *,
    storage: ObjectStorageWriter | None,
    mime_type: str = "image/png",
    max_bytes: int = DEFAULT_MAX_GENERATED_MEDIA_BYTES,
) -> StoredMediaArtifact:
    """校验体积并将生成的媒体字节流写入平台内部对象存储。"""
    if len(raw_bytes) > max_bytes:
        raise AppError(
            status_code=413,
            code="GENERATED_MEDIA_TOO_LARGE",
            title="模型生成媒体文件超过平台上限",
            detail=f"生成文件大小 {len(raw_bytes)}B 超过上限 {max_bytes}B",
        )
    if storage is None:
        raise AppError(
            status_code=500,
            code="MEDIA_STORAGE_WRITER_UNAVAILABLE",
            title="对象存储写入器未配置",
            detail="模型网关未绑定对象存储写入器，无法持久化生成的媒体资产",
        )

    clean_mime = mime_type.split(";")[0].strip().lower() or "image/png"
    ext = _MIME_TO_EXT.get(clean_mime, "bin")
    date_bucket = datetime.now(tz=UTC).strftime("%Y-%m-%d")
    key = generated_media_key(date_bucket, new_prefixed_id("med"), ext)
    digest = hashlib.sha256(raw_bytes).hexdigest()

    await storage.put_bytes(key, raw_bytes, content_type=clean_mime)
    return StoredMediaArtifact(
        storage_key=key,
        mime_type=clean_mime,
        size_bytes=len(raw_bytes),
        sha256=digest,
    )


async def persist_from_base64_or_temp_url(
    *,
    storage: ObjectStorageWriter | None,
    b64_data: str | None = None,
    temp_url: str | None = None,
    default_mime_type: str = "image/png",
    proxy_url: str | None = None,
    allow_private: bool = False,
    allowed_hosts: tuple[str, ...] | None = None,
    allowed_cidrs: Sequence[IPNetwork] | None = None,
    require_explicit_cidr: bool = False,
    resolver: HostResolver | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    max_bytes: int = DEFAULT_MAX_GENERATED_MEDIA_BYTES,
) -> StoredMediaArtifact:
    """统一将上游返回的 Base64 或短期签名临时链接安全拉取并转存进本平台对象存储。"""
    if b64_data:
        raw = base64.b64decode(b64_data)
        return await persist_generated_media_bytes(
            raw,
            storage=storage,
            mime_type=default_mime_type,
            max_bytes=max_bytes,
        )

    if not temp_url:
        raise AppError(
            status_code=502,
            code="UPSTREAM_MEDIA_EMPTY",
            title="上游未返回有效的生成媒体数据",
            detail="响应中既无 b64_json 也无有效下载 URL",
        )

    async with SafeHttpClient(
        proxy_url=proxy_url,
        allow_private=allow_private,
        allowed_domains=allowed_hosts,
        allowed_cidrs=allowed_cidrs,
        require_explicit_cidr=require_explicit_cidr,
        timeout_seconds=60.0,
        max_response_bytes=max_bytes,
        resolver=resolver,
        transport=transport,
    ) as client:
        resp = await client.request("GET", temp_url)

    if resp.status_code >= 400:
        raise AppError(
            status_code=502,
            code="UPSTREAM_MEDIA_DOWNLOAD_FAILED",
            title="拉取上游临时生成媒体失败",
            detail=f"拉取临时媒体 URL 返回 HTTP {resp.status_code}",
        )

    detected_mime = resp.headers.get("content-type") or default_mime_type
    return await persist_generated_media_bytes(
        resp.content,
        storage=storage,
        mime_type=detected_mime,
        max_bytes=max_bytes,
    )
