"""Turns an executor into an A2A server, using the official SDK's handler and routes."""

from collections.abc import Sequence

from a2a.server.agent_execution import AgentExecutor
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCard
from starlette.applications import Starlette
from starlette.middleware import Middleware


def build_a2a_app(
    agent_card: AgentCard, executor: AgentExecutor, *, middleware: Sequence[Middleware] = ()
) -> Starlette:
    """Serves `agent_card` (the server's public description) and runs tasks on `executor`."""
    handler = DefaultRequestHandler(
        agent_executor=executor, task_store=InMemoryTaskStore(), agent_card=agent_card
    )
    routes = [*create_agent_card_routes(agent_card), *create_jsonrpc_routes(handler, rpc_url="/")]
    return Starlette(routes=routes, middleware=middleware)
