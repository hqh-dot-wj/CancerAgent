"""函数工具和从仓库装的包的配置规则（docs/design/executor-v1.md 10.4，store-v1.md 7.6），后台接口
和调用共用。纯函数，不读库。

- config_schema 的 properties 里每项一个配置；标 x-secret: true 的是密钥。必填的是写在 required
  里、又没有 default 的项。密钥项不能有 default，由 admin 的 schema 校验挡住；
- 值存在哪：shared 的工具在工具上（config、secret_hints），per_binding 的在绑定上
  （config_override、secret_hints）。密钥的值只在 secret_enc 的密文里，判断有没有填只看提示；
- 能不能调用（toolhub-v1.md 2.7 加的两条）：发布过；必填的配置都有值。不满足时运行时复查和
  调用都报 TOOL_UNAVAILABLE，配好后马上恢复，不用重新发布。从仓库装的没有发布这一步，只看配置。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from app.toolhub.enums import CredentialMode, ToolhubIssueCode, ToolSource
from app.toolhub.tables import InstalledToolTable, ToolBindingTable

SENSITIVE_KEYWORD = "x-secret"


def _properties(config_schema: Mapping[str, Any]) -> Mapping[str, Any]:
    properties = config_schema.get("properties")
    return properties if isinstance(properties, Mapping) else {}


def is_secret_item(item: object) -> bool:
    return isinstance(item, Mapping) and item.get(SENSITIVE_KEYWORD) is True


def secret_config_names(config_schema: Mapping[str, Any]) -> list[str]:
    """标了 x-secret 的配置项，按 properties 里的顺序。"""
    return [name for name, item in _properties(config_schema).items() if is_secret_item(item)]


def required_config_names(config_schema: Mapping[str, Any]) -> list[str]:
    """写在 required 里、又没有 default 的配置项，按 properties 里的顺序。发布、回滚时存进
    installed_tool.required_config。"""
    required = config_schema.get("required")
    names = set(required) if isinstance(required, list) else set()
    return [
        name
        for name, item in _properties(config_schema).items()
        if name in names and not (isinstance(item, Mapping) and "default" in item)
    ]


def env_name(config_name: str) -> str:
    """密钥项在沙箱里的环境变量名：属性名转大写（如 api_key → API_KEY）。"""
    return config_name.upper()


def config_owner_values(
    tool: InstalledToolTable, binding: ToolBindingTable | None
) -> tuple[Mapping[str, Any], Mapping[str, str]]:
    """生效的 (非密钥配置, 密钥提示)：shared 取工具上的，per_binding 取绑定上的；
    per_binding 而没有绑定（试运行、工具详情）时两者都为空。"""
    if tool.credential_mode != CredentialMode.PER_BINDING:
        return tool.config, tool.secret_hints
    if binding is None:
        return {}, {}
    return binding.config_override, binding.secret_hints


def missing_config(
    required: Sequence[str], config: Mapping[str, Any], secret_hints: Mapping[str, str]
) -> list[str]:
    """还没有值的必填项。"""
    return [name for name in required if name not in config and name not in secret_hints]


def function_issue(tool: InstalledToolTable, binding: ToolBindingTable) -> ToolhubIssueCode | None:
    """函数工具、技能在工具、绑定这一层的两条：后台编写的要发布过；必填的配置都有值。

    没发布过的工具没有操作，绑定建不起来，这里按「操作不在绑定里」处理。
    """
    from_store = tool.source == ToolSource.STORE
    if not from_store and tool.current_version_id is None:
        return ToolhubIssueCode.TOOL_OPERATION_NOT_FOUND
    config, secret_hints = config_owner_values(tool, binding)
    if not missing_config(tool.required_config, config, secret_hints):
        return None
    if from_store:
        return ToolhubIssueCode.PACKAGE_CONFIG_MISSING
    return ToolhubIssueCode.FUNCTION_CONFIG_MISSING
