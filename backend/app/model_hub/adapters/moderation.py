"""内容安全审核（Moderation / Guardrails）协议驱动（支持纯文本与 omni-moderation 图文混合审核）。"""

from __future__ import annotations

from typing import Any

from app.core.utils.json_util import loads
from app.model_hub.adapters.base import (
    RawModerationResult,
    UpstreamConnection,
    classify_upstream_http_error,
    map_client_exception,
)
from app.model_hub.domain.enums import BillingUnit
from app.model_hub.domain.ir import TokenUsage
from app.model_hub.domain.multimodal_ir import ModerationRequest


class OpenAIModerationDriver:
    """兼容 OpenAI /v1/moderations 与企业自建安全护栏网关的内容审核驱动。"""

    async def moderate(
        self,
        conn: UpstreamConnection,
        request: ModerationRequest,
    ) -> RawModerationResult:
        if request.image_base64:
            input_payload: Any = []
            if request.text:
                input_payload.append({"type": "text", "text": request.text})
            input_payload.append(
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:{request.image_mime_type};base64,{request.image_base64}"
                    },
                }
            )
        else:
            input_payload = request.text

        body = {"model": conn.model_name, "input": input_payload}
        path = conn.resolve_endpoint_path("/moderations")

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
        first = (data.get("results") or [{}])[0]
        flagged = bool(first.get("flagged", False))
        categories = {str(k): bool(v) for k, v in (first.get("categories") or {}).items()}
        scores = {str(k): float(v) for k, v in (first.get("category_scores") or {}).items()}

        usage = TokenUsage(
            billing_unit=BillingUnit.REQUESTS,
            unit_quantity=1.0,
            extra_metrics={"char_length": float(len(request.text))},
        )
        return RawModerationResult(
            flagged=flagged,
            categories=categories,
            category_scores=scores,
            usage=usage,
        )
