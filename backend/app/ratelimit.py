import hashlib
import time

from starlette.responses import JSONResponse


class RateLimit:
    """Requests per minute for each key, or for each address when no key is sent.

    Counts live in memory, so they are per server process.
    """

    def __init__(self, app, per_minute: int):
        self.app = app
        self.per_minute = per_minute
        self.window = 0
        self.counts: dict[str, int] = {}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"] == "/health":
            return await self.app(scope, receive, send)
        window = int(time.time() // 60)
        if window != self.window:
            self.window, self.counts = window, {}
        headers = dict(scope["headers"])
        secret = headers.get(b"authorization") or headers.get(b"x-api-key")
        if secret:
            who = hashlib.sha256(secret).hexdigest()
        else:
            who = scope["client"][0] if scope.get("client") else "unknown"
        self.counts[who] = self.counts.get(who, 0) + 1
        if self.counts[who] > self.per_minute:
            response = JSONResponse({"detail": "Too many requests"}, 429, {"Retry-After": "60"})
            return await response(scope, receive, send)
        await self.app(scope, receive, send)
