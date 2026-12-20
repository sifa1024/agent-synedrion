"""Agent host process.

- Mounts one A2A app per agent under /agents/{agent_id} on a single port (ADR-0001 §4).
- Serves each agent's card at an explicit URL; the leader's registry uses those URLs.
- Binds 127.0.0.1 only. Requires the shared bearer token on every request.
- Rejects requests whose Host or Origin is not loopback (DNS-rebinding protection).
"""

import ipaddress
from urllib.parse import urlsplit

from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCard
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Mount
from starlette.types import ASGIApp

from agent_synedrion.agent.backends.base import Backend
from agent_synedrion.agent.executor import SynedrionAgentExecutor


def _is_loopback_host(host: str) -> bool:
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
        if host is not None and not _is_loopback_host(host):
            return JSONResponse({"error": "non-loopback Host header"}, status_code=403)

        origin = request.headers.get("origin")
        if origin:
            origin_host = urlsplit(origin).hostname
            if origin_host is not None and not _is_loopback_host(origin_host):
                return JSONResponse({"error": "non-loopback Origin header"}, status_code=403)

        if request.headers.get("authorization") != f"Bearer {self._token}":
            return JSONResponse({"error": "missing or invalid bearer token"}, status_code=401)

        return await call_next(request)


def build_agent_app(agent_card: AgentCard, backend: Backend) -> Starlette:
    """One agent's A2A app: its card, plus a JSON-RPC endpoint backed by `backend`."""
    handler = DefaultRequestHandler(
        agent_executor=SynedrionAgentExecutor(backend),
        task_store=InMemoryTaskStore(),
        agent_card=agent_card,
    )
    routes = [*create_agent_card_routes(agent_card), *create_jsonrpc_routes(handler, rpc_url="/")]
    return Starlette(routes=routes)


def build_host_app(agents: dict[str, tuple[AgentCard, Backend]], *, token: str) -> Starlette:
    """The host process: every agent mounted under /agents/{agent_id}, one shared auth gate."""
    mounts = [
        Mount(f"/agents/{agent_id}", app=build_agent_app(agent_card, backend))
        for agent_id, (agent_card, backend) in agents.items()
    ]
    middleware = [Middleware(LoopbackAndAuthMiddleware, token=token)]
    return Starlette(routes=mounts, middleware=middleware)
