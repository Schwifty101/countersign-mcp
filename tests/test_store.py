import sqlite3

import pytest

from countersign.store import StoreError


def test_a_key_opens_only_its_own_person(store):
    key = store.add_person("sam", "sales")
    person = store.person_for_key(key)
    assert (person.name, person.role) == ("sam", "sales")
    assert store.person_for_key(key + "x") is None


def test_the_key_itself_is_never_stored(store):
    key = store.add_person("sam", "sales")
    assert key.encode() not in store.path.read_bytes()


def test_two_people_cannot_share_a_name(store):
    store.add_person("sam", "sales")
    with pytest.raises(StoreError, match="sam"):
        store.add_person("sam", "manager")


def test_a_removed_person_is_locked_out(store):
    key = store.add_person("sam", "sales")
    person = store.person_for_key(key)
    store.remove_person("sam")
    assert store.person_for_key(key) is None
    assert store.person(person.id) is None


def test_removing_somebody_unknown_says_so(store):
    with pytest.raises(StoreError, match="nobody"):
        store.remove_person("nobody")


def test_the_log_keeps_who_what_and_outcome(store):
    store.log("sam", "read", {"sql": "SELECT 1"}, "ok")
    entry = store.entries()[0]
    assert (entry["who"], entry["action"], entry["outcome"]) == ("sam", "read", "ok")
    assert entry["detail"] == {"sql": "SELECT 1"} and entry["at"].endswith("Z")


@pytest.mark.parametrize("sql", ["UPDATE log SET who = 'max'", "DELETE FROM log", "INSERT OR REPLACE INTO log SELECT 1, at, 'max', action, detail, outcome FROM log"])
def test_log_entries_cannot_be_edited_or_removed(store, sql):
    store.log("sam", "read", {}, "ok")
    with store.connect() as db, pytest.raises(sqlite3.IntegrityError, match="log"):
        db.execute(sql)
