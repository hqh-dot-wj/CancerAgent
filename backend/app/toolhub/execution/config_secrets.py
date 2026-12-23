"""函数工具、从仓库装的包生效的密钥配置（docs/design/executor-v1.md 10.4，store-v1.md 7.6）。

密文按凭据归属取：shared 在工具上，per_binding 在绑定上（同 MCP 的凭据），AAD 带行 id。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.core.crypto import EnvelopeCipher
from app.toolhub.enums import CredentialMode
from app.toolhub.execution.secrets import SecretColumn, decrypt_secret, function_secret_values
from app.toolhub.function_rules import secret_config_names
from app.toolhub.tables import InstalledToolTable, ToolBindingTable

__all__ = ["config_secrets"]


def _owner(
    tool: InstalledToolTable, binding: ToolBindingTable
) -> tuple[str | None, SecretColumn, str]:
    """密钥配置的密文和 AAD。"""
    if tool.credential_mode == CredentialMode.PER_BINDING.value:
        return binding.secret_enc, SecretColumn.BINDING_CREDENTIAL, binding.id
    return tool.secret_enc, SecretColumn.TOOL_CREDENTIAL, tool.id


def config_secrets(
    cipher: EnvelopeCipher,
    tool: InstalledToolTable,
    binding: ToolBindingTable,
    config_schema: Mapping[str, Any],
) -> dict[str, str]:
    """{配置项名: 值}，只取 schema 里标了 x-secret 的项；schema 里没有密钥项时不解密。

    解不开抛 CryptoError，解开的不是 {名字: 值} 抛 ValueError。
    """
    names = secret_config_names(config_schema)
    token, column, row_id = _owner(tool, binding)
    if not names or token is None:
        return {}
    values = function_secret_values(decrypt_secret(cipher, column, row_id, token))
    return {name: values[name] for name in names if name in values}
