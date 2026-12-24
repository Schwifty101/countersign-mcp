"""Read-only access to the business database, limited to what a role may see.

Grew out of the read tools in the official MCP SQLite reference server (MIT). That server
checked that the text started with SELECT. Here SQLite itself asks before every table and
column it touches, so a hidden column cannot be reached through a join, filter or sub-query.
"""

import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from .policy import Policy, Role

MAX_SQL = 10_000
MAX_VALUE = 1_000_000
FUNCTIONS = frozenset(
    "abs avg ceil ceiling coalesce count date datetime dense_rank first_value floor format glob "
    "group_concat ifnull iif instr julianday lag last_value lead length like lower ltrim max min "
    "nullif printf rank replace round row_number rtrim sign strftime string_agg substr substring "
    "sum time total trim typeof unixepoch upper".split()
)


class ReadRefused(Exception):
    """The question was not allowed, or could not be answered. Safe to show to the person."""


class Reader:
    def __init__(self, database: str | Path, policy: Policy):
        self.database = Path(database)
        self.policy = policy

    def connect(self) -> closing[sqlite3.Connection]:
        db = sqlite3.connect(f"file:{self.database.as_posix()}?mode=ro", uri=True, isolation_level=None)
        db.execute("PRAGMA query_only = ON")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, MAX_VALUE)
        db.setlimit(sqlite3.SQLITE_LIMIT_SQL_LENGTH, MAX_SQL)
        db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        return closing(db)

    def query(self, role: Role, sql: str) -> dict[str, Any]:
        refusals: list[str] = []
        deadline = time.monotonic() + self.policy.seconds
        with self.connect() as db:
            db.set_authorizer(_guard(role, refusals))
            db.set_progress_handler(lambda: time.monotonic() > deadline, 1000)
            try:
                cursor = db.execute(sql)
                if cursor.description is None:
                    raise ReadRefused("Only a single SELECT question is allowed.")
                rows = cursor.fetchmany(self.policy.rows + 1)
                columns = [column[0] for column in cursor.description]
            except (sqlite3.Error, sqlite3.Warning, ValueError) as error:
                if refusals:
                    raise ReadRefused(refusals[0]) from error
                if "interrupted" in str(error):
                    raise ReadRefused("That question took too long, so it was stopped.") from error
                raise ReadRefused(f"SQLite could not run that: {error}") from error
        return {
            "columns": columns,
            "rows": [list(row) for row in rows[: self.policy.rows]],
            "more_rows": len(rows) > self.policy.rows,
        }

    def tables(self, role: Role) -> list[dict[str, Any]]:
        return [
            {
                "table": table,
                "can_read": sorted(role.read[table]),
                "can_ask_to_change": sorted(role.change.get(table, ())),
                "can_ask_to_add": sorted(role.add.get(table, ())),
            }
            for table in self.policy.tables
            if table in role.read
        ]

    def describe(self, role: Role, table: str) -> list[dict[str, Any]]:
        if table not in role.read:
            raise ReadRefused(f"Your role ({role.name}) has no table called {table!r}.")
        with self.connect() as db:
            rows = db.execute('SELECT name, type, "notnull" FROM pragma_table_info(?)', (table,)).fetchall()
        return [
            {"name": name, "type": kind, "required": bool(required)}
            for name, kind, required in rows
            if name in role.read[table]
        ]


def _guard(role: Role, refusals: list[str]):
    """SQLite calls this for everything a statement wants to touch, before it runs."""

    def refuse(reason: str) -> int:
        refusals.append(reason)
        return sqlite3.SQLITE_DENY

    def check(action: int, first: str | None, second: str | None, *_: Any) -> int:
        if action == sqlite3.SQLITE_SELECT:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ:
            if first not in role.read:
                return refuse(f"Your role ({role.name}) cannot read {first}.")
            # SQLite gives an empty column when only the rows are counted.
            if second and second not in role.read[first]:
                return refuse(f"Your role ({role.name}) cannot read {first}.{second}.")
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_FUNCTION:
            if (second or "").lower() in FUNCTIONS:
                return sqlite3.SQLITE_OK
            return refuse(f"The function {second} is not allowed.")
        return refuse("Only reading is allowed here. Use propose_change to ask for a change.")

    return check
