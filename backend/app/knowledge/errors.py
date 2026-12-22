"""知识库的错误码（docs/design/knowledge-v1.md 第 13 节）。接口错误一律 problem+json。"""

from __future__ import annotations

from enum import StrEnum

from app.core.errors import AppError
from app.iam.errors import bad_request, conflict, forbidden, not_found


class DocumentErrorCode(StrEnum):
    """写在文档行上的失败原因，只给接口和日志看，不抛给调用方。"""

    CHECKSUM_MISMATCH = "CHECKSUM_MISMATCH"
    UNSUPPORTED_FILE_TYPE = "UNSUPPORTED_FILE_TYPE"
    TOO_MANY_PAGES = "TOO_MANY_PAGES"
    TEXT_TOO_LONG = "TEXT_TOO_LONG"
    ARCHIVE_BOMB = "ARCHIVE_BOMB"
    ENCRYPTED_FILE = "ENCRYPTED_FILE"
    PARSE_FAILED = "PARSE_FAILED"
    EMPTY_DOCUMENT = "EMPTY_DOCUMENT"
    OCR_REQUIRED = "OCR_REQUIRED"
    OCR_UNAVAILABLE = "OCR_UNAVAILABLE"
    OCR_FAILED = "OCR_FAILED"
    OCR_TIMEOUT = "OCR_TIMEOUT"
    FIGURE_FAILED = "FIGURE_FAILED"  # 图片识别阶段多次中断都没跑完；单张图失败不让文档失败
    EMBED_FAILED = "EMBED_FAILED"
    STORAGE_ERROR = "STORAGE_ERROR"


def document_not_found() -> AppError:
    return not_found(code="DOCUMENT_NOT_FOUND", title="文档不存在")


def eval_case_not_found() -> AppError:
    return not_found(code="EVAL_CASE_NOT_FOUND", title="评测用例不存在")


def term_not_found() -> AppError:
    return not_found(code="TERM_NOT_FOUND", title="术语不存在")


def migration_not_found() -> AppError:
    return not_found(code="SPACE_MIGRATION_NOT_FOUND", title="换模型任务不存在")


def embedding_space_not_found(space_id: int) -> AppError:
    return bad_request("EMBEDDING_SPACE_NOT_FOUND", "向量空间不存在", f"找不到向量空间 {space_id}")


def figure_requires_external_parse() -> AppError:
    return bad_request(
        "FIGURE_REQUIRES_EXTERNAL_PARSE",
        "开启图片理解需要允许外发解析",
        "图片会发给外部视觉模型：先打开「允许外发解析」，或把图片理解关掉",
    )


def figure_model_required() -> AppError:
    detail = "知识库没填模型，也没有配置默认模型"
    return bad_request("FIGURE_MODEL_REQUIRED", "开启图片理解需要选择视觉模型", detail)


def figure_model_not_vision(target: str) -> AppError:
    return bad_request(
        "FIGURE_MODEL_NOT_VISION", "图片理解模型不能识别图片", f"{target} 不是可用的视觉模型"
    )


def unsupported_file_type(filename: str) -> AppError:
    return bad_request("UNSUPPORTED_FILE_TYPE", "不支持的文件类型", f"不支持的文件：{filename}")


def file_too_large(max_bytes: int) -> AppError:
    return bad_request("FILE_TOO_LARGE", "文件过大", f"文件不能超过 {max_bytes} 字节")


def document_duplicate(existing_id: str) -> AppError:
    return conflict("DOCUMENT_DUPLICATE", "知识库里已有相同的文件", f"已有文档 {existing_id}")


def upload_incomplete() -> AppError:
    return conflict("UPLOAD_INCOMPLETE", "文件还没有上传完成")


def document_state_conflict(detail: str | None = None) -> AppError:
    return conflict("DOCUMENT_STATE_CONFLICT", "文档当前的状态不允许这个操作", detail)


def knowledge_base_deleting() -> AppError:
    return conflict("KNOWLEDGE_BASE_DELETING", "知识库正在删除")


def migration_active() -> AppError:
    return conflict("SPACE_MIGRATION_ACTIVE", "这个知识库已有未结束的换模型任务")


def space_same_as_current() -> AppError:
    return conflict("SPACE_SAME_AS_CURRENT", "目标向量空间就是当前空间")


def migration_state(detail: str | None = None) -> AppError:
    return conflict("SPACE_MIGRATION_STATE", "换模型任务当前的状态不允许这个操作", detail)


