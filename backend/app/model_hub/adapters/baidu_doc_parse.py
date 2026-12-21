"""百度智能云文档解析异步作业驱动（PaddleOCR-VL：paddle-vl-parser，Unlimited-OCR：unlimited-ocr-parser）。

提交 POST {base}/rest/2.0/brain/online/v2/{model}/task，查询为同一路径加 /query，表单编码。
access_token 放查询参数：只经 params 交给 httpx，报错、日志、执行详情都不带 URL 与令牌。
官方文档：
- PaddleOCR-VL：https://cloud.baidu.com/doc/OCR/s/7mh8u7ruk
- Unlimited-OCR：https://cloud.baidu.com/doc/OCR/s/fmr1p39gb
- 通用错误码：https://ai.baidu.com/ai-doc/OCR/zkibizyhz
"""

from __future__ import annotations

import base64
import logging
import posixpath
from collections.abc import Mapping
from dataclasses import dataclass
from http import HTTPStatus
from typing import Any
from urllib.parse import quote, urlencode, urlparse

import httpx

from app.core.http_safety import ResponseTooLargeError, SafeHttpClient, SSRFBlockedError
from app.core.utils.json_util import loads
from app.model_hub.adapters.baidu_aip_auth import (
    AipTokenOptions,
    acquire_baidu_aip_token,
    discard_baidu_aip_token,
    scrub_query_secrets,
)
from app.model_hub.adapters.baidu_doc_layout import BaiduResultFormatError, normalize_baidu_result
from app.model_hub.adapters.base import (
    UpstreamConnection,
    classify_upstream_http_error,
    map_client_exception,
)
from app.model_hub.adapters.doc_parse_job import RawDocParseJobState
from app.model_hub.domain.enums import AsyncJobStatus, BillingUnit
from app.model_hub.domain.exceptions import (
    CooldownScope,
    ModelCredentialError,
    ModelGatewayError,
    ModelRateLimitedError,
    ModelUpstreamUnavailableError,
)
from app.model_hub.domain.ir import TokenUsage
from app.model_hub.domain.multimodal_ir import DocumentParseJobRequest

__all__ = [
    "DEFAULT_RESULT_HOST_SUFFIXES",
    "MAX_FILE_DATA_BYTES",
    "MAX_RESULT_BYTES",
    "BaiduDocParseDriver",
    "build_submit_form",
]

logger = logging.getLogger("app.model_hub.baidu_doc_parse")

PADDLE_VL_MODEL = "paddle-vl-parser"
UNLIMITED_OCR_MODEL = "unlimited-ocr-parser"
_TASK_PATH = "/rest/2.0/brain/online/v2/{model}/task"
_QUERY_SUFFIX = "/query"
_OAUTH_PATH = "/oauth/2.0/token"
_FORM_HEADERS = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
# 官方限制 PDF 的 file_data 不超过 50 MB；按 base64 之后的长度算，留足余量
MAX_FILE_DATA_BYTES = 50 * 1024 * 1024
MAX_RESULT_BYTES = 64 * 1024 * 1024
DEFAULT_RESULT_HOST_SUFFIXES = ("bcebos.com",)
_DETAIL_LIMIT = 300
_LOG_FIELD_LIMIT = 64
_MAX_FILE_NAME_CHARS = 200
_FALLBACK_FILE_NAME = "document.pdf"
_RATE_LIMIT_RETRY_SECONDS = 1.0

_TOKEN_REJECTED_CODES = frozenset({110, 111})
_RATE_LIMITED_CODES = frozenset({4, 18})
_QUOTA_EXHAUSTED_CODES = frozenset({17, 19, 282005})
_PERMISSION_CODES = frozenset({6, 14})
_TRANSIENT_CODES = frozenset({1, 2, 282000})

_STATUS_BY_NAME = {
    "pending": AsyncJobStatus.PENDING,
    "running": AsyncJobStatus.RUNNING,
    "success": AsyncJobStatus.SUCCEEDED,
    "failed": AsyncJobStatus.FAILED,
}

