import re

import pytest

from countersign.changes import Changes
from countersign.reader import Reader


@pytest.fixture
def ask(live, business, policy):
    changes = Changes(live.store, Reader(business, policy), policy)

    def ask(name="sam", note="Call back in May"):
        return changes.propose(live.store.person_for_key(live.keys[name]), "customers", {"notes": note}, "Update", row=1)

    return ask


def test_the_page_shows_nothing_without_a_key(live, ask):
    ask()
    with live.browser() as browser:
        for path in ("/approvals", "/log"):
            page = browser.get(path)
            assert page.status_code == 401 and "Call back" not in page.text


@pytest.mark.parametrize("key", ["cs_wrong", ""])
def test_a_wrong_key_does_not_open_the_page(live, key):
    with live.browser() as browser:
        response = browser.post("/session", data={"key": key})
        assert response.status_code == 403 and "set-cookie" not in response.headers


def test_a_person_who_cannot_approve_is_turned_away(live):
    with live.browser() as browser:
        response = browser.post("/session", data={"key": live.keys["sam"]})
        assert response.status_code == 403 and "set-cookie" not in response.headers


def test_an_approver_sees_who_wants_what_and_why(live, ask):
    ask()
    with live.approver() as browser:
        page = browser.get("/approvals").text
    for words in ("sam", "customers", "notes", "Prefers deliveries before 9am.", "Call back in May", "Update"):
        assert words in page


def test_data_cannot_put_code_on_the_page(live, ask):
    ask(note="<img src=x onerror=alert(1)>")
    with live.approver() as browser:
        response = browser.get("/approvals")
    assert "<img" not in response.text and "&lt;img" in response.text
    assert "default-src 'none'" in response.headers["content-security-policy"]


def test_rejecting_leaves_the_data_alone(live, ask, value):
    request = ask()
    with live.approver() as browser:
        assert browser.post(f"/approvals/{request['id']}", data={"decision": "reject"}).status_code == 303
        assert "rejected" in browser.get("/approvals").text
    assert value("SELECT notes FROM customers WHERE id = 1") == "Prefers deliveries before 9am."


def test_a_decision_must_come_from_the_page_itself(live, ask, value):
    request = ask()
    with live.approver() as browser:
        for origin in ("https://evil.example", "null"):
            response = browser.post(f"/approvals/{request['id']}", data={"decision": "approve"}, headers={"Origin": origin})
            assert response.status_code == 403
        del browser.headers["Origin"]
        assert browser.post(f"/approvals/{request['id']}", data={"decision": "approve"}).status_code == 403
    assert value("SELECT notes FROM customers WHERE id = 1") == "Prefers deliveries before 9am."


def test_a_decision_needs_a_session_and_a_clear_answer(live, ask, value):
    request = ask()
    with live.browser() as browser:
        assert browser.post(f"/approvals/{request['id']}", data={"decision": "approve"}).status_code == 401
    with live.approver() as browser:
        assert browser.post(f"/approvals/{request['id']}", data={"decision": "maybe"}).status_code == 400
    assert value("SELECT notes FROM customers WHERE id = 1") == "Prefers deliveries before 9am."


def test_an_approvers_own_request_has_no_approve_button(live, ask):
    ask("mia")
    with live.approver("mia") as browser:
        page = browser.get("/approvals").text
        assert "Call back in May" in page and 'value="approve"' not in page
    with live.approver("max") as browser:
        assert 'value="approve"' in browser.get("/approvals").text


def test_a_decision_that_comes_too_late_is_explained(live, ask):
    request = ask()
    with live.approver() as first, live.approver("max") as second:
        first.post(f"/approvals/{request['id']}", data={"decision": "reject"})
        response = second.post(f"/approvals/{request['id']}", data={"decision": "approve"})
        assert response.status_code == 409 and "already rejected" in response.text


def test_the_cookie_is_locked_down_and_signing_out_ends_it(live):
    with live.browser() as browser:
        cookie = browser.post("/session", data={"key": live.keys["mia"]}).headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie
        saved = dict(browser.cookies)
        browser.post("/sign-out")
        browser.cookies.update(saved)
        assert browser.get("/approvals").status_code == 401


def test_a_removed_approver_loses_the_page(live):
    with live.approver() as browser:
        live.store.remove_person("mia")
        assert browser.get("/approvals").status_code == 401


def test_the_log_page_shows_decisions(live, ask):
    request = ask()
    with live.approver() as browser:
        browser.post(f"/approvals/{request['id']}", data={"decision": "approve"})
        page = browser.get("/log").text
    assert "approve" in page and "applied" in page and "Call back in May" in page


def test_times_and_details_read_as_plain_words(live, ask):
    request = ask()
    with live.approver() as browser:
        waiting = browser.get("/approvals").text
        browser.post(f"/approvals/{request['id']}", data={"decision": "approve"})
        log = browser.get("/log").text
    a_time = r"\d{1,2} [A-Z][a-z]{2} \d{4}, \d{2}:\d{2} UTC"
    assert re.search(a_time, waiting) and re.search(a_time, log)
    assert not re.search(r"\d{2}T\d{2}:", waiting + log)
    assert "<b>after</b> notes: Call back in May" in log


def test_only_waiting_changes_are_called_not_made(live, ask):
    not_made = "None of these changes has been made yet."
    request = ask()
    with live.approver() as browser:
        assert not_made in browser.get("/approvals").text
        browser.post(f"/approvals/{request['id']}", data={"decision": "approve"})
        assert not_made not in browser.get("/approvals").text
