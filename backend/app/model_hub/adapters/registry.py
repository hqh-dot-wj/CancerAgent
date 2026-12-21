"""全类型协议驱动注册表（按 ProtocolKind 动态分发 8 类任务管道驱动，新增协议无需改网关编排器）。"""

from __future__ import annotations

from http import HTTPStatus

from app.model_hub.adapters.anthropic import AnthropicMessagesDriver
from app.model_hub.adapters.audio import OpenAIAudioDriver
from app.model_hub.adapters.baidu_doc_parse import BaiduDocParseDriver
from app.model_hub.adapters.base import (
    ChatProtocolDriver,
    DocumentParseProtocolDriver,
    EmbedProtocolDriver,
    MediaJobProtocolDriver,
    ModerationProtocolDriver,
    RerankProtocolDriver,
    SpeechSTTProtocolDriver,
    SpeechTTSProtocolDriver,
)
from app.model_hub.adapters.doc_parse_job import DocumentParseJobProtocolDriver
from app.model_hub.adapters.gemini import GeminiNativeDriver
from app.model_hub.adapters.media_job import DashScopeAsyncMediaDriver, OpenAIImagesJobDriver
from app.model_hub.adapters.moderation import OpenAIModerationDriver
from app.model_hub.adapters.ocr_doc import MinerUOcrDriver, VisionModelOcrDriver
from app.model_hub.adapters.openai_compat import OpenAICompatDriver
from app.model_hub.adapters.openai_responses import OpenAIResponsesDriver
from app.model_hub.adapters.rerank import CohereCompatRerankDriver
from app.model_hub.domain.enums import ProtocolKind
from app.model_hub.domain.exceptions import ModelGatewayError