# 只放行对版面结果有意义的选项；会放大结果体积的（span_boxes、pdffile_data 等）不放行
_COMMON_OPTIONS = frozenset(
    {
        "angle_adjust",
        "angle_mode",
        "unwarp",
        "erase_seal",
        "erase_watermark",
        "parse_image_text",
        "markdown_ignore_labels",
    }
)
_OPTIONS_BY_MODEL = {
    PADDLE_VL_MODEL: _COMMON_OPTIONS
    | {"analysis_chart", "merge_tables", "relevel_titles", "recognize_seal"},
    # Unlimited-OCR 文档里没有 merge_tables、relevel_titles：跨页表格自动合并，标题层级在 sub_type
    UNLIMITED_OCR_MODEL: _COMMON_OPTIONS | {"split_page_request", "enable_cell_image"},
}
_DEFAULT_OPTIONS: dict[str, object] = {"merge_tables": True, "relevel_titles": True}


@dataclass(frozen=True, slots=True)
class _Reply:
    status_code: int
    payload: dict[str, Any]
    error_code: int
    body: bytes
    retry_after: str | None


class _ResultUnusableError(Exception):
    """上游已判成功但结果拿不到或用不了：作业按失败收尾，不再重试。"""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _clip(text: str) -> str:
    return scrub_query_secrets(text.strip())[:_DETAIL_LIMIT]


def _safe_file_name(filename: str) -> str:
    base = posixpath.basename(filename.replace("\\", "/")).strip()
    cleaned = "".join(ch for ch in base if ch.isprintable())[:_MAX_FILE_NAME_CHARS]
    return cleaned or _FALLBACK_FILE_NAME


def _encode_option(value: object) -> str | None:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _parse_options(conn: UpstreamConnection) -> dict[str, str]:
    """默认选项 + 模型 api_options.parse_options，只保留该模型白名单里的。"""
    allowed = _OPTIONS_BY_MODEL.get(conn.model_name, _OPTIONS_BY_MODEL[PADDLE_VL_MODEL])
    merged: dict[str, object] = {k: v for k, v in _DEFAULT_OPTIONS.items() if k in allowed}
    configured = conn.api_options.get("parse_options")
    if isinstance(configured, Mapping):
        merged.update({str(k): v for k, v in configured.items()})
    form: dict[str, str] = {}
    for name, value in merged.items():
        encoded = _encode_option(value)
        if name in allowed and encoded is not None:
            form[name] = encoded
        else:
            logger.warning(
                "Ignored Baidu doc parse option %r for %s", name[:_LOG_FIELD_LIMIT], conn.model_name
            )
    return form


def build_submit_form(conn: UpstreamConnection, request: DocumentParseJobRequest) -> dict[str, str]:
    if not request.file_bytes:
        raise ModelGatewayError(
            status_code=HTTPStatus.BAD_REQUEST,
            code="DOC_PARSE_FILE_EMPTY",
            title="待解析文件为空",
        )
    file_data = base64.b64encode(request.file_bytes).decode("ascii")
    if len(file_data) > MAX_FILE_DATA_BYTES:
        raise ModelGatewayError(
            status_code=HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
            code="DOC_PARSE_FILE_TOO_LARGE",
            title="待解析文件超过上游大小限制",
            detail=f"base64 后 {len(file_data)}B，上限 {MAX_FILE_DATA_BYTES}B",
        )
    form = {"file_data": file_data, "file_name": _safe_file_name(request.filename)}
    form.update(_parse_options(conn))
    return form


def _task_path(conn: UpstreamConnection) -> str:
    return conn.resolve_endpoint_path(_TASK_PATH.format(model=quote(conn.model_name, safe="-_.")))


