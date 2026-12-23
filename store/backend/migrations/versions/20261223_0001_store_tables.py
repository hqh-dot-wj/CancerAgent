"""仓库服务的全部表：账号、发布者、命名空间、包、审核、任务、签名元数据和审计。

Revision ID: 20261223_0001
Revises:
Create Date: 2026-12-23 19:30:00

- 设计见 docs/design/store-v1.md 4.4。表、约束名和各模块 tables.py 经命名约定生成的一致；
- 审计表用触发器拒绝 UPDATE、DELETE、TRUNCATE，和平台的 audit_log 一样只能追加。
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261223_0001"
down_revision = None
branch_labels = None
depends_on = None

JSONB = postgresql.JSONB()
TIMESTAMPTZ = sa.DateTime(timezone=True)
NOW = sa.text("now()")

AUDIT_TABLE = "store_audit_event"
AUDIT_REJECT_FUNCTION = "store_audit_event_reject_change"
AUDIT_ROW_TRIGGER = "store_audit_event_append_only_row"
AUDIT_TRUNCATE_TRIGGER = "store_audit_event_append_only_truncate"


def _make_audit_append_only() -> None:
    op.execute(
        f"""
        CREATE FUNCTION {AUDIT_REJECT_FUNCTION}() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '{AUDIT_TABLE} 只允许追加，拒绝 %', TG_OP;
        END;
        $$
        """
    )
    op.execute(
        f"CREATE TRIGGER {AUDIT_ROW_TRIGGER} BEFORE UPDATE OR DELETE ON {AUDIT_TABLE} "
        f"FOR EACH ROW EXECUTE FUNCTION {AUDIT_REJECT_FUNCTION}()"
    )
    op.execute(
        f"CREATE TRIGGER {AUDIT_TRUNCATE_TRIGGER} BEFORE TRUNCATE ON {AUDIT_TABLE} "
        f"FOR EACH STATEMENT EXECUTE FUNCTION {AUDIT_REJECT_FUNCTION}()"
    )


def upgrade() -> None:
    op.create_table(
        "job",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("dedup_key", sa.String(length=200), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("retry_from", sa.Integer(), nullable=False),
        sa.Column("run_at", TIMESTAMPTZ, nullable=False),
        sa.Column("lease_until", TIMESTAMPTZ, nullable=True),
        sa.Column("last_error", sa.String(length=500), nullable=True),
        sa.Column("created_at", TIMESTAMPTZ, server_default=NOW, nullable=False),
        sa.Column("updated_at", TIMESTAMPTZ, server_default=NOW, nullable=False),
        sa.CheckConstraint(
            "(status = 'running') = (lease_until IS NOT NULL)", name=op.f("ck_job_lease")
        ),
        sa.CheckConstraint(
            "kind IN ('check_version', 'publish_changes', 'resign', 'verify_namespace')",
            name=op.f("ck_job_kind"),
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'done', 'failed')", name=op.f("ck_job_status")
        ),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_job_attempts")),
        sa.CheckConstraint("retry_from BETWEEN 0 AND attempts", name=op.f("ck_job_retry_from")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_job")),
    )
    op.create_index(
        "ix_job_due",
        "job",
        ["priority", "run_at"],
        unique=False,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )
    op.create_index(
        "uq_job_queued_dedup",
        "job",
        ["kind", "dedup_key"],
        unique=True,
        postgresql_where=sa.text("status = 'queued'"),
    )
    op.create_table(
        "publisher",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("display_name", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("first_approved_at", TIMESTAMPTZ, nullable=True),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", TIMESTAMPTZ, server_default=NOW, nullable=False),
        sa.Column("updated_at", TIMESTAMPTZ, server_default=NOW, nullable=False),
        sa.CheckConstraint("name ~ '^[a-z0-9]+(-[a-z0-9]+)*$'", name=op.f("ck_publisher_name")),
        sa.CheckConstraint("status IN ('active', 'disabled')", name=op.f("ck_publisher_status")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_publisher")),
        sa.UniqueConstraint("name", name=op.f("uq_publisher_name")),
    )
    op.create_table(
        "store_account",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("display_name", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("staff_role", sa.String(length=16), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("disabled_by_staff", sa.Boolean(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=True),
        sa.Column("totp_secret_enc", sa.Text(), nullable=True),
        sa.Column("totp_pending_enc", sa.Text(), nullable=True),
        sa.Column("totp_last_step", sa.BigInteger(), nullable=True),
        sa.Column("failed_logins", sa.Integer(), nullable=False),
        sa.Column("locked_until", TIMESTAMPTZ, nullable=True),
        sa.Column("created_at", TIMESTAMPTZ, server_default=NOW, nullable=False),
        sa.Column("updated_at", TIMESTAMPTZ, server_default=NOW, nullable=False),
        sa.CheckConstraint(
            "(kind = 'staff') = (staff_role IS NOT NULL)",
            name=op.f("ck_store_account_staff_role_kind"),
        ),
        sa.CheckConstraint("kind IN ('staff', 'publisher')", name=op.f("ck_store_account_kind")),
        sa.CheckConstraint(
            "staff_role IS NULL OR staff_role IN ('admin', 'reviewer')",
            name=op.f("ck_store_account_staff_role"),
        ),
        sa.CheckConstraint(
            "status IN ('active', 'disabled')", name=op.f("ck_store_account_status")
        ),
        sa.CheckConstraint(
            "NOT disabled_by_staff OR status = 'disabled'",
            name=op.f("ck_store_account_disabled_by_staff"),
        ),
        sa.CheckConstraint("email = lower(email)", name=op.f("ck_store_account_email_lower")),
        sa.CheckConstraint("failed_logins >= 0", name=op.f("ck_store_account_failed_logins")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_store_account")),
        sa.UniqueConstraint("email", name=op.f("uq_store_account_email")),
    )
    op.create_table(
        "store_audit_event",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("at", TIMESTAMPTZ, nullable=False),
        sa.Column("actor_id", sa.String(length=64), nullable=True),
        sa.Column("actor_email", sa.String(length=254), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=False),
        sa.Column("target_id", sa.String(length=230), nullable=True),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("summary", JSONB, nullable=False),
        sa.Column("ip", sa.String(length=64), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.CheckConstraint(
            "outcome IN ('success', 'denied', 'failed')", name=op.f("ck_store_audit_event_outcome")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_store_audit_event")),
    )
    op.create_index("ix_store_audit_event_at", "store_audit_event", ["at"], unique=False)
    op.create_index(
        "ix_store_audit_event_target",
        "store_audit_event",
        ["target_type", "target_id"],
        unique=False,
    )
    op.create_table(
        "tuf_metadata",
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("expires_at", TIMESTAMPTZ, nullable=False),
        sa.Column("body", sa.LargeBinary(), nullable=False),
        sa.Column("signed_at", TIMESTAMPTZ, nullable=False),
        sa.Column("published_at", TIMESTAMPTZ, nullable=True),
        sa.CheckConstraint(
            "role IN ('root', 'targets', 'snapshot', 'timestamp')",
            name=op.f("ck_tuf_metadata_role"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_tuf_metadata_version")),
        sa.PrimaryKeyConstraint("role", "version", name=op.f("pk_tuf_metadata")),
    )
    op.create_table(
        "account_link",
        sa.Column("token_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("account_id", sa.String(length=64), nullable=False),
        sa.Column("purpose", sa.String(length=16), nullable=False),
        sa.Column("resets_totp", sa.Boolean(), nullable=False),
        sa.Column("totp_pending_enc", sa.Text(), nullable=True),
        sa.Column("created_at", TIMESTAMPTZ, nullable=False),
        sa.Column("expires_at", TIMESTAMPTZ, nullable=False),
        sa.Column("used_at", TIMESTAMPTZ, nullable=True),
        sa.CheckConstraint("purpose IN ('setup', 'reset')", name=op.f("ck_account_link_purpose")),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["store_account.id"],
            name=op.f("fk_account_link_account_id_store_account"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("token_hash", name=op.f("pk_account_link")),
    )
    op.create_index("ix_account_link_account_id", "account_link", ["account_id"], unique=False)
    op.create_table(
        "namespace",
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("publisher_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("token", sa.String(length=64), nullable=False),
        sa.Column("claimed_by", sa.String(length=64), nullable=False),
        sa.Column("claimed_at", TIMESTAMPTZ, nullable=False),
        sa.Column("expires_at", TIMESTAMPTZ, nullable=False),
        sa.Column("verified_at", TIMESTAMPTZ, nullable=True),
        sa.Column("last_checked_at", TIMESTAMPTZ, nullable=True),
        sa.Column("last_error", sa.String(length=200), nullable=True),
        sa.CheckConstraint(
            "status <> 'verified' OR verified_at IS NOT NULL", name=op.f("ck_namespace_verified_at")
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'verified', 'revoked')", name=op.f("ck_namespace_status")
        ),
        sa.ForeignKeyConstraint(
            ["publisher_id"],
            ["publisher.id"],
            name=op.f("fk_namespace_publisher_id_publisher"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("name", name=op.f("pk_namespace")),
    )
    op.create_index("ix_namespace_publisher_id", "namespace", ["publisher_id"], unique=False)
    op.create_table(
        "package",
        sa.Column("id", sa.String(length=165), nullable=False),
        sa.Column("publisher_id", sa.String(length=64), nullable=False),
        sa.Column("type", sa.String(length=16), nullable=False),
        sa.Column("display_name", sa.String(length=64), nullable=False),
        sa.Column("summary", sa.String(length=200), nullable=False),
        sa.Column("created_at", TIMESTAMPTZ, server_default=NOW, nullable=False),
        sa.Column("updated_at", TIMESTAMPTZ, server_default=NOW, nullable=False),
        sa.CheckConstraint("type IN ('function', 'skill')", name=op.f("ck_package_type")),
        sa.ForeignKeyConstraint(
            ["publisher_id"],
            ["publisher.id"],
            name=op.f("fk_package_publisher_id_publisher"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_package")),
    )
    op.create_index("ix_package_publisher_id", "package", ["publisher_id"], unique=False)
    op.create_table(
        "publisher_invitation",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("publisher_id", sa.String(length=64), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("token_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("created_by", sa.String(length=64), nullable=False),
        sa.Column("created_at", TIMESTAMPTZ, nullable=False),
        sa.Column("expires_at", TIMESTAMPTZ, nullable=False),
        sa.Column("accepted_at", TIMESTAMPTZ, nullable=True),
        sa.Column("accepted_by", sa.String(length=64), nullable=True),
        sa.CheckConstraint(
            "role IN ('owner', 'member')", name=op.f("ck_publisher_invitation_role")
        ),
        sa.CheckConstraint(
            "email = lower(email)", name=op.f("ck_publisher_invitation_email_lower")
        ),
        sa.ForeignKeyConstraint(
            ["publisher_id"],
            ["publisher.id"],
            name=op.f("fk_publisher_invitation_publisher_id_publisher"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_publisher_invitation")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_publisher_invitation_token_hash")),
    )
    op.create_index(
        "ix_publisher_invitation_publisher_id",
        "publisher_invitation",
        ["publisher_id"],
        unique=False,
    )
    op.create_table(
        "publisher_member",
        sa.Column("account_id", sa.String(length=64), nullable=False),
        sa.Column("publisher_id", sa.String(length=64), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("created_at", TIMESTAMPTZ, nullable=False),
        sa.CheckConstraint("role IN ('owner', 'member')", name=op.f("ck_publisher_member_role")),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["store_account.id"],
            name=op.f("fk_publisher_member_account_id_store_account"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["publisher_id"],
            ["publisher.id"],
            name=op.f("fk_publisher_member_publisher_id_publisher"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("account_id", name=op.f("pk_publisher_member")),
    )
    op.create_index(
        "ix_publisher_member_publisher_id", "publisher_member", ["publisher_id"], unique=False
    )
    op.create_table(
        "store_session",
        sa.Column("id_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("account_id", sa.String(length=64), nullable=False),
        sa.Column("created_at", TIMESTAMPTZ, nullable=False),
        sa.Column("last_seen_at", TIMESTAMPTZ, nullable=False),
        sa.Column("expires_at", TIMESTAMPTZ, nullable=False),
        sa.ForeignKeyConstraint(
            ["account_id"],
            ["store_account.id"],
            name=op.f("fk_store_session_account_id_store_account"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id_hash", name=op.f("pk_store_session")),
    )
    op.create_index("ix_store_session_account_id", "store_session", ["account_id"], unique=False)
    op.create_table(
        "package_version",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("package_id", sa.String(length=165), nullable=False),
        sa.Column("version", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("pending_status", sa.String(length=16), nullable=True),
        sa.Column("sha256", sa.CHAR(length=64), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("object_key", sa.String(length=512), nullable=False),
        sa.Column("manifest", JSONB, nullable=True),
        sa.Column("risk", sa.String(length=8), nullable=True),
        sa.Column("permissions", JSONB, nullable=True),
        sa.Column("permissions_sha256", sa.CHAR(length=64), nullable=True),
        sa.Column("review_reasons", JSONB, nullable=False),
        sa.Column("claimed_by", sa.String(length=64), nullable=True),
        sa.Column("claimed_until", TIMESTAMPTZ, nullable=True),
        sa.Column("uploaded_by", sa.String(length=64), nullable=False),
        sa.Column("published_at", TIMESTAMPTZ, nullable=True),
        sa.Column("withdrawn_at", TIMESTAMPTZ, nullable=True),
        sa.Column("withdrawn_by", sa.String(length=64), nullable=True),
        sa.Column("revoked_at", TIMESTAMPTZ, nullable=True),
        sa.Column("revoked_by", sa.String(length=64), nullable=True),
        sa.Column("revoked_reason", sa.String(length=16), nullable=True),
        sa.Column("revoked_note", sa.String(length=500), nullable=True),
        sa.Column("created_at", TIMESTAMPTZ, server_default=NOW, nullable=False),
        sa.Column("updated_at", TIMESTAMPTZ, server_default=NOW, nullable=False),
        sa.CheckConstraint(
            "(status <> 'revoked' AND pending_status IS DISTINCT FROM 'revoked') OR (revoked_reason IS NOT NULL AND revoked_by IS NOT NULL)",
            name=op.f("ck_package_version_revoked"),
        ),
        sa.CheckConstraint(
            "jsonb_typeof(review_reasons) = 'array'", name=op.f("ck_package_version_review_reasons")
        ),
        sa.CheckConstraint(
            "pending_status IS NULL OR (status = 'signing' AND pending_status = 'revoked') OR (status = 'published' AND pending_status IN ('withdrawn', 'revoked')) OR (status = 'withdrawn' AND pending_status IN ('published', 'revoked'))",
            name=op.f("ck_package_version_pending_status"),
        ),
        sa.CheckConstraint(
            "revoked_reason IS NULL OR revoked_reason IN ('malicious', 'vulnerability', 'policy', 'legal', 'other')",
            name=op.f("ck_package_version_revoked_reason"),
        ),
        sa.CheckConstraint(
            "risk IS NULL OR risk IN ('L0', 'L1', 'L2', 'L3')", name=op.f("ck_package_version_risk")
        ),
        sa.CheckConstraint(
            "status IN ('checking', 'rejected') OR (manifest IS NOT NULL AND risk IS NOT NULL AND permissions IS NOT NULL AND permissions_sha256 IS NOT NULL)",
            name=op.f("ck_package_version_inspected"),
        ),
        sa.CheckConstraint(
            "status IN ('checking', 'rejected', 'in_review', 'signing', 'published', 'withdrawn', 'revoked')",
            name=op.f("ck_package_version_status"),
        ),
        sa.CheckConstraint(
            "status NOT IN ('published', 'withdrawn') OR published_at IS NOT NULL",
            name=op.f("ck_package_version_published"),
        ),
        sa.CheckConstraint(
            "(claimed_by IS NULL) = (claimed_until IS NULL)", name=op.f("ck_package_version_claim")
        ),
        sa.CheckConstraint("size > 0", name=op.f("ck_package_version_size")),
        sa.ForeignKeyConstraint(
            ["package_id"],
            ["package.id"],
            name=op.f("fk_package_version_package_id_package"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_package_version")),
    )
    op.create_index(
        "ix_package_version_package_id", "package_version", ["package_id", "id"], unique=False
    )
    op.create_index(
        "ix_package_version_status", "package_version", ["status", "created_at"], unique=False
    )
    op.create_index(
        "uq_package_version_live",
        "package_version",
        ["package_id", "version"],
        unique=True,
        postgresql_where=sa.text("status <> 'rejected'"),
    )
    op.create_table(
        "check_report",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("version_id", sa.String(length=64), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("checker", sa.String(length=32), nullable=False),
        sa.Column("checker_version", sa.String(length=64), nullable=False),
        sa.Column("result", sa.String(length=16), nullable=False),
        sa.Column("findings", JSONB, nullable=False),
        sa.Column("started_at", TIMESTAMPTZ, nullable=False),
        sa.Column("finished_at", TIMESTAMPTZ, nullable=False),
        sa.CheckConstraint(
            "jsonb_typeof(findings) = 'array'", name=op.f("ck_check_report_findings")
        ),
        sa.CheckConstraint(
            "result IN ('passed', 'warning', 'failed', 'error')",
            name=op.f("ck_check_report_result"),
        ),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["package_version.id"],
            name=op.f("fk_check_report_version_id_package_version"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_check_report")),
        sa.UniqueConstraint("version_id", "checker", name="uq_check_report_version_checker"),
    )
    op.create_table(
        "review",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("version_id", sa.String(length=64), nullable=False),
        sa.Column("reviewer_id", sa.String(length=64), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("comment", sa.String(length=2000), nullable=True),
        sa.Column("checklist", JSONB, nullable=False),
        sa.Column("created_at", TIMESTAMPTZ, nullable=False),
        sa.CheckConstraint(
            "decision <> 'reject' OR comment IS NOT NULL", name=op.f("ck_review_reject_comment")
        ),
        sa.CheckConstraint("decision IN ('approve', 'reject')", name=op.f("ck_review_decision")),
        sa.CheckConstraint("jsonb_typeof(checklist) = 'array'", name=op.f("ck_review_checklist")),
        sa.ForeignKeyConstraint(
            ["version_id"],
            ["package_version.id"],
            name=op.f("fk_review_version_id_package_version"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_review")),
    )
    op.create_index("ix_review_version_id", "review", ["version_id"], unique=False)
    _make_audit_append_only()


def downgrade() -> None:
    op.drop_index("ix_review_version_id", table_name="review")
    op.drop_table("review")
    op.drop_table("check_report")
    op.drop_index(
        "uq_package_version_live",
        table_name="package_version",
        postgresql_where=sa.text("status <> 'rejected'"),
    )
    op.drop_index("ix_package_version_status", table_name="package_version")
    op.drop_index("ix_package_version_package_id", table_name="package_version")
    op.drop_table("package_version")
    op.drop_index("ix_store_session_account_id", table_name="store_session")
    op.drop_table("store_session")
    op.drop_index("ix_publisher_member_publisher_id", table_name="publisher_member")
    op.drop_table("publisher_member")
    op.drop_index("ix_publisher_invitation_publisher_id", table_name="publisher_invitation")
    op.drop_table("publisher_invitation")
    op.drop_index("ix_package_publisher_id", table_name="package")
    op.drop_table("package")
    op.drop_index("ix_namespace_publisher_id", table_name="namespace")
    op.drop_table("namespace")
    op.drop_index("ix_account_link_account_id", table_name="account_link")
    op.drop_table("account_link")
    op.drop_table("tuf_metadata")
    op.drop_index("ix_store_audit_event_target", table_name="store_audit_event")
    op.drop_index("ix_store_audit_event_at", table_name="store_audit_event")
    op.drop_table("store_audit_event")
    op.drop_table("store_account")
    op.drop_table("publisher")
    op.drop_index(
        "uq_job_queued_dedup", table_name="job", postgresql_where=sa.text("status = 'queued'")
    )
    op.drop_index(
        "ix_job_due", table_name="job", postgresql_where=sa.text("status IN ('queued', 'running')")
    )
    op.drop_table("job")
    op.execute(f"DROP FUNCTION IF EXISTS {AUDIT_REJECT_FUNCTION}()")
