"""A2A clients for registered agents (ADR-0001 §2, M3).

- One httpx client (and so one connection) per agent id, built lazily and reused.
- A per-call timeout and a per-agent concurrency cap (`asyncio.Semaphore`). The timeout
  includes waiting for a turn, and the agent is told when it ends, so that it stops too.
- A failed, timed-out, or non-completed send never raises out of `send()`: it comes back
  as `ClientReply(succeeded=False, error=...)`. An agent's unavailability is data to act
  on, not a crash -- true for an untrusted external agent, and just as true for an
  internal one that happens to be briefly down.
"""

import asyncio
import math
import os
import time
from dataclasses import dataclass
from uuid import uuid4

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.types import Message, Part, Role, SendMessageRequest, TaskState

from agent_synedrion.common.metadata import (
    COST_BILLED,
    COST_USD,
    DEADLINE,
    ROLE,
    ROLE_PROMPT,
    USAGE,
)
from agent_synedrion.common.schemas import Usage
from agent_synedrion.http_client import proxy_mounts
from agent_synedrion.leader.registry import Registry, RegistryEntry

_DEFAULT_MAX_CONCURRENT_PER_AGENT = 2


@dataclass(frozen=True)
class ClientReply:
    """What came back from sending one task to one agent."""

    output_text: str
    usage: Usage | None
    cost_usd: float | None
    succeeded: bool
    error: str | None
    billed: bool = True


def _reported_cost(value: object) -> float | None:
    """The cost an agent reported, or None if it isn't a usable amount. Agents may be
    external: a negative cost would otherwise raise the budget cap.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _unavailable(reason: str) -> ClientReply:
    return ClientReply(output_text="", usage=None, cost_usd=None, succeeded=False, error=reason)


class ClientPool:
    """Sends A2A messages to agents in a `Registry`, with bounded concurrency per agent."""

    def __init__(
        self,
        registry: Registry,
        *,
        internal_token: str,
        max_concurrent_per_agent: int = _DEFAULT_MAX_CONCURRENT_PER_AGENT,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._registry = registry
        self._internal_token = internal_token
        self._max_concurrent_per_agent = max_concurrent_per_agent
        self._transport = transport
        self._semaphores: dict[str, asyncio.Semaphore] = {}
        self._httpx_clients: dict[str, httpx.AsyncClient] = {}

    def _semaphore(self, agent_id: str) -> asyncio.Semaphore:
        semaphore = self._semaphores.get(agent_id)
        if semaphore is None:
            semaphore = asyncio.Semaphore(self._max_concurrent_per_agent)
            self._semaphores[agent_id] = semaphore
        return semaphore

    def _bearer_token(self, entry: RegistryEntry) -> str | None:
        if entry.trust == "internal":
            return self._internal_token
        return os.environ.get(entry.token_env) if entry.token_env else None

    def _httpx_client(self, entry: RegistryEntry) -> httpx.AsyncClient:
        client = self._httpx_clients.get(entry.id)
        if client is None:
            token = self._bearer_token(entry)
            headers = {"authorization": f"Bearer {token}"} if token else {}
            # No httpx timeout: its 5s default is shorter than most answers take. `send()`
            # already bounds the whole call.
            client = httpx.AsyncClient(
                transport=self._transport,
                headers=headers,
                timeout=None,  # noqa: S113
                mounts=proxy_mounts(entry.base_url),
            )
            self._httpx_clients[entry.id] = client
        return client

    async def send(
        self,
        agent_id: str,
        *,
        role: str,
        role_prompt: str,
        text: str,
        timeout: float,  # noqa: ASYNC109 -- the leader sets this per call (ADR-0003 §4-§5)
        context_id: str | None = None,
        question_deadline: float = math.inf,
    ) -> ClientReply:
        """`question_deadline` is a Unix time: when the whole question is stopped, which can be
        before `timeout` is over.
        """
        entry = self._registry.by_id(agent_id)
        if entry is None or not entry.available or entry.card is None:
            return _unavailable(f"agent not available: {agent_id}")

        deadline = min(time.time() + timeout, question_deadline)
        try:
            async with asyncio.timeout(timeout), self._semaphore(agent_id):
                return await self._send_once(
                    entry,
                    text=text,
                    context_id=context_id,
                    metadata={ROLE: role, ROLE_PROMPT: role_prompt, DEADLINE: deadline},
                )
        except TimeoutError:
            return _unavailable(f"{agent_id} did not respond within {timeout}s")
        except Exception as error:  # noqa: BLE001 -- an agent's failure is data, not a crash
            return _unavailable(f"{agent_id}: {error}")

    async def _send_once(
        self,
        entry: RegistryEntry,
        *,
        text: str,
        context_id: str | None,
        metadata: dict[str, str | float],
    ) -> ClientReply:
        assert entry.card is not None  # noqa: S101 -- checked by the caller just above
        config = ClientConfig(streaming=False, httpx_client=self._httpx_client(entry))
        async with ClientFactory(config).create(entry.card) as client:
            message = Message(
                message_id=str(uuid4()),
                context_id=context_id or str(uuid4()),
                role=Role.ROLE_USER,
                parts=[Part(text=text)],
                metadata=metadata,
            )
            request = SendMessageRequest(message=message)
            responses = [response async for response in client.send_message(request)]

        task = responses[-1].task
        if task.status.state != TaskState.TASK_STATE_COMPLETED:
            reason = "".join(part.text for part in task.status.message.parts)
            state = TaskState.Name(task.status.state)
            return _unavailable(f"{entry.id}: {reason or f'task ended in state {state}'}")

        [artifact] = task.artifacts
        reported = dict(artifact.metadata)
        usage_data = reported.get(USAGE)
        output_text = artifact.parts[0].text if artifact.parts else ""
        return ClientReply(
            output_text=output_text,
            usage=Usage.model_validate(dict(usage_data)) if usage_data else None,
            cost_usd=_reported_cost(reported.get(COST_USD)),
            succeeded=True,
            error=None,
            billed=reported.get(COST_BILLED) is not False,
        )

    async def aclose(self) -> None:
        for client in self._httpx_clients.values():
            await client.aclose()
