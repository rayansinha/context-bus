"""Runs against a real Postgres. Set DATABASE_URL to a throwaway database."""

import base64
import hashlib
import os
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.main import create_app

DB = os.environ.get("DATABASE_URL", "postgresql://postgres:postgres@localhost:54322/postgres")
ALICE, BOB = "a" * 40, "b" * 40
CALLBACK = "https://chatgpt.com/connector_platform_oauth_redirect"


class FakeEmbedder:
    """Knows that colour words are related, even when they share no letters."""

    model = "fake"
    broken = False

    async def embed(self, text, *, is_query):
        if self.broken:
            raise RuntimeError("provider down")
        colour = any(w in text.lower() for w in ("blue", "navy", "palette"))
        return [1.0 if colour else 0.0, 0.0 if colour else 1.0] + [0.01] * 382


def make_settings(**changes):
    values = dict(database_url=DB, api_keys=f"alice:{ALICE},bob:{BOB}",
                  embedding_provider="none", requests_per_minute=1000)
    return Settings(_env_file=None, **(values | changes))


def make_client(embedder=None, **changes):
    return TestClient(create_app(make_settings(**changes), embedder),
                      base_url="http://localhost:8000", follow_redirects=False)


@pytest.fixture
def embedder():
    return FakeEmbedder()


@pytest.fixture
def client(embedder):
    with make_client(embedder) as c:
        for key in (ALICE, BOB):
            for row in get(c, key=key, limit=50):
                c.delete(f"/context/{row['id']}", headers={"X-API-Key": key})
        yield c


def add(c, content, key=ALICE, session="demo", **extra):
    r = c.post("/context/add", headers={"X-API-Key": key},
               json={"agent_id": "claude-code", "session_id": session, "content": content} | extra)
    assert r.status_code == 200, r.text
    return r.json()


def get(c, query="", key=ALICE, **extra):
    r = c.post("/context/get", headers={"X-API-Key": key}, json={"query": query} | extra)
    assert r.status_code == 200, r.text
    return r.json()["results"]


def call_tool(c, token, name, **arguments):
    return c.post(
        "/mcp",
        headers={"Authorization": f"Bearer {token}",
                 "Accept": "application/json, text/event-stream"},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
              "params": {"name": name, "arguments": arguments}},
    )


def start_login(c):
    """What ChatGPT does up to the moment the user sees the sign-in page."""
    app = c.post("/register", json={
        "client_name": "ChatGPT", "redirect_uris": [CALLBACK],
        "token_endpoint_auth_method": "none",
        "grant_types": ["authorization_code", "refresh_token"],
    }).json()
    verifier = "v" * 64
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    r = c.get("/authorize", params={
        "response_type": "code", "client_id": app["client_id"], "redirect_uri": CALLBACK,
        "code_challenge": challenge.rstrip(b"=").decode(), "code_challenge_method": "S256",
        "state": "xyz", "resource": "http://localhost:8000/mcp",
    })
    ticket = parse_qs(urlparse(r.headers["location"]).query)["ticket"][0]
    return app["client_id"], verifier, ticket


def sign_in(c, key=ALICE):
    client_id, verifier, ticket = start_login(c)
    r = c.post("/login", data={"ticket": ticket, "key": key})
    assert r.status_code == 303
    params = parse_qs(urlparse(r.headers["location"]).query)
    assert params["state"] == ["xyz"]
    form = {"grant_type": "authorization_code", "code": params["code"][0],
            "redirect_uri": CALLBACK, "client_id": client_id, "code_verifier": verifier}
    r = c.post("/token", data=form)
    assert r.status_code == 200, r.text
    return client_id, r.json(), form


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}


@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "wrong"}])
def test_rest_needs_a_valid_key(client, headers):
    assert client.post("/context/get", json={}, headers=headers).status_code == 401


def test_finds_by_keyword_and_by_meaning(client):
    add(client, "The hero section should be navy")
    add(client, "Deploy on Fridays")
    assert get(client, "hero")[0]["content"] == "The hero section should be navy"
    # shares no words with the note, so only the embedding can find it
    top = get(client, "palette")[0]
    assert top["content"] == "The hero section should be navy"
    assert top["keyword_match"] is False


def test_empty_query_returns_newest_first(client):
    add(client, "first")
    add(client, "second")
    assert [r["content"] for r in get(client)] == ["second", "first"]


def test_session_filter_is_optional(client):
    add(client, "note one", session="site")
    add(client, "note two", session="thesis")
    assert len(get(client, "note")) == 2
    assert [r["content"] for r in get(client, "note", session_id="site")] == ["note one"]


def test_users_cannot_reach_each_other(client):
    saved = add(client, "Alice's private plan")
    assert get(client, "private plan", key=BOB) == []
    assert get(client, key=BOB) == []
    r = client.delete(f"/context/{saved['id']}", headers={"X-API-Key": BOB})
    assert r.status_code == 404
    assert len(get(client)) == 1


