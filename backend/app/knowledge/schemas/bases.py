"""知识库接口的请求、响应模型（docs/design/knowledge-v1.md 第 11.1 节）。"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Self

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from app.core.schemas import BaseSchema
from app.iam.schemas.names import NAME_RULE, TEXT_RULE
from app.knowledge.enums import FigureMode, KnowledgeBaseStatus, ParseMode
from app.knowledge.schemas.common import ChunkPolicy, RetrievalDefaults
from app.knowledge.tables import (
    FIGURE_MAX_DEFAULT,
    FIGURE_MAX_LOWER,
    FIGURE_MAX_UPPER,
    KnowledgeBaseTable,
)

__all__ = [
    "KbLastEvalOut",
    "KbModelDefaultsOut",
    "KnowledgeBaseCreateIn",
    "KnowledgeBaseOut",
    "KnowledgeBaseUpdateIn",
    "ReindexIn",
    "ReindexQueuedOut",
]

KB_NAME_MAX_LENGTH = 128
KB_DESCRIPTION_MAX_LENGTH = 512
MODEL_REF_MAX_LENGTH = 128
SPACE_ID_MAX = 2**31 - 1  # 列是 integer
# 名称规则同 IAM：NFC、拒绝不可见字符；描述在多行文本框里填写，允许换行
KnowledgeBaseName = Annotated[str, Field(min_length=1, max_length=KB_NAME_MAX_LENGTH), NAME_RULE]
KnowledgeBaseDescription = Annotated[str, Field(max_length=KB_DESCRIPTION_MAX_LENGTH), TEXT_RULE]
# 模型 id 或路由别名（如 @ocr）。是否存在在用到时由模型中心判断；
# 「使用」授权在新建、修改知识库时检查（knowledge/model_access.py）
ModelRef = Annotated[
    str, Field(min_length=1, max_length=MODEL_REF_MAX_LENGTH, pattern=r"^\S+$"), NAME_RULE
]

# 每份文档最多处理的图片数（knowledge-figures-v1.md 第 7 节）
FigureMax = Annotated[int, Field(ge=FIGURE_MAX_LOWER, le=FIGURE_MAX_UPPER)]

# PATCH 里显式传 null 表示清空的字段；其余字段传 null 是请求写错了
NULLABLE_UPDATE_FIELDS = frozenset(
    {
        "description",
        "ocr_model_or_route",
        "rerank_model_or_route",
        "figure_model_or_route",
        "query_model_or_route",
    }
)


def _blank_to_none(value: str | None) -> str | None:
    """描述填空白等于没填：库里不存空串。"""
    return value or None


def _column_value(value: object) -> object:
    """请求里的值转成落库形式：策略对象转 JSON，枚举取值。"""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, Enum):
        return value.value
    return value


class KnowledgeBaseCreateIn(BaseSchema):
    """allow_external_parse 不传时取配置 KNOWLEDGE_DEFAULT_ALLOW_EXTERNAL_PARSE。

    figure_mode 为 describe 时要求（按默认值补齐后的）allow_external_parse 为 true，由服务层判断。
    """

    name: KnowledgeBaseName
    description: KnowledgeBaseDescription | None = None
    space_id: int = Field(ge=1, le=SPACE_ID_MAX)
    parse_mode: ParseMode = ParseMode.AUTO
    allow_external_parse: bool | None = None
    ocr_model_or_route: ModelRef | None = None
    rerank_model_or_route: ModelRef | None = None
    figure_mode: FigureMode = FigureMode.OFF
    figure_model_or_route: ModelRef | None = None
    figure_max_per_document: FigureMax = FIGURE_MAX_DEFAULT
    # 查询改写模型：命中测试只读用户、问法生成、retrieval_defaults.rewrite_query 都用它
    query_model_or_route: ModelRef | None = None
    # 用 model_validate({}) 取默认值：common.py 的字段默认值按位置传给 Field，mypy 认不出来
    chunk_policy: ChunkPolicy = Field(default_factory=lambda: ChunkPolicy.model_validate({}))
    retrieval_defaults: RetrievalDefaults = Field(
        default_factory=lambda: RetrievalDefaults.model_validate({})
    )
    access_controlled: bool = False

    @field_validator("description")
    @classmethod
    def _blank_description(cls, value: str | None) -> str | None:
        return _blank_to_none(value)


class KnowledgeBaseUpdateIn(BaseSchema):
    """不传的字段不改。NULLABLE_UPDATE_FIELDS 里的字段显式传 null 表示清空。

    向量空间不在这里改：换模型走迁移接口（第 9 节）。
    """

    name: KnowledgeBaseName | None = None
    description: KnowledgeBaseDescription | None = None
    parse_mode: ParseMode | None = None
    allow_external_parse: bool | None = None
    ocr_model_or_route: ModelRef | None = None
    rerank_model_or_route: ModelRef | None = None
    figure_mode: FigureMode | None = None
    figure_model_or_route: ModelRef | None = None
    figure_max_per_document: FigureMax | None = None
    query_model_or_route: ModelRef | None = None
    chunk_policy: ChunkPolicy | None = None
    retrieval_defaults: RetrievalDefaults | None = None
    access_controlled: bool | None = None

    @field_validator("description")
    @classmethod
    def _blank_description(cls, value: str | None) -> str | None:
        return _blank_to_none(value)

    @model_validator(mode="after")
    def _reject_nulls(self) -> Self:
        nulls = sorted(
            name
            for name in self.model_fields_set - NULLABLE_UPDATE_FIELDS
            if getattr(self, name) is None
        )
        if nulls:
            raise ValueError(f"这些字段不能为 null：{'、'.join(nulls)}")
        return self

    def column_values(self) -> dict[str, Any]:
        """请求里给出的字段及其落库值（策略对象转 JSON、枚举取值）。"""
        return {name: _column_value(getattr(self, name)) for name in self.model_fields_set}


class KbLastEvalOut(BaseSchema):
    """knowledge_base.last_eval 的摘要（knowledge-admin-v2.md 第 3.1 节）：页头、列表的读数。"""

    recall_at_5: float
    mrr: float
    vector_recall_at_5: float | None = None
    case_count: int
    evaluated_count: int
    space_id: int
    ran_at: datetime

    @classmethod
    def from_raw(cls, raw: dict[str, Any] | None) -> KbLastEvalOut | None:
        """老数据或写坏的 JSON 读不出来时当作没评测过，不让整条知识库读失败。"""
        if not raw:
            return None
        try:
            return cls.model_validate(raw)
        except ValidationError:
            return None


class KnowledgeBaseOut(BaseSchema):
    """my_actions：当前登录人在这个知识库上能做的动作，排好序。

    统计列的口径见 app/knowledge/counts.py：chunk_count 只数正文分块，关联问题在 question_count。
    """

    id: str
    name: str
    description: str | None
    owner_id: str
    status: KnowledgeBaseStatus
    space_id: int
    pending_space_id: int | None
    previous_space_id: int | None
    parse_mode: ParseMode
    allow_external_parse: bool
    ocr_model_or_route: str | None
    rerank_model_or_route: str | None
    figure_mode: FigureMode
    figure_model_or_route: str | None
    figure_max_per_document: int
    chunk_policy: ChunkPolicy
    retrieval_defaults: RetrievalDefaults
    access_controlled: bool
    query_model_or_route: str | None = None
    document_count: int
    chunk_count: int
    paragraph_count: int = 0
    question_count: int = 0
    storage_bytes: int = 0
    processing_count: int = 0
    failed_count: int = 0
    content_updated_at: datetime | None = None
    last_eval: KbLastEvalOut | None = None
    created_at: datetime
    updated_at: datetime
    my_actions: list[str]

    @classmethod
    def from_row(cls, row: KnowledgeBaseTable, actions: Collection[str]) -> KnowledgeBaseOut:
        """策略列按模型补齐默认值：老数据缺字段也能读。统计列在还没写库的行上为空，按 0 返回。"""
        return cls(
            id=str(row.id),
            name=row.name,
            description=row.description,
            owner_id=row.owner_id,
            status=KnowledgeBaseStatus(row.status),
            space_id=row.space_id,
            pending_space_id=row.pending_space_id,
            previous_space_id=row.previous_space_id,
            parse_mode=ParseMode(row.parse_mode),
            allow_external_parse=row.allow_external_parse,
            ocr_model_or_route=row.ocr_model_or_route,
            rerank_model_or_route=row.rerank_model_or_route,
            figure_mode=FigureMode(row.figure_mode),
            figure_model_or_route=row.figure_model_or_route,
            figure_max_per_document=row.figure_max_per_document,
            chunk_policy=ChunkPolicy.model_validate(row.chunk_policy or {}),
            retrieval_defaults=RetrievalDefaults.model_validate(row.retrieval_defaults or {}),
            access_controlled=row.access_controlled,
            query_model_or_route=row.query_model_or_route,
            document_count=row.document_count,
            chunk_count=row.chunk_count,
            paragraph_count=row.paragraph_count or 0,
            question_count=row.question_count or 0,
            storage_bytes=row.storage_bytes or 0,
            processing_count=row.processing_count or 0,
            failed_count=row.failed_count or 0,
            content_updated_at=row.content_updated_at,
            last_eval=KbLastEvalOut.from_raw(row.last_eval),
            created_at=row.created_at,
            updated_at=row.updated_at,
            my_actions=sorted(actions),
        )


class KbModelDefaultsOut(BaseSchema):
    """平台配没配知识库的默认模型（配置项 KNOWLEDGE_*_DEFAULT_ROUTE），知识库上不选模型时用它。

    没配时：要 OCR 的页跳过（全要 OCR 时整份失败）；不重排；开图片理解要在库上选视觉模型。
    """

    ocr: bool
    rerank: bool
    figure: bool


class ReindexIn(BaseSchema):
    """reparse=false 从分块阶段开始（改了分块策略时用），true 从解析阶段开始。"""

    reparse: bool = False


class ReindexQueuedOut(BaseSchema):
    queued: int
