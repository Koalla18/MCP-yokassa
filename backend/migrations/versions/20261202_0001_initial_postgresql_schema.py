"""Initial PostgreSQL normalized schema with financial integrity constraints.

Revision ID: 0001_initial_pg
Revises:
Create Date: 2026-12-02 22:45:00+00:00
"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_pg"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "workspaces",
        sa.Column("profile", sa.String(length=64), primary_key=True),
        sa.Column("display_name", sa.String(length=200), nullable=False),
        sa.Column("business_type", sa.String(length=32), nullable=False, server_default="studio"),
        sa.Column("merchant_id", sa.String(length=100), nullable=False),
        sa.Column("source_mode", sa.String(length=32), nullable=False, server_default="FIXTURE"),
        sa.Column("custom_profile", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("history_start", sa.String(length=64), nullable=True),
        sa.Column("as_of", sa.String(length=64), nullable=False),
        sa.Column("business_complete", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("payments_complete", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("refunds_complete", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("unassigned_funds", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("writes_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("tools_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("extra_meta_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("policy_mode", sa.String(length=32), nullable=False, server_default="assisted"),
        sa.Column("policy_limit_minor", sa.BigInteger(), nullable=False, server_default=sa.text("5000000")),
        sa.Column("policy_currency", sa.String(length=8), nullable=False, server_default="RUB"),
        sa.Column("policy_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("scanned_at", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("policy_mode IN ('assisted','shadow','monitor')", name="ck_workspaces_policy_mode"),
        sa.CheckConstraint("policy_limit_minor >= 0", name="ck_workspaces_policy_limit_nonneg"),
        sa.CheckConstraint("policy_version >= 1", name="ck_workspaces_policy_version_pos"),
    )

    op.create_table(
        "obligations",
        sa.Column("profile", sa.String(length=64), sa.ForeignKey("workspaces.profile", ondelete="CASCADE"), nullable=False),
        sa.Column("obligation_id", sa.String(length=100), nullable=False),
        sa.Column("merchant_id", sa.String(length=100), nullable=False),
        sa.Column("entity_id", sa.String(length=100), nullable=False),
        sa.Column("stage", sa.String(length=100), nullable=False),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("due_at", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("business_status", sa.String(length=32), nullable=False, server_default="unknown"),
        sa.Column("price_review", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("comment", sa.Text(), nullable=False, server_default=""),
        sa.Column("earliest_payment_at", sa.String(length=64), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.PrimaryKeyConstraint("profile", "obligation_id"),
        sa.UniqueConstraint("profile", "entity_id", "stage", name="uq_obligations_profile_entity_stage"),
    )
    op.create_index("ix_obligations_profile_order", "obligations", ["profile", "sort_order"])

    op.create_table(
        "obligation_revisions",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("profile", sa.String(length=64), nullable=False),
        sa.Column("obligation_id", sa.String(length=100), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("effective_at", sa.String(length=64), nullable=False),
        sa.Column("source", sa.String(length=128), nullable=False),
        sa.Column("actor", sa.String(length=128), nullable=False),
        sa.Column("evidence_id", sa.String(length=100), nullable=False),
        sa.Column("attested_by", sa.String(length=128), nullable=True),
        sa.ForeignKeyConstraint(
            ["profile", "obligation_id"],
            ["obligations.profile", "obligations.obligation_id"],
            ondelete="CASCADE",
            name="fk_obligation_revisions_obligation",
        ),
        sa.UniqueConstraint("profile", "obligation_id", "revision", name="uq_obligation_revisions_ver"),
        sa.CheckConstraint("revision > 0", name="ck_obligation_revisions_rev_pos"),
        sa.CheckConstraint("amount_minor > 0", name="ck_obligation_revisions_amount_pos"),
    )
    op.create_index(
        "ix_obligation_revisions_lookup",
        "obligation_revisions",
        ["profile", "obligation_id", "revision"],
    )

    op.create_table(
        "payment_snapshots",
        sa.Column("profile", sa.String(length=64), sa.ForeignKey("workspaces.profile", ondelete="CASCADE"), nullable=False),
        sa.Column("payment_id", sa.String(length=100), nullable=False),
        sa.Column("merchant_id", sa.String(length=100), nullable=False),
        sa.Column("entity_id", sa.String(length=100), nullable=True),
        sa.Column("stage", sa.String(length=100), nullable=True),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("candidate_entity_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.PrimaryKeyConstraint("profile", "payment_id"),
        sa.CheckConstraint("amount_minor > 0", name="ck_payment_snapshots_amount_pos"),
    )
    op.create_index("ix_payment_snapshots_entity", "payment_snapshots", ["profile", "entity_id", "stage"])
    op.create_index("ix_payment_snapshots_order", "payment_snapshots", ["profile", "sort_order"])

    op.create_table(
        "refund_snapshots",
        sa.Column("profile", sa.String(length=64), sa.ForeignKey("workspaces.profile", ondelete="CASCADE"), nullable=False),
        sa.Column("refund_id", sa.String(length=100), nullable=False),
        sa.Column("merchant_id", sa.String(length=100), nullable=False),
        sa.Column("payment_id", sa.String(length=100), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.PrimaryKeyConstraint("profile", "refund_id"),
        sa.CheckConstraint("amount_minor > 0", name="ck_refund_snapshots_amount_pos"),
    )
    op.create_index("ix_refund_snapshots_payment", "refund_snapshots", ["profile", "payment_id"])

    op.create_table(
        "recovery_actions",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("profile", sa.String(length=64), sa.ForeignKey("workspaces.profile", ondelete="CASCADE"), nullable=False),
        sa.Column("case_id", sa.String(length=200), nullable=False),
        sa.Column("entity_id", sa.String(length=100), nullable=False),
        sa.Column("stage", sa.String(length=100), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("merchant_id", sa.String(length=100), nullable=False),
        sa.Column("policy_version", sa.Integer(), nullable=False),
        sa.Column("fingerprint", sa.String(length=128), nullable=False),
        sa.Column("principal", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.String(length=64), nullable=False),
        sa.Column("expires", sa.Double(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("provider_id", sa.String(length=128), nullable=True),
        sa.Column("verified_at", sa.String(length=64), nullable=True),
        sa.Column("claimed_at", sa.Double(), nullable=True),
        sa.Column("confirmation_url", sa.Text(), nullable=True),
        sa.Column("last_polled", sa.Double(), nullable=False, server_default=sa.text("0")),
        sa.Column("model_tag", sa.String(length=256), nullable=True),
        sa.CheckConstraint(
            "status IN ('approved','executing','uncertain','pending','succeeded','canceled','expired')",
            name="ck_recovery_actions_status",
        ),
        sa.CheckConstraint("amount_minor > 0", name="ck_recovery_actions_amount_pos"),
    )
    op.create_index(
        "uq_recovery_actions_active_claim",
        "recovery_actions",
        ["profile", "entity_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('approved','executing','uncertain','pending')"),
    )
    op.create_index(
        "ix_recovery_actions_poll",
        "recovery_actions",
        ["profile", "status", "last_polled", "created_at"],
    )
    op.create_index(
        "ix_recovery_actions_profile_created",
        "recovery_actions",
        ["profile", "created_at"],
    )

    op.create_table(
        "fixture_payments",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("profile", sa.String(length=64), nullable=False),
        sa.Column("correlation", sa.String(length=64), nullable=False, unique=True),
        sa.Column("merchant_id", sa.String(length=100), nullable=False),
        sa.Column("entity_id", sa.String(length=100), nullable=False),
        sa.Column("stage", sa.String(length=100), nullable=False),
        sa.Column("amount_minor", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.CheckConstraint("amount_minor > 0", name="ck_fixture_payments_amount_pos"),
    )
    op.create_index("ix_fixture_payments_profile_corr", "fixture_payments", ["profile", "correlation"])

    op.create_table(
        "audit_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("profile", sa.String(length=64), sa.ForeignKey("workspaces.profile", ondelete="CASCADE"), nullable=False),
        sa.Column("at", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("subject", sa.String(length=200), nullable=True),
    )
    op.create_index("ix_audit_events_scope", "audit_events", ["profile", "id"])
    op.create_index("ix_audit_events_blocked", "audit_events", ["profile", "kind", "subject"])

    op.create_table(
        "investigations",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("profile", sa.String(length=64), sa.ForeignKey("workspaces.profile", ondelete="CASCADE"), nullable=False),
        sa.Column("case_id", sa.String(length=200), nullable=False),
        sa.Column("at", sa.String(length=64), nullable=False),
        sa.Column("fingerprint", sa.String(length=128), nullable=True),
        sa.Column("mode", sa.String(length=32), nullable=False, server_default="RULES"),
        sa.Column("billing_currency", sa.String(length=8), nullable=True),
        sa.Column("model_calls", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("estimated_microusd", sa.BigInteger(), nullable=True),
        sa.Column("estimated_microrub", sa.BigInteger(), nullable=True),
        sa.Column("result_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    )
    op.create_index("ix_investigations_cache", "investigations", ["profile", "case_id", "fingerprint", "id"])
    op.create_index("ix_investigations_metering", "investigations", ["profile", "model_calls", "billing_currency"])

    op.create_table(
        "operator_sessions",
        sa.Column("digest", sa.String(length=128), primary_key=True),
        sa.Column("csrf", sa.String(length=128), nullable=False),
        sa.Column("expires", sa.Double(), nullable=False),
    )
    op.create_index("ix_operator_sessions_expires", "operator_sessions", ["expires"])

    op.create_table(
        "llm_budget_allocations",
        sa.Column("allocation", sa.String(length=128), primary_key=True),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("used_micro", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("currency IN ('USD','RUB')", name="ck_llm_budget_currency"),
        sa.CheckConstraint("used_micro >= 0", name="ck_llm_budget_used_nonneg"),
    )


def downgrade() -> None:
    op.drop_table("llm_budget_allocations")
    op.drop_table("operator_sessions")
    op.drop_table("investigations")
    op.drop_table("audit_events")
    op.drop_table("fixture_payments")
    op.drop_table("recovery_actions")
    op.drop_table("refund_snapshots")
    op.drop_table("payment_snapshots")
    op.drop_table("obligation_revisions")
    op.drop_table("obligations")
    op.drop_table("workspaces")
