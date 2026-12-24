"""Reads policy.toml: who can see, change, add and approve what."""

import sqlite3
import tomllib
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

Columns = dict[str, frozenset[str]]


class PolicyError(Exception):
    """The policy file is wrong, or somebody asked for a role it does not have."""


@dataclass(frozen=True)
class Role:
    name: str
    read: Columns = field(default_factory=dict)
    change: Columns = field(default_factory=dict)
    add: Columns = field(default_factory=dict)
    approve: bool = False


@dataclass(frozen=True)
class Policy:
    tables: dict[str, str]  # table name -> the column that identifies a row
    roles: dict[str, Role]
    rows: int = 100
    seconds: float = 2
    own_requests: bool = False
    redirect_hosts: tuple[str, ...] = ("localhost", "127.0.0.1")

    @classmethod
    def load(cls, path: str | Path) -> "Policy":
        try:
            data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as error:
            raise PolicyError(f"Could not read {path}: {error}") from error
        _only(data, {"limits", "approval", "sign_in", "tables", "roles"}, "the policy file")
        limits, approval, sign_in = (data.get(k, {}) for k in ("limits", "approval", "sign_in"))
        _only(limits, {"rows", "seconds"}, "[limits]")
        _only(approval, {"own_requests"}, "[approval]")
        _only(sign_in, {"redirect_hosts"}, "[sign_in]")
        tables = data.get("tables", {})
        roles = {name: _role(name, body, tables) for name, body in data.get("roles", {}).items()}
        extra = {**limits, **approval}
        if "redirect_hosts" in sign_in:
            extra["redirect_hosts"] = tuple(sign_in["redirect_hosts"])
        return cls(tables=tables, roles=roles, **extra)

    def role(self, name: str) -> Role:
        try:
            return self.roles[name]
        except KeyError:
            raise PolicyError(f"There is no role called {name!r} in the policy file.") from None

    def check_against(self, database: str | Path) -> None:
        """Stop at start-up if the policy names something the database does not have."""
        with closing(sqlite3.connect(f"file:{Path(database).as_posix()}?mode=ro", uri=True)) as db:
            for table, key in self.tables.items():
                real = {row[0] for row in db.execute("SELECT name FROM pragma_table_info(?)", (table,))}
                named = {key}.union(*(rule.get(table, frozenset()) for role in self.roles.values()
                                      for rule in (role.read, role.change, role.add)))
                if missing := sorted(named - real):
                    raise PolicyError(f"The database has no {table}.{missing[0]}, but the policy names it.")


def _role(name: str, body: dict, tables: dict[str, str]) -> Role:
    _only(body, {"read", "change", "add", "approve"}, f"[roles.{name}]")
    rules = {}
    for kind in ("read", "change", "add"):
        rules[kind] = {table: frozenset(columns) for table, columns in body.get(kind, {}).items()}
        for table, columns in rules[kind].items():
            if table not in tables:
                raise PolicyError(f"Role {name} names {table}, which is not under [tables].")
            if kind != "read" and tables[table] in columns:
                raise PolicyError(f"Role {name} may not {kind} {table}.{tables[table]}: it identifies the row.")
    for table, columns in rules["change"].items():
        if hidden := sorted(columns - rules["read"].get(table, frozenset())):
            raise PolicyError(f"Role {name} may change {table}.{hidden[0]} but not read it.")
    return Role(name=name, approve=body.get("approve", False) is True, **rules)


def _only(given: dict, allowed: set[str], where: str) -> None:
    if unknown := sorted(set(given) - allowed):
        raise PolicyError(f"{where} has an unknown setting: {unknown[0]}")
