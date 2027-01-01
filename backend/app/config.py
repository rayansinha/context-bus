import hashlib
import hmac
from functools import cached_property
from typing import Literal
from urllib.parse import urlparse

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    api_keys: str  # "alice:key1,bob:key2"
    public_url: str = "http://localhost:8000"
    embedding_provider: Literal["local", "cohere", "none"] = "local"
    cohere_api_key: str = ""
    requests_per_minute: int = 100
    # Apps that may receive a sign-in. Stops a stranger's app from asking for access.
    allowed_redirect_hosts: str = (
        "chatgpt.com,claude.ai,claude.com,agent.meta.ai,muse.ai,localhost,127.0.0.1"
    )

    @field_validator("public_url")
    @classmethod
    def strip_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @model_validator(mode="after")
    def check(self):
        if not self.users:
            raise ValueError("API_KEYS is empty; expected name:key")
        if len(set(self.users.values())) != len(self.users):
            raise ValueError("Two users in API_KEYS share the same key")
        for name, key in self.users.items():
            if len(key) < 32 or key.startswith("replace-with"):
                raise ValueError(f"API key for {name!r} must be 32+ random characters")
        if self.embedding_provider == "cohere" and not self.cohere_api_key:
            raise ValueError("EMBEDDING_PROVIDER=cohere needs COHERE_API_KEY")
        url = urlparse(self.public_url)
        if url.scheme != "https" and url.hostname not in ("localhost", "127.0.0.1"):
            raise ValueError("PUBLIC_URL must be https unless it is localhost")
        return self

    @cached_property
    def users(self) -> dict[str, str]:
        users = {}
        for entry in filter(None, (e.strip() for e in self.api_keys.split(","))):
            name, sep, key = entry.partition(":")
            if not sep or not name.strip() or name.strip() in users:
                raise ValueError("API_KEYS entries must look like name:key, each name once")
            users[name.strip()] = key.strip()
        return users

    @property
    def mcp_url(self) -> str:
        return f"{self.public_url}/mcp"

    def user_for_key(self, key: str) -> str | None:
        found = None
        for name, expected in self.users.items():
            if hmac.compare_digest(key.encode(), expected.encode()):
                found = name
        return found

    def key_fingerprint(self, user: str) -> str | None:
        """Changes when the user's key changes, which invalidates older sign-ins."""
        key = self.users.get(user)
        return hashlib.sha256(f"fingerprint:{key}".encode()).hexdigest() if key else None
