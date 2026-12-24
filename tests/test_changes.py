import sqlite3
from contextlib import closing

import pytest

from countersign.changes import ChangeRefused


def pause_alice(changes, person):
    return changes.propose(person, "customers", {"status": "paused"}, "Alice asked for a break", row=1)


def test_asking_changes_nothing(changes, people, value):
    request = pause_alice(changes, people["sam"])
    assert request["status"] == "pending"
    assert request["before"] == {"status": "active"} and request["after"] == {"status": "paused"}
    assert value("SELECT status FROM customers WHERE id = 1") == "active"


def test_an_approved_change_is_applied(changes, people, value):
    request = pause_alice(changes, people["sam"])
    assert changes.decide(people["mia"], request["id"], approve=True)["status"] == "applied"
    assert value("SELECT status FROM customers WHERE id = 1") == "paused"


def test_only_the_named_row_changes(changes, people, value):
    paused = value("SELECT count(*) FROM customers WHERE status = 'paused'")
    changes.decide(people["mia"], pause_alice(changes, people["sam"])["id"], approve=True)
    assert value("SELECT count(*) FROM customers WHERE status = 'paused'") == paused + 1


def test_a_rejected_change_is_never_applied(changes, people, value):
    request = pause_alice(changes, people["sam"])
    assert changes.decide(people["mia"], request["id"], approve=False)["status"] == "rejected"
    with pytest.raises(ChangeRefused, match="rejected"):
        changes.decide(people["mia"], request["id"], approve=True)
    assert value("SELECT status FROM customers WHERE id = 1") == "active"


def test_a_request_cannot_be_approved_twice(changes, people):
    request = changes.propose(people["sam"], "customers", {"name": "Ivy Cole"}, "New lead")
    changes.decide(people["mia"], request["id"], approve=True)
    with pytest.raises(ChangeRefused, match="applied"):
        changes.decide(people["max"], request["id"], approve=True)


def test_somebody_without_approval_rights_cannot_decide(changes, people, value):
    request = pause_alice(changes, people["sam"])
    for name in ("sam", "fran"):
        with pytest.raises(ChangeRefused, match="approve"):
            changes.decide(people[name], request["id"], approve=True)
    assert value("SELECT status FROM customers WHERE id = 1") == "active"


def test_a_manager_cannot_approve_their_own_request(changes, people):
    request = pause_alice(changes, people["mia"])
    with pytest.raises(ChangeRefused, match="own"):
        changes.decide(people["mia"], request["id"], approve=True)
    assert changes.decide(people["max"], request["id"], approve=True)["status"] == "applied"


@pytest.mark.parametrize("table, values, row", [
    ("customers", {"email": "x@example.com"}, 1),
    ("customers", {"name": "Someone Else"}, 1),
    ("customers", {"id": 99}, 1),
    ("customers", {"status": "paused", "email": "x@example.com"}, 1),
    ("invoices", {"status": "paid"}, 101),
    ("staff_pay", {"salary": 1}, 1),
    ("orders", {"item": "Desk lamp"}, None),
    ("customers", {'status" = "paused", "email': "x"}, 1),
    ("customers", {}, 1),
])
def test_a_role_cannot_ask_for_more_than_the_policy_allows(changes, people, table, values, row):
    with pytest.raises(ChangeRefused):
        changes.propose(people["sam"], table, values, "please", row=row)


@pytest.mark.parametrize("values, message", [
    ({"status": "gone"}, "status"),
    ({"status": None}, "status"),
    ({"status": "active"}, "already"),
])
def test_a_value_the_database_would_reject_is_refused_straight_away(changes, people, values, message):
    with pytest.raises(ChangeRefused, match=message):
        changes.propose(people["sam"], "customers", values, "please", row=1)


def test_text_in_a_number_column_is_refused(changes, people):
    with pytest.raises(ChangeRefused, match="number"):
        changes.propose(people["mia"], "orders", {"quantity": "lots"}, "please", row=1)


def test_a_missing_row_is_refused(changes, people):
    with pytest.raises(ChangeRefused, match="999"):
        changes.propose(people["sam"], "customers", {"status": "paused"}, "please", row=999)


@pytest.mark.parametrize("reason", ["", "   ", "x" * 501])
def test_a_short_reason_is_required(changes, people, reason):
    with pytest.raises(ChangeRefused, match="reason"):
        changes.propose(people["sam"], "customers", {"status": "paused"}, reason, row=1)


