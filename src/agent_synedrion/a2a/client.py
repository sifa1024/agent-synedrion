"""Runs one A2A task on another server and waits for it to end, with the official SDK.

The leader calls agents this way, and `chat` calls the leader.
"""

import asyncio
import contextlib
from collections.abc import Callable, Mapping
from uuid import uuid4

import httpx
from a2a.client import ClientConfig, ClientFactory
from a2a.types import (
    AgentCard,
    CancelTaskRequest,
    GetTaskRequest,
    Message,
    Part,
    Role,
    SendMessageRequest,
    Task,
    TaskState,
    TaskStatus,
)

_UNFINISHED = (
    TaskState.TASK_STATE_UNSPECIFIED,
    TaskState.TASK_STATE_SUBMITTED,
    TaskState.TASK_STATE_WORKING,
)


def _ignore(_status: TaskStatus) -> None:
    pass


async def run_task(
    card: AgentCard,
    text: str,
    *,
    context_id: str,
    task_id: str = "",
    metadata: Mapping[str, str | float],
    httpx_client: httpx.AsyncClient,
    cancel_timeout_s: float,
    on_status: Callable[[TaskStatus], None] = _ignore,
) -> Task:
    """Sends `text` as a new task (one piece of work with its own id and state) to the server
    `card` describes, and returns the task when it has ended. `context_id` names the conversation
    it belongs to: a new one, or one to continue. `on_status` gets every status update on the way.

    The task is also returned if its state is `input-required`: the server asks something back.
    The reply is then `text` for that task, by its `task_id`.

    If the caller stops waiting (it is cancelled, or its `asyncio.timeout` ends), the server is
    told to cancel the task, for at most `cancel_timeout_s`: otherwise it would go on, and cost
    money, for nobody. That needs a server that streams its updates. From any other one, the
    id of the task only comes with its result.
    """
    message = Message(
        message_id=str(uuid4()),
        context_id=context_id,
        task_id=task_id,
        role=Role.ROLE_USER,
        parts=[Part(text=text)],
        metadata=metadata,
    )
    config = ClientConfig(streaming=True, httpx_client=httpx_client)
    async with ClientFactory(config).create(card) as client:
        task = Task(id=task_id)
        try:
            async for event in client.send_message(SendMessageRequest(message=message)):
                if event.HasField("task"):
                    task = event.task
                elif event.HasField("status_update"):
                    on_status(event.status_update.status)
            if task.id and task.status.state in _UNFINISHED:  # streamed: now get all of it
                task = await client.get_task(GetTaskRequest(id=task.id))
        except asyncio.CancelledError:
            if task.id:
                # Whatever goes wrong here, the caller has already stopped waiting.
                with contextlib.suppress(Exception):
                    async with asyncio.timeout(cancel_timeout_s):
                        cancelled = await client.cancel_task(CancelTaskRequest(id=task.id))
                    on_status(cancelled.status)
            raise
    return task


async def cancel_task(
    card: AgentCard, task_id: str, *, httpx_client: httpx.AsyncClient, timeout_s: float
) -> Task:
    """Cancels a task that `run_task` returned unfinished, because the server asked something."""
    async with (
        asyncio.timeout(timeout_s),
        ClientFactory(ClientConfig(httpx_client=httpx_client)).create(card) as client,
    ):
        return await client.cancel_task(CancelTaskRequest(id=task_id))
