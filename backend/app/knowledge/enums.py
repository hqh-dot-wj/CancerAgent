"""知识库的状态与类别枚举（取值即数据库里存的字符串）。"""

from __future__ import annotations

from enum import IntEnum, StrEnum


class KnowledgeBaseStatus(StrEnum):
    ACTIVE = "active"
    DELETING = "deleting"


class ParseMode(StrEnum):
    """auto：PDF 逐页判断、扫描页走 OCR；local：从不调 OCR；ocr：PDF 和图片整份走 OCR。"""

    AUTO = "auto"
    LOCAL = "local"
    OCR = "ocr"


class FigureMode(StrEnum):
    """off：图片只计数；describe：调视觉模型把图片转成文字（knowledge-figures-v1.md 第 7 节）。"""

    OFF = "off"
    DESCRIBE = "describe"


class DocumentStatus(StrEnum):
    UPLOADING = "uploading"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"
    DELETING = "deleting"


class DocumentSourceType(StrEnum):
    """file：预签名文件上传；faq：问答对结构化直导；web：受控网页抓取。"""

    FILE = "file"
    FAQ = "faq"
    WEB = "web"


class ParagraphOrigin(StrEnum):
    """段落从哪来（knowledge-admin-v2.md 第 4 节）：重建时据此继承手改、保留手工新增。"""

    PARSED = "parsed"
    EDITED = "edited"
    ADDED = "added"


class DocumentBatchAction(StrEnum):
    """文档批量操作（knowledge-admin-v2.md 第 3.2 节）。"""

    ENABLE = "enable"
    DISABLE = "disable"
    DELETE = "delete"
    ADD_TAGS = "add_tags"
    REMOVE_TAGS = "remove_tags"
    SET_EXPIRES = "set_expires"


class CandidateOutcome(StrEnum):
    """命中测试候选的去向（knowledge-admin-v2.md 第 3.5 节）。"""

    RETURNED = "returned"
    MERGED = "merged"
    NOT_RERANKED = "not_reranked"
    BELOW_THRESHOLD = "below_threshold"
    TOP_N_CUT = "top_n_cut"
    BUDGET_CUT = "budget_cut"


class DocumentStage(StrEnum):
    """processing 时表示下一个或正在执行的阶段；failed 时表示失败的阶段。"""

    PARSE = "parse"
    OCR = "ocr"
    FIGURE = "figure"  # 图片转文字（knowledge-figures-v1.md 第 5 节），知识库开了图片理解才有
    CHUNK = "chunk"
    EMBED = "embed"


class MigrationStatus(StrEnum):
    PREPARING = "preparing"
    BACKFILLING = "backfilling"
    VERIFYING = "verifying"
    READY = "ready"
    SWITCHED = "switched"
    ROLLED_BACK = "rolled_back"
    FAILED = "failed"
    RETIRED = "retired"
    CANCELED = "canceled"


# 迁移结束后不再占用知识库：同一个库同时只能有一个未结束的迁移
MIGRATION_FINISHED_STATUSES: frozenset[MigrationStatus] = frozenset(
    {MigrationStatus.RETIRED, MigrationStatus.CANCELED}
)


class EvalRunStatus(StrEnum):
    """取值即 kb_eval_run.status 里存的字符串。"""

    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


# 未结束的作业占着这个库（部分唯一索引）；已结束的只留最近若干条
ACTIVE_EVAL_RUN_STATUSES: tuple[EvalRunStatus, ...] = (EvalRunStatus.QUEUED, EvalRunStatus.RUNNING)
FINISHED_EVAL_RUN_STATUSES: tuple[EvalRunStatus, ...] = (
    EvalRunStatus.SUCCEEDED,
    EvalRunStatus.FAILED,
)


class ChunkSourceType(IntEnum):
    BODY = 0
    QUESTION = 1  # 关联问题
    IMAGE_CAPTION = 2  # 预留：独立图片描述


class MissedQuerySource(StrEnum):
    RUNTIME = "runtime"
    HIT_TEST = "hit_test"


class MissedQueryStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"
    IGNORED = "ignored"
