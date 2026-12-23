"""函数工具的配置值和密钥（docs/design/executor-v1.md 10.4、10.6）：校验、合并、加解密。不读库。

- 按 config_schema 校验：config 里只能放非密钥项，secrets 里只能放 x-secret 的项，类型要对得上；
  不合规 400 FUNCTION_CONFIG_INVALID（issues 带 /config/<名字>、/secrets/<名字>）；密钥值短于
  8 个字符 400 SECRET_TOO_SHORT；
- 密钥存成一个 JSON 对象加密进 secret_enc（AAD 同 MCP 的凭据：工具用 installed_tool_secret 加
  工具 ID，绑定用 tool_binding_secret 加绑定 ID），每项一个脱敏提示进 secret_hints；全部清空时
  secret_enc 为空；
- 修改密钥：给了值的改掉，给 null 的清掉，没给的不动；非密钥配置整份替换。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from pydantic import SecretStr

from app.core.crypto import EnvelopeCipher
from app.toolhub.admin.function_schema import Issue
from app.toolhub.errors import function_config_invalid, secret_too_short
from app.toolhub.execution.schema_run import escape_token, type_matches
from app.toolhub.execution.secrets import (
    SecretColumn,
    decrypt_secret,
    encrypt_secret,
    function_secret_hints,
    function_secret_values,
    function_secrets_plaintext,
)
from app.toolhub.function_rules import is_secret_item

__all__ = [
    "CONFIG_PATH",
    "SECRETS_PATH",
    "SECRET_MIN_LENGTH",
    "ConfigItems",
    "SealedSecrets",
    "check_values",
    "config_items",
    "normalized_config",
    "open_secrets",
    "seal_secrets",
    "secret_changes",
    "updated_secrets",
    "value_issues",
]

# 同 executor/runner/protocol.py 的 SECRET_MIN_LENGTH：再短的密钥第二道脱敏不替换
SECRET_MIN_LENGTH = 8
CONFIG_PATH = "/config"
SECRETS_PATH = "/secrets"


@dataclass(frozen=True, slots=True)
class ConfigItems:
    """config_schema 里的配置项，按 properties 的顺序分成非密钥、密钥两组。"""

    plain: Mapping[str, Mapping[str, Any]]
    secret: Mapping[str, Mapping[str, Any]]

    def defaults(self) -> dict[str, Any]:
        """带 default 的非密钥项（密钥项不能有 default）。"""
        return {name: item["default"] for name, item in self.plain.items() if "default" in item}


def config_items(schema: Mapping[str, Any] | None) -> ConfigItems:
    raw = schema.get("properties") if schema is not None else None
    properties = raw if isinstance(raw, Mapping) else {}
    plain: dict[str, Mapping[str, Any]] = {}
    secret: dict[str, Mapping[str, Any]] = {}
    for name, item in properties.items():
        if not isinstance(item, Mapping):
            continue
        (secret if is_secret_item(item) else plain)[str(name)] = item
    return ConfigItems(plain=plain, secret=secret)


def value_issues(items: ConfigItems, config: Mapping[str, Any], base: str) -> list[Issue]:
    """base 是这份配置在请求体里的路径，如 /config。"""
    issues: list[Issue] = []
    for name, value in config.items():
        where = f"{base}/{escape_token(name)}"
        if name in items.secret:
            issues.append(Issue(where, "是密钥，要填在 secrets 里"))
        elif name not in items.plain:
            issues.append(Issue(where, "config_schema 里没有这一项"))
        elif not type_matches(str(items.plain[name].get("type")), value):
            issues.append(Issue(where, f"要是 {items.plain[name].get('type')}"))
    return issues


def _secret_name_issues(
    items: ConfigItems, secrets: Mapping[str, SecretStr | None], base: str
) -> list[Issue]:
    """null 是清掉：config_schema 里已经没有的旧密钥项也能清。"""
    issues: list[Issue] = []
    for name, value in secrets.items():
        where = f"{base}/{escape_token(name)}"
        if name in items.plain:
            issues.append(Issue(where, "不是密钥，要填在 config 里"))
        elif name not in items.secret and value is not None:
            issues.append(Issue(where, "config_schema 里没有这一项"))
    return issues


def check_values(
    items: ConfigItems,
    config: Mapping[str, Any],
    secrets: Mapping[str, SecretStr | None],
    *,
    paths: tuple[str, str] = (CONFIG_PATH, SECRETS_PATH),
) -> None:
    """paths 是两项在请求体里的路径：工具级、试运行是 /config、/secrets，绑定的在
    /config_override 下。"""
    config_path, secrets_path = paths
    issues = value_issues(items, config, config_path)
    issues += _secret_name_issues(items, secrets, secrets_path)
    if issues:
        raise function_config_invalid(issues)
    short = sorted(
        name
        for name, value in secrets.items()
        if value is not None and len(value.get_secret_value()) < SECRET_MIN_LENGTH
    )
    if short:
        raise secret_too_short(short, SECRET_MIN_LENGTH)


def normalized_config(items: ConfigItems, config: Mapping[str, Any]) -> dict[str, Any]:
    """integer 项的 1.0 存成 1；校验过以后再调。"""
    values: dict[str, Any] = {}
    for name, value in config.items():
        integral = items.plain.get(name, {}).get("type") == "integer" and isinstance(value, float)
        values[name] = int(value) if integral else value
    return values


# ---------------------------------------------------------------- 密钥的加解密


@dataclass(frozen=True, slots=True)
class SealedSecrets:
    """要写进行里的密文和提示；全部清空时都为空。"""

    secret_enc: str | None
    hints: dict[str, str]


def seal_secrets(
    cipher: EnvelopeCipher, column: SecretColumn, row_id: str, values: Mapping[str, str]
) -> SealedSecrets:
    if not values:
        return SealedSecrets(secret_enc=None, hints={})
    plaintext = function_secrets_plaintext(values)
    return SealedSecrets(
        secret_enc=encrypt_secret(cipher, column, row_id, plaintext),
        hints=function_secret_hints(values),
    )


def open_secrets(
    cipher: EnvelopeCipher, column: SecretColumn, row_id: str, secret_enc: str | None
) -> dict[str, str]:
    """解密成 {配置项名: 值}；没有密文时是空的。"""
    if secret_enc is None:
        return {}
    return function_secret_values(decrypt_secret(cipher, column, row_id, secret_enc))


def updated_secrets(
    current: Mapping[str, str], changes: Mapping[str, SecretStr | None]
) -> dict[str, str]:
    """给了值的改掉，给 null 的清掉，没给的不动。"""
    values = dict(current)
    for name, value in changes.items():
        if value is None:
            values.pop(name, None)
        else:
            values[name] = value.get_secret_value()
    return values


def secret_changes(
    current: Mapping[str, str], changes: Mapping[str, SecretStr | None]
) -> dict[str, list[str]]:
    """审计用：改了、清了哪些密钥项，只有名字。值没变、清的本来就没有的不算。"""
    changed = sorted(
        name
        for name, value in changes.items()
        if value is not None and current.get(name) != value.get_secret_value()
    )
    cleared = sorted(name for name, value in changes.items() if value is None and name in current)
    return {"set": changed, "cleared": cleared}
