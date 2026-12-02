"""SQLite repository implementations and UnitOfWorkFactory mapping rows to typed domain models."""

from contextlib import contextmanager
import json
import sqlite3

from ...application.ports import Clock
from ...domain.errors import NotFoundError
from ...domain.models import BusinessPolicy, RecoveryAction, WorkspaceState
from ...domain.policy import canonical_encode
from ..clock import SystemClock
from .sqlite import sqlite_transaction


def _action_from_row(row: sqlite3.Row) -> RecoveryAction:
    return RecoveryAction(
        id=row["id"],
        profile=row["profile"],
        case_id=row["case_id"],
        entity_id=row["entity_id"],
        stage=row["stage"],
        revision=row["revision"],
        amount_minor=row["amount_minor"],
        currency=row["currency"],
        merchant_id=row["merchant_id"],
        policy_version=row["policy_version"],
        fingerprint=row["fingerprint"],
        principal=row["principal"],
        created_at=row["created_at"],
        expires=row["expires"],
        status=row["status"],
        provider_id=row["provider_id"],
        verified_at=row["verified_at"],
        claimed_at=row["claimed_at"],
        confirmation_url=row["confirmation_url"],
        last_polled=row["last_polled"],
        model_tag=row["model_tag"],
    )


class SqliteWorkspaceRepository:
    def __init__(self, db: sqlite3.Connection, monitor_interval: int = 60):
        self._db = db
        self._monitor_interval = monitor_interval

    def get(self, profile: str) -> WorkspaceState:
        row = self._db.execute("SELECT * FROM workspaces WHERE profile=?", (profile,)).fetchone()
        if row is None:
            raise NotFoundError("Профиль не найден", code="profile_not_found")
        return WorkspaceState(
            profile=row["profile"],
            source=json.loads(row["source"]),
            policy=BusinessPolicy(
                mode=row["mode"],
                limit_minor=row["limit_minor"],
                currency="RUB",
                version=row["version"],
                monitor_interval_seconds=self._monitor_interval,
            ),
            scanned_at=row["scanned_at"],
        )

    def exists(self, profile: str) -> bool:
        return self._db.execute("SELECT 1 FROM workspaces WHERE profile=?", (profile,)).fetchone() is not None

    def list_profiles(self, base_profiles: dict[str, str]) -> list[dict[str, str]]:
        profiles = dict(base_profiles)
        for record in self._db.execute(
            "SELECT profile, json_extract(source, '$.display_name') AS name FROM workspaces"
        ):
            if record["name"]:
                profiles[record["profile"]] = record["name"]
        return [{"id": pid, "name": name} for pid, name in profiles.items()]

    def create(self, profile: str, source: dict, mode: str = "shadow") -> None:
        self._db.execute(
            "INSERT INTO workspaces(profile,source,mode) VALUES (?,?,?)",
            (profile, canonical_encode(source), mode),
        )

    def save_source(self, profile: str, source: dict) -> None:
        self._db.execute(
            "UPDATE workspaces SET source=? WHERE profile=?",
            (canonical_encode(source), profile),
        )

    def update_scanned_at(self, profile: str, scanned_at: str) -> None:
        self._db.execute("UPDATE workspaces SET scanned_at=? WHERE profile=?", (scanned_at, profile))

    def update_policy(self, profile: str, mode: str, limit_minor: int) -> bool:
        ws = self.get(profile)
        if (ws.policy.mode, ws.policy.limit_minor) == (mode, limit_minor):
            return False
        self._db.execute(
            "UPDATE workspaces SET mode=?, limit_minor=?, version=version+1 WHERE profile=?",
            (mode, limit_minor, profile),
        )
        return True

    def list_monitor_targets(self) -> list[tuple[str, str]]:
        return [
            (r["profile"], r["mode"])
            for r in self._db.execute("SELECT profile, mode FROM workspaces").fetchall()
        ]


