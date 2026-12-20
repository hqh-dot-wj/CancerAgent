"""model_hub 媒体内联转运与生成产物持久化出口。"""

from app.model_hub.media.inliner import ObjectBytesFetcher, inline_internal_images
from app.model_hub.media.persister import (
    ObjectStorageWriter,
    persist_from_base64_or_temp_url,
    persist_generated_media_bytes,
)

__all__ = [
    "ObjectBytesFetcher",
    "ObjectStorageWriter",
    "inline_internal_images",
    "persist_from_base64_or_temp_url",
    "persist_generated_media_bytes",
]
