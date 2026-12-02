"""Local operator database. Each write transaction takes its lock before reading."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3

DDL = """
CREATE TABLE workspaces (
 profile TEXT PRIMARY KEY, source TEXT NOT NULL, mode TEXT NOT NULL DEFAULT 'assisted',
 limit_minor INTEGER NOT NULL DEFAULT 5000000, version INTEGER NOT NULL DEFAULT 1,
 scanned_at TEXT
);
CREATE TABLE actions (
 id TEXT PRIMARY KEY, profile TEXT NOT NULL REFERENCES workspaces(profile),
 case_id TEXT NOT NULL, entity_id TEXT NOT NULL, stage TEXT NOT NULL,
 revision INTEGER NOT NULL, amount_minor INTEGER NOT NULL, currency TEXT NOT NULL,
 merchant_id TEXT NOT NULL, policy_version INTEGER NOT NULL, fingerprint TEXT NOT NULL,
 principal TEXT NOT NULL, created_at TEXT NOT NULL, expires REAL NOT NULL,
 status TEXT NOT NULL, provider_id TEXT, verified_at TEXT, claimed_at REAL
);
CREATE UNIQUE INDEX active_claim ON actions(profile,entity_id)
 WHERE status IN ('approved','executing','uncertain','pending');
CREATE TABLE fixture_provider (
 id TEXT PRIMARY KEY, profile TEXT NOT NULL, correlation TEXT NOT NULL UNIQUE,
 merchant_id TEXT NOT NULL, entity_id TEXT NOT NULL, stage TEXT NOT NULL,
 amount_minor INTEGER NOT NULL, currency TEXT NOT NULL, status TEXT NOT NULL
);
CREATE TABLE activity (
 id INTEGER PRIMARY KEY, profile TEXT NOT NULL, at TEXT NOT NULL, kind TEXT NOT NULL,
 message TEXT NOT NULL, subject TEXT
);
CREATE INDEX activity_scope ON activity(profile,id);
CREATE TABLE sessions (
 digest TEXT PRIMARY KEY, csrf TEXT NOT NULL, expires REAL NOT NULL
);
CREATE TABLE investigations (
 id INTEGER PRIMARY KEY, profile TEXT NOT NULL, case_id TEXT NOT NULL, at TEXT NOT NULL,
 result TEXT NOT NULL
);
"""

def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")

def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

def connect(path):
    db = sqlite3.connect(path, timeout=12, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db

@contextmanager
def transaction(path, *, write=False):
    db = connect(path)
    try:
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()

def migrate(path, profiles, dataset):
    Path(path).parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        os.close(fd)
    db = connect(path)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("BEGIN IMMEDIATE")
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            for sql in DDL.split(";"):
                if sql.strip():
                    db.execute(sql)
            db.execute("PRAGMA user_version=1")
        if version in (0, 1):
            db.execute("ALTER TABLE actions ADD COLUMN confirmation_url TEXT")
            db.execute("PRAGMA user_version=2")
        if version in (0, 1, 2):
            db.execute("ALTER TABLE actions ADD COLUMN last_polled REAL NOT NULL DEFAULT 0")
            db.execute("ALTER TABLE investigations ADD COLUMN fingerprint TEXT")
            db.execute("CREATE INDEX investigation_cache ON investigations(profile,case_id,fingerprint)")
            db.execute("PRAGMA user_version=3")
        if version in (0, 1, 2, 3):
            db.execute("ALTER TABLE actions ADD COLUMN model_tag TEXT")
            db.execute("PRAGMA user_version=4")
        elif version != 4:
            raise RuntimeError("Unsupported database version")
        existing = db.execute("SELECT profile,source FROM workspaces").fetchall()
        for row in existing:
            stored = json.loads(row["source"])
            if row["profile"] not in profiles:
                if (dataset(next(iter(profiles))).get("mode") == "FIXTURE"
                        and stored.get("mode") == "FIXTURE" and stored.get("custom_profile")
                        and stored.get("merchant_id") == "fixture-" + row["profile"]):
                    continue
                raise RuntimeError("Database belongs to another operator environment")
            seed = dataset(row["profile"])
            if any(stored.get(k) != seed.get(k) for k in ("mode", "merchant_id", "history_start")):
                raise RuntimeError("Database belongs to another shop or environment")
        for profile in profiles:
            if not db.execute("SELECT 1 FROM workspaces WHERE profile=?", (profile,)).fetchone():
                db.execute("INSERT INTO workspaces(profile,source) VALUES (?,?)",
                           (profile, encode(dataset(profile))))
                if dataset(profile).get("mode") == "LIVE MCP":
                    db.execute("UPDATE workspaces SET mode='shadow' WHERE profile=?", (profile,))
                    audit(db, profile, "integration", "Создан отдельный профиль тестового магазина в режиме наблюдения.")
                else:
                    audit(db, profile, "import", "Загружен синтетический реестр обязательств и платежей.")
        db.commit()
    finally:
        db.close()

def audit(db, profile, kind, message, subject=None):
    db.execute("INSERT INTO activity(profile,at,kind,message,subject) VALUES (?,?,?,?,?)",
               (profile, utcnow(), kind, message, subject))