class DriverRegistry:
    """统一管理全部 8 类大模型 API 管道（Chat/Responses/Embed/Rerank/审核/语音/OCR/生图）。"""

    def __init__(self) -> None:
        openai_driver = OpenAICompatDriver()
        responses_driver = OpenAIResponsesDriver()
        anthropic_driver = AnthropicMessagesDriver()
        gemini_driver = GeminiNativeDriver()
        rerank_driver = CohereCompatRerankDriver()
        moderation_driver = OpenAIModerationDriver()
        audio_driver = OpenAIAudioDriver()
        mineru_driver = MinerUOcrDriver()
        openai_img_driver = OpenAIImagesJobDriver()
        dashscope_async_driver = DashScopeAsyncMediaDriver()

        self._chat: dict[ProtocolKind, ChatProtocolDriver] = {
            ProtocolKind.OPENAI_COMPAT: openai_driver,
            ProtocolKind.AZURE_OPENAI: openai_driver,
            ProtocolKind.OPENAI_RESPONSES: responses_driver,
            ProtocolKind.ANTHROPIC_MESSAGES: anthropic_driver,
            ProtocolKind.GEMINI_NATIVE: gemini_driver,
        }
        self._embed: dict[ProtocolKind, EmbedProtocolDriver] = {
            ProtocolKind.OPENAI_COMPAT: openai_driver,
            ProtocolKind.AZURE_OPENAI: openai_driver,
            ProtocolKind.GEMINI_NATIVE: gemini_driver,
        }
        self._rerank: dict[ProtocolKind, RerankProtocolDriver] = {
            ProtocolKind.COHERE_RERANK: rerank_driver,
            ProtocolKind.OPENAI_COMPAT: rerank_driver,
        }
        self._moderation: dict[ProtocolKind, ModerationProtocolDriver] = {
            ProtocolKind.OPENAI_COMPAT: moderation_driver,
            ProtocolKind.AZURE_OPENAI: moderation_driver,
        }
        self._stt: dict[ProtocolKind, SpeechSTTProtocolDriver] = {
            ProtocolKind.OPENAI_COMPAT: audio_driver,
            ProtocolKind.AZURE_OPENAI: audio_driver,
        }
        self._tts: dict[ProtocolKind, SpeechTTSProtocolDriver] = {
            ProtocolKind.OPENAI_COMPAT: audio_driver,
            ProtocolKind.AZURE_OPENAI: audio_driver,
        }
        self._doc_parse: dict[ProtocolKind, DocumentParseProtocolDriver] = {
            ProtocolKind.MINERU_OCR: mineru_driver,
            ProtocolKind.OPENAI_COMPAT: VisionModelOcrDriver(openai_driver),
            ProtocolKind.AZURE_OPENAI: VisionModelOcrDriver(openai_driver),
            ProtocolKind.OPENAI_RESPONSES: VisionModelOcrDriver(responses_driver),
            ProtocolKind.GEMINI_NATIVE: VisionModelOcrDriver(gemini_driver),
            ProtocolKind.ANTHROPIC_MESSAGES: VisionModelOcrDriver(anthropic_driver),
        }
        self._media_job: dict[ProtocolKind, MediaJobProtocolDriver] = {
            ProtocolKind.OPENAI_COMPAT: openai_img_driver,
            ProtocolKind.AZURE_OPENAI: openai_img_driver,
            ProtocolKind.DASHSCOPE_ASYNC: dashscope_async_driver,
        }
        # 文档解析作业（提交 + 轮询），与同步的 _doc_parse 分开登记
        self._doc_parse_job: dict[ProtocolKind, DocumentParseJobProtocolDriver] = {
            ProtocolKind.BAIDU_DOC_PARSE: BaiduDocParseDriver(),
        }

    def supports_doc_parse_job(self, protocol: ProtocolKind | None) -> bool:
        return protocol is not None and protocol in self._doc_parse_job

    def get_doc_parse_job_driver(self, protocol: ProtocolKind) -> DocumentParseJobProtocolDriver:
        driver = self._doc_parse_job.get(protocol)
        if driver is None:
            raise ModelGatewayError(
                status_code=HTTPStatus.NOT_IMPLEMENTED,
                code="DOC_PARSE_JOB_UNSUPPORTED",
                title="当前协议不支持文档解析作业",
                detail=f"未注册文档解析作业协议 {protocol}",
            )
        return driver

    def get_chat_driver(self, protocol: ProtocolKind) -> ChatProtocolDriver:
        driver = self._chat.get(protocol)
        if driver is None:
            raise ModelGatewayError(
                status_code=500,
                code="UNSUPPORTED_CHAT_PROTOCOL",
                title="不支持的对话/推理协议驱动",
                detail=f"未注册对话协议 {protocol}",
            )
        return driver

    def get_embed_driver(self, protocol: ProtocolKind) -> EmbedProtocolDriver:
        driver = self._embed.get(protocol)
        if driver is None:
            raise ModelGatewayError(
                status_code=500,
                code="UNSUPPORTED_EMBED_PROTOCOL",
                title="不支持的向量化协议驱动",
                detail=f"未注册向量协议 {protocol}",
            )
        return driver

    def get_rerank_driver(self, protocol: ProtocolKind) -> RerankProtocolDriver:
        driver = self._rerank.get(protocol)
        if driver is None:
            raise ModelGatewayError(
                status_code=500,
                code="UNSUPPORTED_RERANK_PROTOCOL",
                title="不支持的重排协议驱动",
                detail=f"未注册重排协议 {protocol}",
            )
        return driver

    def get_moderation_driver(self, protocol: ProtocolKind) -> ModerationProtocolDriver:
        driver = self._moderation.get(protocol)
        if driver is None:
            raise ModelGatewayError(
                status_code=500,
                code="UNSUPPORTED_MODERATION_PROTOCOL",
                title="不支持的内容安全审核协议驱动",
                detail=f"未注册审核协议 {protocol}",
            )
        return driver

    def get_stt_driver(self, protocol: ProtocolKind) -> SpeechSTTProtocolDriver:
        driver = self._stt.get(protocol)
        if driver is None:
            raise ModelGatewayError(
                status_code=500,
                code="UNSUPPORTED_STT_PROTOCOL",
                title="不支持的语音识别协议驱动",
                detail=f"未注册 STT 协议 {protocol}",
            )
        return driver

    def get_tts_driver(self, protocol: ProtocolKind) -> SpeechTTSProtocolDriver:
        driver = self._tts.get(protocol)
        if driver is None:
            raise ModelGatewayError(
                status_code=500,
                code="UNSUPPORTED_TTS_PROTOCOL",
                title="不支持的语音合成协议驱动",
                detail=f"未注册 TTS 协议 {protocol}",
            )
        return driver

    def get_doc_parse_driver(self, protocol: ProtocolKind) -> DocumentParseProtocolDriver:
        driver = self._doc_parse.get(protocol)
        if driver is None:
            raise ModelGatewayError(
                status_code=500,
                code="UNSUPPORTED_DOC_PARSE_PROTOCOL",
                title="不支持的版面文档解析/OCR 协议驱动",
                detail=f"未注册 OCR 协议 {protocol}",
            )
        return driver

    def get_media_job_driver(self, protocol: ProtocolKind) -> MediaJobProtocolDriver:
        driver = self._media_job.get(protocol)
        if driver is None:
            raise ModelGatewayError(
                status_code=500,
                code="UNSUPPORTED_MEDIA_JOB_PROTOCOL",
                title="不支持的媒体生成作业协议驱动",
                detail=f"未注册媒体作业协议 {protocol}",
            )
        return driver


default_driver_registry = DriverRegistry()
