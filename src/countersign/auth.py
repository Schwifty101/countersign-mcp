"""Sign-in for AI apps: OAuth 2.1, one person at a time, with the key they were given.

The MCP SDK handles the protocol (metadata, registration, PKCE, token requests). This file
decides who may have a token. For a company that already signs in with Google or Microsoft,
swap it for the SDK's TokenVerifier.
"""

import secrets
from urllib.parse import urlsplit

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    OAuthAuthorizationServerProvider,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from .store import Person, Secret, Store

SCOPE = "database"
MINUTE, HOUR, DAY = 60, 3600, 86400
LOCAL = ("localhost", "127.0.0.1")


class SignIn(OAuthAuthorizationServerProvider[AuthorizationCode, RefreshToken, AccessToken]):
    def __init__(self, store: Store, url: str, redirect_hosts: tuple[str, ...]):
        self.store = store
        self.url = url
        self.redirect_hosts = redirect_hosts

    # Apps

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        with self.store.connect() as db:
            row = db.execute("SELECT data FROM clients WHERE id = ?", (client_id,)).fetchone()
        return OAuthClientInformationFull.model_validate_json(row["data"]) if row else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        for uri in client_info.redirect_uris or []:
            parts = urlsplit(str(uri))
            safe = parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOCAL)
            if not safe or parts.hostname not in self.redirect_hosts:
                raise RegistrationError("invalid_redirect_uri", "This server does not allow that return address.")
        with self.store.connect() as db:
            db.execute("INSERT INTO clients VALUES (?, ?)", (client_info.client_id, client_info.model_dump_json()))

    # The sign-in page

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        data = {"client_id": client.client_id, "app": client.client_name or "An app",
                "params": params.model_dump(mode="json")}
        return f"{self.url}/sign-in?request={self.store.issue('sign-in', 10 * MINUTE, data)}"

    def allow(self, request: str, person: Person) -> str | None:
        """The person said yes: returns the address that takes them back to the app."""
        waiting = self.store.find("sign-in", request)
        if waiting is None:
            return None
        params = AuthorizationParams.model_validate(waiting.data["params"])
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self.store.spend(request, db):
                return None
            code = self.store.issue("code", MINUTE, waiting.data, person.id, secrets.token_hex(8), db)
            self.store.write_log(db, person.name, "connect", {"app": waiting.data["app"]}, "ok")
            db.execute("COMMIT")
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state, iss=self.url)

    # Tokens

    async def load_authorization_code(self, client: OAuthClientInformationFull,
                                      authorization_code: str) -> AuthorizationCode | None:
        found = self.store.find("code", authorization_code)
        if found is None or found.data["client_id"] != client.client_id:
            return None
        return AuthorizationCode(code=authorization_code, scopes=[SCOPE], expires_at=found.expires_at,
                                 subject=str(found.person_id),
                                 **{k: v for k, v in found.data["params"].items() if k not in ("state", "scopes")},
                                 client_id=client.client_id)

    async def exchange_authorization_code(self, client: OAuthClientInformationFull,
                                          authorization_code: AuthorizationCode) -> OAuthToken:
        return self._swap("code", authorization_code.code)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        found = self.store.find("refresh", refresh_token)
        if found is None or found.data["client_id"] != client.client_id:
            return None
        return RefreshToken(token=refresh_token, **self._claims(found))

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken,
                                     scopes: list[str]) -> OAuthToken:
        return self._swap("refresh", refresh_token.token)

    def _swap(self, kind: str, secret: str) -> OAuthToken:
        """Trades a code or refresh token for a fresh pair. Each can be traded once."""
        found = self.store.find(kind, secret)
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if found is None or not self.store.spend(secret, db):
                raise TokenError("invalid_grant", "That sign-in has already been used or has run out.")
            db.execute("DELETE FROM secrets WHERE family = ?", (found.family,))
            resource = found.data["params"]["resource"] if kind == "code" else found.data["resource"]
            data = {"client_id": found.data["client_id"], "resource": resource}
            access = self.store.issue("access", HOUR, data, found.person_id, found.family, db)
            refresh = self.store.issue("refresh", 30 * DAY, data, found.person_id, found.family, db)
            db.execute("COMMIT")
        return OAuthToken(access_token=access, refresh_token=refresh, expires_in=HOUR, scope=SCOPE)

    async def load_access_token(self, token: str) -> AccessToken | None:
        found = self.store.find("access", token)
        return AccessToken(token=token, **self._claims(found)) if found else None

    def _claims(self, found: Secret) -> dict:
        return {"client_id": found.data["client_id"], "scopes": [SCOPE], "expires_at": found.expires_at,
                "resource": found.data["resource"], "subject": str(found.person_id)}

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        kind = "access" if isinstance(token, AccessToken) else "refresh"
        if found := self.store.find(kind, token.token):
            self.store.end_family(found.family)
