"""Sign-in for apps that need OAuth, such as ChatGPT.

The app sends the user to /login, the user pastes their API key once, and the app
receives its own tokens. The app never sees the API key.
"""

import hashlib
import html
import json
import secrets

import asyncpg
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    AuthorizeError,
    RefreshToken,
    RegistrationError,
    TokenError,
    construct_redirect_uri,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

from .config import Settings

SCOPES = ["context", "offline_access"]
PENDING_SECONDS = 10 * 60
CODE_SECONDS = 5 * 60
ACCESS_SECONDS = 60 * 60
REFRESH_SECONDS = 60 * 24 * 60 * 60


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class OAuthProvider:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.pool: asyncpg.Pool | None = None  # set at startup
        self.redirect_hosts = {
            h.strip() for h in settings.allowed_redirect_hosts.split(",") if h.strip()
        }

    async def _save(self, conn, kind, seconds, *, client_id, family, data, user=None) -> str:
        token = secrets.token_urlsafe(32)
        await conn.execute(
            """INSERT INTO oauth_grants (hash, kind, client_id, user_id, family, data, expires_at)
               VALUES ($1,$2,$3,$4,$5,$6::jsonb, now() + make_interval(secs => $7))""",
            _hash(token), kind, client_id, user, family, json.dumps(data), seconds,
        )
        return token

    async def _load(self, kind: str, token: str) -> asyncpg.Record | None:
        row = await self.pool.fetchrow(
            "SELECT * FROM oauth_grants WHERE hash = $1 AND kind = $2 AND expires_at > now()",
            _hash(token), kind,
        )
        if row and kind != "pending":
            # The user was removed or their key changed since they signed in.
            current = self.settings.key_fingerprint(row["user_id"])
            if current is None or json.loads(row["data"])["fingerprint"] != current:
                return None
        return row

    async def _take(self, conn, kind: str, token: str) -> asyncpg.Record:
        """Use a one-time code or token. Deleting it is atomic, so it works only once."""
        row = await conn.fetchrow(
            "DELETE FROM oauth_grants WHERE hash = $1 AND kind = $2 AND expires_at > now() RETURNING *",
            _hash(token), kind,
        )
        if row is None:
            raise TokenError("invalid_grant", "This code or token was already used or has expired")
        return row

    # --- registration ---

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        data = await self.pool.fetchval(
            "SELECT data FROM oauth_clients WHERE client_id = $1", client_id
        )
        return OAuthClientInformationFull.model_validate_json(data) if data else None

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        for uri in client_info.redirect_uris or []:
            local = uri.host in ("localhost", "127.0.0.1")
            if uri.host not in self.redirect_hosts or (uri.scheme != "https" and not local):
                raise RegistrationError(
                    "invalid_redirect_uri", f"{uri.host} is not in ALLOWED_REDIRECT_HOSTS"
                )
        async with self.pool.acquire() as conn:
            await conn.execute("DELETE FROM oauth_grants WHERE expires_at < now()")
            # Registration is open to anyone, so clear out apps that never signed in.
            await conn.execute(
                """DELETE FROM oauth_clients c WHERE created_at < now() - interval '1 day'
                   AND NOT EXISTS (SELECT 1 FROM oauth_grants g WHERE g.client_id = c.client_id)"""
            )
            await conn.execute(
                "INSERT INTO oauth_clients (client_id, data) VALUES ($1, $2::jsonb)",
                client_info.client_id, client_info.model_dump_json(),
            )

    # --- sign-in ---

    async def authorize(
        self, client: OAuthClientInformationFull, params: AuthorizationParams
    ) -> str:
        if params.resource and params.resource.rstrip("/") != self.settings.mcp_url:
            raise AuthorizeError("invalid_target", "Unknown resource")
        ticket = await self._save(
            self.pool, "pending", PENDING_SECONDS, client_id=client.client_id,
            family=secrets.token_hex(16), data=params.model_dump(mode="json"),
        )
        return f"{self.settings.public_url}/login?ticket={ticket}"

    async def login_page(self, ticket: str, error: str = "") -> str | None:
        row = await self._load("pending", ticket)
        if row is None:
            return None
        client = await self.get_client(row["client_id"])
        params = AuthorizationParams.model_validate_json(row["data"])
        return LOGIN_PAGE.format(
            app=html.escape(client.client_name or "An app"),
            host=html.escape(params.redirect_uri.host or ""),
            ticket=html.escape(ticket, quote=True),
            error=f'<p class="error" role="alert">{html.escape(error)}</p>' if error else "",
        )

    async def finish_login(self, ticket: str, user: str) -> str:
        async with self.pool.acquire() as conn, conn.transaction():
            row = await self._take(conn, "pending", ticket)
            params = AuthorizationParams.model_validate_json(row["data"])
            data = json.loads(row["data"]) | {"fingerprint": self.settings.key_fingerprint(user)}
            code = await self._save(
                conn, "code", CODE_SECONDS, client_id=row["client_id"],
                family=row["family"], data=data, user=user,
            )
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    # --- tokens ---

    async def _issue(self, conn, row: asyncpg.Record, scopes: list[str]) -> OAuthToken:
        data = {"scopes": scopes, "fingerprint": json.loads(row["data"])["fingerprint"]}
        shared = dict(
            client_id=row["client_id"], family=row["family"], data=data, user=row["user_id"]
        )
        return OAuthToken(
            access_token=await self._save(conn, "access", ACCESS_SECONDS, **shared),
            refresh_token=await self._save(conn, "refresh", REFRESH_SECONDS, **shared),
            expires_in=ACCESS_SECONDS,
            scope=" ".join(scopes),
        )

    async def load_authorization_code(self, client, authorization_code: str):
        row = await self._load("code", authorization_code)
        if row is None or row["client_id"] != client.client_id:
            return None
        params = AuthorizationParams.model_validate_json(row["data"])
        return AuthorizationCode(
            code=authorization_code,
            scopes=params.scopes or SCOPES,
            expires_at=row["expires_at"].timestamp(),
            client_id=client.client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=self.settings.mcp_url,
            subject=row["user_id"],
        )

    async def exchange_authorization_code(self, client, authorization_code) -> OAuthToken:
        async with self.pool.acquire() as conn, conn.transaction():
            row = await self._take(conn, "code", authorization_code.code)
            return await self._issue(conn, row, authorization_code.scopes)

    async def load_refresh_token(self, client, refresh_token: str) -> RefreshToken | None:
        row = await self._load("refresh", refresh_token)
        if row is None or row["client_id"] != client.client_id:
            return None
        return RefreshToken(
            token=refresh_token,
            client_id=client.client_id,
            scopes=json.loads(row["data"])["scopes"],
            expires_at=int(row["expires_at"].timestamp()),
            resource=self.settings.mcp_url,
            subject=row["user_id"],
        )

    async def exchange_refresh_token(self, client, refresh_token, scopes) -> OAuthToken:
        async with self.pool.acquire() as conn, conn.transaction():
            row = await self._take(conn, "refresh", refresh_token.token)
            return await self._issue(conn, row, scopes or refresh_token.scopes)

    async def load_access_token(self, token: str) -> AccessToken | None:
        # Claude Code can send the API key itself, so it needs no sign-in page.
        user = self.settings.user_for_key(token)
        if user:
            return AccessToken(token=token, client_id="api-key", scopes=SCOPES,
                               resource=self.settings.mcp_url, subject=user)
        row = await self._load("access", token)
        if row is None:
            return None
        return AccessToken(
            token=token,
            client_id=row["client_id"],
            scopes=json.loads(row["data"])["scopes"],
            expires_at=int(row["expires_at"].timestamp()),
            resource=self.settings.mcp_url,
            subject=row["user_id"],
        )

    async def revoke_token(self, token) -> None:
        await self.pool.execute(
            """DELETE FROM oauth_grants WHERE family =
               (SELECT family FROM oauth_grants WHERE hash = $1)""",
            _hash(token.token),
        )


LOGIN_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Connect to Context Bus</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{ font: 16px/1.5 system-ui, sans-serif; max-width: 26rem; margin: 12vh auto;
    padding: 0 1.25rem; }}
  h1 {{ font-size: 1.4rem; }}
  input, button {{ font: inherit; width: 100%; box-sizing: border-box; padding: .7rem;
    border-radius: .4rem; }}
  input {{ border: 1px solid #888; margin: .3rem 0 1rem; }}
  button {{ border: 0; background: #1d4ed8; color: #fff; cursor: pointer; }}
  .error {{ color: light-dark(#b91c1c, #fca5a5); }}
</style></head><body>
<h1>Connect {app} to Context Bus</h1>
<p>It will be able to read, add and delete your saved context. You will return to
<strong>{host}</strong>. If you did not start this, close the page.</p>
{error}
<form method="post" action="/login">
  <input type="hidden" name="ticket" value="{ticket}">
  <label for="key">Your Context Bus API key</label>
  <input id="key" name="key" type="password" autocomplete="off" required autofocus>
  <button>Allow access</button>
</form></body></html>"""