def _pooled_client(conn: UpstreamConnection) -> httpx.AsyncClient | None:
    if conn.transport is not None or conn.http_client_pool is None:
        return None
    return conn.http_client_pool.get_client(
        proxy_url=conn.proxy_url,
        mtls=conn.mtls,
        allow_private=conn.allow_private,
    )


def _token_options(conn: UpstreamConnection) -> AipTokenOptions:
    # 令牌接口与业务接口同主机：AK/SK 不会发往业务端点以外的地方
    return AipTokenOptions(
        oauth_url=f"{conn.base_url.rstrip('/')}{_OAUTH_PATH}",
        proxy_url=conn.proxy_url,
        allow_private=conn.allow_private,
        allowed_cidrs=conn.allowed_cidrs,
        require_explicit_cidr=conn.require_explicit_cidr,
        resolver=conn.resolver,
        transport=conn.transport,
        http_client=_pooled_client(conn),
    )


def _upstream_error_code(payload: Mapping[str, Any]) -> int:
    raw = payload.get("error_code")
    if raw is None or raw == "":
        return 0
    try:
        return int(str(raw).strip())
    except ValueError:
        return -1


def _error_for_code(code: int, payload: Mapping[str, Any]) -> ModelGatewayError:
    message = _clip(str(payload.get("error_msg") or ""))
    if code in _TOKEN_REJECTED_CODES or code in _PERMISSION_CODES:
        return ModelCredentialError(
            f"百度 AIP 鉴权失败 (error_code {code})", upstream_detail=message
        )
    if code in _RATE_LIMITED_CODES:
        return ModelRateLimitedError(
            f"百度文档解析触发限流 (error_code {code})",
            retry_after_seconds=_RATE_LIMIT_RETRY_SECONDS,
            upstream_detail=message,
        )
    if code in _QUOTA_EXHAUSTED_CODES:
        # 百度按接口计额度：长冷却只挡这把凭据调这个模型，同一凭据调别的接口照常
        return ModelCredentialError(
            f"百度文档解析额度用尽 (error_code {code})",
            exhausted=True,
            upstream_detail=message,
            cooldown_scope=CooldownScope.MODEL,
        )
    if code in _TRANSIENT_CODES:
        return ModelUpstreamUnavailableError(
            f"百度文档解析服务暂不可用 (error_code {code})", upstream_detail=message
        )
    return ModelGatewayError(
        status_code=HTTPStatus.BAD_REQUEST,
        code="BAIDU_DOC_PARSE_REJECTED",
        title="百度文档解析拒绝请求",
        detail=f"百度文档解析拒绝请求 (error_code {code})",
        upstream_detail=message,
    )


async def _post_form(
    conn: UpstreamConnection,
    path: str,
    form: Mapping[str, str],
    token: str,
) -> _Reply:
    body = urlencode(form).encode("ascii")
    try:
        async with conn.create_http_client() as client:
            resp = await client.request(
                "POST",
                path,
                headers=dict(_FORM_HEADERS),
                params={"access_token": token},
                content=body,
            )
    except Exception as exc:
        # httpx 异常的请求对象带着令牌，from None 截断异常链
        raise map_client_exception(exc) from None
    content = resp.content.replace(token.encode("utf-8"), b"***")
    payload: object = None
    try:
        payload = loads(content)
    except Exception:
        payload = None
    if not isinstance(payload, dict):
        if resp.status_code < HTTPStatus.BAD_REQUEST:
            # 提交可能已经建了作业：标成可能已送达，执行内核不会换模型重复提交
            raise ModelUpstreamUnavailableError(
                "百度文档解析返回了无法解析的响应", request_possibly_sent=True
            )
        payload = {}
    retry_after = resp.headers.get("retry-after")
    return _Reply(resp.status_code, payload, _upstream_error_code(payload), content, retry_after)


