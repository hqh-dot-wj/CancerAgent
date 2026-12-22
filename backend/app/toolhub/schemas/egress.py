"""出网白名单的接口模型（docs/design/toolhub-v1.md 第 2.5、5.3、9.2 节「白名单」）。

主机（小写、punycode、*.example.com 只匹配一级子域、通配符后至少两级）、路径前缀（以 / 开头、
规范化）的规则由服务层查，不合规报 400 EGRESS_RULE_INVALID，存库前用 common.normalize_host
规范化；这里只限长度和取值范围。port 不填时按协议取 443 或 80。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Self

from pydantic import AfterValidator, Field, model_validator

from app.core.schemas import BaseSchema
from app.iam.schemas.names import NAME_RULE
from app.toolhub.enums import EgressScheme
from app.toolhub.schemas.common import Port, ToolhubInput, blank_to_none, reject_nulls
from app.toolhub.tables import HOST_MAX_LENGTH, NOTE_MAX_LENGTH, PATH_PREFIX_MAX_LENGTH

EgressHost = Annotated[str, Field(min_length=1, max_length=HOST_MAX_LENGTH)]
PathPrefix = Annotated[str, Field(min_length=1, max_length=PATH_PREFIX_MAX_LENGTH)]
# 备注填空白等于没填
Note = Annotated[str, Field(max_length=NOTE_MAX_LENGTH), NAME_RULE, AfterValidator(blank_to_none)]


class EgressRuleCreateIn(ToolhubInput):
    scheme: EgressScheme = EgressScheme.HTTPS
    host: EgressHost
    port: Port | None = Field(default=None, description="不填时按协议取 443 或 80")
    path_prefix: PathPrefix = "/"
    note: Note | None = None
    enabled: bool = True


# 显式传 null 的含义：note 清空；port 改回按协议取默认端口
EGRESS_NULLABLE_UPDATE_FIELDS = frozenset({"note", "port"})


class EgressRuleUpdateIn(ToolhubInput):
    """不传的字段不改。"""

    scheme: EgressScheme | None = None
    host: EgressHost | None = None
    port: Port | None = None
    path_prefix: PathPrefix | None = None
    note: Note | None = None
    enabled: bool | None = None

    @model_validator(mode="after")
    def _reject_nulls(self) -> Self:
        reject_nulls(self, EGRESS_NULLABLE_UPDATE_FIELDS)
        return self


class EgressRuleOut(BaseSchema):
    """etag 是 PATCH 要带的 If-Match。"""

    id: str
    scheme: EgressScheme
    host: str
    port: int
    path_prefix: str
    enabled: bool
    note: str | None
    created_by: str
    created_at: datetime
    updated_at: datetime
    etag: str
