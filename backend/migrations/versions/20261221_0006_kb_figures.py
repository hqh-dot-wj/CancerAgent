"""知识库的图片理解设置三列与文档的 figure 阶段。

Revision ID: 20261221_0006
Revises: 20261221_0005
Create Date: 2026-12-21 20:00:00

- 设计见 docs/design/knowledge-figures-v1.md 第 7 节：
  figure_mode、figure_model_or_route、figure_max_per_document；
- 已有的知识库补成 off、50：加列时临时带服务端默认值回填，随后去掉，
  和 ORM（只有 Python 侧默认值）一致；
- figure_mode 不为 off 时必须允许外发解析（ck_knowledge_base_figure_external）；
- kb_document.stage 多一个取值 figure（在 ocr 与 chunk 之间），F3 起由流水线使用；
- 约束名与 app/knowledge/tables.py 经命名约定生成的名字一致，全部显式写出（op.f 不再加前缀）。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "20261221_0006"
down_revision = "20261221_0005"
branch_labels = None
depends_on = None

TABLE = "knowledge_base"
DOCUMENT_TABLE = "kb_document"
STAGE_CHECK = "ck_kb_document_stage"
STAGES = "'parse', 'ocr', 'chunk', 'embed'"
STAGES_WITH_FIGURE = "'parse', 'ocr', 'figure', 'chunk', 'embed'"
CHECKS = {
    "ck_knowledge_base_figure_mode": "figure_mode IN ('off', 'describe')",
    "ck_knowledge_base_figure_max": "figure_max_per_document BETWEEN 1 AND 500",
    "ck_knowledge_base_figure_external": "figure_mode = 'off' OR allow_external_parse",
}


def upgrade() -> None:
    op.add_column(
        TABLE, sa.Column("figure_mode", sa.String(16), nullable=False, server_default="off")
    )
    op.add_column(TABLE, sa.Column("figure_model_or_route", sa.String(128), nullable=True))
    op.add_column(
        TABLE,
        sa.Column("figure_max_per_document", sa.Integer(), nullable=False, server_default="50"),
    )
    op.alter_column(TABLE, "figure_mode", server_default=None)
    op.alter_column(TABLE, "figure_max_per_document", server_default=None)
    for name, condition in CHECKS.items():
        op.create_check_constraint(op.f(name), TABLE, condition)
    _replace_stage_check(STAGES_WITH_FIGURE)


def downgrade() -> None:
    # 还停在 figure 阶段的文档改记成 chunk：旧版本不认识 figure，在文档页点「重试」从分块接着做
    op.execute(sa.text("UPDATE kb_document SET stage = 'chunk' WHERE stage = 'figure'"))
    _replace_stage_check(STAGES)
    for name in CHECKS:
        op.drop_constraint(op.f(name), TABLE, type_="check")
    op.drop_column(TABLE, "figure_max_per_document")
    op.drop_column(TABLE, "figure_model_or_route")
    op.drop_column(TABLE, "figure_mode")


def _replace_stage_check(stages: str) -> None:
    op.drop_constraint(op.f(STAGE_CHECK), DOCUMENT_TABLE, type_="check")
    condition = f"stage IS NULL OR stage IN ({stages})"
    op.create_check_constraint(op.f(STAGE_CHECK), DOCUMENT_TABLE, condition)
