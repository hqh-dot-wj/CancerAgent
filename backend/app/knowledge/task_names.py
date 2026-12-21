"""知识库 Celery 任务名。

接口和各阶段按名投递，不 import 任务函数；名字以 app.knowledge.tasks. 开头，
worker/celery_app.py 的 task_routes 按前缀分队列（parse_/chunk_/retokenize_ 进 ingest-parse，
embed_ 进 ingest-embed，ocr_ 进 ingest-ocr，其余进默认队列）。
"""

from __future__ import annotations

_PREFIX = "app.knowledge.tasks."

# 入库（K2）
PARSE_DOCUMENT = _PREFIX + "parse_document"
CHUNK_DOCUMENT = _PREFIX + "chunk_document"
EMBED_DOCUMENT = _PREFIX + "embed_document"
PURGE_DOCUMENT = _PREFIX + "purge_document"
PURGE_KNOWLEDGE_BASE = _PREFIX + "purge_knowledge_base"
RETOKENIZE_KNOWLEDGE_BASE = _PREFIX + "retokenize_knowledge_base"
RECONCILE_INGEST = _PREFIX + "reconcile_ingest"

# OCR（K5）
OCR_SUBMIT_DOCUMENT = _PREFIX + "ocr_submit_document"
OCR_POLL_DOCUMENT = _PREFIX + "ocr_poll_document"

# 图片理解（knowledge-figures-v1.md 第 5.4 节）：worker/celery_app.py 把 describe_ 分到 ingest-ocr
DESCRIBE_FIGURES = _PREFIX + "describe_figures"

# 换模型（K4）
EMBED_BACKFILL_BATCH = _PREFIX + "embed_backfill_batch"
VERIFY_SPACE_MIGRATION = _PREFIX + "verify_space_migration"
PURGE_SPACE_VECTORS = _PREFIX + "purge_space_vectors"
RECONCILE_SPACE_MIGRATIONS = _PREFIX + "reconcile_space_migrations"

# 评测作业（第二轮 T3）：进默认队列
RUN_EVAL_JOB = _PREFIX + "run_eval_job"
RECONCILE_EVAL_RUNS = _PREFIX + "reconcile_eval_runs"
