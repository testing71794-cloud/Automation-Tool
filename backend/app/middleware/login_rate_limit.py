"""Simple in-memory rate limit for POST /api/auth/login (per client IP)."""
from __future__ import annotations

import time
from collections import defaultdict, deque
from typing import Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

_LOGIN_PATH = "/api/auth/login"


class LoginRateLimitMiddleware(BaseHTTPMiddleware):
    """Allow *max_requests* login attempts per *window_seconds* per IP."""

    def __init__(
        self,
        app,
        *,
        max_requests: int = 20,
        window_seconds: int = 60,
    ) -> None:
        super().__init__(app)
        self._max = max_requests
        self._window = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def _client_ip(self, request: Request) -> str:
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            return forwarded.split(",", 1)[0].strip()
        if request.client:
            return request.client.host
        return "unknown"

    def _prune(self, key: str, now: float) -> deque[float]:
        q = self._hits[key]
        cutoff = now - self._window
        while q and q[0] <= cutoff:
            q.popleft()
        return q

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        if request.method.upper() == "POST" and request.url.path.rstrip("/") == _LOGIN_PATH:
            now = time.monotonic()
            key = self._client_ip(request)
            q = self._prune(key, now)
            if len(q) >= self._max:
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Too many login attempts; try again later"},
                )
            q.append(now)
        return await call_next(request)