class SqliteActionRepository:
    def __init__(self, db: sqlite3.Connection):
        self._db = db

    def get(self, profile: str, action_id: str) -> RecoveryAction:
        row = self._db.execute(
            "SELECT * FROM actions WHERE profile=? AND id=?", (profile, action_id)
        ).fetchone()
        if row is None:
            raise NotFoundError("Действие не найдено", code="action_not_found")
        return _action_from_row(row)

    def list_for_profile(self, profile: str) -> list[RecoveryAction]:
        rows = self._db.execute(
            "SELECT * FROM actions WHERE profile=? ORDER BY created_at DESC", (profile,)
        ).fetchall()
        return [_action_from_row(r) for r in rows]

    def find_open_for_entity(self, profile: str, entity_id: str) -> RecoveryAction | None:
        row = self._db.execute(
            """SELECT * FROM actions WHERE profile=? AND entity_id=?
               AND status IN ('approved','executing','uncertain','pending')""",
            (profile, entity_id),
        ).fetchone()
        return _action_from_row(row) if row is not None else None

    def create(self, action: RecoveryAction) -> None:
        self._db.execute(
            """INSERT INTO actions (id,profile,case_id,entity_id,stage,revision,amount_minor,
               currency,merchant_id,policy_version,fingerprint,principal,created_at,expires,
               model_tag,status)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                action.id,
                action.profile,
                action.case_id,
                action.entity_id,
                action.stage,
                action.revision,
                action.amount_minor,
                action.currency,
                action.merchant_id,
                action.policy_version,
                action.fingerprint,
                action.principal,
                action.created_at,
                action.expires,
                action.model_tag,
                action.status,
            ),
        )

    def expire_stale(self, profile: str, now_ts: float, claim_timeout: float) -> list[tuple[str, str]]:
        rows = self._db.execute(
            """SELECT id, status FROM actions WHERE profile=? AND
               ((status='approved' AND expires<=?) OR (status='executing' AND claimed_at<=?))""",
            (profile, now_ts, now_ts - claim_timeout),
        ).fetchall()
        changed: list[tuple[str, str]] = []
        for row in rows:
            new_state = "expired" if row["status"] == "approved" else "uncertain"
            self._db.execute("UPDATE actions SET status=? WHERE id=?", (new_state, row["id"]))
            changed.append((row["id"], new_state))
        return changed

    def expire_approved_for_profile(self, profile: str) -> None:
        self._db.execute("UPDATE actions SET status='expired' WHERE profile=? AND status='approved'", (profile,))

    def mark_expired(self, action_id: str) -> None:
        self._db.execute("UPDATE actions SET status='expired' WHERE id=?", (action_id,))

    def mark_executing(self, action_id: str, claimed_at: float) -> None:
        self._db.execute(
            "UPDATE actions SET status='executing', claimed_at=? WHERE id=?",
            (claimed_at, action_id),
        )

    def mark_uncertain(self, action_id: str, *, only_if_executing: bool = False) -> None:
        if only_if_executing:
            self._db.execute(
                "UPDATE actions SET status='uncertain' WHERE id=? AND status='executing'",
                (action_id,),
            )
        else:
            self._db.execute("UPDATE actions SET status='uncertain' WHERE id=?", (action_id,))

    def record_provider_dispatch(
        self,
        action_id: str,
        provider_id: str,
        confirmation_url: str | None = None,
    ) -> None:
        if confirmation_url is not None:
            self._db.execute(
                """UPDATE actions SET provider_id=?, confirmation_url=?
                   WHERE id=? AND status IN ('executing','uncertain')""",
                (provider_id, confirmation_url, action_id),
            )
        else:
            self._db.execute(
                """UPDATE actions SET provider_id=?
                   WHERE id=? AND status IN ('executing','uncertain')""",
                (provider_id, action_id),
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
        if status == "pending" and confirmation_url:
            self._db.execute(
                """UPDATE actions SET status=?, provider_id=?, verified_at=?, confirmation_url=?
                   WHERE id=?""",
                (status, provider_id, verified_at, confirmation_url, action_id),
            )
        elif status in ("succeeded", "canceled"):
            self._db.execute(
                """UPDATE actions SET status=?, provider_id=?, verified_at=?, confirmation_url=NULL
                   WHERE id=?""",
                (status, provider_id, verified_at, action_id),
            )
        else:
            self._db.execute(
                "UPDATE actions SET status=?, provider_id=?, verified_at=? WHERE id=?",
                (status, provider_id, verified_at, action_id),
            )

    def claim_poll_batch(self, profile: str, now_ts: float, limit: int = 10) -> list[str]:
        rows = self._db.execute(
            """SELECT id FROM actions WHERE profile=?
               AND status IN ('pending','executing','uncertain')
               ORDER BY last_polled, created_at LIMIT ?""",
            (profile, limit),
        ).fetchall()
        ids = [r["id"] for r in rows]
        if ids:
            self._db.executemany(
                "UPDATE actions SET last_polled=? WHERE id=?",
                [(now_ts, action_id) for action_id in ids],
            )
        return ids


class SqliteAuditRepository:
    def __init__(self, db: sqlite3.Connection, clock: Clock):
        self._db = db
        self._clock = clock

    def record(self, profile: str, kind: str, message: str, subject: str | None = None) -> None:
        self._db.execute(
            "INSERT INTO activity(profile,at,kind,message,subject) VALUES (?,?,?,?,?)",
            (profile, self._clock.utc_iso(), kind, message, subject),
        )

    def list_recent(self, profile: str, limit: int = 200) -> list[dict]:
        rows = self._db.execute(
            "SELECT id,at,kind,message,subject FROM activity WHERE profile=? ORDER BY id DESC LIMIT ?",
            (profile, limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def count_blocked_subjects(self, profile: str) -> int:
        row = self._db.execute(
            "SELECT count(DISTINCT subject) FROM activity WHERE profile=? AND kind='blocked'",
            (profile,),
        ).fetchone()
        return int(row[0])


class SqliteInvestigationRepository:
    def __init__(self, db: sqlite3.Connection):
        self._db = db

    def find_by_fingerprint(self, profile: str, case_id: str, fingerprint: str) -> dict | None:
        row = self._db.execute(
            """SELECT result FROM investigations
               WHERE profile=? AND case_id=? AND fingerprint=?
               ORDER BY id DESC LIMIT 1""",
            (profile, case_id, fingerprint),
        ).fetchone()
        return json.loads(row["result"]) if row is not None else None

    def save(self, profile: str, case_id: str, at: str, result: dict, fingerprint: str) -> None:
        self._db.execute(
            "INSERT INTO investigations(profile,case_id,at,result,fingerprint) VALUES (?,?,?,?,?)",
            (profile, case_id, at, canonical_encode(result), fingerprint),
        )

    def list_recent(self, profile: str, limit: int = 100) -> list[dict]:
        rows = self._db.execute(
            "SELECT case_id,at,result FROM investigations WHERE profile=? ORDER BY id DESC LIMIT ?",
            (profile, limit),
        ).fetchall()
        return [dict(json.loads(r["result"]), case_id=r["case_id"], at=r["at"]) for r in rows]

    def metering(self, profile: str) -> tuple[dict[str, int | None], int]:
        # Rows written before multi-currency billing default to USD.
        rows = self._db.execute(
            """SELECT coalesce(json_extract(result,'$.usage.billing_currency'),'USD') AS currency,
               count(*) AS runs,
               sum(json_extract(result,'$.usage.estimated_microusd')) AS usd,
               sum(json_extract(result,'$.usage.estimated_microrub')) AS rub,
               count(json_extract(result,'$.usage.estimated_microusd')) AS usd_measured,
               count(json_extract(result,'$.usage.estimated_microrub')) AS rub_measured
               FROM investigations
               WHERE profile=? AND json_extract(result,'$.usage.calls')>0
               GROUP BY currency""",
            (profile,),
        ).fetchall()
        estimates: dict[str, int | None] = {}
        total_runs = 0
        for row in rows:
            total_runs += int(row["runs"])
            col = str(row["currency"]).lower()
            if col in ("usd", "rub"):
                estimates[row["currency"]] = (
                    row[col] if row[col + "_measured"] == row["runs"] else None
                )
        return estimates, total_runs


class SqliteSessionRepository:
    def __init__(self, db: sqlite3.Connection):
        self._db = db

    def get_csrf(self, digest: str, now_ts: float) -> str | None:
        row = self._db.execute(
            "SELECT csrf FROM sessions WHERE digest=? AND expires>?", (digest, now_ts)
        ).fetchone()
        return row["csrf"] if row is not None else None

    def create(self, digest: str, csrf: str, expires: float, now_ts: float) -> None:
        self._db.execute("DELETE FROM sessions WHERE expires<=?", (now_ts,))
        self._db.execute("INSERT INTO sessions VALUES (?,?,?)", (digest, csrf, expires))


class SqliteUnitOfWork:
    def __init__(self, db: sqlite3.Connection, clock: Clock, monitor_interval: int = 60):
        self._db = db
        self.workspaces = SqliteWorkspaceRepository(db, monitor_interval=monitor_interval)
        self.actions = SqliteActionRepository(db)
        self.audits = SqliteAuditRepository(db, clock)
        self.investigations = SqliteInvestigationRepository(db)
        self.sessions = SqliteSessionRepository(db)

    def database_version(self) -> int:
        return int(self._db.execute("PRAGMA user_version").fetchone()[0])


class SqliteUnitOfWorkFactory:
    def __init__(self, path: str, *, clock: Clock | None = None, monitor_interval: int = 60):
        self.path = str(path)
        self.clock = clock or SystemClock()
        self.monitor_interval = monitor_interval

    @contextmanager
    def begin(self, *, write: bool = False):
        with sqlite_transaction(self.path, write=write) as db:
            yield SqliteUnitOfWork(db, self.clock, monitor_interval=self.monitor_interval)
