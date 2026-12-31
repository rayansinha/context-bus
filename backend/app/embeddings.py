"""Turn text into 384-number embeddings, either on this machine or through Cohere."""

import asyncio
from typing import Protocol

import httpx

from .config import Settings


class Embedder(Protocol):
    model: str

    async def embed(self, text: str, *, is_query: bool) -> list[float]: ...


class LocalEmbedder:
    model = "sentence-transformers/all-MiniLM-L6-v2"

    def __init__(self):
        self._model = None
        self._lock = asyncio.Lock()

    async def embed(self, text: str, *, is_query: bool) -> list[float]:
        async with self._lock:
            return await asyncio.to_thread(self._run, text)

    def _run(self, text: str) -> list[float]:
        if self._model is None:  # downloaded once (about 90 MB), then cached
            from fastembed import TextEmbedding

            self._model = TextEmbedding(self.model)
        return next(iter(self._model.embed([text]))).tolist()


class CohereEmbedder:
    model = "embed-english-light-v3.0"

    def __init__(self, api_key: str):
        self._client = httpx.AsyncClient(
            base_url="https://api.cohere.com",
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=15,
        )

    async def embed(self, text: str, *, is_query: bool) -> list[float]:
        response = await self._client.post(
            "/v2/embed",
            json={
                "model": self.model,
                "texts": [text],
                "input_type": "search_query" if is_query else "search_document",
                "embedding_types": ["float"],
            },
        )
        response.raise_for_status()
        return response.json()["embeddings"]["float"][0]


def make_embedder(settings: Settings) -> Embedder | None:
    if settings.embedding_provider == "local":
        return LocalEmbedder()
    if settings.embedding_provider == "cohere":
        return CohereEmbedder(settings.cohere_api_key)
    return None
