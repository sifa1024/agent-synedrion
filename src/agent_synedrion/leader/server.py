"""The leader is itself an A2A server.

The CLI (and later the web UI, or any other A2A client) talks to it over A2A.
Binds 127.0.0.1, requires the shared bearer token, and rejects non-loopback Host/Origin
headers, with the same `middleware.loopback_auth` as the agent host.

Single owner: only the leader writes task state; clients only read and send.
"""

from a2a.types import AgentCard
from starlette.applications import Starlette
from starlette.middleware import Middleware

from agent_synedrion.a2a.agent_card import build_card
from agent_synedrion.a2a.server import build_a2a_app
from agent_synedrion.config import Settings
from agent_synedrion.leader.client_pool import ClientPool
from agent_synedrion.leader.executor import LeaderAgentExecutor
from agent_synedrion.leader.modes.base import Mode
from agent_synedrion.leader.registry import Registry
from agent_synedrion.leader.usage_log import UsageLog
from agent_synedrion.middleware.loopback_auth import LoopbackAndAuthMiddleware


def build_leader_card(*, base_url: str) -> AgentCard:
    """The leader's own Agent Card: one skill, "answer a question", not tied to a model."""
    return build_card(
        name="agent-synedrion leader",
        description="agent-synedrion's leader: the single entry point for questions.",
        skill_id="answer",
        skill_description="Answers a question, delegating to a team of agents it assembles.",
        tags=["question-answering"],  # the A2A spec requires at least one
        base_url=base_url,
    )


def build_leader_app(
    mode: Mode,
    registry: Registry,
    client_pool: ClientPool,
    settings: Settings,
    *,
    base_url: str,
    token: str,
    usage_log: UsageLog | None = None,
) -> Starlette:
    """The leader's A2A app: its card, plus a JSON-RPC endpoint backed by `mode`. Without a
    `usage_log`, what calls cost is only in the answers.
    """
    return build_a2a_app(
        build_leader_card(base_url=base_url),
        LeaderAgentExecutor(mode, registry, client_pool, settings, usage_log),
        middleware=[Middleware(LoopbackAndAuthMiddleware, token=token)],
    )
