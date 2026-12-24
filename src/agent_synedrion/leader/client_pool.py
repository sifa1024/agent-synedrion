"""A2A clients for registered agents (ADR-0001 §2, M3).

- One httpx client (and so one connection) per agent id, built lazily and reused.
- A per-agent concurrency cap (`asyncio.Semaphore`), and a timeout that starts when it is the
  call's turn. The agent is told when its time ends, so that it stops too.
- A failed, timed-out, or non-completed send never raises out of `send()`: it comes back
  as `ClientReply(succeeded=False, error=...)`. An agent's unavailability is data to act
  on, not a crash -- true for an untrusted external agent, and just as true for an
  internal one that happens to be briefly down.
"""

import asyncio
import math
import os
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx
from a2a.types import Artifact, TaskState

from agent_synedrion.a2a.client import run_task
from agent_synedrion.common.metadata import (
    COST_BILLED,
    COST_USD,
    DEADLINE,
    INSTEAD_OF,
    KEEP_UNTIL,
    MODEL,
    ROLE,
    ROLE_PROMPT,
    USAGE,
)
from agent_synedrion.common.schemas import Usage
from agent_synedrion.http_client import proxy_mounts
from agent_synedrion.leader.registry import Registry, RegistryEntry
from agent_synedrion.pricing import cost_of_tokens

_CANCEL_TIMEOUT_S = 5.0


@dataclass(frozen=True)
class ClientReply:
    """What came back from sending one task to one agent."""

    output_text: str
    usage: Usage | None
    cost_usd: float | None
    succeeded: bool
    error: str | None
    billed: bool = True
    model: str | None = None
    instead_of: str | None = None
    counts_towards_cap: bool = True  # False: the user's own subscription pays for it


def _reported_cost(value: object) -> float | None:
    """The cost an agent reported, or None if it isn't a usable amount. Agents may be
    external: a negative cost would otherwise raise the budget cap.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _reported_model(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _reported_usage(value: Any) -> Usage | None:
    """The usage an agent reported, or None if it isn't usable. That is no reason to
    lose the answer that came with it.
    """
    try:
        usage = Usage.model_validate(dict(value))
    except (TypeError, ValueError):
        return None
    return usage if min(usage.model_dump().values()) >= 0 else None


def _answer_text(artifacts: Sequence[Artifact]) -> str:
    """All text in a task's artifacts (the pieces of its output), in order. Parts of one
    artifact belong together: an agent that streams sends a sentence as several parts.
    """
    texts = ("".join(part.text for part in artifact.parts) for artifact in artifacts)
    return "\n\n".join(text for text in texts if text)


def _unavailable(reason: str) -> ClientReply:
    return ClientReply(output_text="", usage=None, cost_usd=None, succeeded=False, error=reason)


async def _nothing() -> None:
    pass


class ClientPool:
    """Sends A2A messages to agents in a `Registry`, with bounded concurrency per agent."""

    def __init__(
        self,
        registry: Registry,
        *,
        internal_token: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._registry = registry
        self._internal_token = internal_token
        self._transport = transport
        self._semaphores: dict[str, asyncio.Semaphore] = {}
        self._httpx_clients: dict[str, httpx.AsyncClient] = {}

    def _semaphore(self, entry: RegistryEntry) -> asyncio.Semaphore:
        semaphore = self._semaphores.get(entry.id)
        if semaphore is None:
            semaphore = asyncio.Semaphore(entry.max_concurrent)
            self._semaphores[entry.id] = semaphore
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
        context_id: str,
        role: str,
        role_prompt: str,
        text: str,
        timeout: float,  # noqa: ASYNC109 -- the leader sets this per call (ADR-0003 §4-§5)
        question_deadline: float = math.inf,
        keep_until: float | None = None,
        on_turn: Callable[[], Awaitable[None]] = _nothing,
    ) -> ClientReply:
        """`context_id` is the conversation to go on with. `question_deadline` is a Unix time: when
        the whole question is stopped, which can be before `timeout` is over. `keep_until`: when the
        agent can forget the conversation; None: never. `on_turn` runs right before the call is
        sent; if it raises, nothing is sent and the error is the caller's.
        """
        entry = self._registry.by_id(agent_id)
        if entry is None or not entry.available or entry.card is None:
            return _unavailable(f"agent not available: {agent_id}")

        async with self._semaphore(entry):
            await on_turn()
            metadata: dict[str, str | float] = {
                ROLE: role,
                ROLE_PROMPT: role_prompt,
                DEADLINE: min(time.time() + timeout, question_deadline),
            }
            if keep_until is not None:
                metadata[KEEP_UNTIL] = keep_until
            try:
                async with asyncio.timeout(timeout):
                    return await self._send_once(
                        entry,
                        text=text,
                        context_id=context_id,
                        metadata=metadata,
                    )
            except TimeoutError:
                return _unavailable(f"{agent_id} did not respond within {timeout:g}s")
            except Exception as error:  # noqa: BLE001 -- an agent's failure is data, not a crash
                return _unavailable(f"{agent_id}: {error}")

    async def _send_once(
        self,
        entry: RegistryEntry,
        *,
        text: str,
        context_id: str,
        metadata: Mapping[str, str | float],
    ) -> ClientReply:
        assert entry.card is not None  # noqa: S101 -- checked by the caller just above
        task = await run_task(
            entry.card,
            text,
            context_id=context_id,
            metadata=metadata,
            httpx_client=self._httpx_client(entry),
            cancel_timeout_s=_CANCEL_TIMEOUT_S,
        )
        if task.status.state != TaskState.TASK_STATE_COMPLETED:
            reason = "".join(part.text for part in task.status.message.parts)
            state = TaskState.Name(task.status.state)
            return _unavailable(f"{entry.id}: {reason or f'task ended in state {state}'}")

        answer = _answer_text(task.artifacts)
        succeeded = bool(answer.strip())  # a model can use up its tokens before it says anything
        reported = {
            key: value for artifact in task.artifacts for key, value in artifact.metadata.items()
        }
        usage = _reported_usage(reported.get(USAGE))
        cost_usd = _reported_cost(reported.get(COST_USD))
        billed = reported.get(COST_BILLED) is not False
        if cost_usd is None and (price := entry.named_price) is not None:
            billed = False
            if usage is not None:
                cost_usd = cost_of_tokens(
                    price, prompt=usage.prompt_tokens, completion=usage.completion_tokens
                )
        # An external agent could claim to be any model, or that its calls cost nothing.
        own = entry.trust == "internal"
        return ClientReply(
            output_text=answer,
            usage=usage,
            cost_usd=cost_usd,
            succeeded=succeeded,
            error=None if succeeded else f"{entry.id}: finished without an answer",
            billed=billed,
            model=_reported_model(reported.get(MODEL)) if own else entry.named_model,
            instead_of=_reported_model(reported.get(INSTEAD_OF)) if own else None,
            counts_towards_cap=billed or not own,
        )

    async def aclose(self) -> None:
        for client in self._httpx_clients.values():
            await client.aclose()