def migration_incomplete() -> AppError:
    return conflict("SPACE_MIGRATION_INCOMPLETE", "新空间还有分块缺向量，已回到补齐阶段")


def eval_force_reason_required() -> AppError:
    return conflict("EVAL_FORCE_REASON_REQUIRED", "评测未达标，强制切换需要填写理由")


def eval_cases_empty() -> AppError:
    return conflict("EVAL_CASES_EMPTY", "没有可用的评测用例")


def term_invalid(detail: str) -> AppError:
    return bad_request("TERM_INVALID", "术语不合法", detail)


def query_empty() -> AppError:
    return bad_request("QUERY_EMPTY", "检索问题不能为空")


def rollback_incomplete() -> AppError:
    """回滚用和切换相同的完整性条件；旧空间缺向量时不改状态，等入库补齐后再试。"""
    return conflict("SPACE_MIGRATION_INCOMPLETE", "旧空间还有分块缺向量，暂时不能回滚")


def eval_cases_limit(limit: int) -> AppError:
    """一次评测作业要在软超时内跑完，用例数要有上限（第 11.4 节：最多 100 条）。"""
    return conflict("EVAL_CASES_LIMIT", "评测用例已达上限", f"每个知识库最多 {limit} 条评测用例")


def eval_paragraph_invalid(count: int) -> AppError:
    """期望段落要属于这个库且在服务：用例按建用例时段落的 content_sha 匹配。"""
    return bad_request(
        "EVAL_PARAGRAPH_INVALID", "期望段落不可用", f"有 {count} 个段落不属于这个知识库或已失效"
    )


def eval_run_active(existing_id: str) -> AppError:
    """一个库同时只有一个未结束的评测：detail 里带它的 id，界面可以直接跳过去看进度。"""
    return conflict("EVAL_RUN_ACTIVE", "这个知识库已有未结束的评测", f"已有评测作业 {existing_id}")


def eval_run_not_found() -> AppError:
    return not_found(code="EVAL_RUN_NOT_FOUND", title="评测作业不存在")


def paragraph_not_found() -> AppError:
    return not_found(code="PARAGRAPH_NOT_FOUND", title="段落不存在")


def question_not_found() -> AppError:
    return not_found(code="PARAGRAPH_QUESTION_NOT_FOUND", title="关联问题不存在")


def missed_query_not_found() -> AppError:
    return not_found(code="MISSED_QUERY_NOT_FOUND", title="待优化问题不存在")


def last_paragraph_protected() -> AppError:
    return conflict("LAST_PARAGRAPH_PROTECTED", "文档至少要保留一个段落，如需移除请直接删除文档")


def paragraph_content_empty() -> AppError:
    return bad_request("PARAGRAPH_CONTENT_EMPTY", "段落正文不能为空")


def question_invalid(detail: str) -> AppError:
    return bad_request("PARAGRAPH_QUESTION_INVALID", "关联问题不合法", detail)


def tag_invalid(detail: str) -> AppError:
    return bad_request("DOCUMENT_TAG_INVALID", "文档标签不合法", detail)


def faq_items_invalid(detail: str) -> AppError:
    return bad_request("FAQ_ITEMS_INVALID", "问答对数据不合法", detail)


def web_requires_external_parse() -> AppError:
    return bad_request(
        "WEB_REQUIRES_EXTERNAL_PARSE",
        "网页导入需要开启允许外发或外部抓取",
        "请先在知识库设置中打开「允许外发解析」再抓取外部网页",
    )


def web_source_required() -> AppError:
    return conflict("DOCUMENT_NOT_WEB_SOURCE", "只有网页导入的文档支持刷新来源网页")


def web_fetch_failed(detail: str) -> AppError:
    return bad_request("WEB_FETCH_FAILED", "抓取网页失败", detail)


def model_target_required() -> AppError:
    return bad_request("MODEL_TARGET_REQUIRED", "请选择用于生成的对话模型或路由")


def synthesize_no_paragraphs() -> AppError:
    return conflict("SYNTHESIZE_NO_PARAGRAPHS", "知识库里还没有可用于生成评测题的已就绪段落")


def hit_test_model_override_forbidden() -> AppError:
    return forbidden(
        "HIT_TEST_MODEL_OVERRIDE_FORBIDDEN",
        "自选改写或重排模型需要编辑权限",
        "只有查看权限时只能用知识库设置里的模型",
    )


def write_set_changed() -> AppError:
    return conflict(
        "WRITE_SET_CHANGED",
        "知识库正在切换向量模型",
        "向量空间在写入前又变了，请稍后重试",
    )
