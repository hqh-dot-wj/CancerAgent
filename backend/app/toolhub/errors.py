"""工具中心接口的错误（docs/design/toolhub-v1.md 第 9.3 节）。一律 problem+json。

- 业务校验不通过报 400，和 iam、model_hub 的 bad_request 一致；请求体本身不合法仍是 core 的 422；
- 409 的 *_IN_USE 带扩展成员 references，列出引用它的智能体和版本，写法同 agent 的 GRAPH_INVALID；
- 412 ETAG_MISMATCH、428 PRECONDITION_REQUIRED 由 core 的 assert_if_match 抛；
- 说明（detail）里不放密钥、令牌和完整地址。
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from http import HTTPStatus
from typing import Protocol

from app.core.errors import AppError
from app.iam.errors import bad_request, conflict, forbidden, not_found
from app.toolhub.schemas.common import ToolhubReferenceOut

# 函数工具的 400 最多带这么多处问题
FUNCTION_ISSUES_MAX = 20


class FunctionIssue(Protocol):
    """函数工具 400 的 issues 的一项：path 是相对请求体的 JSON Pointer。"""

    @property
    def path(self) -> str: ...

    @property
    def message(self) -> str: ...


# ---------------------------------------------------------------- 404


def tool_not_found() -> AppError:
    return not_found(code="TOOL_NOT_FOUND", title="工具不存在")


def tool_operation_not_found() -> AppError:
    return not_found(code="TOOL_OPERATION_NOT_FOUND", title="操作不存在")


def tool_binding_not_found() -> AppError:
    """绑定不存在，或不属于路径里的智能体。"""
    return not_found(code="TOOL_BINDING_NOT_FOUND", title="绑定不存在")


def http_credential_not_found() -> AppError:
    """凭据不存在，或不属于路径里的智能体。"""
    return not_found(code="HTTP_CREDENTIAL_NOT_FOUND", title="凭据不存在")


def egress_rule_not_found() -> AppError:
    return not_found(code="EGRESS_RULE_NOT_FOUND", title="规则不存在")


def function_version_not_found() -> AppError:
    """版本不存在，或不属于路径里的工具。"""
    return not_found(code="FUNCTION_VERSION_NOT_FOUND", title="版本不存在")


# ---------------------------------------------------------------- 409 名字重复


def tool_name_duplicate() -> AppError:
    return conflict("TOOL_NAME_DUPLICATE", "已有同名的工具")


def binding_alias_duplicate() -> AppError:
    return conflict("BINDING_ALIAS_DUPLICATE", "这个智能体里已有同样的别名")


def http_credential_name_duplicate() -> AppError:
    return conflict("HTTP_CREDENTIAL_NAME_DUPLICATE", "这个智能体里已有同名的凭据")


def egress_rule_duplicate() -> AppError:
    return conflict("EGRESS_RULE_DUPLICATE", "已有相同的规则")


# ---------------------------------------------------------------- 409 被线上版本引用


def _in_use(code: str, title: str, references: Iterable[object]) -> AppError:
    """references 的每一项可以是 ToolhubReference 数据类、ToolhubReferenceOut 或字典。"""
    items = [ToolhubReferenceOut.model_validate(item) for item in references]
    agents = {item.agent_id for item in items}
    return AppError(
        status_code=HTTPStatus.CONFLICT,
        code=code,
        title=title,
        detail=f"被 {len(agents)} 个智能体的当前版本使用",
        extensions={"references": [item.model_dump(mode="json") for item in items]},
    )


def tool_in_use(references: Iterable[object]) -> AppError:
    """删除工具：它的任一绑定被当前线上版本引用。"""
    return _in_use("TOOL_IN_USE", "工具还在被智能体的线上版本使用", references)


def tool_binding_in_use(references: Iterable[object]) -> AppError:
    """删除绑定，或从绑定里去掉线上版本的工具节点还在用的操作。"""
    return _in_use("TOOL_BINDING_IN_USE", "绑定还在被智能体的线上版本使用", references)


def credential_in_use(references: Iterable[object]) -> AppError:
    return _in_use("CREDENTIAL_IN_USE", "凭据还在被智能体的线上版本使用", references)


# ---------------------------------------------------------------- 409 其他


def operation_changed() -> AppError:
    """复核时提交的 definition_hash 不是当前定义的：管理员看到的不是最新的定义。"""
    return conflict("OPERATION_CHANGED", "操作的定义已经变了，请刷新后重新复核")


def tool_disabled() -> AppError:
    """绑定到停用或吊销的工具。"""
    return conflict("TOOL_DISABLED", "工具已停用")


def tool_revoked(action: str = "启用") -> AppError:
    """启用、发布或回滚已吊销的工具。吊销只由 M4 的仓库同步写入，后台不能撤销。"""
    return conflict("TOOL_REVOKED", f"工具已吊销，不能{action}")


def tool_type_mismatch(detail: str) -> AppError:
    """接口和工具对不上：函数工具的接口用在 MCP 工具上、MCP 专有的接口（换连接、同步）用在函数
    工具上、后台编写的和从仓库装的用错了对方的接口、给技能选了操作。"""
    return conflict("TOOL_TYPE_MISMATCH", "工具类型不符", detail)


def function_not_published() -> AppError:
    """试运行当前版本，而工具还没发布过。"""
    return conflict(
        "FUNCTION_NOT_PUBLISHED", "函数工具还没有发布过", "还没有当前版本，可以试运行草稿"
    )


def tool_binding_limit(limit: int) -> AppError:
    return conflict("TOOL_BINDING_LIMIT", "绑定数已达上限", f"一个智能体最多 {limit} 个绑定")


def egress_rule_limit(limit: int) -> AppError:
    return conflict("EGRESS_RULE_LIMIT", "规则数已达上限", f"最多 {limit} 条规则")


# ---------------------------------------------------------------- 403


def tool_not_usable() -> AppError:
    """绑定时对工具没有「使用」。"""
    return forbidden(code="TOOL_NOT_USABLE", title="没有这个工具的使用权")


# ---------------------------------------------------------------- 400


def tool_url_not_allowed(detail: str | None = None) -> AppError:
    """服务地址不符合 5.2（协议、端口、主机、解析出的 IP）。detail 里只放源，不放完整地址。"""
    return bad_request("TOOL_URL_NOT_ALLOWED", "服务地址不在允许范围内", detail)


def tool_operation_not_callable(operations: Sequence[str]) -> AppError:
    """绑定时选了不可调用的操作：待复核、已移除、被停用，或工具里没有。"""
    return bad_request(
        "TOOL_OPERATION_NOT_CALLABLE",
        "选了不能调用的操作",
        f"不能调用：{'、'.join(operations)}",
    )


def credential_mode_mismatch(detail: str | None = None) -> AppError:
    """凭据和工具的 credential_mode 对不上：per_binding 的绑定没带凭据、shared 的绑定带了凭据；
    工具设成 per_binding 但认证方式是 none。"""
    return bad_request("CREDENTIAL_MODE_MISMATCH", "凭据和工具的凭据范围不符", detail)


def tool_operations_required() -> AppError:
    """绑定 MCP 工具、函数工具时一个操作也没选；技能整体绑定，不用选。"""
    return bad_request("TOOL_OPERATIONS_REQUIRED", "至少选一个操作")


def credential_kind_mismatch(detail: str | None = None) -> AppError:
    """凭据的写法和认证方式不符：绑定凭据按工具的 auth_kind（令牌或请求头，请求头名要和
    auth_header_names 一一对应），更换 HTTP 凭据的 secret 要和它的 kind 一致。"""
    return bad_request("CREDENTIAL_KIND_MISMATCH", "凭据的写法和认证方式不符", detail)


def credential_secret_required() -> AppError:
    """改 HTTP 凭据的目标源时没有同时填密钥（第 6 节：凭据只发往它的目标源）。

    不重填就能改目标源的话，有编辑权的协作者可以把别人建的密钥指到白名单里的另一个源。
    """
    return bad_request(
        "CREDENTIAL_SECRET_REQUIRED",
        "改目标源时要重填密钥",
        "凭据只发往它的目标源，改目标源要同时填密钥",
    )


def header_not_allowed(name: str) -> AppError:
    """请求头名不符合 RFC 9110 的 token 语法，或在黑名单里（3.2、5.4）。"""
    return bad_request("HEADER_NOT_ALLOWED", "请求头名不合规", f"不能使用的请求头：{name}")


def egress_rule_invalid(detail: str) -> AppError:
    """主机、通配符、端口或路径前缀不合规（5.3），如 *.com、路径不以 / 开头。"""
    return bad_request("EGRESS_RULE_INVALID", "规则不合规", detail)


# ---------------------------------------------------------------- 400 函数工具（10.3、10.4）


def _with_issues(
    code: str, title: str, issues: Iterable[FunctionIssue], detail: str | None = None
) -> AppError:
    """带扩展成员 issues 的 400，每项 {path, message}，最多 FUNCTION_ISSUES_MAX 项。"""
    shown = [{"path": item.path, "message": item.message} for item in issues]
    shown = shown[:FUNCTION_ISSUES_MAX]
    first = f"{shown[0]['path'] or '/'}：{shown[0]['message']}" if shown else None
    return AppError(
        status_code=HTTPStatus.BAD_REQUEST,
        code=code,
        title=title,
        detail=detail or first,
        extensions={"issues": shown},
    )


def function_schema_invalid(issues: Iterable[FunctionIssue]) -> AppError:
    """代码、三份 schema、allowed_domains 不合 10.3、10.4、6.3 的规则。"""
    return _with_issues("FUNCTION_SCHEMA_INVALID", "函数的定义不合规", issues)


def function_signature_mismatch(issues: Iterable[FunctionIssue]) -> AppError:
    """main 不存在、不能调用，或签名和 input_schema 对不上（10.3）。"""
    return _with_issues("FUNCTION_SIGNATURE_MISMATCH", "main 的签名和 input_schema 对不上", issues)


def function_analyze_failed(detail: str, issues: Iterable[FunctionIssue]) -> AppError:
    """导入代码时就出错（语法错误、顶层代码抛异常或超时）。detail 是「异常类型：消息」。"""
    return _with_issues("FUNCTION_ANALYZE_FAILED", "代码导入失败", issues, detail)


def function_arguments_invalid(issues: Iterable[FunctionIssue]) -> AppError:
    """试运行的参数不合 input_schema。"""
    return _with_issues("FUNCTION_ARGUMENTS_INVALID", "参数不合 input_schema", issues)


def function_config_invalid(issues: Iterable[FunctionIssue]) -> AppError:
    """配置或密钥不合 config_schema：没有这一项、类型不对、密钥和非密钥放错了地方、缺必填项。"""
    return _with_issues("FUNCTION_CONFIG_INVALID", "配置不合 config_schema", issues)


def function_operation_immutable(locked: str) -> AppError:
    """第一次发布以后改了操作名：绑定的函数名、线上版本的工具节点都按它找操作。"""
    return bad_request(
        "FUNCTION_OPERATION_IMMUTABLE", "发布后不能改操作名", f"操作名已定为 {locked}"
    )


def secret_too_short(names: Sequence[str], minimum: int) -> AppError:
    """密钥配置的值太短。detail 里只有配置项名，不带值。"""
    return bad_request("SECRET_TOO_SHORT", "密钥太短", f"至少 {minimum} 个字符：{'、'.join(names)}")


# ---------------------------------------------------------------- 5xx


def mcp_connect_failed(detail: str) -> AppError:
    """注册、换连接、手动同步时连不上，或返回的不是合法的 MCP 响应。detail 先脱敏再传进来。"""
    return AppError(
        status_code=HTTPStatus.BAD_GATEWAY,
        code="MCP_CONNECT_FAILED",
        title="连接 MCP 服务失败",
        detail=detail,
    )


def executor_unavailable(detail: str | None = None) -> AppError:
    """analyze、试运行、发布时 executor 不可用：没装配、连不上、沙箱忙或出错。不是用户代码的错。"""
    return AppError(
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
        code="EXECUTOR_UNAVAILABLE",
        title="执行服务暂时不可用",
        detail=detail,
    )


def toolhub_uninitialized(detail: str) -> AppError:
    """应用没装配加密器或 ToolhubService（不校验配置启动的测试应用）。"""
    return AppError(
        status_code=HTTPStatus.SERVICE_UNAVAILABLE,
        code="TOOLHUB_UNINITIALIZED",
        title="工具中心尚未完成初始化",
        detail=detail,
    )
