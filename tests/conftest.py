import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

import countersign
from countersign.changes import Changes
from countersign.policy import Policy
from countersign.reader import Reader
from countersign.sample import create_sample
from countersign.store import Store
from live import running

POLICY = Path(countersign.__file__).parent / "policy.toml"


@pytest.fixture
def business(tmp_path):
    path = tmp_path / "business.db"
    create_sample(path)
    return path


@pytest.fixture
def policy():
    return Policy.load(POLICY)


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "control.db")


@pytest.fixture
def people(store):
    """One signed-up person per role, plus a second manager."""
    roles = {"sam": "sales", "fran": "finance", "mia": "manager", "max": "manager"}
    return {name: store.person_for_key(store.add_person(name, role)) for name, role in roles.items()}


@pytest.fixture
def changes(store, business, policy):
    return Changes(store, Reader(business, policy), policy)


@pytest.fixture
def value(business):
    """Look straight into the business database, past every rule."""

    def look(sql):
        with closing(sqlite3.connect(business)) as db:
            return db.execute(sql).fetchone()[0]

    return look


@pytest.fixture
def live(tmp_path, business, policy):
    with running(business, tmp_path / "control.db", policy) as server:
        yield server


@pytest.fixture
def anyio_backend():
    return "asyncio"
