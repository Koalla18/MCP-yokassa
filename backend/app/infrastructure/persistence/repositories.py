"""PostgreSQL repository implementations and UnitOfWorkFactory mapping ORM models to typed domain objects."""

from collections import defaultdict
from contextlib import contextmanager
from datetime import UTC, datetime

from sqlalchemy import Engine, delete, func, select, text, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ...application.ports import Clock
from ...domain.errors import ConflictError, NotFoundError
from ...domain.models import BusinessPolicy, RecoveryAction, WorkspaceState
from ..clock import SystemClock
from .database import CORE_WORKSPACE_KEYS, create_pg_engine, sync_workspace_snapshot
from .orm import (
    AuditEventModel,
    InvestigationModel,
    ObligationModel,
    ObligationRevisionModel,
    OperatorSessionModel,
    PaymentSnapshotModel,
    RecoveryActionModel,
    RefundSnapshotModel,
    WorkspaceModel,
)


def _action_to_domain(row: RecoveryActionModel) -> RecoveryAction:
    return RecoveryAction(
        id=row.id,
        profile=row.profile,
        case_id=row.case_id,
        entity_id=row.entity_id,
        stage=row.stage,
        revision=row.revision,
        amount_minor=row.amount_minor,
        currency=row.currency,
        merchant_id=row.merchant_id,
        policy_version=row.policy_version,
        fingerprint=row.fingerprint,
        principal=row.principal,
        created_at=row.created_at,
        expires=row.expires,
        status=row.status,
        provider_id=row.provider_id,
        verified_at=row.verified_at,
        claimed_at=row.claimed_at,
        confirmation_url=row.confirmation_url,
        last_polled=row.last_polled,
        model_tag=row.model_tag,
    )


def _workspace_to_source(session: Session, ws: WorkspaceModel) -> dict:
    obligations = session.execute(
        select(ObligationModel)
        .where(ObligationModel.profile == ws.profile)
        .order_by(ObligationModel.sort_order, ObligationModel.obligation_id)
    ).scalars().all()
    revisions = session.execute(
        select(ObligationRevisionModel)
        .where(ObligationRevisionModel.profile == ws.profile)
        .order_by(ObligationRevisionModel.obligation_id, ObligationRevisionModel.revision)
    ).scalars().all()
    rev_map: dict[str, list[dict]] = defaultdict(list)
    for rev in revisions:
        item = {
            "revision": rev.revision,
            "amount_minor": rev.amount_minor,
            "effective_at": rev.effective_at,
            "source": rev.source,
            "actor": rev.actor,
            "evidence_id": rev.evidence_id,
        }
        if rev.attested_by is not None:
            item["attested_by"] = rev.attested_by
        rev_map[rev.obligation_id].append(item)

    obligation_dicts = []
    for ob in obligations:
        entry = {
            "id": ob.obligation_id,
            "profile": ob.profile,
            "merchant_id": ob.merchant_id,
            "entity_id": ob.entity_id,
            "stage": ob.stage,
            "title": ob.title,
            "currency": ob.currency,
            "due_at": ob.due_at,
            "status": ob.status,
            "business_status": ob.business_status,
            "price_review": ob.price_review,
            "comment": ob.comment,
            "revisions": rev_map.get(ob.obligation_id, []),
        }
        if ob.earliest_payment_at is not None:
            entry["earliest_payment_at"] = ob.earliest_payment_at
        obligation_dicts.append(entry)

    payments = session.execute(
        select(PaymentSnapshotModel)
        .where(PaymentSnapshotModel.profile == ws.profile)
        .order_by(PaymentSnapshotModel.sort_order, PaymentSnapshotModel.payment_id)
    ).scalars().all()
    payment_dicts = []
    for pay in payments:
        entry = {
            "id": pay.payment_id,
            "profile": pay.profile,
            "merchant_id": pay.merchant_id,
            "entity_id": pay.entity_id,
            "stage": pay.stage,
            "amount_minor": pay.amount_minor,
            "currency": pay.currency,
            "status": pay.status,
        }
        if pay.candidate_entity_ids:
            entry["candidate_entity_ids"] = list(pay.candidate_entity_ids)
        if pay.description:
            entry["description"] = pay.description
        payment_dicts.append(entry)

    refunds = session.execute(
        select(RefundSnapshotModel)
        .where(RefundSnapshotModel.profile == ws.profile)
        .order_by(RefundSnapshotModel.sort_order, RefundSnapshotModel.refund_id)
    ).scalars().all()
    refund_dicts = [
        {
            "id": ref.refund_id,
            "profile": ref.profile,
            "merchant_id": ref.merchant_id,
            "payment_id": ref.payment_id,
            "amount_minor": ref.amount_minor,
            "currency": ref.currency,
            "status": ref.status,
        }
        for ref in refunds
    ]

    source: dict = {
        **(ws.extra_meta_json or {}),
        "profile": ws.profile,
        "merchant_id": ws.merchant_id,
        "mode": ws.source_mode,
        "as_of": ws.as_of,
        "coverage": {
            "business_complete": ws.business_complete,
            "payments_complete": ws.payments_complete,
            "refunds_complete": ws.refunds_complete,
        },
        "obligations": obligation_dicts,
        "payments": payment_dicts,
        "refunds": refund_dicts,
    }
    if ws.custom_profile:
        source["custom_profile"] = True
        source["display_name"] = ws.display_name
        source["business_type"] = ws.business_type
    if ws.history_start is not None:
        source["history_start"] = ws.history_start
    if ws.source_mode == "LIVE MCP" or ws.tools_json:
        source["tools"] = list(ws.tools_json or [])
    if ws.unassigned_funds:
        source["unassigned_funds"] = True
    if ws.source_mode == "LIVE MCP" or ws.writes_enabled:
        source["writes_enabled"] = ws.writes_enabled
    return source


