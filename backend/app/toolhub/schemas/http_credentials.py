"""HTTP 凭据与目标检查的接口模型（docs/design/toolhub-v1.md 第 2.4、5.4、6、8.5、9.2 节）。

- 新建按 kind 区分：bearer 的 secret 是 {token}，basic 是 {username, password}，
  header 是 {value} 并且要带 header_name；
- allowed_origin 在这里规范成 scheme://host:port（common.normalize_origin），执行时请求的源用
  同一个函数算出来再比；header_name 的语法和黑名单由服务层查（400 HEADER_NOT_ALLOWED）；
- 只写不读：响应里只有 hint。更换的 secret 要和凭据的 kind 一致，否则服务层报
  400 CREDENTIAL_KIND_MISMATCH；kind、header_name 创建后不能改。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import AfterValidator, Field, model_validator

from app.core.schemas import BaseSchema
from app.iam.schemas.names import NAME_RULE
from app.toolhub.enums import HttpCredentialKind, ToolhubIssueCode
from app.toolhub.schemas.common import (
    HeaderName,
    Origin,
    ResourceId,
    SecretValue,
    ToolhubInput,
    reject_nulls,
)
from app.toolhub.tables import HTTP_CREDENTIAL_NAME_MAX_LENGTH

# Basic 认证的用户名不能有冒号（RFC 7617），也不能有回车、换行和空字符
BASIC_USERNAME_MAX_LENGTH = 256
HTTP_TARGET_URL_MAX_LENGTH = 2048
_USERNAME_FORBIDDEN = frozenset(":\r\n\x00")


def _plain_username(value: str) -> str:
    if _USERNAME_FORBIDDEN.intersection(value):
        raise ValueError("用户名不能包含冒号、回车、换行或空字符")
    return value


CredentialName = Annotated[
    str, Field(min_length=1, max_length=HTTP_CREDENTIAL_NAME_MAX_LENGTH), NAME_RULE
]
BasicUsername = Annotated[
    str, Field(min_length=1, max_length=BASIC_USERNAME_MAX_LENGTH), AfterValidator(_plain_username)
]


class BearerSecretIn(ToolhubInput):
    """发送 Authorization: Bearer <token>。"""

    token: SecretValue


class BasicSecretIn(ToolhubInput):
    """发送 Authorization: Basic base64(username:password)。"""

    username: BasicUsername
    password: SecretValue


class HeaderSecretIn(ToolhubInput):
    """发送 <header_name>: <value>。"""

    value: SecretValue


class _CredentialCreateBase(ToolhubInput):
    name: CredentialName
    allowed_origin: Origin


class BearerCredentialCreateIn(_CredentialCreateBase):
    kind: Literal["bearer"]
    secret: BearerSecretIn


class BasicCredentialCreateIn(_CredentialCreateBase):
    kind: Literal["basic"]
    secret: BasicSecretIn


class HeaderCredentialCreateIn(_CredentialCreateBase):
    kind: Literal["header"]
    header_name: HeaderName
    secret: HeaderSecretIn


HttpCredentialCreateIn = Annotated[
    BearerCredentialCreateIn | BasicCredentialCreateIn | HeaderCredentialCreateIn,
    Field(discriminator="kind"),
]


# 都不能传 null
_NO_NULLABLE_FIELDS: frozenset[str] = frozenset()


class HttpCredentialUpdateIn(ToolhubInput):
    """不传的字段不改。secret 是更换，写法要和凭据的 kind 一致。"""

    name: CredentialName | None = None
    secret: BearerSecretIn | BasicSecretIn | HeaderSecretIn | None = None
    allowed_origin: Origin | None = None

    @model_validator(mode="after")
    def _reject_nulls(self) -> Self:
        reject_nulls(self, _NO_NULLABLE_FIELDS)
        return self


class HttpCredentialOut(BaseSchema):
    """hint 是脱敏提示，如 Bearer sk-ab…xyz、user:ab…yz、X-Api-Key: ab…yz。"""

    id: str
    name: str
    kind: HttpCredentialKind
    header_name: str | None
    allowed_origin: str
    hint: str
    created_at: datetime
    updated_at: datetime
    etag: str


class HttpTargetCheckIn(ToolhubInput):
    """url 是 HTTP 请求节点的地址模板原样：只看第一个占位符之前写死的部分，不解析域名（8.5）。"""

    url: Annotated[str, Field(min_length=1, max_length=HTTP_TARGET_URL_MAX_LENGTH)]
    credential_id: ResourceId | None = None


class HttpTargetCheckOut(BaseSchema):
    """allowed 为假时 code 是 HTTP_TARGET_NOT_ALLOWED、CREDENTIAL_ORIGIN_MISMATCH 或
    CREDENTIAL_NOT_FOUND。"""

    allowed: bool
    code: ToolhubIssueCode | None
