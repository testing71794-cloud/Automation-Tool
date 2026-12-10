"""Same-origin protection for session-authenticated unsafe browser requests in deployed environments."""
from urllib.parse import urlsplit
from starlette.responses import JSONResponse

class BrowserOriginMiddleware:
    def __init__(self, app, trusted_origins: str = ""):
        self.app = app
        self.trusted = {x.strip().rstrip("/") for x in trusted_origins.split(",") if x.strip()}

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] not in {"GET", "HEAD", "OPTIONS"}:
            headers = dict(scope.get("headers", []))
            origin = headers.get(b"origin", b"").decode("latin1")
            referer = headers.get(b"referer", b"").decode("latin1")
            if not origin and referer:
                parsed = urlsplit(referer)
                origin = f"{parsed.scheme}://{parsed.netloc}"
            # Bearer-only native clients do not use browser session cookies.
            browser = bool(headers.get(b"cookie")) or bool(origin) or bool(headers.get(b"sec-fetch-site"))
            if browser and (not origin or origin.rstrip("/") not in self.trusted):
                await JSONResponse({"detail": "Untrusted browser origin"}, status_code=403)(scope, receive, send)
                return
        await self.app(scope, receive, send)
