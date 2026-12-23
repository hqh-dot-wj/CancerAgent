"""读目录和吊销清单（docs/design/store-v1.md 5.3）：按 JSON Schema 校验，不合规的整份不要。

schemas/ 里的两份是 docs/api/agentpkg/ 的副本，测试比对两边逐字节相同。schema 允许多出来的键，仓库
以后加字段时旧的平台照常能读；只有权限摘要 permissions 里不许：管理员要确认的是全部权限，漏掉一项
不认识的，等于没告诉他。
"""

from __future__ import annotations

import json
from functools import lru_cache
from importlib.resources import files
from typing import Any

from jsonschema import Draft202012Validator

from app.toolhub.store_client.failures import IndexInvalidError

__all__ = ["CATALOG_SCHEMA", "REVOCATIONS_SCHEMA", "read_catalog", "read_revocations"]

CATALOG_SCHEMA = "catalog-v1.schema.json"
REVOCATIONS_SCHEMA = "revocations-v1.schema.json"


@lru_cache(maxsize=2)
def _validator(schema: str) -> Draft202012Validator:
    text = files(__package__).joinpath("schemas", schema).read_text(encoding="utf-8")
    return Draft202012Validator(json.loads(text))


def read_catalog(raw: bytes) -> dict[str, Any]:
    return _read(raw, CATALOG_SCHEMA, "仓库目录")


def read_revocations(raw: bytes) -> dict[str, Any]:
    return _read(raw, REVOCATIONS_SCHEMA, "吊销清单")


def _read(raw: bytes, schema: str, title: str) -> dict[str, Any]:
    try:
        document = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise IndexInvalidError(f"{title}不是合法的 JSON") from exc
    error = next(_validator(schema).iter_errors(document), None)
    if error is not None:
        # 只说位置：jsonschema 的说明里带着整段内容，留在 __cause__ 里进日志
        raise IndexInvalidError(f"{title}不合规，位置 {error.json_path}") from error
    result: dict[str, Any] = document
    return result
