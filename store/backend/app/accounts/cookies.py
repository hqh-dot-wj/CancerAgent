"""会话的 Cookie（docs/design/store-v1.md 4.2）。"""

from __future__ import annotations

from fastapi import Response

from app.config import StoreSettings


def set_session_cookie(response: Response, settings: StoreSettings, token: str) -> None:
    _write(response, settings, token, max_age=settings.session_ttl_seconds)


def clear_session_cookie(response: Response, settings: StoreSettings) -> None:
    _write(response, settings, "", max_age=0)


def _write(response: Response, settings: StoreSettings, value: str, *, max_age: int) -> None:
    """清除时的属性要和设置时一样，浏览器才认得是同一个。不设 domain：只发回签发它的主机。"""
    response.set_cookie(
        key=settings.session_cookie_name,
        value=value,
        max_age=max_age,
        path="/",
        secure=settings.cookie_secure(),
        httponly=True,
        samesite="strict",
    )