async def _call(conn: UpstreamConnection, path: str, form: Mapping[str, str]) -> _Reply:
    secret = (conn.api_key or "").strip()
    if not secret:
        raise ModelCredentialError("百度 AIP 供应商缺少凭据")
    options = _token_options(conn)
    token = await acquire_baidu_aip_token(conn.oauth_cache, secret, options)
    reply = await _post_form(conn, path, form, token)
    if reply.error_code in _TOKEN_REJECTED_CODES:
        # 110 令牌无效、111 令牌过期：清掉这份缓存，重换一次令牌再试
        await discard_baidu_aip_token(conn.oauth_cache, secret, token, options)
        token = await acquire_baidu_aip_token(conn.oauth_cache, secret, options)
        reply = await _post_form(conn, path, form, token)
    if reply.error_code:
        raise _error_for_code(reply.error_code, reply.payload)
    if reply.status_code >= HTTPStatus.BAD_REQUEST:
        raise classify_upstream_http_error(
            reply.status_code,
            scrub_query_secrets(reply.body.decode("utf-8", errors="replace")).encode("utf-8"),
            retry_after_header=reply.retry_after,
        )
    return reply


def _result_host_suffixes(conn: UpstreamConnection) -> tuple[str, ...]:
    raw = conn.api_options.get("result_host_suffixes")
    if not isinstance(raw, list | tuple):
        return DEFAULT_RESULT_HOST_SUFFIXES
    suffixes = tuple(
        str(item).strip().lower().strip(".") for item in raw if str(item).strip().strip(".")
    )
    return suffixes or DEFAULT_RESULT_HOST_SUFFIXES


def _checked_result_host(conn: UpstreamConnection, url: str) -> str:
    if not url:
        raise _ResultUnusableError("DOC_PARSE_RESULT_MISSING", "上游未返回解析结果地址")
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    allowed = any(
        host == suffix or host.endswith(f".{suffix}") for suffix in _result_host_suffixes(conn)
    )
    if parsed.scheme.lower() != "https" or not host or not allowed:
        raise _ResultUnusableError(
            "DOC_PARSE_RESULT_HOST_REJECTED", "解析结果地址不在允许的主机范围内"
        )
    return host


async def _download_result(conn: UpstreamConnection, url: str) -> httpx.Response:
    """预签名 URL 本身就是读权限凭证：不带鉴权头，不进日志，不进报错。"""
    host = _checked_result_host(conn, url)
    try:
        async with SafeHttpClient(
            proxy_url=conn.proxy_url,
            allow_private=conn.allow_private,
            allowed_domains=(host,),
            allowed_cidrs=conn.allowed_cidrs,
            require_explicit_cidr=conn.require_explicit_cidr,
            timeout_seconds=conn.total_timeout_seconds,
            max_response_bytes=MAX_RESULT_BYTES,
            resolver=conn.resolver,
            transport=conn.transport,
            http_client=_pooled_client(conn),
        ) as client:
            return await client.request("GET", url)
    except ResponseTooLargeError:
        raise _ResultUnusableError("DOC_PARSE_RESULT_TOO_LARGE", "解析结果超过 64 MiB") from None
    except SSRFBlockedError:
        raise _ResultUnusableError(
            "DOC_PARSE_RESULT_HOST_REJECTED", "解析结果地址未通过出网安全检查"
        ) from None
    except Exception as exc:
        raise ModelUpstreamUnavailableError(f"下载解析结果失败: {type(exc).__name__}") from None


async def _fetch_result_document(conn: UpstreamConnection, url: str) -> object:
    resp = await _download_result(conn, url)
    status = resp.status_code
    if status >= HTTPStatus.INTERNAL_SERVER_ERROR or status == HTTPStatus.TOO_MANY_REQUESTS:
        raise ModelUpstreamUnavailableError(f"下载解析结果失败 (HTTP {status})")
    if status >= HTTPStatus.BAD_REQUEST:
        raise _ResultUnusableError(
            "DOC_PARSE_RESULT_UNAVAILABLE", f"解析结果已无法下载 (HTTP {status})"
        )
    try:
        return loads(resp.content)
    except Exception:
        raise _ResultUnusableError("DOC_PARSE_RESULT_INVALID", "解析结果不是合法 JSON") from None


