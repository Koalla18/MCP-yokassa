"""SQLAlchemy 2.x PostgreSQL ORM schema with normalized financial entities and selective JSONB."""

from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Double,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class WorkspaceModel(Base):
    __tablename__ = "workspaces"
    __table_args__ = (
        CheckConstraint("policy_mode IN ('assisted','shadow','monitor')", name="ck_workspaces_policy_mode"),
        CheckConstraint("policy_limit_minor >= 0", name="ck_workspaces_policy_limit_nonneg"),
        CheckConstraint("policy_version >= 1", name="ck_workspaces_policy_version_pos"),
    )

    profile: Mapped[str] = mapped_column(String(64), primary_key=True)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    business_type: Mapped[str] = mapped_column(String(32), nullable=False, default="studio")
    merchant_id: Mapped[str] = mapped_column(String(100), nullable=False)
    source_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="FIXTURE")
    custom_profile: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    history_start: Mapped[str | None] = mapped_column(String(64), nullable=True)
    as_of: Mapped[str] = mapped_column(String(64), nullable=False)
    business_complete: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    payments_complete: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    refunds_complete: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    unassigned_funds: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    writes_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    tools_json: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    extra_meta_json: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    policy_mode: Mapped[str] = mapped_column(String(32), nullable=False, default="assisted")
    policy_limit_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=5_000_000)
    policy_currency: Mapped[str] = mapped_column(String(8), nullable=False, default="RUB")
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    scanned_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class ObligationModel(Base):
    __tablename__ = "obligations"
    __table_args__ = (
        UniqueConstraint("profile", "entity_id", "stage", name="uq_obligations_profile_entity_stage"),
        Index("ix_obligations_profile_order", "profile", "sort_order"),
    )

    profile: Mapped[str] = mapped_column(
        String(64), ForeignKey("workspaces.profile", ondelete="CASCADE"), primary_key=True
    )
    obligation_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    merchant_id: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(100), nullable=False)
    stage: Mapped[str] = mapped_column(String(100), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    due_at: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    business_status: Mapped[str] = mapped_column(String(32), nullable=False, default="unknown")
    price_review: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    comment: Mapped[str] = mapped_column(Text, nullable=False, default="")
    earliest_payment_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class ObligationRevisionModel(Base):
    __tablename__ = "obligation_revisions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["profile", "obligation_id"],
            ["obligations.profile", "obligations.obligation_id"],
            ondelete="CASCADE",
            name="fk_obligation_revisions_obligation",
        ),
        UniqueConstraint("profile", "obligation_id", "revision", name="uq_obligation_revisions_ver"),
        CheckConstraint("revision > 0", name="ck_obligation_revisions_rev_pos"),
        CheckConstraint("amount_minor > 0", name="ck_obligation_revisions_amount_pos"),
        Index("ix_obligation_revisions_lookup", "profile", "obligation_id", "revision"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    profile: Mapped[str] = mapped_column(String(64), nullable=False)
    obligation_id: Mapped[str] = mapped_column(String(100), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    effective_at: Mapped[str] = mapped_column(String(64), nullable=False)
    source: Mapped[str] = mapped_column(String(128), nullable=False)
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    evidence_id: Mapped[str] = mapped_column(String(100), nullable=False)
    attested_by: Mapped[str | None] = mapped_column(String(128), nullable=True)


class PaymentSnapshotModel(Base):
    __tablename__ = "payment_snapshots"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="ck_payment_snapshots_amount_pos"),
        Index("ix_payment_snapshots_entity", "profile", "entity_id", "stage"),
        Index("ix_payment_snapshots_order", "profile", "sort_order"),
    )

    profile: Mapped[str] = mapped_column(
        String(64), ForeignKey("workspaces.profile", ondelete="CASCADE"), primary_key=True
    )
    payment_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    merchant_id: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    stage: Mapped[str | None] = mapped_column(String(100), nullable=True)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    candidate_entity_ids: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class RefundSnapshotModel(Base):
    __tablename__ = "refund_snapshots"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="ck_refund_snapshots_amount_pos"),
        Index("ix_refund_snapshots_payment", "profile", "payment_id"),
    )

    profile: Mapped[str] = mapped_column(
        String(64), ForeignKey("workspaces.profile", ondelete="CASCADE"), primary_key=True
    )
    refund_id: Mapped[str] = mapped_column(String(100), primary_key=True)
    merchant_id: Mapped[str] = mapped_column(String(100), nullable=False)
    payment_id: Mapped[str] = mapped_column(String(100), nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class RecoveryActionModel(Base):
    __tablename__ = "recovery_actions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('approved','executing','uncertain','pending','succeeded','canceled','expired')",
            name="ck_recovery_actions_status",
        ),
        CheckConstraint("amount_minor > 0", name="ck_recovery_actions_amount_pos"),
        Index(
            "uq_recovery_actions_active_claim",
            "profile",
            "entity_id",
            unique=True,
            postgresql_where=text("status IN ('approved','executing','uncertain','pending')"),
        ),
        Index("ix_recovery_actions_poll", "profile", "status", "last_polled", "created_at"),
        Index("ix_recovery_actions_profile_created", "profile", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    profile: Mapped[str] = mapped_column(
        String(64), ForeignKey("workspaces.profile", ondelete="CASCADE"), nullable=False
    )
    case_id: Mapped[str] = mapped_column(String(200), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(100), nullable=False)
    stage: Mapped[str] = mapped_column(String(100), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    merchant_id: Mapped[str] = mapped_column(String(100), nullable=False)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    principal: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[str] = mapped_column(String(64), nullable=False)
    expires: Mapped[float] = mapped_column(Double, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    provider_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    verified_at: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claimed_at: Mapped[float | None] = mapped_column(Double, nullable=True)
    confirmation_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_polled: Mapped[float] = mapped_column(Double, nullable=False, default=0.0)
    model_tag: Mapped[str | None] = mapped_column(String(256), nullable=True)


class FixturePaymentModel(Base):
    __tablename__ = "fixture_payments"
    __table_args__ = (
        CheckConstraint("amount_minor > 0", name="ck_fixture_payments_amount_pos"),
        Index("ix_fixture_payments_profile_corr", "profile", "correlation"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    profile: Mapped[str] = mapped_column(String(64), nullable=False)
    correlation: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    merchant_id: Mapped[str] = mapped_column(String(100), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(100), nullable=False)
    stage: Mapped[str] = mapped_column(String(100), nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)


class AuditEventModel(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_scope", "profile", "id"),
        Index("ix_audit_events_blocked", "profile", "kind", "subject"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    profile: Mapped[str] = mapped_column(
        String(64), ForeignKey("workspaces.profile", ondelete="CASCADE"), nullable=False
    )
    at: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    subject: Mapped[str | None] = mapped_column(String(200), nullable=True)


class InvestigationModel(Base):
    __tablename__ = "investigations"
    __table_args__ = (
        Index("ix_investigations_cache", "profile", "case_id", "fingerprint", "id"),
        Index("ix_investigations_metering", "profile", "model_calls", "billing_currency"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    profile: Mapped[str] = mapped_column(
        String(64), ForeignKey("workspaces.profile", ondelete="CASCADE"), nullable=False
    )
    case_id: Mapped[str] = mapped_column(String(200), nullable=False)
    at: Mapped[str] = mapped_column(String(64), nullable=False)
    fingerprint: Mapped[str | None] = mapped_column(String(128), nullable=True)
    mode: Mapped[str] = mapped_column(String(32), nullable=False, default="RULES")
    billing_currency: Mapped[str | None] = mapped_column(String(8), nullable=True)
    model_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    estimated_microusd: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    estimated_microrub: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    result_json: Mapped[dict] = mapped_column(JSONB, nullable=False)


class OperatorSessionModel(Base):
    __tablename__ = "operator_sessions"
    __table_args__ = (Index("ix_operator_sessions_expires", "expires"),)

    digest: Mapped[str] = mapped_column(String(128), primary_key=True)
    csrf: Mapped[str] = mapped_column(String(128), nullable=False)
    expires: Mapped[float] = mapped_column(Double, nullable=False)


class LlmBudgetAllocationModel(Base):
    __tablename__ = "llm_budget_allocations"
    __table_args__ = (
        CheckConstraint("currency IN ('USD','RUB')", name="ck_llm_budget_currency"),
        CheckConstraint("used_micro >= 0", name="ck_llm_budget_used_nonneg"),
    )

    allocation: Mapped[str] = mapped_column(String(128), primary_key=True)
    currency: Mapped[str] = mapped_column(String(8), nullable=False)
    used_micro: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=lambda: datetime.now(UTC)
    )


class LegacyImportModel(Base):
    __tablename__ = "legacy_imports"

    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
