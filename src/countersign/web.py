"""The pages people use: signing an app in, approving changes, and reading the log.

Approval lives here, outside the chat, so no AI tool can reach it.
"""

from collections.abc import Awaitable, Callable
from datetime import datetime
from html import escape
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from mcp.server import MCPServer
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

from .auth import SignIn
from .changes import ChangeRefused, Changes
from .policy import Policy
from .store import Person, Store

COOKIE = "countersign"
WORKDAY = 8 * 3600
STYLE = (Path(__file__).parent / "style.css").read_text(encoding="utf-8")
Handler = Callable[[Request], Awaitable[Response]]


def add_pages(mcp: MCPServer, url: str, store: Store, policy: Policy, changes: Changes, sign_in: SignIn) -> None:
    def session(request: Request) -> Person | None:
        found = store.find("session", request.cookies.get(COOKIE, ""))
        person = store.person(found.person_id) if found else None
        return person if person and policy.role(person.role).approve else None

    def from_this_site(handler: Handler) -> Handler:
        """Refuses a form sent from any other website."""

        async def check(request: Request) -> Response:
            if request.headers.get("origin") != url:
                return message("That form did not come from this site.", 403)
            return await handler(request)

        return check

    @mcp.custom_route("/", methods=["GET"])
    async def home(request: Request) -> Response:
        return RedirectResponse("/approvals", 303)

    @mcp.custom_route("/style.css", methods=["GET"])
    async def style(request: Request) -> Response:
        return Response(STYLE, media_type="text/css")

    # Signing an app in

    @mcp.custom_route("/sign-in", methods=["GET"])
    async def show_sign_in(request: Request) -> Response:
        return sign_in_page(request.query_params.get("request", ""))

    def sign_in_page(token: str, error: str = "", status: int = 200) -> Response:
        waiting = store.find("sign-in", token)
        if waiting is None:
            return message("This sign-in link has been used or has run out. Start again from your app.", 400)
        back = urlsplit(waiting.data["params"]["redirect_uri"])
        body = f"""<div class="card narrow">
<h1>Let {escape(waiting.data["app"])} use the database as you?</h1>
<p>It will see what your role may see. It can ask for changes, but not make them.</p>
<p class="soft">You will be sent back to <strong>{escape(back.netloc)}</strong>. Stop here if you do not recognise it.</p>
{_error(error)}
<form method="post" action="/sign-in"><input type="hidden" name="request" value="{escape(token)}">
<label for="key">Your access key</label>
<input id="key" name="key" type="password" autocomplete="off" required autofocus>
<button class="yes">Allow</button></form></div>"""
        # Browsers also apply form-action to the redirect that follows, so the app's address is added.
        return page("Sign in", body, status, form_action=f"{back.scheme}://{back.netloc}")

    @mcp.custom_route("/sign-in", methods=["POST"])
    @from_this_site
    async def finish_sign_in(request: Request) -> Response:
        form = await request.form()
        token = str(form.get("request", ""))
        person = store.person_for_key(str(form.get("key", "")))
        if person is None:
            return sign_in_page(token, "That key is not right.", 403)
        back = sign_in.allow(token, person)
        return RedirectResponse(back, 303) if back else sign_in_page(token)

    # Signing an approver in

    def key_page(error: str = "", status: int = 401) -> Response:
        body = f"""<div class="card narrow"><h1>Approve changes</h1>
<p>Sign in to see what Claude has asked to change.</p>{_error(error)}
<form method="post" action="/session"><label for="key">Your access key</label>
<input id="key" name="key" type="password" autocomplete="off" required autofocus>
<button class="yes">Sign in</button></form></div>"""
        return page("Sign in", body, status)

    @mcp.custom_route("/session", methods=["POST"])
    @from_this_site
    async def start_session(request: Request) -> Response:
        person = store.person_for_key(str((await request.form()).get("key", "")))
        if person is None:
            return key_page("That key is not right.", 403)
        if not policy.role(person.role).approve:
            return key_page(f"Your role ({person.role}) cannot approve changes.", 403)
        response = RedirectResponse("/approvals", 303)
        response.set_cookie(COOKIE, store.issue("session", WORKDAY, {}, person.id), max_age=WORKDAY, httponly=True,
                            samesite="strict", secure=url.startswith("https:"))
        store.log(person.name, "open approvals", {}, "ok")
        return response

    @mcp.custom_route("/sign-out", methods=["POST"])
    @from_this_site
    async def end_session(request: Request) -> Response:
        with store.connect() as db:
            store.spend(request.cookies.get(COOKIE, ""), db)
        response = RedirectResponse("/approvals", 303)
        response.delete_cookie(COOKIE)
        return response

    # Deciding

    @mcp.custom_route("/approvals", methods=["GET"])
    async def show_approvals(request: Request) -> Response:
        person = session(request)
        if person is None:
            return key_page()
        waiting = changes.pending(person)
        recent = [entry for entry in store.entries() if entry["action"] in ("approve", "reject")][:10]
        cards = "".join(_card(item, item["asked_by"] != person.name or policy.own_requests) for item in waiting)
        decided = "".join(
            f"<tr><td>#{entry['detail']['request']}</td><td>{escape(entry['outcome'])}</td>"
            f"<td>{escape(entry['who'])}</td><td>{_time(entry['at'])}</td></tr>" for entry in recent)
        title = f"{len(waiting)} waiting for a decision" if waiting else "Nothing is waiting"
        promise = "<p class='soft'>None of these changes has been made yet.</p>" if waiting else ""
        body = f"<h1>{title}</h1>{promise}{cards}"
        if decided:
            body += ("<h2>Decided recently</h2><div class='scroll'><table><tr><th>Request</th><th>Result</th>"
                     f"<th>Decided by</th><th>When</th></tr>{decided}</table></div>")
        return page("Approvals", body, person=person)

    @mcp.custom_route("/approvals/{number:int}", methods=["POST"])
    @from_this_site
    async def decide(request: Request) -> Response:
        person = session(request)
        if person is None:
            return key_page()
        decision = (await request.form()).get("decision")
        if decision not in ("approve", "reject"):
            return message("Choose approve or reject.", 400)
        try:
            done = changes.decide(person, request.path_params["number"], approve=decision == "approve")
        except ChangeRefused as error:
            return message(str(error), 409)
        if done["problem"]:
            return message(f"Request {done['id']} was not applied. {done['problem']}", 409)
        return RedirectResponse("/approvals", 303)

    @mcp.custom_route("/log", methods=["GET"])
    async def show_log(request: Request) -> Response:
        person = session(request)
        if person is None:
            return key_page()
        rows = "".join(
            f"<tr><td>{_time(entry['at'])}</td><td>{escape(entry['who'])}</td><td>{escape(entry['action'])}</td>"
            f"<td>{escape(entry['outcome'])}</td>"
            f"<td class='detail'>{_detail(entry['detail'])}</td></tr>"
            for entry in store.entries())
        body = ("<h1>Log</h1><p class='soft'>Every question, request and decision, newest first.</p>"
                "<div class='scroll'><table class='log'><tr><th>When</th><th>Who</th><th>What</th><th>Result</th>"
                f"<th>Detail</th></tr>{rows}</table></div>")
        return page("Log", body, person=person)


