"""Strip trailing slashes on /api routes so POST does not fall through to static files (405)."""
from __future__ import annotations

from typing import Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import Response


class ApiPathNormalizeMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        path = request.scope.get("path") or ""
        if path.startswith("/api/") and len(path) > len("/api") and path.endswith("/"):
            request.scope["path"] = path.rstrip("/")
        return await call_next(request)