class PostgresWorkspaceRepository:
    def __init__(self, session: Session, *, write: bool = False, monitor_interval: int = 60):
        self._session = session
        self._write = write
        self._monitor_interval = monitor_interval

    def _load_row(self, profile: str) -> WorkspaceModel:
        stmt = select(WorkspaceModel).where(WorkspaceModel.profile == profile)
        if self._write:
            # Workspace updates preserve the primary key. Allow FK checks for audit rows.
            stmt = stmt.with_for_update(key_share=True)
        row = self._session.execute(stmt).scalar_one_or_none()
        if row is None:
            raise NotFoundError("Профиль не найден", code="profile_not_found")
        return row

    def get(self, profile: str) -> WorkspaceState:
        row = self._load_row(profile)
        return WorkspaceState(
            profile=row.profile,
            source=_workspace_to_source(self._session, row),
            policy=BusinessPolicy(
                mode=row.policy_mode,
                limit_minor=row.policy_limit_minor,
                currency=row.policy_currency,
                version=row.policy_version,
                monitor_interval_seconds=self._monitor_interval,
            ),
            scanned_at=row.scanned_at,
        )

    def exists(self, profile: str) -> bool:
        return (
            self._session.execute(
                select(WorkspaceModel.profile).where(WorkspaceModel.profile == profile)
            ).scalar_one_or_none()
            is not None
        )

    def list_profiles(self, base_profiles: dict[str, str]) -> list[dict[str, str]]:
        profiles = dict(base_profiles)
        rows = self._session.execute(
            select(WorkspaceModel.profile, WorkspaceModel.display_name, WorkspaceModel.custom_profile)
            .order_by(WorkspaceModel.created_at, WorkspaceModel.profile)
        ).all()
        for profile, display_name, custom_profile in rows:
            if custom_profile and display_name:
                profiles[profile] = display_name
            elif profile in profiles and display_name and profile not in base_profiles:
                profiles[profile] = display_name
        return [{"id": pid, "name": name} for pid, name in profiles.items()]

    def create(self, profile: str, source: dict, mode: str = "shadow") -> None:
        coverage = source.get("coverage") or {}
        ws = WorkspaceModel(
            profile=profile,
            display_name=str(source.get("display_name") or profile),
            business_type=str(source.get("business_type") or "studio"),
            merchant_id=str(source["merchant_id"]),
            source_mode=str(source.get("mode", "FIXTURE")),
            custom_profile=bool(source.get("custom_profile", False)),
            history_start=source.get("history_start"),
            as_of=str(source["as_of"]),
            business_complete=bool(coverage.get("business_complete", True)),
            payments_complete=bool(coverage.get("payments_complete", True)),
            refunds_complete=bool(coverage.get("refunds_complete", True)),
            unassigned_funds=bool(source.get("unassigned_funds", False)),
            writes_enabled=bool(source.get("writes_enabled", False)),
            tools_json=list(source.get("tools", [])),
            extra_meta_json={k: v for k, v in source.items() if k not in CORE_WORKSPACE_KEYS},
            policy_mode=mode,
            policy_limit_minor=5_000_000,
            policy_currency="RUB",
            policy_version=1,
        )
        try:
            self._session.add(ws)
            self._session.flush()
            sync_workspace_snapshot(self._session, ws, source)
        except IntegrityError:
            raise ConflictError("Такой профиль уже существует", code="profile_exists") from None

    def save_source(self, profile: str, source: dict) -> None:
        ws = self._load_row(profile)
        ws.updated_at = datetime.now(UTC)
        sync_workspace_snapshot(self._session, ws, source)

    def update_scanned_at(self, profile: str, scanned_at: str) -> None:
        self._session.execute(
            update(WorkspaceModel)
            .where(WorkspaceModel.profile == profile)
            .values(scanned_at=scanned_at, updated_at=datetime.now(UTC))
        )

    def update_policy(self, profile: str, mode: str, limit_minor: int) -> bool:
        ws = self._load_row(profile)
        if (ws.policy_mode, ws.policy_limit_minor) == (mode, limit_minor):
            return False
        ws.policy_mode = mode
        ws.policy_limit_minor = limit_minor
        ws.policy_version += 1
        ws.updated_at = datetime.now(UTC)
        self._session.flush()
        return True

    def list_monitor_targets(self) -> list[tuple[str, str]]:
        rows = self._session.execute(
            select(WorkspaceModel.profile, WorkspaceModel.policy_mode)
        ).all()
        return [(profile, mode) for profile, mode in rows]


