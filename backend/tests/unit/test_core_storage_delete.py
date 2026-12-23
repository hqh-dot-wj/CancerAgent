"""批量删除、列出对象（app/core/storage.py）。

S3 把单个对象的失败写在响应里，不报错，这里要认出来。
"""

from __future__ import annotations

from typing import Any

import pytest

from app.core.config import Settings
from app.core.storage import ObjectsNotDeletedError, S3StorageClient

pytestmark = pytest.mark.unit

BATCH = 1000


class _Client:
    """boto 客户端的替身：locked 里的删不掉，别的照删。"""

    def __init__(self, keys: list[str], locked: frozenset[str] = frozenset()) -> None:
        self.keys = keys
        self.locked = locked
        self.batches: list[int] = []

    def delete_objects(self, *, Bucket: str, Delete: dict[str, Any]) -> dict[str, Any]:
        asked = [item["Key"] for item in Delete["Objects"]]
        self.batches.append(len(asked))
        self.keys = [key for key in self.keys if key not in asked or key in self.locked]
        errors = [{"Key": key, "Code": "AccessDenied"} for key in asked if key in self.locked]
        return {"Errors": errors} if errors else {}

    def get_paginator(self, name: str) -> _Client:
        assert name == "list_objects_v2"
        return self

    def paginate(self, *, Bucket: str, Prefix: str) -> list[dict[str, Any]]:
        return [{"Contents": [{"Key": key} for key in self.keys if key.startswith(Prefix)]}]


def _storage(settings: Settings, client: _Client) -> S3StorageClient:
    storage = S3StorageClient(settings)
    storage._client = client
    return storage


async def test_objects_that_stay_are_reported_after_every_batch(test_settings: Settings) -> None:
    keys = [f"runs/r1/files/rf_{number}" for number in range(BATCH + 5)]
    client = _Client(list(keys), frozenset({keys[0], keys[-1]}))
    with pytest.raises(ObjectsNotDeletedError, match="2 个对象没有删掉：AccessDenied") as caught:
        await _storage(test_settings, client).delete_objects(keys)
    # 第一批里就有删不掉的，后一批照样删
    assert client.batches == [BATCH, 5]
    assert caught.value.keys == (keys[0], keys[-1])
    assert client.keys == [keys[0], keys[-1]]


async def test_missing_objects_and_empty_lists_are_fine(test_settings: Settings) -> None:
    client = _Client([])
    storage = _storage(test_settings, client)
    await storage.delete_objects(["runs/r1/files/rf_gone"])
    await storage.delete_objects([])
    assert client.batches == [1]


async def test_deleting_a_prefix_reports_leftovers_too(test_settings: Settings) -> None:
    client = _Client(["raw/a/1", "raw/a/2", "raw/ab/3"], frozenset({"raw/a/2"}))
    storage = _storage(test_settings, client)
    with pytest.raises(ObjectsNotDeletedError):
        await storage.delete_prefix("raw/a/")
    assert client.keys == ["raw/a/2", "raw/ab/3"]
    client.locked = frozenset()
    assert await storage.delete_prefix("raw/a/") == 1
    assert client.keys == ["raw/ab/3"]


async def test_listing_stays_inside_the_directory(test_settings: Settings) -> None:
    storage = _storage(test_settings, _Client(["raw/a/1", "raw/a/2", "raw/ab/3"]))
    assert await storage.list_keys("raw/a/") == ["raw/a/1", "raw/a/2"]
    assert await storage.list_keys("raw/none/") == []


@pytest.mark.parametrize("prefix", ["raw/a", "/", ""])
async def test_a_prefix_that_is_not_a_directory_is_refused(
    test_settings: Settings, prefix: str
) -> None:
    client = _Client(["raw/a/1", "raw/ab/3"])
    storage = _storage(test_settings, client)
    for attempt in (storage.list_keys(prefix), storage.delete_prefix(prefix)):
        with pytest.raises(ValueError, match="非法的对象前缀"):
            await attempt
    assert client.keys == ["raw/a/1", "raw/ab/3"]
