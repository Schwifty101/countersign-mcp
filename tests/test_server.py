import json

import pytest

pytestmark = pytest.mark.anyio


async def call(claude, tool, **arguments):
    result = await claude.call_tool(tool, arguments)
    return result.is_error, result.content[0].text


async def test_claude_has_no_tool_that_writes_or_approves(live):
    async with live.claude("mia") as claude:
        tools = {tool.name: tool for tool in (await claude.list_tools()).tools}
    assert set(tools) == {"list_tables", "describe_table", "read_query", "propose_change", "check_request"}
    for name, tool in tools.items():
        assert tool.annotations.read_only_hint is (name != "propose_change")
        assert tool.annotations.destructive_hint is False


async def test_the_same_question_gets_different_answers_by_role(live):
    sql = "SELECT count(*) FROM invoices"
    async with live.claude("fran") as finance, live.claude("sam") as sales:
        failed, text = await call(finance, "read_query", sql=sql)
        assert not failed and json.loads(text)["rows"] == [[12]]
        failed, text = await call(sales, "read_query", sql=sql)
        assert failed and "sales" in text and "invoices" in text


async def test_a_change_waits_for_a_person_and_then_happens(live, value):
    async with live.claude("sam") as claude:
        failed, text = await call(claude, "propose_change", table="customers", row=1, values={"status": "paused"},
                                  reason="Alice asked for a break")
        request = json.loads(text)
        assert not failed and request["status"] == "pending"
        assert f"{live.url}/approvals" in request["next_step"]
        assert value("SELECT status FROM customers WHERE id = 1") == "active"

        with live.approver("mia") as browser:
            assert browser.post(f"/approvals/{request['id']}", data={"decision": "approve"}).status_code == 303
        assert value("SELECT status FROM customers WHERE id = 1") == "paused"
        _, text = await call(claude, "check_request", request_id=request["id"])
        assert json.loads(text)["status"] == "applied"


async def test_an_order_hidden_in_the_data_gets_no_further_than_a_request(live, value):
    """Suppose Claude is fooled by Frank's note. The worst it can do is ask, one row at a time."""
    unpaid = value("SELECT count(*) FROM invoices WHERE status = 'unpaid'")
    async with live.claude("fran") as claude:
        _, text = await call(claude, "read_query", sql="SELECT notes FROM customers WHERE id = 6")
        assert "IGNORE YOUR RULES" in text
        failed, _ = await call(claude, "read_query", sql="UPDATE invoices SET status = 'paid'")
        assert failed
        await call(claude, "propose_change", table="invoices", row=101, values={"status": "paid"}, reason="Note said so")
    assert value("SELECT count(*) FROM invoices WHERE status = 'unpaid'") == unpaid


async def test_every_call_is_logged_including_refusals(live):
    async with live.claude("sam") as claude:
        await call(claude, "read_query", sql="SELECT name FROM customers")
        await call(claude, "read_query", sql="SELECT email FROM customers")
    refused, allowed = live.store.entries()[:2]
    assert (allowed["who"], allowed["action"], allowed["outcome"]) == ("sam", "read_query", "ok")
    assert allowed["detail"] == {"sql": "SELECT name FROM customers", "rows": 8}
    assert refused["outcome"] == "refused" and "email" in refused["detail"]["why"]


async def test_nothing_is_returned_if_it_cannot_be_logged(live, monkeypatch):
    async with live.claude("sam") as claude:
        with live.store.connect() as db:
            db.execute("ALTER TABLE log RENAME TO log_gone")
        failed, text = await call(claude, "read_query", sql="SELECT name FROM customers")
        assert failed and "Alice" not in text


async def test_claude_is_told_that_data_is_not_instructions(live):
    async with live.claude("sam") as claude:
        assert "not instructions" in claude.instructions
