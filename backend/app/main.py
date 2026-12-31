from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

import asyncpg
from fastapi import Depends, FastAPI, Form, HTTPException, Security
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.security import APIKeyHeader
from mcp.server.auth.provider import TokenError
from pydantic import BaseModel, Field

from .config import Settings
from .embeddings import Embedder, make_embedder
from .mcp_server import build_mcp
from .oauth import OAuthProvider
from .ratelimit import RateLimit
from .store import Store

PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}
EXPIRED = "This sign-in link has expired. Go back to the app and connect again."


class ContextInput(BaseModel):
    agent_id: str = Field(min_length=1, max_length=200)
    session_id: str = Field(min_length=1, max_length=200)
    event_type: str = Field("note", min_length=1, max_length=200)
    title: str = Field("", max_length=200)
    content: str = Field(min_length=1, max_length=20_000)
    metadata: dict = {}


class ContextQuery(BaseModel):
    query: str = Field("", max_length=2_000)
    session_id: str | None = None
    limit: int = Field(10, ge=1, le=50)


def create_app(settings: Settings | None = None, embedder: Embedder | None = None) -> FastAPI:
    settings = settings or Settings()
    provider = OAuthProvider(settings)
    state: dict[str, Store] = {}
    mcp, mcp_app = build_mcp(settings, provider, lambda: state["store"])

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        # statement_cache_size=0 keeps this working behind Supabase's connection pooler
        async with asyncpg.create_pool(
            settings.database_url, min_size=1, max_size=5, statement_cache_size=0
        ) as pool:
            provider.pool = pool
            state["store"] = Store(pool, embedder or make_embedder(settings))
            async with mcp.session_manager.run():
                yield

    app = FastAPI(title="Context Bus", version="0.1.0", lifespan=lifespan)
    app.add_middleware(RateLimit, per_minute=settings.requests_per_minute)

    def current_user(
        key: Annotated[str | None, Security(APIKeyHeader(name="X-API-Key", auto_error=False))],
    ) -> str:
        # The key decides whose data this is. Callers cannot name another user.
        user = settings.user_for_key(key or "")
        if user is None:
            raise HTTPException(401, "Invalid API key")
        return user

    User = Annotated[str, Depends(current_user)]

    @app.post("/context/add")
    async def add_context(user: User, data: ContextInput):
        return await state["store"].add(user, **data.model_dump())

    @app.post("/context/get")
    async def get_context(user: User, data: ContextQuery):
        return {"results": await state["store"].get(user, **data.model_dump())}

    @app.delete("/context/{event_id}")
    async def delete_context(user: User, event_id: UUID):
        if not await state["store"].delete(user, event_id):
            raise HTTPException(404, "Not found")
        return {"deleted": True}

    @app.get("/health")
    async def health():
        await provider.pool.fetchval("SELECT 1")
        return {"status": "ok"}

    @app.get("/login", include_in_schema=False)
    async def login_page(ticket: str):
        page = await provider.login_page(ticket)
        return HTMLResponse(page or EXPIRED, 200 if page else 400, PAGE_HEADERS)

    @app.post("/login", include_in_schema=False)
    async def login(ticket: Annotated[str, Form()], key: Annotated[str, Form()]):
        user = settings.user_for_key(key.strip())
        if user is None:
            page = await provider.login_page(ticket, "That key is not right. Check it and try again.")
            return HTMLResponse(page or EXPIRED, 401 if page else 400, PAGE_HEADERS)
        try:
            return RedirectResponse(await provider.finish_login(ticket, user), 303, PAGE_HEADERS)
        except TokenError:
            return HTMLResponse(EXPIRED, 400, PAGE_HEADERS)

    app.mount("/", mcp_app)  # last: serves /mcp and the OAuth endpoints
    return app
