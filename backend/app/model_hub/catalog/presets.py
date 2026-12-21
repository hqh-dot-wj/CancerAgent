"""内置供应商预设目录（6 大主流云厂商 + 4 类自建推理集群 + 通用自定义入口）。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field

from app.model_hub.domain.enums import (
    AuthType,
    DataResidency,
    DialectKind,
    HostingType,
    ModelCapability,
    ModelCategory,
    ModelTier,
    ProtocolKind,
)


@dataclass(frozen=True, slots=True)
class ModelTemplate:
    """预设下的常用模型快速添加模板。"""

    model_name: str
    display_name: str
    category: ModelCategory
    tier: ModelTier
    max_context_tokens: int
    capabilities: tuple[ModelCapability, ...] = ()
    default_dims: int | None = None
    protocol_override: ProtocolKind | None = None


@dataclass(frozen=True, slots=True)
class ProviderPreset:
    """供应商接入预设元数据。"""

    key: str
    display_name: str
    hosting_type: HostingType
    data_residency: DataResidency
    chat_protocol: ProtocolKind
    embed_protocol: ProtocolKind | None
    rerank_protocol: ProtocolKind | None
    dialect: DialectKind
    auth_type: AuthType
    default_base_url: str
    default_rerank_url: str | None = None
    embed_batch_limit: int = 32
    recommended_models: tuple[ModelTemplate, ...] = ()
    # 建供应商时未填 rate_limits 就用这里的值（键同 rate_limits，如 rpm、burst）
    default_rate_limits: Mapping[str, int] = field(default_factory=dict)


_FULL_CHAT_CAPS = (
    ModelCapability.TEXT,
    ModelCapability.STREAMING,
    ModelCapability.TOOL_CALL,
    ModelCapability.PARALLEL_TOOL_CALL,
    ModelCapability.JSON_OBJECT,
    ModelCapability.JSON_SCHEMA,
)

PROVIDER_PRESETS: dict[str, ProviderPreset] = {
    "qwen": ProviderPreset(
        key="qwen",
        display_name="阿里云百炼 · 通义千问 (Qwen)",
        hosting_type=HostingType.DOMESTIC_CLOUD,
        data_residency=DataResidency.DOMESTIC,
        chat_protocol=ProtocolKind.OPENAI_COMPAT,
        embed_protocol=ProtocolKind.OPENAI_COMPAT,
        rerank_protocol=ProtocolKind.COHERE_RERANK,
        dialect=DialectKind.QWEN,
        auth_type=AuthType.BEARER,
        default_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_rerank_url="https://dashscope.aliyuncs.com/compatible-api/v1/reranks",
        embed_batch_limit=10,
        recommended_models=(
            ModelTemplate(
                "qwen-max",
                "通义千问 Max",
                ModelCategory.LLM,
                ModelTier.FLAGSHIP,
                131072,
                (*_FULL_CHAT_CAPS, ModelCapability.REASONING),
            ),
            ModelTemplate(
                "qwen-plus",
                "通义千问 Plus",
                ModelCategory.LLM,
                ModelTier.BALANCED,
                131072,
                (*_FULL_CHAT_CAPS, ModelCapability.REASONING),
            ),
            ModelTemplate(
                "qwen-flash",
                "通义千问 Flash",
                ModelCategory.LLM,
                ModelTier.ECONOMY,
                131072,
                _FULL_CHAT_CAPS,
            ),
            ModelTemplate(
                "qwen-vl-max",
                "通义千问 VL Max",
                ModelCategory.LLM,
                ModelTier.FLAGSHIP,
                131072,
                (*_FULL_CHAT_CAPS, ModelCapability.VISION),
            ),
            ModelTemplate(
                "text-embedding-v4",
                "百炼 Text Embedding v4",
                ModelCategory.EMBEDDING,
                ModelTier.BALANCED,
                8192,
                default_dims=1024,
            ),
            ModelTemplate(
                "qwen3-rerank",
                "百炼 Qwen3 Rerank",
                ModelCategory.RERANK,
                ModelTier.BALANCED,
                32768,
            ),
            ModelTemplate(
                "wanx2.1-t2i-turbo",
                "通义万相 2.1 文生图（异步任务）",
                ModelCategory.IMAGE_GEN,
                ModelTier.BALANCED,
                4096,
                protocol_override=ProtocolKind.DASHSCOPE_ASYNC,
            ),
        ),
    ),
    "deepseek": ProviderPreset(
        key="deepseek",
        display_name="DeepSeek 官方开放平台",
        hosting_type=HostingType.DOMESTIC_CLOUD,
        data_residency=DataResidency.DOMESTIC,
        chat_protocol=ProtocolKind.OPENAI_COMPAT,
        embed_protocol=None,
        rerank_protocol=None,
        dialect=DialectKind.DEEPSEEK,
        auth_type=AuthType.BEARER,
        default_base_url="https://api.deepseek.com/v1",
        recommended_models=(
            ModelTemplate(
                "deepseek-reasoner",
                "DeepSeek R1 深度思考",
                ModelCategory.LLM,
                ModelTier.FLAGSHIP,
                131072,
                (*_FULL_CHAT_CAPS, ModelCapability.REASONING, ModelCapability.PROMPT_CACHING),
            ),
            ModelTemplate(
                "deepseek-chat",
                "DeepSeek V3",
                ModelCategory.LLM,
                ModelTier.BALANCED,
                131072,
                (*_FULL_CHAT_CAPS, ModelCapability.PROMPT_CACHING),
            ),
        ),
    ),
    "glm": ProviderPreset(
        key="glm",
        display_name="智谱清言 · BigModel (GLM)",
        hosting_type=HostingType.DOMESTIC_CLOUD,
        data_residency=DataResidency.DOMESTIC,
        chat_protocol=ProtocolKind.OPENAI_COMPAT,
        embed_protocol=ProtocolKind.OPENAI_COMPAT,
        rerank_protocol=ProtocolKind.COHERE_RERANK,
        dialect=DialectKind.GLM,
        auth_type=AuthType.BEARER,
        default_base_url="https://open.bigmodel.cn/api/paas/v4",
        default_rerank_url="https://open.bigmodel.cn/api/paas/v4/rerank",
        embed_batch_limit=64,
        recommended_models=(
            ModelTemplate(
                "glm-4-plus",
                "GLM-4 Plus",
                ModelCategory.LLM,
                ModelTier.FLAGSHIP,
                128000,
                (*_FULL_CHAT_CAPS, ModelCapability.REASONING),
            ),
            ModelTemplate(
                "glm-4-flash",
                "GLM-4 Flash",
                ModelCategory.LLM,
                ModelTier.ECONOMY,
                128000,
                _FULL_CHAT_CAPS,
            ),
            ModelTemplate(
                "embedding-3",
                "智谱 Embedding-3",
                ModelCategory.EMBEDDING,
                ModelTier.BALANCED,
                8192,
                default_dims=1024,
            ),
            ModelTemplate("rerank", "智谱 Rerank", ModelCategory.RERANK, ModelTier.BALANCED, 8192),
        ),
    ),
    "openai": ProviderPreset(
        key="openai",
        display_name="OpenAI",
        hosting_type=HostingType.OVERSEAS_CLOUD,
        data_residency=DataResidency.OVERSEAS,
        chat_protocol=ProtocolKind.OPENAI_COMPAT,
        embed_protocol=ProtocolKind.OPENAI_COMPAT,
        rerank_protocol=None,
        dialect=DialectKind.OPENAI_REASONING,
        auth_type=AuthType.BEARER,
        default_base_url="https://api.openai.com/v1",
        embed_batch_limit=100,
        recommended_models=(
            ModelTemplate(
                "gpt-4.1",
                "GPT-4.1",
                ModelCategory.LLM,
                ModelTier.FLAGSHIP,
                1047576,
                (*_FULL_CHAT_CAPS, ModelCapability.VISION, ModelCapability.PROMPT_CACHING),
            ),
            ModelTemplate(
                "o4-mini",
                "OpenAI o4-mini (Responses API)",
                ModelCategory.LLM,
                ModelTier.BALANCED,
                200000,
                (*_FULL_CHAT_CAPS, ModelCapability.VISION, ModelCapability.REASONING),
                protocol_override=ProtocolKind.OPENAI_RESPONSES,
            ),
            ModelTemplate(
                "text-embedding-3-large",
                "OpenAI Embedding 3 Large",
                ModelCategory.EMBEDDING,
                ModelTier.BALANCED,
                8191,
                default_dims=1024,
            ),
            ModelTemplate(
                "gpt-4o-transcribe",
                "OpenAI 语音转文字 (STT)",
                ModelCategory.SPEECH_STT,
                ModelTier.BALANCED,
                16000,
                (ModelCapability.AUDIO_IN, ModelCapability.TEXT),
            ),
            ModelTemplate(
                "gpt-4o-mini-tts",
                "OpenAI 语音合成流 (TTS)",
                ModelCategory.SPEECH_TTS,
                ModelTier.ECONOMY,
                8192,
                (ModelCapability.STREAMING,),
            ),
            ModelTemplate(
                "omni-moderation-latest",
                "OpenAI 多模态内容安全审核",
                ModelCategory.MODERATION,
                ModelTier.ECONOMY,
                32768,
                (ModelCapability.TEXT, ModelCapability.VISION),
            ),
            ModelTemplate(
                "gpt-image-1",
                "OpenAI 图像生成",
                ModelCategory.IMAGE_GEN,
                ModelTier.FLAGSHIP,
                8192,
            ),
        ),
    ),
    "azure_openai": ProviderPreset(
        key="azure_openai",
        display_name="Microsoft Azure OpenAI / AI Foundry",
        hosting_type=HostingType.OVERSEAS_CLOUD,
        data_residency=DataResidency.OVERSEAS,
        chat_protocol=ProtocolKind.AZURE_OPENAI,
        embed_protocol=ProtocolKind.AZURE_OPENAI,
        rerank_protocol=None,
        dialect=DialectKind.STANDARD,
        auth_type=AuthType.AZURE_API_KEY,
        default_base_url="https://your-resource.openai.azure.com/openai",
        embed_batch_limit=64,
    ),
    "claude": ProviderPreset(
        key="claude",
        display_name="Anthropic Claude",
        hosting_type=HostingType.OVERSEAS_CLOUD,
        data_residency=DataResidency.OVERSEAS,
        chat_protocol=ProtocolKind.ANTHROPIC_MESSAGES,
        embed_protocol=None,
        rerank_protocol=None,
        dialect=DialectKind.STANDARD,
        auth_type=AuthType.X_API_KEY,
        default_base_url="https://api.anthropic.com/v1",
        recommended_models=(
            ModelTemplate(
                "claude-sonnet-4-5",
                "Claude Sonnet 4.5",
                ModelCategory.LLM,
                ModelTier.FLAGSHIP,
                200000,
                (
                    *_FULL_CHAT_CAPS,
                    ModelCapability.VISION,
                    ModelCapability.PDF_IN,
                    ModelCapability.REASONING,
                    ModelCapability.PROMPT_CACHING,
                ),
            ),
            ModelTemplate(
                "claude-haiku-3-5",
                "Claude Haiku 3.5",
                ModelCategory.LLM,
                ModelTier.ECONOMY,
                200000,
                (*_FULL_CHAT_CAPS, ModelCapability.VISION, ModelCapability.PROMPT_CACHING),
            ),
        ),
    ),
    "gemini": ProviderPreset(
        key="gemini",
        display_name="Google Gemini",
        hosting_type=HostingType.OVERSEAS_CLOUD,
        data_residency=DataResidency.OVERSEAS,
        chat_protocol=ProtocolKind.GEMINI_NATIVE,
        embed_protocol=ProtocolKind.GEMINI_NATIVE,
        rerank_protocol=None,
        dialect=DialectKind.STANDARD,
        auth_type=AuthType.GOOG_API_KEY,
        default_base_url="https://generativelanguage.googleapis.com/v1beta",
        embed_batch_limit=100,
        recommended_models=(
            ModelTemplate(
                "gemini-2.5-pro",
                "Gemini 2.5 Pro",
                ModelCategory.LLM,
                ModelTier.FLAGSHIP,
                1048576,
                (
                    *_FULL_CHAT_CAPS,
                    ModelCapability.VISION,
                    ModelCapability.AUDIO_IN,
                    ModelCapability.PDF_IN,
                    ModelCapability.REASONING,
                ),
            ),
            ModelTemplate(
                "gemini-2.5-flash",
                "Gemini 2.5 Flash",
                ModelCategory.LLM,
                ModelTier.BALANCED,
                1048576,
                (*_FULL_CHAT_CAPS, ModelCapability.VISION, ModelCapability.REASONING),
            ),
            ModelTemplate(
                "gemini-embedding-001",
                "Gemini Embedding",
                ModelCategory.EMBEDDING,
                ModelTier.BALANCED,
                8192,
                default_dims=1024,
            ),
        ),
    ),
    # --- 企业内网自建大模型入口预设 ---
    "vllm": ProviderPreset(
        key="vllm",
        display_name="自建推理集群 · vLLM (OpenAI 兼容)",
        hosting_type=HostingType.SELF_HOSTED,
        data_residency=DataResidency.INTERNAL,
        chat_protocol=ProtocolKind.OPENAI_COMPAT,
        embed_protocol=ProtocolKind.OPENAI_COMPAT,
        rerank_protocol=ProtocolKind.COHERE_RERANK,
        dialect=DialectKind.VLLM,
        auth_type=AuthType.BEARER,
        default_base_url="http://vllm.internal:8000/v1",
        default_rerank_url="http://vllm.internal:8000/v1/rerank",
        embed_batch_limit=64,
    ),
    "sglang": ProviderPreset(
        key="sglang",
        display_name="自建推理集群 · SGLang (RadixAttention)",
        hosting_type=HostingType.SELF_HOSTED,
        data_residency=DataResidency.INTERNAL,
        chat_protocol=ProtocolKind.OPENAI_COMPAT,
        embed_protocol=ProtocolKind.OPENAI_COMPAT,
        rerank_protocol=None,
        dialect=DialectKind.SGLANG,
        auth_type=AuthType.BEARER,
        default_base_url="http://sglang.internal:30000/v1",
        embed_batch_limit=64,
    ),
    "ollama": ProviderPreset(
        key="ollama",
        display_name="自建本地服务 · Ollama",
        hosting_type=HostingType.SELF_HOSTED,
        data_residency=DataResidency.INTERNAL,
        chat_protocol=ProtocolKind.OPENAI_COMPAT,
        embed_protocol=ProtocolKind.OPENAI_COMPAT,
        rerank_protocol=None,
        dialect=DialectKind.OLLAMA,
        auth_type=AuthType.NONE,
        default_base_url="http://ollama.internal:11434/v1",
        embed_batch_limit=32,
    ),
    "tei": ProviderPreset(
        key="tei",
        display_name="自建向量/重排服务 · HuggingFace TEI / Xinference",
        hosting_type=HostingType.SELF_HOSTED,
        data_residency=DataResidency.INTERNAL,
        chat_protocol=ProtocolKind.OPENAI_COMPAT,
        embed_protocol=ProtocolKind.OPENAI_COMPAT,
        rerank_protocol=ProtocolKind.COHERE_RERANK,
        dialect=DialectKind.TEI,
        auth_type=AuthType.NONE,
        default_base_url="http://tei.internal:8080/v1",
        default_rerank_url="http://tei.internal:8080/rerank",
        embed_batch_limit=64,
    ),
    "mineru": ProviderPreset(
        key="mineru",
        display_name="自建版面文档解析 · MinerU / PDF-Extract-Kit",
        hosting_type=HostingType.SELF_HOSTED,
        data_residency=DataResidency.INTERNAL,
        chat_protocol=ProtocolKind.MINERU_OCR,
        embed_protocol=None,
        rerank_protocol=None,
        dialect=DialectKind.STANDARD,
        auth_type=AuthType.NONE,
        default_base_url="http://mineru.internal:8888",
    ),
    # 百度智能云文档解析：异步作业，官方 QPS 2（提交与查询各自计），这里按 2 RPS、突发 2 个限流
    "baidu-aip": ProviderPreset(
        key="baidu-aip",
        display_name="百度智能云 · 文档解析 (PaddleOCR-VL / Unlimited-OCR)",
        hosting_type=HostingType.DOMESTIC_CLOUD,
        data_residency=DataResidency.DOMESTIC,
        chat_protocol=ProtocolKind.BAIDU_DOC_PARSE,
        embed_protocol=None,
        rerank_protocol=None,
        dialect=DialectKind.STANDARD,
        auth_type=AuthType.BAIDU_AIP,
        default_base_url="https://aip.baidubce.com",
        recommended_models=(
            ModelTemplate(
                "paddle-vl-parser",
                "PaddleOCR-VL 1.8",
                ModelCategory.OCR_DOC,
                ModelTier.BALANCED,
                32768,
                (ModelCapability.PDF_IN, ModelCapability.VISION),
            ),
            ModelTemplate(
                "unlimited-ocr-parser",
                "Unlimited-OCR-2",
                ModelCategory.OCR_DOC,
                ModelTier.BALANCED,
                32768,
                (ModelCapability.PDF_IN, ModelCapability.VISION),
            ),
        ),
        default_rate_limits={"rpm": 120, "burst": 2},
    ),
    "custom_openai": ProviderPreset(
        key="custom_openai",
        display_name="通用 OpenAI 兼容网关 / 第三方聚合路由",
        hosting_type=HostingType.DOMESTIC_CLOUD,
        data_residency=DataResidency.DOMESTIC,
        chat_protocol=ProtocolKind.OPENAI_COMPAT,
        embed_protocol=ProtocolKind.OPENAI_COMPAT,
        rerank_protocol=ProtocolKind.COHERE_RERANK,
        dialect=DialectKind.STANDARD,
        auth_type=AuthType.BEARER,
        default_base_url="https://api.example.com/v1",
        embed_batch_limit=32,
    ),
}


def get_preset(key: str) -> ProviderPreset | None:
    return PROVIDER_PRESETS.get(key.strip().lower())


def list_presets() -> list[ProviderPreset]:
    return list(PROVIDER_PRESETS.values())
