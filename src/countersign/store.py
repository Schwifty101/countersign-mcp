"""The server's own records: people, sign-ins, change requests and the log.

Kept in a separate file from the business data, which Claude's tools have no way to open.
Keys and tokens are stored as SHA-256 hashes, so reading this file does not let anyone in.
"""

import hashlib
import json
import secrets
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS people (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL,
    key_hash TEXT NOT NULL UNIQUE,
    active INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS clients (id TEXT PRIMARY KEY, data TEXT NOT NULL);
-- One table for every short-lived secret: sign-in pages, codes, tokens and browser sessions.
CREATE TABLE IF NOT EXISTS secrets (
    hash TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    person_id INTEGER REFERENCES people(id),
    family TEXT NOT NULL,
    data TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY,
    person_id INTEGER NOT NULL REFERENCES people(id),
    table_name TEXT NOT NULL,
    row TEXT,
    before TEXT NOT NULL,
    after TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    asked_at TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT,
    problem TEXT
);
CREATE TABLE IF NOT EXISTS log (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    who TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL,
    outcome TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS log_no_edit BEFORE UPDATE ON log
    BEGIN SELECT RAISE(ABORT, 'log entries cannot be edited'); END;
CREATE TRIGGER IF NOT EXISTS log_no_delete BEFORE DELETE ON log
    BEGIN SELECT RAISE(ABORT, 'log entries cannot be deleted'); END;
CREATE TRIGGER IF NOT EXISTS log_no_replace BEFORE INSERT ON log
    WHEN EXISTS (SELECT 1 FROM log WHERE id = NEW.id)
    BEGIN SELECT RAISE(ABORT, 'log entries cannot be replaced'); END;
"""


class StoreError(Exception):
    """Something about a person could not be saved or found."""


@dataclass(frozen=True)
class Person:
    id: int
    name: str
    role: str


@dataclass(frozen=True)
class Secret:
    person_id: int | None
    family: str
    data: dict[str, Any]
    expires_at: int


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def hashed(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        with self.connect() as db:
            db.executescript(SCHEMA)

    def connect(self) -> closing[sqlite3.Connection]:
        """A connection that commits each statement by itself unless a caller opens a transaction."""
        db = sqlite3.connect(self.path, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return closing(db)

    # People

    def add_person(self, name: str, role: str) -> str:
        """Returns the new person's access key. This is the only time it can be seen."""
        key = "cs_" + secrets.token_urlsafe(32)
        with self.connect() as db:
            try:
                db.execute("INSERT INTO people (name, role, key_hash) VALUES (?, ?, ?)", (name, role, hashed(key)))
            except sqlite3.IntegrityError as error:
                raise StoreError(f"There is already somebody called {name}.") from error
        return key

    def remove_person(self, name: str) -> None:
        with self.connect() as db:
            if not db.execute("UPDATE people SET active = 0 WHERE name = ? AND active", (name,)).rowcount:
                raise StoreError(f"There is nobody active called {name}.")

    def person(self, person_id: int) -> Person | None:
        return self._person("id", person_id)

    def person_for_key(self, key: str) -> Person | None:
        return self._person("key_hash", hashed(key))

    def _person(self, column: str, value: Any) -> Person | None:
        with self.connect() as db:
            row = db.execute(f"SELECT id, name, role FROM people WHERE active AND {column} = ?", (value,)).fetchone()
        return Person(**row) if row else None

    # Short-lived secrets

    def issue(self, kind: str, seconds: int, data: dict[str, Any], person_id: int | None = None,
              family: str = "", db: sqlite3.Connection | None = None) -> str:
        """Returns a new secret and keeps only its hash."""
        if db is None:
            with self.connect() as db:
                return self.issue(kind, seconds, data, person_id, family, db)
        secret = secrets.token_urlsafe(32)
        db.execute("INSERT INTO secrets VALUES (?, ?, ?, ?, ?, ?)",
                   (hashed(secret), kind, person_id, family, json.dumps(data), int(time.time()) + seconds))
        return secret

    def find(self, kind: str, secret: str) -> Secret | None:
        """The secret's details, if it is still good and its person has not been removed."""
        with self.connect() as db:
            row = db.execute(
                "SELECT s.person_id, s.family, s.data, s.expires_at FROM secrets s "
                "LEFT JOIN people p ON p.id = s.person_id "
                "WHERE s.hash = ? AND s.kind = ? AND s.expires_at > ? AND (s.person_id IS NULL OR p.active)",
                (hashed(secret), kind, time.time())).fetchone()
        return Secret(row["person_id"], row["family"], json.loads(row["data"]), row["expires_at"]) if row else None

    def spend(self, secret: str, db: sqlite3.Connection) -> bool:
        """Uses a secret up. False if somebody else got there first."""
        return db.execute("DELETE FROM secrets WHERE hash = ?", (hashed(secret),)).rowcount == 1

    def end_family(self, family: str) -> None:
        """Cancels every token that came from the same sign-in."""
        with self.connect() as db:
            db.execute("DELETE FROM secrets WHERE family = ?", (family,))

    # Log

    def log(self, who: str, action: str, detail: dict[str, Any], outcome: str) -> None:
        with self.connect() as db:
            self.write_log(db, who, action, detail, outcome)

    def write_log(self, db: sqlite3.Connection, who: str, action: str, detail: dict[str, Any], outcome: str) -> None:
        """Adds an entry on a connection the caller holds, so it lands with the caller's other changes."""
        db.execute(
            "INSERT INTO main.log (at, who, action, detail, outcome) VALUES (?, ?, ?, ?, ?)",
            (now(), who, action, json.dumps(detail, ensure_ascii=False), outcome),
        )

    def entries(self, limit: int = 200) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute("SELECT * FROM log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{**row, "detail": json.loads(row["detail"])} for row in rows]
