"""Agent host process.

- Mounts one A2A app per agent under /agents/{agent_id} on a single port (ADR-0001 §4).
- Serves each agent's card at an explicit URL; the leader's registry uses those URLs.
- Binds 127.0.0.1 only. Requires the shared bearer token on every request.
- Rejects requests whose Host or Origin is not loopback (DNS-rebinding protection).
"""

from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCard
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Mount

from agent_synedrion.agent.backends.base import Backend
from agent_synedrion.agent.executor import SynedrionAgentExecutor
from agent_synedrion.middleware.loopback_auth import LoopbackAndAuthMiddleware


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