def test_asking_again_gives_the_same_request_back(changes, people):
    assert pause_alice(changes, people["sam"])["id"] == pause_alice(changes, people["sam"])["id"]
    assert len(changes.pending(people["mia"])) == 1


def test_one_person_cannot_flood_the_approver(changes, people):
    for number in range(20):
        changes.propose(people["sam"], "customers", {"name": f"Lead {number}"}, "New lead")
    with pytest.raises(ChangeRefused, match="20"):
        changes.propose(people["sam"], "customers", {"name": "One more"}, "New lead")


def test_a_new_row_is_added_after_approval(changes, people, value):
    request = changes.propose(people["sam"], "customers", {"name": "Ivy Cole", "city": "Perth"}, "New lead")
    assert request["row"] is None
    done = changes.decide(people["mia"], request["id"], approve=True)
    assert value(f"SELECT name FROM customers WHERE id = {done['row']}") == "Ivy Cole"


def test_a_change_goes_out_of_date_if_the_row_moved_on(changes, people, business, value):
    request = changes.propose(people["sam"], "customers", {"notes": "New note"}, "Update", row=1)
    with closing(sqlite3.connect(business)) as db, db:
        db.execute("UPDATE customers SET notes = 'Edited by hand' WHERE id = 1")
    done = changes.decide(people["mia"], request["id"], approve=True)
    assert done["status"] == "out of date"
    assert value("SELECT notes FROM customers WHERE id = 1") == "Edited by hand"


def test_a_change_the_database_refuses_at_the_last_step_is_marked_failed(changes, people, business, value):
    with closing(sqlite3.connect(business)) as db, db:
        db.execute("CREATE UNIQUE INDEX one_name ON customers(name)")
    before = value("SELECT count(*) FROM customers")
    request = changes.propose(people["sam"], "customers", {"name": "Alice Moreau"}, "New lead")
    assert changes.decide(people["mia"], request["id"], approve=True)["status"] == "failed"
    assert value("SELECT count(*) FROM customers") == before


def test_the_change_and_its_log_entry_land_together(changes, people, store, value, monkeypatch):
    request = pause_alice(changes, people["sam"])

    def broken(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(store, "write_log", broken)
    with pytest.raises(OSError):
        changes.decide(people["mia"], request["id"], approve=True)
    assert value("SELECT status FROM customers WHERE id = 1") == "active"


def test_every_decision_is_logged_with_before_and_after(changes, people, store):
    changes.decide(people["mia"], pause_alice(changes, people["sam"])["id"], approve=True)
    entry = store.entries()[0]
    assert (entry["who"], entry["action"], entry["outcome"]) == ("mia", "approve", "applied")
    assert entry["detail"]["asked_by"] == "sam"
    assert entry["detail"]["before"] == {"status": "active"}
    assert entry["detail"]["after"] == {"status": "paused"}


def test_people_see_only_their_own_requests(changes, people):
    request = pause_alice(changes, people["sam"])
    assert changes.get(people["sam"], request["id"])["status"] == "pending"
    with pytest.raises(ChangeRefused, match="no request"):
        changes.get(people["fran"], request["id"])


def test_an_approver_never_sees_columns_their_role_cannot_read(store, business, tmp_path):
    from countersign.changes import Changes
    from countersign.policy import Policy
    from countersign.reader import Reader

    path = tmp_path / "p.toml"
    path.write_text(
        '[tables]\ncustomers = "id"\n'
        '[roles.asks.read]\ncustomers = ["id", "phone"]\n[roles.asks.change]\ncustomers = ["phone"]\n'
        '[roles.boss]\napprove = true\n[roles.boss.read]\ncustomers = ["id"]\n'
    )
    policy = Policy.load(path)
    changes = Changes(store, Reader(business, policy), policy)
    asker = store.person_for_key(store.add_person("ann", "asks"))
    boss = store.person_for_key(store.add_person("bo", "boss"))
    request = changes.propose(asker, "customers", {"phone": "555-9999"}, "New number", row=1)
    assert changes.pending(boss) == []
    with pytest.raises(ChangeRefused, match="no request"):
        changes.decide(boss, request["id"], approve=True)
