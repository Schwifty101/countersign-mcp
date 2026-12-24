"""Asking for a change, and a person deciding on it.

The original reference server ran any SQL write as soon as the AI sent it. Here the AI can
only describe a change to one row. Nothing is written until a person with approval rights
says yes, and the change and its log entry are saved together or not at all.
"""

import json
import sqlite3
from contextlib import closing
from typing import Any

from .policy import Policy, Role
from .reader import Reader
from .store import Person, Store, now

Value = str | int | float | None
MAX_REASON = 500
MAX_PENDING = 20


class ChangeRefused(Exception):
    """The change was not allowed or made no sense. Safe to show to the person."""


class _OutOfDate(Exception):
    pass


class Changes:
    def __init__(self, store: Store, reader: Reader, policy: Policy):
        self.store = store
        self.reader = reader
        self.policy = policy

    # Asking

    def propose(self, person: Person, table: str, values: dict[str, Value], reason: str,
                row: int | str | None = None) -> dict[str, Any]:
        reason = reason.strip()
        if not reason or len(reason) > MAX_REASON:
            raise ChangeRefused(f"Give a reason of up to {MAX_REASON} characters.")
        self._check_allowed(self.policy.role(person.role), table, values, adding=row is None)
        before, after = self._rehearse(table, values, row)
        if row is not None and before == after:
            raise ChangeRefused("That row already has those values.")
        record = (person.id, table, json.dumps(row), json.dumps(before), json.dumps(after))
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            same = db.execute(
                "SELECT id FROM requests WHERE status = 'pending' AND person_id = ? AND table_name = ? "
                "AND row = ? AND before = ? AND after = ?", record).fetchone()
            if same:
                request_id = same["id"]
            else:
                waiting = db.execute("SELECT count(*) FROM requests WHERE status = 'pending' AND person_id = ?",
                                     (person.id,)).fetchone()[0]
                if waiting >= MAX_PENDING:
                    raise ChangeRefused(f"You already have {MAX_PENDING} changes waiting for approval.")
                request_id = db.execute(
                    "INSERT INTO requests (person_id, table_name, row, before, after, reason, asked_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)", (*record, reason, now())).lastrowid
            db.execute("COMMIT")
        return self.get(person, request_id)

    def _check_allowed(self, role: Role, table: str, values: dict[str, Value], adding: bool) -> None:
        allowed = (role.add if adding else role.change).get(table)
        if allowed is None:
            raise ChangeRefused(f"Your role ({role.name}) cannot {'add to' if adding else 'change'} {table}.")
        if not values:
            raise ChangeRefused("Say which values to set.")
        if blocked := sorted(set(values) - allowed):
            raise ChangeRefused(f"Your role ({role.name}) cannot set {table}.{blocked[0]}.")

    def _rehearse(self, table: str, values: dict[str, Value], row: int | str | None) -> tuple[dict, dict]:
        """Try the change on a throwaway copy of the row, so mistakes surface before anyone is asked."""
        key = self.policy.tables[table]
        names = ", ".join(map(_quote, values))
        with self.reader.connect() as db, closing(sqlite3.connect(":memory:")) as copy:
            create = db.execute("SELECT sql FROM sqlite_schema WHERE type = 'table' AND name = ?", (table,)).fetchone()
            copy.execute(create[0])
            types = dict(db.execute("SELECT name, type FROM pragma_table_info(?)", (table,)))
            before: dict[str, Value] = {}
            if row is not None:
                everything = ", ".join(map(_quote, types))
                current = db.execute(f"SELECT {everything} FROM {_quote(table)} WHERE {_quote(key)} = ?",
                                     (row,)).fetchone()
                if current is None:
                    raise ChangeRefused(f"There is no {table} row {row}.")
                copy.execute(f"INSERT INTO {_quote(table)} ({everything}) VALUES ({_marks(types)})", current)
                before = {name: dict(zip(types, current))[name] for name in values}
            try:
                _write(copy, table, key, values, row)
            except (sqlite3.IntegrityError, OverflowError) as error:
                raise ChangeRefused(f"The database would refuse that: {error}") from error
            stored = copy.execute(f"SELECT {names} FROM {_quote(table)}").fetchone()
        after = dict(zip(values, stored))
        for name, value in after.items():
            if isinstance(value, str) and any(word in types[name].upper() for word in ("INT", "REAL", "NUM", "DEC")):
                raise ChangeRefused(f"{table}.{name} needs a number.")
        return before, after

    # Looking

    def get(self, person: Person, request_id: int) -> dict[str, Any]:
        """Somebody's own request, or any request an approver is allowed to see."""
        with self.store.connect() as db:
            request = self._load(db, request_id)
        if request and (request["asked_by"] == person.name or self._may_review(person, request)):
            return request
        raise ChangeRefused(f"You have no request number {request_id}.")

    def pending(self, approver: Person) -> list[dict[str, Any]]:
        with self.store.connect() as db:
            numbers = db.execute("SELECT id FROM requests WHERE status = 'pending' ORDER BY id").fetchall()
            requests = [self._load(db, number["id"]) for number in numbers]
        return [request for request in requests if self._may_review(approver, request)]

    def _load(self, db: sqlite3.Connection, request_id: int) -> dict[str, Any] | None:
        row = db.execute(
            "SELECT r.id, p.name AS asked_by, p.role AS asked_as, r.table_name AS 'table', r.row, r.before, r.after, "
            "r.reason, r.status, r.asked_at, r.decided_by, r.decided_at, r.problem "
            "FROM requests r JOIN people p ON p.id = r.person_id WHERE r.id = ?", (request_id,)).fetchone()
        return {**row, **{name: json.loads(row[name]) for name in ("row", "before", "after")}} if row else None

    def _may_review(self, person: Person, request: dict[str, Any]) -> bool:
        role = self.policy.role(person.role)
        return role.approve and set(request["after"]) <= role.read.get(request["table"], frozenset())

    # Deciding

    def decide(self, approver: Person, request_id: int, approve: bool) -> dict[str, Any]:
        if not self.policy.role(approver.role).approve:
            raise ChangeRefused(f"Your role ({approver.role}) cannot approve changes.")
        with self.store.connect() as db:
            # One transaction across both files: the change, its status and its log entry.
            db.execute("ATTACH DATABASE ? AS business", (str(self.reader.database),))
            db.execute("BEGIN IMMEDIATE")
            request = self._load(db, request_id)
            if request is None or not self._may_review(approver, request):
                raise ChangeRefused(f"You have no request number {request_id}.")
            if request["status"] != "pending":
                raise ChangeRefused(f"Request {request_id} is already {request['status']}.")
            if request["asked_by"] == approver.name and not self.policy.own_requests:
                raise ChangeRefused("Somebody else has to decide on your own request.")
            row, problem = request["row"], None
            if not approve:
                status = "rejected"
            else:
                db.execute("SAVEPOINT change")
                try:
                    row = self._apply(db, request)
                    status = "applied"
                except (_OutOfDate, ChangeRefused, sqlite3.IntegrityError) as error:
                    db.execute("ROLLBACK TO change")
                    status = "out of date" if isinstance(error, _OutOfDate) else "failed"
                    problem = str(error)
            db.execute("UPDATE main.requests SET status = ?, row = ?, decided_by = ?, decided_at = ?, problem = ? "
                       "WHERE id = ?", (status, json.dumps(row), approver.name, now(), problem, request_id))
            detail = {"request": request_id, "asked_by": request["asked_by"], "table": request["table"], "row": row,
                      "before": request["before"], "after": request["after"]}
            if problem:
                detail["problem"] = problem
            self.store.write_log(db, approver.name, "approve" if approve else "reject", detail, status)
            db.execute("COMMIT")
            return self._load(db, request_id)

    def _apply(self, db: sqlite3.Connection, request: dict[str, Any]) -> int | str:
        table, row, after = request["table"], request["row"], request["after"]
        # The rules may have been tightened since the change was asked for.
        self._check_allowed(self.policy.role(request["asked_as"]), table, after, adding=row is None)
        key = self.policy.tables[table]
        if row is not None:
            names = ", ".join(map(_quote, after))
            current = db.execute(f"SELECT {names} FROM business.{_quote(table)} WHERE {_quote(key)} = ?",
                                 (row,)).fetchone()
            if current is None or dict(current) != request["before"]:
                raise _OutOfDate("The row has been changed since this was asked for.")
        return _write(db, table, key, after, row, schema="business.")


def _write(db: sqlite3.Connection, table: str, key: str, values: dict[str, Value], row: int | str | None,
           schema: str = "") -> int | str:
    """Names come from the policy file, never from the AI. Values are always passed separately."""
    target, names = schema + _quote(table), ", ".join(map(_quote, values))
    if row is None:
        sql = f"INSERT INTO {target} ({names}) VALUES ({_marks(values)}) RETURNING {_quote(key)}"
        return db.execute(sql, list(values.values())).fetchone()[0]
    settings = ", ".join(f"{_quote(name)} = ?" for name in values)
    db.execute(f"UPDATE {target} SET {settings} WHERE {_quote(key)} = ?", [*values.values(), row])
    return row


def _marks(values: Any) -> str:
    return ", ".join("?" * len(values))


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'
