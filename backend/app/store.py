"""Save, search and delete context. Every query is limited to one user."""

import json
import logging
from uuid import UUID

import asyncpg

from .embeddings import Embedder

log = logging.getLogger("context_bus")

# Runs a meaning search and a keyword search, then merges the two rankings
# (reciprocal rank fusion): a result near the top of either list ranks well.
SEARCH = """
WITH mine AS (
  SELECT * FROM context_events
  WHERE user_id = $1 AND ($2::text IS NULL OR session_id = $2)
),
terms AS (  -- match any word, not all of them
  SELECT replace(plainto_tsquery('english', $3)::text, '&', '|')::tsquery AS q
),
by_meaning AS (
  SELECT id, 1 - (embedding <=> $4::vector) AS similarity,
         row_number() OVER (ORDER BY embedding <=> $4::vector) AS pos
  FROM mine WHERE embedding_model = $5 AND $4::vector IS NOT NULL
  ORDER BY pos LIMIT 50
),
by_keyword AS (
  SELECT id, row_number() OVER (ORDER BY ts_rank(search_text, q) DESC, created_at DESC) AS pos
  FROM mine, terms WHERE search_text @@ q
  ORDER BY pos LIMIT 50
)
SELECT m.id, m.agent_id, m.session_id, m.event_type, m.title, m.content, m.metadata,
       m.created_at, v.similarity, k.id IS NOT NULL AS keyword_match
FROM mine m
LEFT JOIN by_meaning v USING (id)
LEFT JOIN by_keyword k USING (id)
WHERE v.id IS NOT NULL OR k.id IS NOT NULL
ORDER BY coalesce(1.0 / (60 + v.pos), 0) + coalesce(1.0 / (60 + k.pos), 0) DESC,
         m.created_at DESC
LIMIT $6
"""

RECENT = """
SELECT id, agent_id, session_id, event_type, title, content, metadata, created_at
FROM context_events
WHERE user_id = $1 AND ($2::text IS NULL OR session_id = $2)
ORDER BY created_at DESC LIMIT $3
"""


def _row(record: asyncpg.Record) -> dict:
    row = dict(record)
    row["id"] = str(row["id"])
    row["created_at"] = row["created_at"].isoformat()
    row["metadata"] = json.loads(row["metadata"])
    if row.get("similarity") is not None:
        row["similarity"] = round(row["similarity"], 3)
    return row


class Store:
    def __init__(self, pool: asyncpg.Pool, embedder: Embedder | None):
        self.pool = pool
        self.embedder = embedder

    async def _embed(self, text: str, *, is_query: bool) -> str | None:
        """An embedding outage degrades search to keywords; it never loses a save."""
        if self.embedder is None:
            return None
        try:
            return str(await self.embedder.embed(text, is_query=is_query))
        except Exception as error:
            log.warning("Embedding failed, using keywords only: %s", type(error).__name__)
            return None

    async def add(self, user_id: str, *, agent_id: str, session_id: str, event_type: str,
                  title: str, content: str, metadata: dict | None = None) -> dict:
        vector = await self._embed(f"{title}\n{content}".strip(), is_query=False)
        event_id = await self.pool.fetchval(
            """INSERT INTO context_events (user_id, agent_id, session_id, event_type, title,
                                           content, metadata, embedding, embedding_model)
               VALUES ($1,$2,$3,$4,$5,$6,$7::jsonb,$8::vector,$9) RETURNING id""",
            user_id, agent_id, session_id, event_type, title, content,
            json.dumps(metadata or {}), vector, self.embedder.model if vector else None,
        )
        return {"id": str(event_id), "searchable_by_meaning": vector is not None}

    async def get(self, user_id: str, *, query: str = "", session_id: str | None = None,
                  limit: int = 10) -> list[dict]:
        if not query.strip():
            rows = await self.pool.fetch(RECENT, user_id, session_id, limit)
        else:
            vector = await self._embed(query, is_query=True)
            model = self.embedder.model if self.embedder else None
            rows = await self.pool.fetch(SEARCH, user_id, session_id, query, vector, model, limit)
        return [_row(r) for r in rows]

    async def delete(self, user_id: str, event_id: UUID) -> bool:
        result = await self.pool.execute(
            "DELETE FROM context_events WHERE user_id = $1 AND id = $2", user_id, event_id
        )
        return result == "DELETE 1"
