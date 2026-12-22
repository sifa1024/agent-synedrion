"""The leader is itself an A2A server.

The CLI (and later the web UI, or any other A2A client) talks to it over A2A.
Binds 127.0.0.1, requires the shared bearer token, and rejects non-loopback Host/Origin
headers -- the same `LoopbackAndAuthMiddleware` shape `agent.host` uses, duplicated here
on purpose rather than imported: `agent_synedrion.leader` never imports
`agent_synedrion.agent` (AGENTS.md §3), and each side must stay independently buildable.

Single owner: only the leader writes task state; clients only read and send.
"""

import ipaddress
from urllib.parse import urlsplit

from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    HTTPAuthSecurityScheme,
    SecurityRequirement,
    SecurityScheme,
    StringList,
)
from a2a.utils.constants import PROTOCOL_VERSION_CURRENT, TransportProtocol
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp

from agent_synedrion.common.settings import Settings
from agent_synedrion.leader.client_pool import ClientPool
from agent_synedrion.leader.executor import LeaderAgentExecutor
from agent_synedrion.leader.modes.base import Mode
from agent_synedrion.leader.registry import Registry

SYNEDRION_VERSION = "0.0.1"
BEARER_SECURITY_SCHEME = "synedrion-bearer"
DEFAULT_MODE = "text/plain"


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


def build_leader_card(*, base_url: str) -> AgentCard:
    """The leader's own Agent Card: one skill, "answer a question", not tied to a model."""
    rpc_url = base_url if base_url.endswith("/") else f"{base_url}/"
    skill = AgentSkill(
        id="answer",
        name="answer",
        description="Answers a question, delegating to a team of agents it assembles.",
        tags=["question-answering"],  # the A2A spec requires at least one
        input_modes=[DEFAULT_MODE],
        output_modes=[DEFAULT_MODE],
    )
    return AgentCard(
        name="agent-synedrion leader",
        description="agent-synedrion's leader: the single entry point for questions.",
        version=SYNEDRION_VERSION,
        supported_interfaces=[
            AgentInterface(
                url=rpc_url,
                protocol_binding=TransportProtocol.JSONRPC.value,
                protocol_version=PROTOCOL_VERSION_CURRENT,
            )
        ],
        capabilities=AgentCapabilities(streaming=False, push_notifications=False),
        default_input_modes=[DEFAULT_MODE],
        default_output_modes=[DEFAULT_MODE],
        skills=[skill],
        security_schemes={
            BEARER_SECURITY_SCHEME: SecurityScheme(
                http_auth_security_scheme=HTTPAuthSecurityScheme(scheme="bearer"),
            ),
        },
        security_requirements=[
            SecurityRequirement(schemes={BEARER_SECURITY_SCHEME: StringList(list=[])}),
        ],
    )


def build_leader_app(
    mode: Mode,
    registry: Registry,
    client_pool: ClientPool,
    settings: Settings,
    *,
    base_url: str,
    token: str,
) -> Starlette:
    """The leader's A2A app: its card, plus a JSON-RPC endpoint backed by `mode`."""
    agent_card = build_leader_card(base_url=base_url)
    handler = DefaultRequestHandler(
        agent_executor=LeaderAgentExecutor(mode, registry, client_pool, settings),
        task_store=InMemoryTaskStore(),
        agent_card=agent_card,
    )
    routes = [*create_agent_card_routes(agent_card), *create_jsonrpc_routes(handler, rpc_url="/")]
    middleware = [Middleware(LoopbackAndAuthMiddleware, token=token)]
    return Starlette(routes=routes, middleware=middleware)
