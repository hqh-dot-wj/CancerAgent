"""模型中心三维正交分类、部署归属、鉴权与协议枚举定义（纯领域层，零基础设施依赖）。"""

from __future__ import annotations

from enum import StrEnum


class HostingType(StrEnum):
    """供应商部署归属（决定出网通道、代理与 SSRF 内网豁免策略）。"""

    DOMESTIC_CLOUD = "domestic_cloud"
    OVERSEAS_CLOUD = "overseas_cloud"
    SELF_HOSTED = "self_hosted"


class DataResidency(StrEnum):
    """数据驻留合规等级（数值顺序：internal 最严 -> domestic -> overseas 最宽）。"""

    INTERNAL = "internal"
    DOMESTIC = "domestic"
    OVERSEAS = "overseas"

    def allows_target(self, target: DataResidency) -> bool:
        """检查请求要求的最高允许驻留边界（self）是否允许路由到目标模型驻留域（target）。"""
        rank = {
            DataResidency.INTERNAL: 0,
            DataResidency.DOMESTIC: 1,
            DataResidency.OVERSEAS: 2,
        }
        return rank[target] <= rank[self]


class ProtocolKind(StrEnum):
    """底层通信协议族（将多代际与多模态厂商接口收敛为标准协议驱动）。"""

    OPENAI_COMPAT = "openai_compat"
    OPENAI_RESPONSES = "openai_responses"
    AZURE_OPENAI = "azure_openai"
    ANTHROPIC_MESSAGES = "anthropic_messages"
    GEMINI_NATIVE = "gemini_native"
    COHERE_RERANK = "cohere_rerank"
    MINERU_OCR = "mineru_ocr"
    DASHSCOPE_ASYNC = "dashscope_async"
    BAIDU_DOC_PARSE = "baidu_doc_parse"


class AuthType(StrEnum):
    """上游鉴权模式（覆盖静态 Key、动态 OAuth2 换 Token、AWS SigV4 请求签名与 mTLS）。"""

    BEARER = "bearer"
    X_API_KEY = "x_api_key"
    GOOG_API_KEY = "goog_api_key"
    AZURE_API_KEY = "azure_api_key"
    AWS_SIGV4 = "aws_sigv4"
    OAUTH2_CLIENT_CREDENTIALS = "oauth2_client_credentials"
    # 百度智能云 AIP：API Key + Secret Key 换 access_token，令牌放在查询参数里
    BAIDU_AIP = "baidu_aip"
    CUSTOM_HEADERS = "custom_headers"
    MTLS = "mtls"
    NONE = "none"


class DialectKind(StrEnum):
    """OpenAI 兼容协议下的细微厂商/推理引擎方言。"""

    STANDARD = "standard"
    QWEN = "qwen"
    DEEPSEEK = "deepseek"
    GLM = "glm"
    OPENAI_REASONING = "openai_reasoning"
    VLLM = "vllm"
    SGLANG = "sglang"
    OLLAMA = "ollama"
    TEI = "tei"


class ModelCategory(StrEnum):
    """维度一：主任务类别（决定网关调用原语，8 类全覆盖）。"""

    LLM = "llm"
    EMBEDDING = "embedding"
    RERANK = "rerank"
    OCR_DOC = "ocr_doc"
    MODERATION = "moderation"
    SPEECH_STT = "speech_stt"
    SPEECH_TTS = "speech_tts"
    IMAGE_GEN = "image_gen"


class ModelCapability(StrEnum):
    """维度二：细粒度能力标签（供智能体绑定筛选、跨模型参数净化与升降级校验）。"""

    TEXT = "text"
    VISION = "vision"
    AUDIO_IN = "audio_in"
    PDF_IN = "pdf_in"
    STREAMING = "streaming"
    TOOL_CALL = "tool_call"
    PARALLEL_TOOL_CALL = "parallel_tool_call"
    REASONING = "reasoning"
    JSON_OBJECT = "json_object"
    JSON_SCHEMA = "json_schema"
    PROMPT_CACHING = "prompt_caching"
    FIM_CODE = "fim_code"


class ModelTier(StrEnum):
    """维度三：规格与成本档位（用于任务分级路由与预算软上限平滑降级）。"""

    FLAGSHIP = "flagship"
    BALANCED = "balanced"
    ECONOMY = "economy"


class CredentialStatus(StrEnum):
    """API Key / 凭证健康状态。"""

    ENABLED = "enabled"
    COOLDOWN = "cooldown"
    EXHAUSTED = "exhausted"
    INVALID = "invalid"
    DISABLED = "disabled"


class ResourceStatus(StrEnum):
    """供应商、端点或模型启停状态。"""

    ENABLED = "enabled"
    DISABLED = "disabled"
    UNHEALTHY = "unhealthy"


class UsagePurpose(StrEnum):
    """调用用途：计量流水按它统计花费去向（docs/design/model-hub-v2.md 第 3.2 节）。

    同一用途下再按 category 区分查询向量、重排、改写；没标注的流水 purpose 为空。
    """

    INGEST_EMBED = "ingest_embed"
    OCR = "ocr"
    FIGURE_DESCRIBE = "figure_describe"
    QUESTION_GENERATE = "question_generate"
    SPACE_BACKFILL = "space_backfill"
    HIT_TEST = "hit_test"
    EVAL_RUN = "eval_run"
    EVAL_SYNTHESIZE = "eval_synthesize"
    RETRIEVAL = "retrieval"
    CHAT = "chat"
    CONNECTIVITY_TEST = "connectivity_test"
    # 智能体运行：对话型正式运行用 chat，这两个分别是任务型和调试（agent-v1.md 第 15.5 节）
    AGENT_TASK = "agent_task"
    AGENT_DEBUG = "agent_debug"


class EmbedInputKind(StrEnum):
    """向量化输入角色（映射到 text_type / taskType 或指令前缀）。"""

    QUERY = "query"
    DOCUMENT = "document"


class ReasoningEffort(StrEnum):
    """统一深度思考档位（由各驱动映射为厂商原生参数）。"""

    MINIMAL = "minimal"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"


class BillingUnit(StrEnum):
    """多模态全类型 API 统一计量计费单位（突破纯 Token 计量局限）。"""

    TOKENS = "tokens"
    CHARACTERS = "characters"
    AUDIO_SECONDS = "audio_seconds"
    PAGES = "pages"
    IMAGES = "images"
    REQUESTS = "requests"


class AsyncJobStatus(StrEnum):
    """长耗时异步大模型作业（如文生图/视频/离线批处理）生命周期状态。"""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
