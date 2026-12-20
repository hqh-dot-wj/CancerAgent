"""登录认证测试共用：接口地址、测试密码、Set-Cookie 解析、审计行全文、需要正式登录的探针接口。"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass

import httpx
from fastapi import APIRouter

from app.core.audit import AuditLogTable
from app.iam.deps import PrincipalDep

LOGIN_URL = "/api/auth/v1/login"
LOGOUT_URL = "/api/auth/v1/logout"
ME_URL = "/api/auth/v1/me"
PASSWORD_URL = "/api/auth/v1/password"
PROBE_URL = "/api/test/needs-login"

# 都满足默认密码策略（≥ 15 个字符、不在弱密码表里）
PASSWORD = "correct horse battery staple"
NEW_PASSWORD = "a brand new passphrase for 2026"
WRONG_PASSWORD = "definitely not the password"

AUDIT_COLUMNS = (
    "actor_id",
    "actor_type",
    "actor_name",
    "action",
    "category",
    "outcome",
    "error_code",
    "resource_type",
    "resource_id",
    "resource_name",
    "summary",
    "ip",
    "user_agent",
    "request_id",
    "trace_id",
)

probe_router = APIRouter(prefix="/api/test")


@probe_router.get("/needs-login")
async def needs_login(principal: PrincipalDep) -> dict[str, str]:
    """任意一个要求正式登录（非待改密）的接口。"""
    return {"user_id": principal.user_id}


@dataclass(frozen=True)
class SetCookie:
    name: str
    value: str
    attrs: dict[str, str]  # 属性名小写；HttpOnly、Secure 这类无值属性为空串

    def has(self, attr: str) -> bool:
        return attr.lower() in self.attrs


def parse_set_cookie(header: str) -> SetCookie:
    pair, *attributes = (part.strip() for part in header.split(";"))
    name, _, value = pair.partition("=")
    attrs: dict[str, str] = {}
    for attribute in attributes:
        key, _, attr_value = attribute.partition("=")
        attrs[key.strip().lower()] = attr_value.strip()
    return SetCookie(name=name, value=value.strip('"'), attrs=attrs)


def session_cookies(response: httpx.Response) -> list[SetCookie]:
    return [parse_set_cookie(raw) for raw in response.headers.get_list("set-cookie")]


async def post_login(client: httpx.AsyncClient, username: str, password: str) -> httpx.Response:
    return await client.post(LOGIN_URL, json={"username": username, "password": password})


def audit_text(rows: Iterable[AuditLogTable]) -> str:
    """全部审计行的全部列拼成一段文本，用来断言里面搜不到密码、令牌、哈希。"""
    dumped = [{column: getattr(row, column) for column in AUDIT_COLUMNS} for row in rows]
    return json.dumps(dumped, ensure_ascii=False, default=str)
