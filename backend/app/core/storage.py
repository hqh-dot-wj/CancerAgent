"""S3 兼容对象存储客户端与统一对象键布局（对齐 docs/architecture.md 第 8.5 节）。

对象存储目录布局：
- raw/{kb_id}/{document_id}/{filename}         原文件
- parsed/{document_id}/content.md              解析后的 Markdown
- parsed/{document_id}/blocks.json             解析出的块结构（分块的唯一输入）
- parsed/{document_id}/local.json              需要 OCR 时先存的本地解析页
- parsed/{document_id}/ocr/{n}.json            第 n 个 OCR 作业的归一化结果
- parsed/{document_id}/images/{n}.png          抽取出的图片
- packages/{package_id}/{version}/{version_row_id}.agentpkg  已下载的包（只读）
- runs/{run_id}/skills/{session_key}/{seq}-{token}.tar.gz  技能会话的工作区快照
- runs/{run_id}/files/{file_id}                运行产出的文件
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import anyio
import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import ClientError

from app.core.config import Settings

_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
# Content-Disposition 的 ASCII 兜底文件名里不能出现的字符
_UNSAFE_ASCII_RE = re.compile(r'[^\x20-\x7e]|["\\]')
# 文件名规整后什么都不剩时用它
UNNAMED_FILE = "未命名"
# S3 DeleteObjects 一次最多 1000 个键
_DELETE_BATCH_SIZE = 1000
_SNAPSHOT_SEQ_RE = re.compile(r"/(\d+)-[^/]+$")
_NOT_FOUND_CODES = frozenset({"404", "NoSuchKey", "NotFound"})
_CONNECT_TIMEOUT_SECONDS = 5
_READ_TIMEOUT_SECONDS = 30


class ObjectNotFoundError(LookupError):
    """对象不存在。调用方据此区分「文件丢了」和「存储暂时不可用」（其余异常）。"""

    def __init__(self, key: str) -> None:
        super().__init__(f"对象不存在: {key}")
        self.key = key


class ObjectsNotDeletedError(RuntimeError):
    """批量删除里有对象没删掉。S3 对这种失败不报错，只写在响应里；keys 是没删掉的那些。"""

    def __init__(self, keys: Sequence[str], reasons: Collection[str]) -> None:
        super().__init__(f"{len(keys)} 个对象没有删掉：{'、'.join(sorted(reasons))}")
        self.keys = tuple(keys)


@dataclass(frozen=True, slots=True)
class StoredObjectInfo:
    """上传完成后的对象校验元信息。"""

    bucket: str
    key: str
    size_bytes: int
    sha256: str


@dataclass(frozen=True, slots=True)
class PresignedPost:
    """预签名 POST 直传表单：浏览器把 fields 原样放进 multipart 表单，最后附上 file 字段。"""

    url: str
    fields: dict[str, str]
    expires_in: int


@dataclass(frozen=True, slots=True)
class ObjectHead:
    """HEAD 请求拿到的对象元信息（不含内容校验和）。"""

    key: str
    size_bytes: int
    content_type: str | None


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


def filename_or_unnamed(filename: str) -> str:
    """规整过的文件名；规整后什么都不剩的（只有空白，或者空白加点）给兜底名，不抛错。"""
    try:
        return sanitize_filename(filename)
    except ValueError:
        return UNNAMED_FILE


def attachment_disposition(filename: str) -> str:
    """下载用的 Content-Disposition：filename 是 ASCII 兜底，filename* 按 RFC 6266 带原名（UTF-8）。

    兜底名里非 ASCII、引号、反斜杠、控制字符都换成下划线，老浏览器至少能拿到扩展名。
    """
    name = sanitize_filename(filename)
    fallback = _UNSAFE_ASCII_RE.sub("_", name)
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(name, safe='')}"


def raw_document_key(kb_id: str, document_id: str, filename: str) -> str:
    return (
        f"raw/{_validate_segment(kb_id, 'kb_id')}/"
        f"{_validate_segment(document_id, 'document_id')}/"
        f"{sanitize_filename(filename)}"
    )


def parsed_markdown_key(document_id: str) -> str:
    return f"parsed/{_validate_segment(document_id, 'document_id')}/content.md"


def parsed_blocks_key(document_id: str) -> str:
    return f"parsed/{_validate_segment(document_id, 'document_id')}/blocks.json"


def parsed_local_key(document_id: str) -> str:
    return f"parsed/{_validate_segment(document_id, 'document_id')}/local.json"


def parsed_ocr_key(document_id: str, index: int) -> str:
    if index < 0:
        raise ValueError("OCR 作业序号不得为负数")
    return f"parsed/{_validate_segment(document_id, 'document_id')}/ocr/{index}.json"


def parsed_figures_key(document_id: str) -> str:
    """图片描述 figures.json（knowledge-figures-v1.md 第 5.5 节）。"""
    return f"parsed/{_validate_segment(document_id, 'document_id')}/figures.json"


def parsed_figure_key(document_id: str, digest: str) -> str:
    """送模型前处理过的图片；digest 是原始字节的 sha256，格式靠魔数区分（PNG 或 JPEG）。"""
    if not _SHA256_HEX_RE.fullmatch(digest):
        raise ValueError("图片摘要必须是 64 位小写十六进制")
    return f"parsed/{_validate_segment(document_id, 'document_id')}/figures/{digest}"


def document_prefixes(kb_id: str, document_id: str) -> tuple[str, str]:
    """一个文档在对象存储里的全部前缀：原文件目录与解析产物目录（都以 / 结尾）。"""
    safe_doc = _validate_segment(document_id, "document_id")
    return (f"raw/{_validate_segment(kb_id, 'kb_id')}/{safe_doc}/", f"parsed/{safe_doc}/")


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


def skill_workspace_prefix(run_id: str, session_key: str) -> str:
    """一个技能会话的全部工作区快照（store-v1.md 10.1），以 / 结尾。"""
    safe_run = _validate_segment(run_id, "run_id")
    return f"runs/{safe_run}/skills/{_validate_segment(session_key, 'session_key')}/"


def skill_workspace_key(run_id: str, session_key: str, seq: int, token: str) -> str:
    """token 每写一份现造一个：两次执行撞上时序号一样，各写各的，不会盖掉对方的。用哪一份以库里记的
    键为准。"""
    if seq < 1:
        raise ValueError("工作区快照的序号从 1 起")
    prefix = skill_workspace_prefix(run_id, session_key)
    return f"{prefix}{seq}-{_validate_segment(token, 'token')}.tar.gz"


def skill_workspace_seq(key: str) -> int | None:
    """快照的对象键里的序号；不是快照的键为 None。"""
    found = _SNAPSHOT_SEQ_RE.search(key)
    return int(found.group(1)) if found else None


def run_file_key(run_id: str, file_id: str) -> str:
    """运行产出的文件（store-v1.md 10.5）；原名只存库里，不进对象键。"""
    safe_run = _validate_segment(run_id, "run_id")
    return f"runs/{safe_run}/files/{_validate_segment(file_id, 'file_id')}"


def generated_media_key(date_bucket: str, artifact_id: str, ext: str) -> str:
    """大模型网关生成的图片/音视频持久化对象键：generated/{YYYY-MM-DD}/{artifact_id}.{ext}。"""
    safe_date = _validate_segment(date_bucket, "date_bucket")
    safe_id = _validate_segment(artifact_id, "artifact_id")
    safe_ext = _validate_segment(ext.lstrip("."), "ext")
    return f"generated/{safe_date}/{safe_id}.{safe_ext}"


def _boto_client(settings: Settings, endpoint_url: str) -> Any:
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url,
        region_name=settings.s3_region,
        aws_access_key_id=settings.s3_access_key or None,
        aws_secret_access_key=settings.s3_secret_key.get_secret_value() or None,
        config=BotoConfig(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=_CONNECT_TIMEOUT_SECONDS,
            read_timeout=_READ_TIMEOUT_SECONDS,
        ),
    )


class S3StorageClient:
    """S3 兼容对象存储异步封装（适配 MinIO / AWS S3 / 阿里云 OSS / RustFS）。"""

    def __init__(self, settings: Settings) -> None:
        self.bucket = settings.s3_bucket
        self.default_presign_expires = settings.s3_presign_expires_seconds
        self._client: Any = _boto_client(settings, settings.s3_endpoint_url)
        # 预签名只在本地算签名、不发请求：按浏览器能到达的地址生成。
        # 预签名 URL（GET、PUT）的签名含主机名，换地址必须换客户端，不能事后替换 URL 里的主机
        public = settings.s3_public_endpoint_url
        self._presign_client: Any = _boto_client(settings, public) if public else self._client

    def presign_put_url(
        self,
        key: str,
        *,
        content_type: str = "application/octet-stream",
        expires_in: int | None = None,
    ) -> str:
        """生成预签名上传 URL，供前端直传对象存储（对齐第 9.1 节）。"""
        url: str = self._presign_client.generate_presigned_url(
            ClientMethod="put_object",
            Params={
                "Bucket": self.bucket,
                "Key": key,
                "ContentType": content_type,
            },
            ExpiresIn=expires_in or self.default_presign_expires,
        )
        return url

    def presign_post(
        self,
        key: str,
        *,
        max_bytes: int,
        content_type: str | None = None,
        expires_in: int | None = None,
    ) -> PresignedPost:
        """生成预签名 POST 表单：用 content-length-range 把上传大小限制在 max_bytes 以内。"""
        if max_bytes < 1:
            raise ValueError("max_bytes 必须为正数")
        ttl = expires_in or self.default_presign_expires
        conditions: list[Any] = [["content-length-range", 1, max_bytes]]
        fields: dict[str, str] = {}
        if content_type:
            fields["Content-Type"] = content_type
            conditions.append({"Content-Type": content_type})
        post: dict[str, Any] = self._presign_client.generate_presigned_post(
            Bucket=self.bucket,
            Key=key,
            Fields=fields or None,
            Conditions=conditions,
            ExpiresIn=ttl,
        )
        return PresignedPost(
            url=str(post["url"]),
            fields={str(k): str(v) for k, v in dict(post["fields"]).items()},
            expires_in=ttl,
        )

    def presign_get_url(
        self, key: str, *, expires_in: int | None = None, filename: str | None = None
    ) -> str:
        """生成预签名下载 URL。给了 filename 时响应带 Content-Disposition，浏览器按这个名字保存。"""
        params: dict[str, str] = {"Bucket": self.bucket, "Key": key}
        if filename:
            params["ResponseContentDisposition"] = attachment_disposition(filename)
        url: str = self._presign_client.generate_presigned_url(
            ClientMethod="get_object",
            Params=params,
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
        """对象不存在时抛 ObjectNotFoundError。"""

        def _download() -> bytes:
            try:
                resp = self._client.get_object(Bucket=self.bucket, Key=key)
            except ClientError as exc:
                code = str(exc.response.get("Error", {}).get("Code", ""))
                if code in _NOT_FOUND_CODES:
                    raise ObjectNotFoundError(key) from exc
                raise
            body = resp["Body"]
            try:
                content: bytes = body.read()
                return content
            finally:
                body.close()

        return await anyio.to_thread.run_sync(_download)

    async def head_object(self, key: str) -> ObjectHead | None:
        """对象不存在时返回 None。"""

        def _head() -> ObjectHead | None:
            try:
                resp = self._client.head_object(Bucket=self.bucket, Key=key)
            except ClientError as exc:
                code = str(exc.response.get("Error", {}).get("Code", ""))
                if code in _NOT_FOUND_CODES:
                    return None
                raise
            return ObjectHead(
                key=key,
                size_bytes=int(resp.get("ContentLength", 0)),
                content_type=resp.get("ContentType"),
            )

        return await anyio.to_thread.run_sync(_head)

    def _keys_under(self, prefix: str) -> list[str]:
        """前缀必须以 / 结尾，免得带上同名前缀的兄弟目录。"""
        if not prefix.endswith("/") or prefix.strip("/") == "":
            raise ValueError(f"非法的对象前缀: {prefix!r}")
        paginator = self._client.get_paginator("list_objects_v2")
        pages = paginator.paginate(Bucket=self.bucket, Prefix=prefix)
        return [str(item["Key"]) for page in pages for item in page.get("Contents", [])]

    async def list_keys(self, prefix: str) -> list[str]:
        """前缀下全部对象的键；前缀以 / 结尾。"""
        return await anyio.to_thread.run_sync(self._keys_under, prefix)

    async def delete_prefix(self, prefix: str) -> int:
        """删除前缀下的全部对象，返回删除个数；有没删掉的抛 ObjectsNotDeletedError。

        前缀以 / 结尾。
        """

        def _delete_all() -> int:
            keys = self._keys_under(prefix)
            self._delete_batches(keys)
            return len(keys)

        return await anyio.to_thread.run_sync(_delete_all)

    async def delete_objects(self, keys: Sequence[str]) -> None:
        """一次删多个对象，不存在的不算错；有没删掉的抛 ObjectsNotDeletedError。"""
        if keys:
            await anyio.to_thread.run_sync(self._delete_batches, list(keys))

    def _delete_batches(self, keys: list[str]) -> None:
        """每一批都删过再报错：个别删不掉的，不耽误后面的。"""
        errors: list[dict[str, Any]] = []
        for start in range(0, len(keys), _DELETE_BATCH_SIZE):
            batch = keys[start : start + _DELETE_BATCH_SIZE]
            response = self._client.delete_objects(
                Bucket=self.bucket,
                Delete={"Objects": [{"Key": k} for k in batch], "Quiet": True},
            )
            errors += response.get("Errors", [])
        if errors:
            raise ObjectsNotDeletedError(
                [str(item.get("Key", "")) for item in errors],
                {str(item.get("Code", "")) for item in errors},
            )

    async def delete_object(self, key: str) -> None:
        await anyio.to_thread.run_sync(
            lambda: self._client.delete_object(Bucket=self.bucket, Key=key)
        )

    async def check_health(self) -> dict[str, str]:
        await anyio.to_thread.run_sync(lambda: self._client.head_bucket(Bucket=self.bucket))
        return {"status": "ok", "bucket": self.bucket}
