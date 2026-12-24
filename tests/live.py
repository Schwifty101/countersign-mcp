"""Runs the real server on a real port and connects to it the way Claude does."""

import re
import socket
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlsplit

import httpx2
import uvicorn
from mcp import Client
from mcp.client.auth import OAuthClientProvider
from mcp.client.auth.oauth2 import AuthorizationCodeResult
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientMetadata

from countersign.server import create_app
from countersign.store import Store

CALLBACK = "http://localhost:8765/callback"
ROLES = {"sam": "sales", "fran": "finance", "mia": "manager", "max": "manager"}


class Memory:
    """Where the test client keeps its tokens."""

    def __init__(self):
        self.tokens = self.client = None

    async def get_tokens(self):
        return self.tokens

    async def set_tokens(self, tokens):
        self.tokens = tokens

    async def get_client_info(self):
        return self.client

    async def set_client_info(self, client):
        self.client = client


@dataclass
class Live:
    url: str
    store: Store
    keys: dict[str, str] = field(default_factory=dict)

    def browser(self) -> httpx2.Client:
        return httpx2.Client(base_url=self.url, headers={"Origin": self.url})

    @contextmanager
    def approver(self, name: str = "mia"):
        with self.browser() as browser:
            response = browser.post("/session", data={"key": self.keys[name]})
            assert response.status_code == 303, response.text
            yield browser

    def sign_in(self, authorize_url: str, key: str) -> httpx2.Response:
        """What a person does in the browser: open the link, paste their key, press Allow."""
        with self.browser() as browser:
            page = browser.get(authorize_url, follow_redirects=True)
            token = re.search(r'name="request" value="([^"]+)"', page.text).group(1)
            return browser.post("/sign-in", data={"request": token, "key": key})

    @asynccontextmanager
    async def claude(self, name: str, memory: Memory | None = None):
        """The official MCP client, going through the whole sign-in as the named person."""
        landed = {}

        async def open_browser(url):
            landed["at"] = self.sign_in(url, self.keys[name]).headers["location"]

        async def wait_for_callback():
            answer = parse_qs(urlsplit(landed["at"]).query)
            return AuthorizationCodeResult(**{k: answer[k][0] for k in ("code", "state", "iss") if k in answer})

        metadata = OAuthClientMetadata(client_name="Test client", redirect_uris=[CALLBACK])
        auth = OAuthClientProvider(f"{self.url}/mcp", metadata, memory or Memory(), open_browser, wait_for_callback)
        async with httpx2.AsyncClient(auth=auth) as http, \
                Client(streamable_http_client(f"{self.url}/mcp", http_client=http)) as client:
            yield client


@contextmanager
def running(business, control, policy):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        store = Store(control)
        live = Live(url, store, {name: store.add_person(name, role) for name, role in ROLES.items()})
        app = create_app(business, control, policy, url)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        while not server.started:
            assert thread.is_alive(), "the server did not start"
            time.sleep(0.01)
        try:
            yield live
        finally:
            server.should_exit = True
            thread.join()
