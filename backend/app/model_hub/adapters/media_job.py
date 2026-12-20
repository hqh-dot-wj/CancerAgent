"""媒体生成作业驱动（兼容 OpenAI /images/generations 同步直出与百炼万相异步 Submit+Poll）。"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from app.core.utils.json_util import loads
from app.model_hub.adapters.base import (
    RawMediaJobState,
    RawMediaOutputItem,
    UpstreamConnection,
    classify_upstream_http_error,
    map_client_exception,
)
from app.model_hub.domain.enums import AsyncJobStatus, BillingUnit
from app.model_hub.domain.exceptions import ModelGatewayError
from app.model_hub.domain.ir import TokenUsage
from app.model_hub.domain.multimodal_ir import MediaJobSubmitRequest


class OpenAIImagesJobDriver:
    """兼容 OpenAI /v1/images/generations（如 gpt-image-1 / Flux / 硅基流动）的图像生成驱动。"""

    async def submit(
        self,
        conn: UpstreamConnection,
        request: MediaJobSubmitRequest,
    ) -> RawMediaJobState:
        body: dict[str, Any] = {
            "model": conn.model_name,
            "prompt": request.prompt,
            "size": request.size,
            "n": request.n,
            **request.extra_params,
        }
        path = conn.resolve_endpoint_path("/images/generations")

        try:
            dyn_headers = await conn.prepare_dynamic_headers("POST", path, json_body=body)
            async with conn.create_http_client() as client:
                resp = await client.request("POST", path, headers=dyn_headers, json_body=body)
        except Exception as exc:
            raise map_client_exception(exc) from exc

        if resp.status_code >= 400:
            raise classify_upstream_http_error(
                resp.status_code,
                resp.content,
                retry_after_header=resp.headers.get("retry-after"),
            )

        data = loads(resp.content)
        items: list[RawMediaOutputItem] = []
        for entry in data.get("data") or []:
            if isinstance(entry, dict):
                items.append(
                    RawMediaOutputItem(
                        b64_data=entry.get("b64_json"),
                        temp_url=entry.get("url"),
                        mime_type="image/png",
                    )
                )

        raw_u = data.get("usage") or {}
        usage = TokenUsage(
            input_tokens=int(raw_u.get("input_tokens", 0) or 0),
            output_tokens=int(raw_u.get("output_tokens", 0) or 0),
            billing_unit=BillingUnit.IMAGES,
            unit_quantity=float(max(1, len(items) or request.n)),
        )
        return RawMediaJobState(
            status=AsyncJobStatus.SUCCEEDED,
            items=tuple(items),
            usage=usage,
        )

    async def poll(
        self,
        conn: UpstreamConnection,
        upstream_job_id: str,
    ) -> RawMediaJobState:
        _ = (conn, upstream_job_id)
        raise ModelGatewayError(
            status_code=400,
            code="SYNC_MEDIA_DRIVER_NO_POLL",
            title="当前图像生成协议已同步完成，无需轮询任务状态",
        )


def _resolve_dashscope_origin(base_url: str) -> str:
    parsed = urlparse(base_url)
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return base_url.rstrip("/")


class DashScopeAsyncMediaDriver:
    """兼容百炼通义万相（X-DashScope-Async 提交 task_id -> GET /api/v1/tasks/{id} 轮询）。"""

    async def submit(
        self,
        conn: UpstreamConnection,
        request: MediaJobSubmitRequest,
    ) -> RawMediaJobState:
        origin = _resolve_dashscope_origin(conn.base_url)
        custom_sub = conn.api_options.get("endpoint_path")
        submit_url = (
            f"{origin}/{str(custom_sub).lstrip('/')}"
            if isinstance(custom_sub, str) and custom_sub.strip()
            else f"{origin}/api/v1/services/aigc/text2image/image-synthesis"
        )
        dash_size = request.size.replace("x", "*")
        body: dict[str, Any] = {
            "model": conn.model_name,
            "input": {"prompt": request.prompt},
            "parameters": {"size": dash_size, "n": request.n, **request.extra_params},
        }

        try:
            headers = await conn.prepare_dynamic_headers(
                "POST",
                submit_url,
                json_body=body,
                extra_headers={"X-DashScope-Async": "enable"},
            )
            async with conn.create_http_client() as client:
                resp = await client.request("POST", submit_url, headers=headers, json_body=body)
        except Exception as exc:
            raise map_client_exception(exc) from exc

        if resp.status_code >= 400:
            raise classify_upstream_http_error(
                resp.status_code,
                resp.content,
                retry_after_header=resp.headers.get("retry-after"),
            )

        data = loads(resp.content)
        output = data.get("output") or {}
        task_id = str(output.get("task_id") or "").strip()
        if not task_id:
            raise ModelGatewayError(
                status_code=502,
                code="ASYNC_JOB_ID_MISSING",
                title="上游异步媒体接口未返回 task_id",
            )
        raw_status = str(output.get("task_status") or "PENDING").upper()
        status = (
            AsyncJobStatus.RUNNING
            if raw_status in {"RUNNING", "PRE-PROCESSING"}
            else AsyncJobStatus.PENDING
        )
        return RawMediaJobState(status=status, upstream_job_id=task_id)

    async def poll(
        self,
        conn: UpstreamConnection,
        upstream_job_id: str,
    ) -> RawMediaJobState:
        origin = _resolve_dashscope_origin(conn.base_url)
        poll_url = f"{origin}/api/v1/tasks/{upstream_job_id}"

        try:
            headers = await conn.prepare_dynamic_headers("GET", poll_url)
            async with conn.create_http_client() as client:
                resp = await client.request("GET", poll_url, headers=headers)
        except Exception as exc:
            raise map_client_exception(exc) from exc

        if resp.status_code >= 400:
            raise classify_upstream_http_error(
                resp.status_code,
                resp.content,
                retry_after_header=resp.headers.get("retry-after"),
            )

        data = loads(resp.content)
        output = data.get("output") or {}
        raw_status = str(output.get("task_status") or "UNKNOWN").upper()

        if raw_status in {"PENDING", "SUSPENDED"}:
            return RawMediaJobState(status=AsyncJobStatus.PENDING, upstream_job_id=upstream_job_id)
        if raw_status in {"RUNNING", "PRE-PROCESSING"}:
            return RawMediaJobState(status=AsyncJobStatus.RUNNING, upstream_job_id=upstream_job_id)
        if raw_status == "SUCCEEDED":
            results = output.get("results") or []
            items = tuple(
                RawMediaOutputItem(temp_url=str(r["url"]), mime_type="image/png")
                for r in results
                if isinstance(r, dict) and r.get("url")
            )
            img_count = int((data.get("usage") or {}).get("image_count") or len(items) or 1)
            return RawMediaJobState(
                status=AsyncJobStatus.SUCCEEDED,
                upstream_job_id=upstream_job_id,
                items=items,
                usage=TokenUsage(
                    billing_unit=BillingUnit.IMAGES,
                    unit_quantity=float(img_count),
                ),
            )

        err_msg = str(output.get("message") or data.get("message") or f"task_status={raw_status}")
        return RawMediaJobState(
            status=AsyncJobStatus.FAILED,
            upstream_job_id=upstream_job_id,
            error_detail=err_msg,
        )