def test_embedding_outage_keeps_the_note(client, embedder):
    embedder.broken = True
    assert add(client, "Budget is 5000")["searchable_by_meaning"] is False
    assert get(client, "budget")[0]["content"] == "Budget is 5000"


def test_odd_queries_do_not_crash(client):
    add(client, "hello")
    for query in ("the", "!!! & | :*", "it's a 'test'", "\\"):
        get(client, query)


def test_mcp_with_api_key(client):
    r = call_tool(client, ALICE, "add_context", agent_id="claude-code", session_id="demo",
                  content="Use Postgres")
    assert r.status_code == 200 and not r.json()["result"].get("isError"), r.text
    assert "Use Postgres" in call_tool(client, ALICE, "get_context", query="postgres").text
    assert "Use Postgres" not in call_tool(client, BOB, "get_context", query="postgres").text


def test_mcp_refuses_strangers_and_points_to_sign_in(client):
    r = call_tool(client, "nope", "get_context")
    assert r.status_code == 401
    assert "resource_metadata" in r.headers["www-authenticate"]
    meta = client.get("/.well-known/oauth-protected-resource/mcp").json()
    assert meta["resource"] == "http://localhost:8000/mcp"
    server = client.get("/.well-known/oauth-authorization-server").json()
    assert server["code_challenge_methods_supported"] == ["S256"]
    assert "offline_access" in server["scopes_supported"]


def test_chatgpt_sign_in_shares_context_with_claude_code(client):
    add(client, "The hero should be blue")
    _, tokens, _ = sign_in(client)
    assert "hero should be blue" in call_tool(
        client, tokens["access_token"], "get_context", query="hero colour").text


def test_codes_and_refresh_tokens_work_once(client):
    client_id, tokens, form = sign_in(client)
    assert client.post("/token", data=form).status_code == 400
    refresh = {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"],
               "client_id": client_id}
    r = client.post("/token", data=refresh)
    assert r.status_code == 200
    assert call_tool(client, r.json()["access_token"], "get_context").status_code == 200
    assert client.post("/token", data=refresh).status_code == 400


def test_wrong_key_does_not_sign_in(client):
    _, _, ticket = start_login(client)
    r = client.post("/login", data={"ticket": ticket, "key": "wrong"})
    assert r.status_code == 401 and "location" not in r.headers


def test_changing_the_key_signs_apps_out(client, embedder):
    _, tokens, _ = sign_in(client)
    with make_client(embedder, api_keys=f"alice:{'c' * 40}") as changed:
        assert call_tool(changed, tokens["access_token"], "get_context").status_code == 401


def test_unknown_apps_cannot_register(client):
    r = client.post("/register", json={"redirect_uris": ["https://evil.example/cb"],
                                       "token_endpoint_auth_method": "none"})
    assert r.status_code == 400


def test_login_page_escapes_app_name(client):
    app = client.post("/register", json={"client_name": "<script>x</script>",
                                         "redirect_uris": [CALLBACK]}).json()
    r = client.get("/authorize", params={
        "response_type": "code", "client_id": app["client_id"], "redirect_uri": CALLBACK,
        "code_challenge": "x" * 43, "code_challenge_method": "S256"})
    assert "<script>" not in client.get(r.headers["location"]).text


def test_rate_limit():
    with make_client(requests_per_minute=3) as c:
        codes = [c.post("/context/get", json={}, headers={"X-API-Key": ALICE}).status_code
                 for _ in range(8)]
    assert 429 in codes


@pytest.mark.parametrize("bad", [
    {"api_keys": ""}, {"api_keys": "alice:short"}, {"api_keys": f"a:{ALICE},b:{ALICE}"},
    {"public_url": "http://example.com"}, {"embedding_provider": "cohere"},
])
def test_unsafe_settings_refuse_to_start(bad):
    with pytest.raises(ValidationError):
        make_settings(**bad)


@pytest.mark.skipif(not os.environ.get("TEST_LOCAL_MODEL"), reason="downloads a 90 MB model")
def test_real_local_model_finds_by_meaning():
    with make_client(embedding_provider="local") as c:
        for row in get(c, limit=50):
            c.delete(f"/context/{row['id']}", headers={"X-API-Key": ALICE})
        assert add(c, "We chose Postgres to store everything")["searchable_by_meaning"] is True
        add(c, "Lunch is at noon")
        assert "Postgres" in get(c, "which database are we using")[0]["content"]


@pytest.mark.parametrize("host", ["claude.ai", "agent.meta.ai", "muse.ai"])
def test_other_assistants_can_register(client, host):
    r = client.post("/register", json={"redirect_uris": [f"https://{host}/callback"],
                                       "token_endpoint_auth_method": "none"})
    assert r.status_code == 201