def _billed_pages(result: Mapping[str, Any]) -> int | None:
    try:
        pages = int(str(result.get("cost_page_num")).strip())
    except ValueError:
        return None
    return pages if pages >= 0 else None


def _page_usage(pages: int, *, estimated: bool) -> TokenUsage:
    return TokenUsage(
        billing_unit=BillingUnit.PAGES, unit_quantity=float(pages), estimated=estimated
    )


async def _collect_result(
    conn: UpstreamConnection,
    job_id: str,
    result: Mapping[str, Any],
) -> RawDocParseJobState:
    billed = _billed_pages(result)
    url = str(result.get("parse_result_url") or "").strip()
    try:
        blocks, page_count = normalize_baidu_result(await _fetch_result_document(conn, url))
    except BaiduResultFormatError as exc:
        failure = _ResultUnusableError("DOC_PARSE_RESULT_INVALID", str(exc))
    except _ResultUnusableError as exc:
        failure = exc
    else:
        pages = billed if billed is not None else page_count
        return RawDocParseJobState(
            status=AsyncJobStatus.SUCCEEDED,
            upstream_job_id=job_id,
            blocks=blocks,
            page_count=page_count,
            usage=_page_usage(pages, estimated=billed is None),
        )
    logger.warning(
        "Baidu doc parse result unusable job=%s code=%s", job_id[:_LOG_FIELD_LIMIT], failure.code
    )
    return RawDocParseJobState(
        status=AsyncJobStatus.FAILED,
        upstream_job_id=job_id,
        error_code=failure.code,
        error_detail=failure.detail,
        usage=_page_usage(billed or 0, estimated=False),
    )


def _task_id(payload: Mapping[str, Any]) -> str:
    result = payload.get("result")
    nested = result.get("task_id") if isinstance(result, Mapping) else None
    return str(nested or payload.get("task_id") or "").strip()


class BaiduDocParseDriver:
    """百度文档解析作业驱动：提交返回 task_id，轮询直到 success / failed。"""

    async def submit(
        self,
        conn: UpstreamConnection,
        request: DocumentParseJobRequest,
    ) -> RawDocParseJobState:
        form = build_submit_form(conn, request)
        reply = await _call(conn, _task_path(conn), form)
        task_id = _task_id(reply.payload)
        if not task_id:
            raise ModelUpstreamUnavailableError(
                "百度文档解析提交后未返回 task_id", request_possibly_sent=True
            )
        return RawDocParseJobState(status=AsyncJobStatus.PENDING, upstream_job_id=task_id)

    async def poll(self, conn: UpstreamConnection, upstream_job_id: str) -> RawDocParseJobState:
        reply = await _call(
            conn, f"{_task_path(conn)}{_QUERY_SUFFIX}", {"task_id": upstream_job_id}
        )
        raw_result = reply.payload.get("result")
        result: Mapping[str, Any] = raw_result if isinstance(raw_result, Mapping) else {}
        status_name = str(result.get("status") or "").strip().lower()
        status = _STATUS_BY_NAME.get(status_name)
        if status is None:
            logger.warning("Unknown Baidu doc parse task status %r", status_name[:_LOG_FIELD_LIMIT])
            status = AsyncJobStatus.RUNNING
        if status == AsyncJobStatus.SUCCEEDED:
            return await _collect_result(conn, upstream_job_id, result)
        if status == AsyncJobStatus.FAILED:
            return RawDocParseJobState(
                status=status,
                upstream_job_id=upstream_job_id,
                error_code="DOC_PARSE_TASK_FAILED",
                error_detail=_clip(str(result.get("task_error") or "")) or "上游作业失败",
            )
        return RawDocParseJobState(status=status, upstream_job_id=upstream_job_id)
