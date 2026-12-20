"""语音二进制管道驱动：STT (multipart/form-data 上传) 与 TTS (Chunked 二进制音频流输出)。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from app.core.http_client import encode_multipart_formdata
from app.core.utils.json_util import loads
from app.model_hub.adapters.base import (
    RawAudioChunk,
    RawTranscribeResult,
    UpstreamConnection,
    classify_upstream_http_error,
    map_client_exception,
)
from app.model_hub.domain.enums import BillingUnit
from app.model_hub.domain.ir import TokenUsage
from app.model_hub.domain.multimodal_ir import (
    SpeechSegment,
    SpeechSynthesizeRequest,
    SpeechTranscribeRequest,
)

_FORMAT_TO_MIME: dict[str, str] = {
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "pcm": "audio/pcm",
    "opus": "audio/opus",
}


class OpenAIAudioDriver:
    """兼容 OpenAI Whisper / GPT-4o-transcribe / TTS / 百炼与自建 Faster-Whisper 的语音驱动。"""

    async def transcribe(
        self,
        conn: UpstreamConnection,
        request: SpeechTranscribeRequest,
    ) -> RawTranscribeResult:
        fields: dict[str, str] = {
            "model": conn.model_name,
            "response_format": "verbose_json",
        }
        if request.language:
            fields["language"] = request.language
        if request.prompt:
            fields["prompt"] = request.prompt

        body_bytes, content_type = encode_multipart_formdata(
            fields=fields,
            files=[("file", request.filename, request.audio_bytes, request.mime_type)],
        )
        path = conn.resolve_endpoint_path("/audio/transcriptions")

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
        text = str(data.get("text") or "")
        duration = float(data.get("duration") or 0.0)
        if duration <= 0.0 and request.audio_bytes:
            # 若上游未返回 duration，按 16kHz 16-bit 单声道近似折算兜底秒数用于成本预估
            duration = round(max(1.0, len(request.audio_bytes) / 32000.0), 2)

        segments = tuple(
            SpeechSegment(
                start_sec=float(seg.get("start", 0.0) or 0.0),
                end_sec=float(seg.get("end", 0.0) or 0.0),
                text=str(seg.get("text") or ""),
            )
            for seg in (data.get("segments") or [])
            if isinstance(seg, dict)
        )
        raw_u = data.get("usage") or {}
        in_tok = int(raw_u.get("input_tokens", 0) or 0)
        out_tok = int(raw_u.get("output_tokens", 0) or 0)

        usage = TokenUsage(
            input_tokens=in_tok,
            output_tokens=out_tok,
            billing_unit=BillingUnit.AUDIO_SECONDS,
            unit_quantity=duration,
            extra_metrics={"audio_bytes": float(len(request.audio_bytes))},
        )
        return RawTranscribeResult(
            text=text,
            duration_seconds=duration,
            language=data.get("language"),
            segments=segments,
            usage=usage,
        )

    async def synthesize_stream(
        self,
        conn: UpstreamConnection,
        request: SpeechSynthesizeRequest,
    ) -> AsyncIterator[RawAudioChunk]:
        body = {
            "model": conn.model_name,
            "input": request.text,
            "voice": request.voice,
            "response_format": request.response_format,
            "speed": request.speed,
        }
        path = conn.resolve_endpoint_path("/audio/speech")
        fallback_mime = _FORMAT_TO_MIME.get(request.response_format, "audio/mpeg")

        try:
            dyn_headers = await conn.prepare_dynamic_headers("POST", path, json_body=body)
            async with conn.create_http_client() as client:
                async for chunk_bytes, content_type in client.stream_bytes(
                    "POST",
                    path,
                    headers=dyn_headers,
                    json_body=body,
                ):
                    clean_ct = (
                        content_type
                        if content_type and content_type != "application/octet-stream"
                        else fallback_mime
                    )
                    yield RawAudioChunk(audio_bytes=chunk_bytes, content_type=clean_ct)
        except Exception as exc:
            raise map_client_exception(exc) from exc
