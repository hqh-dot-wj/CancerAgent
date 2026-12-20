"""ETag 生成与 If-Match / If-None-Match 乐观锁辅助（对齐 docs/architecture.md 附录 B）。

用于智能体草稿编辑等场景，防止多人同时编辑互相覆盖。
"""

from __future__ import annotations

import hashlib
from typing import Any

from app.core.errors import AppError
from app.core.utils.json_util import dumps_bytes


def compute_etag(value: Any, *, weak: bool = False) -> str:
    """根据对象内容或版本号生成确定性 HTTP ETag（使用 SHA-256 截断 128-bit）。"""
    if isinstance(value, (bytes, bytearray)):
        raw = bytes(value)
    elif isinstance(value, str):
        raw = value.encode("utf-8")
    else:
        raw = dumps_bytes(value, sort_keys=True)
    digest = hashlib.sha256(raw).hexdigest()[:32]
    return f'W/"{digest}"' if weak else f'"{digest}"'


def _strip_weak_prefix(tag: str) -> str:
    cleaned = tag.strip()
    if cleaned.startswith(("W/", "w/")):
        return cleaned[2:].strip()
    return cleaned


def _parse_etag_header(header_value: str) -> list[str]:
    return [part.strip() for part in header_value.split(",") if part.strip()]


def assert_if_match(
    if_match_header: str | None, current_etag: str, *, required: bool = True
) -> None:
    """校验更新请求的 If-Match 头与当前资源 ETag 是否一致，不匹配抛出 412。"""
    if not if_match_header or not if_match_header.strip():
        if required:
            raise AppError(
                status_code=428,
                code="PRECONDITION_REQUIRED",
                title="缺少并发控制请求头",
                detail="更新此资源必须在请求头中提供 If-Match（当前版本的 ETag）",
            )
        return

    candidates = _parse_etag_header(if_match_header)
    if "*" in candidates:
        return

    normalized_current = _strip_weak_prefix(current_etag)
    if any(_strip_weak_prefix(c) == normalized_current for c in candidates):
        return

    raise AppError(
        status_code=412,
        code="ETAG_MISMATCH",
        title="资源已被其他人修改",
        detail="提交的 If-Match 与服务器当前版本不一致，请刷新后重新编辑",
    )


def is_not_modified(if_none_match_header: str | None, current_etag: str) -> bool:
    """判断只读 GET 请求是否命中 If-None-Match（命中后可返回 304 Not Modified）。"""
    if not if_none_match_header or not if_none_match_header.strip():
        return False
    candidates = _parse_etag_header(if_none_match_header)
    if "*" in candidates:
        return True
    normalized_current = _strip_weak_prefix(current_etag)
    return any(_strip_weak_prefix(c) == normalized_current for c in candidates)