def _card(request: dict[str, Any], may_decide: bool) -> str:
    adding = request["row"] is None
    title = f"Add to {request['table']}" if adding else f"Change {request['table']} row {request['row']}"
    rows = "".join(
        f"<tr><td>{escape(name)}</td><td class='was'>{'' if adding else _value(request['before'][name])}</td>"
        f"<td class='will'>{_value(value)}</td></tr>" for name, value in request["after"].items())
    buttons = (f"""<form method="post" action="/approvals/{request['id']}">
<button class="yes" name="decision" value="approve">Approve</button>
<button name="decision" value="reject">Reject</button></form>""" if may_decide
               else "<p class='soft'>You asked for this, so somebody else has to decide.</p>")
    return f"""<section class="card"><h3>#{request['id']} {escape(title)}</h3>
<p class="soft">Asked by {escape(request['asked_by'])} ({escape(request['asked_as'])}) at {_time(request['asked_at'])}</p>
<div class="scroll"><table><tr><th>Column</th><th>Now</th><th>After</th></tr>{rows}</table></div>
<p>Reason given: {escape(request['reason'])}</p>{buttons}</section>"""


def _time(at: str) -> str:
    when = datetime.fromisoformat(at)
    return f"{when.day} {when:%b %Y, %H:%M} UTC"


def _detail(detail: dict[str, Any]) -> str:
    def words(value: Any) -> str:
        if isinstance(value, dict):
            return ", ".join(f"{escape(str(name))}: {_value(item)}" for name, item in value.items())
        return _value(value)

    return "<br>".join(f"<b>{escape(name)}</b> {words(value)}" for name, value in detail.items() if value not in (None, {}))


def _value(value: Any) -> str:
    return "<span class='soft'>empty</span>" if value is None else escape(str(value))


def _error(text: str) -> str:
    return f'<p class="error" role="alert">{escape(text)}</p>' if text else ""


def message(text: str, status: int) -> Response:
    return page("Countersign", f'<div class="card narrow"><p>{escape(text)}</p>'
                               '<p><a href="/approvals">Back to approvals</a></p></div>', status)


def page(title: str, body: str, status: int = 200, person: Person | None = None, form_action: str = "") -> Response:
    menu = ""
    if person:
        menu = (f'<a href="/approvals">Approvals</a><a href="/log">Log</a><span class="soft">{escape(person.name)}</span>'
                '<form class="inline" method="post" action="/sign-out"><button>Sign out</button></form>')
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{escape(title)}</title>
<link rel="stylesheet" href="/style.css"></head>
<body><header><div><strong>Countersign</strong>{menu}</div></header><main>{body}</main></body></html>"""
    return HTMLResponse(html, status, headers={
        "Content-Security-Policy": f"default-src 'none'; style-src 'self'; form-action 'self' {form_action}; "
                                   "frame-ancestors 'none'; base-uri 'none'",
        "Cache-Control": "no-store",
        "Referrer-Policy": "same-origin",
        "X-Content-Type-Options": "nosniff",
    })
