"""内网对象存储图片安全内联转运器（S3/MinIO 私有对象 -> Base64 内联块）。

解决企业内网对象存储图片无法被公有云多模态大模型直接通过 URL 拉取的痛点。
"""

from __future__ import annotations

import base64
import dataclasses
from typing import Protocol

from app.core.errors import AppError
from app.model_hub.domain.ir import CanonicalMessage, ChatRequest, ContentPart, ImagePart

DEFAULT_MAX_INLINE_IMAGE_BYTES = 5 * 1024 * 1024  # 5 MiB


class ObjectBytesFetcher(Protocol):
    async def get_bytes(self, key: str) -> bytes: ...


async def inline_internal_images(
    request: ChatRequest,
    fetcher: ObjectBytesFetcher | None,
    *,
    max_image_bytes: int = DEFAULT_MAX_INLINE_IMAGE_BYTES,
) -> ChatRequest:
    """将消息中引用内部对象存储 storage_key 的图片拉取并转换为 Base64 数据。"""
    has_storage_img = any(
        isinstance(part, ImagePart) and part.storage_key and not part.base64_data
        for msg in request.messages
        for part in msg.parts
    )
    if not has_storage_img:
        return request

    if fetcher is None:
        raise AppError(
            status_code=500,
            code="STORAGE_FETCHER_UNAVAILABLE",
            title="无法读取内部存储图片",
            detail="模型网关未绑定对象存储读取器，无法转运内网多模态图片",
        )

    new_messages: list[CanonicalMessage] = []
    for msg in request.messages:
        new_parts: list[ContentPart] = []
        for part in msg.parts:
            if isinstance(part, ImagePart) and part.storage_key and not part.base64_data:
                raw = await fetcher.get_bytes(part.storage_key)
                if len(raw) > max_image_bytes:
                    raise AppError(
                        status_code=413,
                        code="MULTIMODAL_IMAGE_TOO_LARGE",
                        title="多模态输入图片体积超限",
                        detail=f"图片 {part.storage_key} ({len(raw)}B) 超过上限 {max_image_bytes}B",
                    )
                b64 = base64.b64encode(raw).decode("ascii")
                new_parts.append(
                    ImagePart(
                        storage_key=part.storage_key,
                        base64_data=b64,
                        mime_type=part.mime_type,
                    )
                )
            else:
                new_parts.append(part)
        new_messages.append(CanonicalMessage(role=msg.role, parts=tuple(new_parts)))

    return dataclasses.replace(request, messages=tuple(new_messages))
