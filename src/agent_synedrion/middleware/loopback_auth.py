"""The security checks every server of ours makes on every request (AGENTS.md §7).

- Requires the shared bearer token.
- Rejects requests whose Host or Origin is not loopback (DNS-rebinding protection).
"""

import ipaddress
from urllib.parse import urlsplit

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp


def is_loopback_host(host: str) -> bool:
    """Whether `host` (a Host/Origin hostname, no port) names the local machine."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class LoopbackAndAuthMiddleware(BaseHTTPMiddleware):
    """Rejects non-loopback Host/Origin, and requests missing the shared bearer token."""

    def __init__(self, app: ASGIApp, *, token: str) -> None:
        super().__init__(app)
        self._token = token

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        host = request.url.hostname
        if host is not None and not is_loopback_host(host):
            return JSONResponse({"error": "non-loopback Host header"}, status_code=403)

        origin = request.headers.get("origin")
        if origin:
            origin_host = urlsplit(origin).hostname
            if origin_host is not None and not is_loopback_host(origin_host):
                return JSONResponse({"error": "non-loopback Origin header"}, status_code=403)

        if request.headers.get("authorization") != f"Bearer {self._token}":
            return JSONResponse({"error": "missing or invalid bearer token"}, status_code=401)

        return await call_next(request)
