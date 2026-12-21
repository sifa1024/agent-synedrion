"""ClaudePrintBackend: Claude Code's `claude -p` as a `Backend` (ADR-0007 §1, §3, M2.5).

- usage and cost from a canned `claude -p --output-format json` response map onto
  `BackendReply` correctly, taking `total_cost_usd` directly (not recomputed).
- the role prompt and question reach the subprocess as `--system-prompt` and the
  positional prompt, respectively.
- a non-zero exit code raises, with stderr included.
- a call exceeding `timeout` is killed and raises, rather than hanging.
- `max_concurrent=1` runs the underlying subprocess one at a time.

Monkeypatches `asyncio.create_subprocess_exec`: no real `claude` process, no subscription used.
"""

import asyncio
import json
from typing import Any

import pytest

from agent_synedrion.agent.backends.base import BackendMessage
from agent_synedrion.agent.backends.claude_print import ClaudePrintBackend, ClaudePrintError

_CANNED_RESPONSE = {
    "is_error": False,
    "result": "2+2 equals 4.",
    "total_cost_usd": 0.05347,
    "usage": {
        "input_tokens": 2,
        "cache_creation_input_tokens": 13339,
        "cache_read_input_tokens": 0,
        "output_tokens": 11,
        "output_tokens_details": {"thinking_tokens": 0},
    },
}


class _FakeProcess:
    def __init__(self, stdout: bytes, stderr: bytes = b"", returncode: int = 0) -> None:
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr
        self.killed = False

    async def communicate(self) -> tuple[bytes, bytes]:
        return self._stdout, self._stderr

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> None:
        return None


class _HangingProcess(_FakeProcess):
    async def communicate(self) -> tuple[bytes, bytes]:
        await asyncio.sleep(10)
        return self._stdout, self._stderr  # pragma: no cover -- never reached in the test


def _patch_subprocess(monkeypatch: pytest.MonkeyPatch, process: _FakeProcess) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    async def fake_create_subprocess_exec(*args: str, **kwargs: Any) -> _FakeProcess:
        captured["args"] = args
        captured["kwargs"] = kwargs
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)
    return captured


async def test_usage_and_cost_map_from_canned_response(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_subprocess(monkeypatch, _FakeProcess(json.dumps(_CANNED_RESPONSE).encode()))

    backend = ClaudePrintBackend(model="sonnet")
    reply = await backend.complete(
        role="worker", messages=[BackendMessage(role="user", content="what is 2+2?")]
    )

    assert reply.output_text == "2+2 equals 4."
    assert reply.usage.prompt_tokens == 2 + 13339 + 0
    assert reply.usage.completion_tokens == 11
    assert reply.usage.reasoning_tokens == 0
    assert reply.cost_usd == 0.05347


async def test_system_prompt_and_question_reach_the_subprocess(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _patch_subprocess(monkeypatch, _FakeProcess(json.dumps(_CANNED_RESPONSE).encode()))

    backend = ClaudePrintBackend(model="sonnet")
    await backend.complete(
        role="worker",
        messages=[
            BackendMessage(role="system", content="You are terse."),
            BackendMessage(role="user", content="what is 2+2?"),
        ],
    )

    args = captured["args"]
    assert args[0] == "claude"
    assert "--model" in args and args[args.index("--model") + 1] == "sonnet"
    assert "--system-prompt" in args
    assert args[args.index("--system-prompt") + 1] == "You are terse."
    assert args[-1] == "what is 2+2?"


async def test_nonzero_exit_raises_with_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_subprocess(monkeypatch, _FakeProcess(b"", stderr=b"boom", returncode=1))

    backend = ClaudePrintBackend(model="sonnet")
    with pytest.raises(ClaudePrintError, match="boom"):
        await backend.complete(role="worker", messages=[BackendMessage(role="user", content="?")])


async def test_timeout_kills_process_and_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    process = _HangingProcess(b"")
    _patch_subprocess(monkeypatch, process)

    backend = ClaudePrintBackend(model="sonnet", timeout=0.05)
    with pytest.raises(ClaudePrintError, match="did not respond"):
        await backend.complete(role="worker", messages=[BackendMessage(role="user", content="?")])

    assert process.killed


async def test_max_concurrent_one_runs_subprocess_calls_one_at_a_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = 0
    high_water_mark = 0

    class _TrackingProcess(_FakeProcess):
        async def communicate(self) -> tuple[bytes, bytes]:
            nonlocal current, high_water_mark
            current += 1
            high_water_mark = max(high_water_mark, current)
            await asyncio.sleep(0.05)
            current -= 1
            return self._stdout, self._stderr

    async def fake_create_subprocess_exec(*_args: str, **_kwargs: Any) -> _TrackingProcess:
        return _TrackingProcess(json.dumps(_CANNED_RESPONSE).encode())

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    backend = ClaudePrintBackend(model="sonnet", max_concurrent=1)
    await asyncio.gather(
        *(
            backend.complete(role="worker", messages=[BackendMessage(role="user", content="?")])
            for _ in range(3)
        )
    )

    assert high_water_mark == 1
