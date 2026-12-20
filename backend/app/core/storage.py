"""S3 兼容对象存储客户端与统一对象键布局（对齐 docs/architecture.md 第 8.5 节）。

对象存储目录布局：
- raw/{kb_id}/{document_id}/{filename}         原文件
- parsed/{document_id}/content.md              解析后的 Markdown
- parsed/{document_id}/images/{n}.png          抽取出的图片
- packages/{package_id}/{version}.agentpkg     已下载的包（只读）
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from typing import Any

import anyio
import boto3
from botocore.config import Config as BotoConfig

from app.core.config import Settings

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")


@dataclass(frozen=True, slots=True)
class StoredObjectInfo:
    """上传完成后的对象校验元信息。"""

    bucket: str
    key: str
    size_bytes: int
    sha256: str


def _validate_segment(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned or cleaned in {".", ".."} or "/" in cleaned or "\\" in cleaned:
        raise ValueError(f"非法的对象路径段 {field_name}: {value!r}")
    if not _SAFE_SEGMENT_RE.match(cleaned):
        raise ValueError(f"对象路径段 {field_name} 包含不允许的字符: {value!r}")
    return cleaned


def sanitize_filename(filename: str) -> str:
    """剥离路径前缀并清洗文件名，防止路径穿越攻击。"""
    base = filename.replace("\\", "/").split("/")[-1].strip()
    if not base or base in {".", ".."}:
        raise ValueError(f"非法文件名: {filename!r}")
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", "_", base)
    return cleaned[:255]


def raw_document_key(kb_id: str, document_id: str, filename: str) -> str:
    return (
        f"raw/{_validate_segment(kb_id, 'kb_id')}/"
        f"{_validate_segment(document_id, 'document_id')}/"
        f"{sanitize_filename(filename)}"
    )


def parsed_markdown_key(document_id: str) -> str:
    return f"parsed/{_validate_segment(document_id, 'document_id')}/content.md"


def parsed_image_key(document_id: str, index: int) -> str:
    if index < 0:
        raise ValueError("图片序号不得为负数")
    return f"parsed/{_validate_segment(document_id, 'document_id')}/images/{index}.png"


def package_archive_key(package_id: str, version: str) -> str:
    # 包 ID 如 com.example/douyin-publisher，允许一段命名空间 + 一段包名
    parts = [p for p in package_id.strip().split("/") if p]
    if len(parts) not in {1, 2}:
        raise ValueError(f"非法包 ID: {package_id!r}")
    safe_pkg = "/".join(_validate_segment(p, "package_id") for p in parts)
    safe_ver = _validate_segment(version, "version")
    return f"packages/{safe_pkg}/{safe_ver}.agentpkg"


def generated_media_key(date_bucket: str, artifact_id: str, ext: str) -> str:
    """大模型网关生成的图片/音视频持久化对象键：generated/{YYYY-MM-DD}/{artifact_id}.{ext}。"""
    safe_date = _validate_segment(date_bucket, "date_bucket")
    safe_id = _validate_segment(artifact_id, "artifact_id")
    safe_ext = _validate_segment(ext.lstrip("."), "ext")
    return f"generated/{safe_date}/{safe_id}.{safe_ext}"


class S3StorageClient:
    """S3 兼容对象存储异步封装（适配 MinIO / AWS S3 / 阿里云 OSS / RustFS）。"""

    def __init__(self, settings: Settings) -> None:
        self.bucket = settings.s3_bucket
        self.default_presign_expires = settings.s3_presign_expires_seconds
        self._client: Any = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            region_name=settings.s3_region,
            aws_access_key_id=settings.s3_access_key or None,
            aws_secret_access_key=settings.s3_secret_key.get_secret_value() or None,
            config=BotoConfig(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
                connect_timeout=5,
                read_timeout=30,
            ),
        )

    def presign_put_url(
        self,
        key: str,
        *,
        content_type: str = "application/octet-stream",
        expires_in: int | None = None,
    ) -> str:
        """生成预签名上传 URL，供前端直传对象存储（对齐第 9.1 节）。"""
        url: str = self._client.generate_presigned_url(
            ClientMethod="put_object",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "ContentType": content_type,
            },
            ExpiresIn=expires_in or self.default_presign_expires,
        )
        return url

    def presign_get_url(self, key: str, *, expires_in: int | None = None) -> str:
        """生成预签名下载 URL。"""
        url: str = self._client.generate_presigned_url(
            ClientMethod="get_object",
            Params={"Bucket": self.bucket, "Key": key},
            ExpiresIn=expires_in or self.default_presign_expires,
        )
        return url

    async def put_bytes(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
    ) -> StoredObjectInfo:
        digest = hashlib.sha256(data).hexdigest()
        await anyio.to_thread.run_sync(
            lambda: self._client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=data,
                ContentType=content_type,
            )
        )
        return StoredObjectInfo(
            bucket=self.bucket,
            key=key,
            size_bytes=len(data),
            sha256=digest,
        )

    async def get_bytes(self, key: str) -> bytes:
        def _download() -> bytes:
            resp = self._client.get_object(Bucket=self.bucket, Key=key)
            body = resp["Body"]
            try:
                content: bytes = body.read()
                return content
            finally:
                body.close()

        return await anyio.to_thread.run_sync(_download)

    async def delete_object(self, key: str) -> None:
        await anyio.to_thread.run_sync(
            lambda: self._client.delete_object(Bucket=self.bucket, Key=key)
        )

    async def check_health(self) -> dict[str, str]:
        await anyio.to_thread.run_sync(lambda: self._client.head_bucket(Bucket=self.bucket))
        return {"status": "ok", "bucket": self.bucket}
