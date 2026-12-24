"""Agent host process.

- Mounts one A2A app per agent under /agents/{agent_id} on a single port (ADR-0001 §4).
- Serves each agent's card at an explicit URL; the leader's registry uses those URLs.
- Keeps the conversations of all its agents together, in memory (ADR-0001, M4 amendment), those of
  workers and verifiers only as long as their question can take.
- Binds 127.0.0.1 only. Requires the shared bearer token on every request.
- Rejects requests whose Host or Origin is not loopback (DNS-rebinding protection).
"""

from a2a.types import AgentCard
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Mount

from agent_synedrion.a2a.server import build_a2a_app
from agent_synedrion.agent.backends.base import Backend
from agent_synedrion.agent.executor import KeptConversation, SynedrionAgentExecutor
from agent_synedrion.middleware.loopback_auth import LoopbackAndAuthMiddleware


def build_host_app(agents: dict[str, tuple[AgentCard, Backend]], *, token: str) -> Starlette:
    """The host process: every agent mounted under /agents/{agent_id}, one shared auth gate."""
    conversations: dict[str, KeptConversation] = {}
    mounts = [
        Mount(
            f"/agents/{agent_id}",
            app=build_a2a_app(agent_card, SynedrionAgentExecutor(backend, conversations)),
        )
        for agent_id, (agent_card, backend) in agents.items()
    ]
    middleware = [Middleware(LoopbackAndAuthMiddleware, token=token)]
    return Starlette(routes=mounts, middleware=middleware)