class PostgresActionRepository:
    def __init__(self, session: Session, *, write: bool = False):
        self._session = session
        self._write = write

    def get(self, profile: str, action_id: str) -> RecoveryAction:
        stmt = select(RecoveryActionModel).where(
            RecoveryActionModel.profile == profile,
            RecoveryActionModel.id == action_id,
        )
        if self._write:
            stmt = stmt.with_for_update()
        row = self._session.execute(stmt).scalar_one_or_none()
        if row is None:
            raise NotFoundError("Действие не найдено", code="action_not_found")
        return _action_to_domain(row)

    def list_for_profile(self, profile: str) -> list[RecoveryAction]:
        rows = self._session.execute(
            select(RecoveryActionModel)
            .where(RecoveryActionModel.profile == profile)
            .order_by(RecoveryActionModel.created_at.desc())
        ).scalars().all()
        return [_action_to_domain(r) for r in rows]

    def find_open_for_entity(self, profile: str, entity_id: str) -> RecoveryAction | None:
        stmt = select(RecoveryActionModel).where(
            RecoveryActionModel.profile == profile,
            RecoveryActionModel.entity_id == entity_id,
            RecoveryActionModel.status.in_(("approved", "executing", "uncertain", "pending")),
        )
        if self._write:
            stmt = stmt.with_for_update()
        row = self._session.execute(stmt).scalar_one_or_none()
        return _action_to_domain(row) if row is not None else None

    def create(self, action: RecoveryAction) -> None:
        row = RecoveryActionModel(
            id=action.id,
            profile=action.profile,
            case_id=action.case_id,
            entity_id=action.entity_id,
            stage=action.stage,
            revision=action.revision,
            amount_minor=action.amount_minor,
            currency=action.currency,
            merchant_id=action.merchant_id,
            policy_version=action.policy_version,
            fingerprint=action.fingerprint,
            principal=action.principal,
            created_at=action.created_at,
            expires=action.expires,
            status=action.status,
            provider_id=action.provider_id,
            verified_at=action.verified_at,
            claimed_at=action.claimed_at,
            confirmation_url=action.confirmation_url,
            last_polled=action.last_polled,
            model_tag=action.model_tag,
        )
        try:
            self._session.add(row)
            self._session.flush()
        except IntegrityError:
            raise ConflictError(
                "У обязательства уже есть действие. Сначала проверьте его результат",
                code="open_action_exists",
            ) from None

    def expire_stale(self, profile: str, now_ts: float, claim_timeout: float) -> list[tuple[str, str]]:
        stmt = (
            select(RecoveryActionModel)
            .where(
                RecoveryActionModel.profile == profile,
                (
                    (RecoveryActionModel.status == "approved") & (RecoveryActionModel.expires <= now_ts)
                )
                | (
                    (RecoveryActionModel.status == "executing")
                    & (RecoveryActionModel.claimed_at <= now_ts - claim_timeout)
                ),
            )
            .with_for_update(skip_locked=False)
        )
        rows = self._session.execute(stmt).scalars().all()
        changed: list[tuple[str, str]] = []
        for row in rows:
            new_state = "expired" if row.status == "approved" else "uncertain"
            row.status = new_state
            changed.append((row.id, new_state))
        if changed:
            self._session.flush()
        return changed

    def expire_approved_for_profile(self, profile: str) -> None:
        self._session.execute(
            update(RecoveryActionModel)
            .where(
                RecoveryActionModel.profile == profile,
                RecoveryActionModel.status == "approved",
            )
            .values(status="expired")
        )

    def mark_expired(self, action_id: str) -> None:
        self._session.execute(
            update(RecoveryActionModel)
            .where(RecoveryActionModel.id == action_id)
            .values(status="expired")
        )

    def mark_executing(self, action_id: str, claimed_at: float) -> None:
        """Atomically transition an approved action into executing; fails closed if already claimed."""
        result = self._session.execute(
            update(RecoveryActionModel)
            .where(
                RecoveryActionModel.id == action_id,
                RecoveryActionModel.status == "approved",
            )
            .values(status="executing", claimed_at=claimed_at)
        )
        if result.rowcount != 1:
            raise ConflictError(
                "Срок или статус согласия не допускает исполнения",
                code="action_not_approved",
            )

    def mark_uncertain(self, action_id: str, *, only_if_executing: bool = False) -> None:
        stmt = update(RecoveryActionModel).where(RecoveryActionModel.id == action_id)
        if only_if_executing:
            stmt = stmt.where(RecoveryActionModel.status == "executing")
        self._session.execute(stmt.values(status="uncertain"))

    def record_provider_dispatch(
        self,
        action_id: str,
        provider_id: str,
        confirmation_url: str | None = None,
    ) -> None:
        values: dict = {"provider_id": provider_id}
        if confirmation_url is not None:
            values["confirmation_url"] = confirmation_url
        self._session.execute(
            update(RecoveryActionModel)
            .where(
                RecoveryActionModel.id == action_id,
                RecoveryActionModel.status.in_(("executing", "uncertain")),
            )
            .values(**values)
        )

    def mark_verified(
        self,
        action_id: str,
        *,
        status: str,
        provider_id: str,
        verified_at: str,
        confirmation_url: str | None = None,
    ) -> None:
        values: dict = {
            "status": status,
            "provider_id": provider_id,
            "verified_at": verified_at,
        }
        if status == "pending" and confirmation_url:
            values["confirmation_url"] = confirmation_url
        elif status in ("succeeded", "canceled"):
            values["confirmation_url"] = None
        self._session.execute(
            update(RecoveryActionModel)
            .where(RecoveryActionModel.id == action_id)
            .values(**values)
        )

    def claim_poll_batch(self, profile: str, now_ts: float, limit: int = 10) -> list[str]:
        rows = self._session.execute(
            select(RecoveryActionModel)
            .where(
                RecoveryActionModel.profile == profile,
                RecoveryActionModel.status.in_(("pending", "executing", "uncertain")),
            )
            .order_by(RecoveryActionModel.last_polled, RecoveryActionModel.created_at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        ).scalars().all()
        ids = [r.id for r in rows]
        for row in rows:
            row.last_polled = now_ts
        if ids:
            self._session.flush()
        return ids


class PostgresAuditRepository:
    def __init__(self, session: Session, clock: Clock):
        self._session = session
        self._clock = clock

    def record(self, profile: str, kind: str, message: str, subject: str | None = None) -> None:
        self._session.add(
            AuditEventModel(
                profile=profile,
                at=self._clock.utc_iso(),
                kind=kind,
                message=message,
                subject=subject,
            )
        )
        self._session.flush()

    def list_recent(self, profile: str, limit: int = 200) -> list[dict]:
        rows = self._session.execute(
            select(AuditEventModel)
            .where(AuditEventModel.profile == profile)
            .order_by(AuditEventModel.id.desc())
            .limit(limit)
        ).scalars().all()
        return [
            {
                "id": r.id,
                "at": r.at,
                "kind": r.kind,
                "message": r.message,
                "subject": r.subject,
            }
            for r in rows
        ]

    def count_blocked_subjects(self, profile: str) -> int:
        count = self._session.execute(
            select(func.count(func.distinct(AuditEventModel.subject))).where(
                AuditEventModel.profile == profile,
                AuditEventModel.kind == "blocked",
            )
        ).scalar()
        return int(count or 0)


class PostgresInvestigationRepository:
    def __init__(self, session: Session):
        self._session = session

    def find_by_fingerprint(self, profile: str, case_id: str, fingerprint: str) -> dict | None:
        row = self._session.execute(
            select(InvestigationModel.result_json)
            .where(
                InvestigationModel.profile == profile,
                InvestigationModel.case_id == case_id,
                InvestigationModel.fingerprint == fingerprint,
            )
            .order_by(InvestigationModel.id.desc())
            .limit(1)
        ).scalar_one_or_none()
        return dict(row) if row is not None else None

    def save(self, profile: str, case_id: str, at: str, result: dict, fingerprint: str) -> None:
        usage = result.get("usage") or {}
        calls = int(usage.get("calls") or 0)
        billing_currency = usage.get("billing_currency")
        est_usd = usage.get("estimated_microusd")
        est_rub = usage.get("estimated_microrub")
        self._session.add(
            InvestigationModel(
                profile=profile,
                case_id=case_id,
                at=at,
                fingerprint=fingerprint,
                mode=str(result.get("mode", "RULES")),
                billing_currency=str(billing_currency) if billing_currency else None,
                model_calls=calls,
                estimated_microusd=int(est_usd) if isinstance(est_usd, int) else None,
                estimated_microrub=int(est_rub) if isinstance(est_rub, int) else None,
                result_json=result,
            )
        )
        self._session.flush()

    def list_recent(self, profile: str, limit: int = 100) -> list[dict]:
        rows = self._session.execute(
            select(InvestigationModel)
            .where(InvestigationModel.profile == profile)
            .order_by(InvestigationModel.id.desc())
            .limit(limit)
        ).scalars().all()
        return [dict(r.result_json, case_id=r.case_id, at=r.at) for r in rows]

    def metering(self, profile: str) -> tuple[dict[str, int | None], int]:
        # Rows written before multi-currency billing default to USD.
        currency_expr = func.coalesce(InvestigationModel.billing_currency, "USD").label("currency")
        rows = self._session.execute(
            select(
                currency_expr,
                func.count().label("runs"),
                func.sum(InvestigationModel.estimated_microusd).label("usd"),
                func.sum(InvestigationModel.estimated_microrub).label("rub"),
                func.count(InvestigationModel.estimated_microusd).label("usd_measured"),
                func.count(InvestigationModel.estimated_microrub).label("rub_measured"),
            )
            .where(
                InvestigationModel.profile == profile,
                InvestigationModel.model_calls > 0,
            )
            .group_by(currency_expr)
        ).all()
        estimates: dict[str, int | None] = {}
        total_runs = 0
        for row in rows:
            runs = int(row.runs)
            total_runs += runs
            curr = str(row.currency)
            col = curr.lower()
            if col == "usd":
                estimates[curr] = int(row.usd) if int(row.usd_measured) == runs else None
            elif col == "rub":
                estimates[curr] = int(row.rub) if int(row.rub_measured) == runs else None
        return estimates, total_runs


class PostgresSessionRepository:
    def __init__(self, session: Session):
        self._session = session

    def get_csrf(self, digest: str, now_ts: float) -> str | None:
        return self._session.execute(
            select(OperatorSessionModel.csrf).where(
                OperatorSessionModel.digest == digest,
                OperatorSessionModel.expires > now_ts,
            )
        ).scalar_one_or_none()

    def create(self, digest: str, csrf: str, expires: float, now_ts: float) -> None:
        self._session.execute(
            delete(OperatorSessionModel).where(OperatorSessionModel.expires <= now_ts)
        )
        self._session.add(OperatorSessionModel(digest=digest, csrf=csrf, expires=expires))
        self._session.flush()


class PostgresUnitOfWork:
    def __init__(self, session: Session, clock: Clock, *, write: bool = False, monitor_interval: int = 60):
        self._session = session
        self.workspaces = PostgresWorkspaceRepository(session, write=write, monitor_interval=monitor_interval)
        self.actions = PostgresActionRepository(session, write=write)
        self.audits = PostgresAuditRepository(session, clock)
        self.investigations = PostgresInvestigationRepository(session)
        self.sessions = PostgresSessionRepository(session)

    def database_version(self) -> str:
        rev = self._session.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).scalar()
        return str(rev or "unmigrated")


class PostgresUnitOfWorkFactory:
    """SQLAlchemy 2.x + Psycopg 3 transactional UnitOfWorkFactory."""

    def __init__(
        self,
        database_url_or_engine: str | Engine,
        *,
        clock: Clock | None = None,
        monitor_interval: int = 60,
    ):
        if isinstance(database_url_or_engine, Engine):
            self.engine = database_url_or_engine
            self._owns_engine = False
            self.database_url = str(database_url_or_engine.url)
        else:
            self.engine = create_pg_engine(database_url_or_engine)
            self._owns_engine = True
            self.database_url = str(self.engine.url)
        self.clock = clock or SystemClock()
        self.monitor_interval = monitor_interval

    def dispose(self) -> None:
        if self._owns_engine:
            self.engine.dispose()

    @contextmanager
    def begin(self, *, write: bool = False):
        with Session(self.engine) as session:
            try:
                if not write:
                    session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
                uow = PostgresUnitOfWork(
                    session,
                    self.clock,
                    write=write,
                    monitor_interval=self.monitor_interval,
                )
                yield uow
                if write:
                    session.commit()
                else:
                    session.rollback()
            except BaseException:
                session.rollback()
                raise
