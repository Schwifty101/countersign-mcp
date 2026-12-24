import time

import httpx2
import pytest
from live import CALLBACK, Memory

from countersign.store import hashed

CALL = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
HEADERS = {"Accept": "application/json, text/event-stream"}


def register(live, redirect=CALLBACK, name="Test client"):
    return httpx2.post(f"{live.url}/register", json={"client_name": name, "redirect_uris": [redirect]})


def authorize_url(live, client, redirect=CALLBACK):
    query = {"client_id": client["client_id"], "redirect_uri": redirect, "response_type": "code", "state": "s",
             "code_challenge": "x" * 43, "code_challenge_method": "S256", "resource": f"{live.url}/mcp"}
    return str(httpx2.URL(f"{live.url}/authorize", params=query))


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer made-up"}])
def test_nobody_gets_in_without_signing_in(live, headers):
    response = httpx2.post(f"{live.url}/mcp", json=CALL, headers={**HEADERS, **headers})
    assert response.status_code == 401
    assert "resource_metadata" in response.headers["www-authenticate"]


@pytest.mark.anyio
async def test_a_person_can_sign_in_with_their_key(live):
    async with live.claude("sam") as claude:
        assert "read_query" in {tool.name for tool in (await claude.list_tools()).tools}


def test_a_wrong_key_is_turned_away(live):
    response = live.sign_in(authorize_url(live, register(live).json()), "cs_wrong")
    assert response.status_code == 403 and "location" not in response.headers


def test_an_app_that_sends_people_elsewhere_cannot_register(live):
    for redirect in ("https://evil.example/callback", "http://claude.ai/callback", "https://claude.ai.evil.example/x",
                     "javascript:alert(1)"):
        assert register(live, redirect).status_code == 400, redirect


def test_claude_and_chatgpt_can_register(live):
    for redirect in ("https://claude.ai/api/mcp/auth_callback", "https://chatgpt.com/connector/oauth/abc"):
        assert register(live, redirect).status_code == 201


def test_the_sign_in_page_shows_where_access_is_going_and_escapes_the_app_name(live):
    client = register(live, "https://claude.ai/api/mcp/auth_callback", "<script>alert(1)</script>").json()
    page = httpx2.get(authorize_url(live, client, "https://claude.ai/api/mcp/auth_callback"), follow_redirects=True)
    assert "claude.ai" in page.text
    assert "<script>" not in page.text and "&lt;script&gt;" in page.text


def test_a_sign_in_page_works_once(live):
    url = authorize_url(live, register(live).json())
    with live.browser() as browser:
        page = browser.get(url, follow_redirects=True)
        token = page.text.split('name="request" value="')[1].split('"')[0]
        form = {"request": token, "key": live.keys["sam"]}
        assert browser.post("/sign-in", data=form).status_code == 303
        assert browser.post("/sign-in", data=form).status_code == 400


def test_the_sign_in_form_cannot_be_posted_from_another_site(live):
    with live.browser() as browser:
        page = browser.get(authorize_url(live, register(live).json()), follow_redirects=True)
        token = page.text.split('name="request" value="')[1].split('"')[0]
        response = browser.post("/sign-in", data={"request": token, "key": live.keys["sam"]},
                                headers={"Origin": "https://evil.example"})
        assert response.status_code == 403


@pytest.mark.anyio
async def test_tokens_are_stored_only_as_hashes_and_replaced_on_refresh(live):
    memory = Memory()
    async with live.claude("sam", memory):
        pass
    file = live.store.path.read_bytes()
    assert memory.tokens.access_token.encode() not in file and memory.tokens.refresh_token.encode() not in file
    form = {"grant_type": "refresh_token", "refresh_token": memory.tokens.refresh_token,
            "client_id": memory.client.client_id, "client_secret": memory.client.client_secret}
    first = httpx2.post(f"{live.url}/token", data=form)
    assert first.status_code == 200 and first.json()["access_token"] != memory.tokens.access_token
    assert httpx2.post(f"{live.url}/token", data=form).status_code == 400
    old = httpx2.post(f"{live.url}/mcp", json=CALL,
                      headers={**HEADERS, "Authorization": f"Bearer {memory.tokens.access_token}"})
    assert old.status_code == 401


async def signed_in(live, name="sam"):
    memory = Memory()
    async with live.claude(name, memory):
        pass
    return {**HEADERS, "Authorization": f"Bearer {memory.tokens.access_token}"}, memory


@pytest.mark.anyio
async def test_removing_a_person_cuts_off_their_claude_at_once(live):
    headers, _ = await signed_in(live)
    live.store.remove_person("sam")
    assert httpx2.post(f"{live.url}/mcp", json=CALL, headers=headers).status_code == 401


@pytest.mark.anyio
async def test_access_runs_out(live):
    headers, memory = await signed_in(live)
    with live.store.connect() as db:
        lasts = db.execute("SELECT expires_at FROM secrets WHERE hash = ?",
                           (hashed(memory.tokens.access_token),)).fetchone()[0] - time.time()
        assert 3500 < lasts <= 3600
        db.execute("UPDATE secrets SET expires_at = 1")
    assert httpx2.post(f"{live.url}/mcp", json=CALL, headers=headers).status_code == 401


@pytest.mark.anyio
async def test_signing_in_is_logged(live):
    await signed_in(live)
    entry = live.store.entries()[0]
    assert (entry["who"], entry["action"]) == ("sam", "connect") and entry["detail"]["app"] == "Test client"
