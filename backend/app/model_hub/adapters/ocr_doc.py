"""版面文档解析与视觉 OCR 协议驱动（支持企业内网自建 MinerU 服务与通用多模态视觉大模型抽取）。"""

from __future__ import annotations

import base64
from typing import Any

from app.core.http_client import encode_multipart_formdata
from app.core.utils.json_util import loads
from app.model_hub.adapters.base import (
    ChatProtocolDriver,
    RawDocumentParseResult,
    UpstreamConnection,
    classify_upstream_http_error,
    map_client_exception,
)
from app.model_hub.domain.enums import BillingUnit
from app.model_hub.domain.ir import CanonicalMessage, ChatRequest, ImagePart, TokenUsage
from app.model_hub.domain.multimodal_ir import DocumentParseRequest, ParsedPageBlock


class MinerUOcrDriver:
    """对接自建 MinerU / PDF-Extract-Kit 版面解析服务（multipart 上传 -> Markdown + 插图）。"""

    async def parse_document(
        self,
        conn: UpstreamConnection,
        request: DocumentParseRequest,
    ) -> RawDocumentParseResult:
        body_bytes, content_type = encode_multipart_formdata(
            fields={"return_images": "true", "output_format": "markdown"},
            files=[("file", request.filename, request.file_bytes, request.mime_type)],
        )
        path = conn.resolve_endpoint_path("/api/v1/pdf/parse")

        try:
            headers = await conn.prepare_dynamic_headers(
                "POST",
                path,
                raw_body=body_bytes,
                extra_headers={"Content-Type": content_type},
            )
            async with conn.create_http_client() as client:
                resp = await client.request("POST", path, headers=headers, content=body_bytes)
        except Exception as exc:
            raise map_client_exception(exc) from exc

        if resp.status_code >= 400:
            raise classify_upstream_http_error(
                resp.status_code,
                resp.content,
                retry_after_header=resp.headers.get("retry-after"),
            )

        data: dict[str, Any] = loads(resp.content)
        markdown = str(data.get("markdown") or data.get("md_content") or "")
        raw_pages = data.get("pages") or []
        pages = tuple(
            ParsedPageBlock(
                page_number=int(p.get("page_number", idx + 1)),
                markdown=str(p.get("markdown") or ""),
            )
            for idx, p in enumerate(raw_pages)
            if isinstance(p, dict)
        )
        if not pages and markdown:
            pages = (ParsedPageBlock(page_number=1, markdown=markdown),)

        page_count = max(1, int(data.get("page_count") or len(pages) or 1))
        extracted_images: dict[str, bytes] = {}
        raw_imgs = data.get("images") or {}
        if isinstance(raw_imgs, dict):
            for img_name, b64_str in raw_imgs.items():
                if isinstance(b64_str, str) and b64_str:
                    extracted_images[str(img_name)] = base64.b64decode(b64_str)

        usage = TokenUsage(
            billing_unit=BillingUnit.PAGES,
            unit_quantity=float(page_count),
            extra_metrics={"extracted_images": float(len(extracted_images))},
        )
        return RawDocumentParseResult(
            markdown=markdown,
            page_count=page_count,
            pages=pages,
            extracted_images=extracted_images,
            usage=usage,
        )


class VisionModelOcrDriver:
    """复用多模态视觉大模型（Qwen2.5-VL / DeepSeek-OCR / Gemini）解析扫描件为 Markdown。"""

    def __init__(self, chat_driver: ChatProtocolDriver) -> None:
        self._chat_driver = chat_driver

    async def parse_document(
        self,
        conn: UpstreamConnection,
        request: DocumentParseRequest,
    ) -> RawDocumentParseResult:
        b64 = base64.b64encode(request.file_bytes).decode("ascii")
        prompt = (
            "请精确提取该文档图片中的全部文字、标题层级、列表与表格"
            "（转换为标准 GitHub Flavored Markdown 表格），"
            "只输出提取后的 Markdown 正文，不要附加任何寒暄或代码块围栏。"
        )
        chat_req = ChatRequest(
            model_or_route=conn.model_name,
            messages=(
                CanonicalMessage.user(
                    prompt,
                    images=(ImagePart(base64_data=b64, mime_type=request.mime_type),),
                ),
            ),
            temperature=0.0,
        )
        raw_chat = await self._chat_driver.complete(conn, chat_req)
        md_text = "".join(getattr(p, "text", "") for p in raw_chat.parts if hasattr(p, "text"))
        usage = TokenUsage(
            input_tokens=raw_chat.usage.input_tokens,
            output_tokens=raw_chat.usage.output_tokens,
            reasoning_tokens=raw_chat.usage.reasoning_tokens,
            cached_input_tokens=raw_chat.usage.cached_input_tokens,
            estimated=raw_chat.usage.estimated,
            billing_unit=BillingUnit.PAGES,
            unit_quantity=1.0,
        )
        return RawDocumentParseResult(
            markdown=md_text.strip(),
            page_count=1,
            pages=(ParsedPageBlock(page_number=1, markdown=md_text.strip()),),
            extracted_images={},
            usage=usage,
        )
