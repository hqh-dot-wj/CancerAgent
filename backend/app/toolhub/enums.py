"""工具中心的枚举（docs/design/toolhub-v1.md 第 1、2、4.5、8.3 节）。表、接口和执行共用。

表里的枚举列都按这里的取值写 CHECK 约束（tables.py 的 _in），库里不会出现代码不认识的值；
加取值要同时加迁移改约束。
"""

from __future__ import annotations

from enum import StrEnum


class ToolType(StrEnum):
    """function 是函数工具（M3.2，executor-v1.md 第 10 节）；M4 加 skill（技能包）。"""

    MCP = "mcp"
    FUNCTION = "function"


class ToolSource(StrEnum):
    """manual 是后台注册；M4 加 store（仓库安装）。"""

    MANUAL = "manual"


class ToolStatus(StrEnum):
    """revoked 只由 M4 的吊销同步写入，后台不能设。"""

    ENABLED = "enabled"
    DISABLED = "disabled"
    REVOKED = "revoked"


class AuthKind(StrEnum):
    """MCP 服务的静态凭据（第 3.2 节）；OAuth 不做。"""

    NONE = "none"
    BEARER = "bearer"
    HEADERS = "headers"


class CredentialMode(StrEnum):
    """shared：所有绑定共用工具级凭据；per_binding：每个绑定自带，工具级的只用于同步和连接测试。"""

    SHARED = "shared"
    PER_BINDING = "per_binding"


class SyncStatus(StrEnum):
    OK = "ok"
    FAILED = "failed"


class ReviewStatus(StrEnum):
    """操作的复核状态（第 3.4 节的比对表）。只有 approved 的能调用。"""

    APPROVED = "approved"
    PENDING = "pending"  # 新出现，从没复核过
    CHANGED = "changed"  # 复核过，之后定义变了
    REMOVED = "removed"  # 服务上已经没有


class SideEffectSource(StrEnum):
    """副作用标记的来源：annotation 是同步时按 readOnlyHint 给的初始值，admin 是管理员改过。"""

    ANNOTATION = "annotation"
    ADMIN = "admin"


class HttpCredentialKind(StrEnum):
    """HTTP 请求节点的凭据：Authorization: Bearer、Authorization: Basic，或自定义请求头。"""

    BEARER = "bearer"
    BASIC = "basic"
    HEADER = "header"


class EgressScheme(StrEnum):
    """http 只用于目标 IP 全部落在 TOOLHUB_PRIVATE_CIDRS 里的地址（第 5.2 节）。"""

    HTTPS = "https"
    HTTP = "http"


class WarningCode(StrEnum):
    """同步、连接测试时的提示（第 3.4、3.7 节）。不阻止复核，复核界面上标出来。

    每项存成 {code, params}：工具级的在 installed_tool.sync_warnings，操作级的在
    tool_operation.warnings。params 的键：
    - suspicious_text（操作级）：kind 命中的特征，field 出现在哪（title、description、
      参数的描述），snippet 命中的片段；
    - description_truncated（操作级）：length 原来的字符数；
    - too_many_operations（工具级）：limit 上限；
    - definition_skipped（工具级）：operation 操作名（名字不合规时截断显示），
      reason 取 DefinitionSkipReason。
    """

    SUSPICIOUS_TEXT = "suspicious_text"
    DESCRIPTION_TRUNCATED = "description_truncated"
    TOO_MANY_OPERATIONS = "too_many_operations"
    DEFINITION_SKIPPED = "definition_skipped"


class DefinitionSkipReason(StrEnum):
    """DEFINITION_SKIPPED 的 params.reason（第 3.4 节「下列定义不入库」）。"""

    INVALID_NAME = "invalid_name"
    INPUT_SCHEMA_NOT_OBJECT = "input_schema_not_object"
    SCHEMA_TOO_LARGE = "schema_too_large"  # 输入或输出 schema 超过 64 KiB
    SCHEMA_TOO_DEEP = "schema_too_deep"  # 嵌套超过 32 层
    INVALID_MCP_HEADER = "invalid_mcp_header"


class ToolhubIssueCode(StrEnum):
    """check_bindings、check_http_target 的问题码（第 8.3、8.5 节，agent-v1.md 第 4 节）。

    绑定列表里不可用的操作也用它说明原因（BindingOperationOut.unavailable_code）。
    """

    TOOL_BINDING_NOT_FOUND = "TOOL_BINDING_NOT_FOUND"
    TOOL_REVOKED = "TOOL_REVOKED"
    TOOL_DISABLED = "TOOL_DISABLED"
    TOOL_NOT_USABLE = "TOOL_NOT_USABLE"
    CREDENTIAL_NOT_FOUND = "CREDENTIAL_NOT_FOUND"
    TOOL_OPERATION_NOT_FOUND = "TOOL_OPERATION_NOT_FOUND"
    TOOL_OPERATION_REMOVED = "TOOL_OPERATION_REMOVED"
    TOOL_OPERATION_PENDING_REVIEW = "TOOL_OPERATION_PENDING_REVIEW"
    HTTP_TARGET_NOT_ALLOWED = "HTTP_TARGET_NOT_ALLOWED"
    CREDENTIAL_ORIGIN_MISMATCH = "CREDENTIAL_ORIGIN_MISMATCH"
    # 函数工具必填的配置还没有值（executor-v1.md 10.4）
    FUNCTION_CONFIG_MISSING = "FUNCTION_CONFIG_MISSING"


class CallErrorCode(StrEnum):
    """ToolCallResult、HttpCallResult 的 error_code（4.5、8.6），runtime 再映射成运行错误码。"""

    TOOL_ARGUMENTS_INVALID = "TOOL_ARGUMENTS_INVALID"
    TOOL_UNAVAILABLE = "TOOL_UNAVAILABLE"
    REPUBLISH_REQUIRED = "REPUBLISH_REQUIRED"
    HTTP_TARGET_NOT_ALLOWED = "HTTP_TARGET_NOT_ALLOWED"
    TOOL_FAILED = "TOOL_FAILED"
    TOOL_TIMEOUT = "TOOL_TIMEOUT"
    HTTP_FAILED = "HTTP_FAILED"
