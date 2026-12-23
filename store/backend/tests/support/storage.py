"""对象存储的内存实现，接口同 app/storage.py 的 PackageStorage。"""

from __future__ import annotations

from app.storage import DEFAULT_CONTENT_TYPE, Bucket, ObjectMissingError


class MemoryStorage:
    """objects 按 (桶, 键) 存内容；headers 记下 content_type 和 cache_control，供断言。

    fail_puts 里的键写入时抛异常，用来测中途失败。
    """

    def __init__(self) -> None:
        self.objects: dict[tuple[Bucket, str], bytes] = {}
        self.headers: dict[tuple[Bucket, str], tuple[str, str | None]] = {}
        self.fail_puts: set[str] = set()

    async def put(
        self,
        bucket: Bucket,
        key: str,
        data: bytes,
        *,
        content_type: str = DEFAULT_CONTENT_TYPE,
        cache_control: str | None = None,
    ) -> None:
        if key in self.fail_puts:
            raise OSError(f"模拟写入失败：{key}")
        self.objects[bucket, key] = data
        self.headers[bucket, key] = (content_type, cache_control)

    async def get(self, bucket: Bucket, key: str) -> bytes:
        try:
            return self.objects[bucket, key]
        except KeyError:
            raise ObjectMissingError(key) from None

    async def delete(self, bucket: Bucket, key: str) -> None:
        self.objects.pop((bucket, key), None)

    async def list_keys(self, bucket: Bucket, prefix: str) -> list[str]:
        return sorted(
            key for owner, key in self.objects if owner is bucket and key.startswith(prefix)
        )

    async def check_health(self) -> dict[str, str]:
        return {"status": "ok"}
