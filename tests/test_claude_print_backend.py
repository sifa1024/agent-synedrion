"""ClaudePrintBackend: Claude Code's `claude -p` as a `Backend` (ADR-0007 §1, §3, M2.5).

- usage and cost from a canned `claude -p --output-format json` response map onto
  `BackendReply` correctly, taking `total_cost_usd` directly (not recomputed).
- the role prompt reaches the subprocess as `--system-prompt`, the question on stdin, so a
  question that looks like a flag, or is very long, arrives unchanged.
- every tool and MCP server is turned off.
- the subprocess never inherits provider keys or the shared token; `key_env` opts in to an
  API key, and an unset `key_env` variable fails loudly.
- a non-zero exit code raises, with stderr included.
- a call that times out or is cancelled leaves no `claude` process behind.
- `max_concurrent=1` runs the underlying subprocess one at a time.

No real `claude` process, no subscription used. Tests about what crosses the process
boundary run a stand-in `claude` script, since a mocked `create_subprocess_exec` accepts
arguments the operating system or the real CLI would not; the rest use that mock.
"""

import asyncio
import json
import os
import sys
from pathlib import Path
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
        self.returncode: int | None = returncode
        self._stdout = stdout
        self._stderr = stderr
        self.killed = False

    async def communicate(self, _stdin: bytes | None = None) -> tuple[bytes, bytes]:
        return self._stdout, self._stderr

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> None:
        return None


def _patch_subprocess(monkeypatch: pytest.MonkeyPatch, process: _FakeProcess) -> None:
    async def fake_create_subprocess_exec(*_args: str, **_kwargs: Any) -> _FakeProcess:
        return process

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_create_subprocess_exec)


# Records what it was given, then either answers or hangs. `call.json` is written to a
# temporary name first, so a test that sees the file always sees all of it.
_STAND_IN = """#!{python}
import json, os, sys, time
from pathlib import Path

call = {{"pid": os.getpid(), "argv": sys.argv[1:], "env": dict(os.environ),
        "cwd_entries": os.listdir("."), "stdin": sys.stdin.read()}}
out = Path({call_path!r})
out.with_suffix(".tmp").write_text(json.dumps(call), encoding="utf-8")
out.with_suffix(".tmp").rename(out)
if {hang!r}:
    time.sleep(30)
print({response!r})
"""


def _install_stand_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, hang: bool = False
) -> Path:
    """Puts a stand-in `claude` first on PATH. Returns where it records its call."""
    call_path = tmp_path / "call.json"
    script = tmp_path / "claude"
    script.write_text(
        _STAND_IN.format(
            python=sys.executable,
            call_path=str(call_path),
            hang=hang,
            response=json.dumps(_CANNED_RESPONSE),
        ),
        encoding="utf-8",
    )
    script.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    return call_path


def _read_call(call_path: Path) -> dict[str, Any]:
    call: dict[str, Any] = json.loads(call_path.read_text(encoding="utf-8"))
    return call


def _is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _question(text: str) -> list[BackendMessage]:
    return [BackendMessage(role="user", content=text)]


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


async def test_role_prompt_and_question_reach_the_subprocess(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    call_path = _install_stand_in(monkeypatch, tmp_path)

    reply = await ClaudePrintBackend(model="sonnet").complete(
        role="worker",
        messages=[BackendMessage(role="system", content="You are terse."), *_question("2+2?")],
    )

    call = _read_call(call_path)
    argv = call["argv"]
    assert reply.output_text == "2+2 equals 4."
    assert argv[argv.index("--model") + 1] == "sonnet"
    assert argv[argv.index("--system-prompt") + 1] == "You are terse."
    assert call["stdin"] == "2+2?"
    assert "2+2?" not in argv
    assert call["cwd_entries"] == []


@pytest.mark.parametrize(
    "question", ["--version", "- compare A and B", "x" * 200_000], ids=["flag", "bullet", "long"]
)
async def test_question_arrives_unchanged_whatever_it_looks_like(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, question: str
) -> None:
    call_path = _install_stand_in(monkeypatch, tmp_path)

    await ClaudePrintBackend(model="sonnet").complete(role="worker", messages=_question(question))

    call = _read_call(call_path)
    assert call["stdin"] == question
    assert question not in call["argv"]


async def test_every_tool_and_mcp_server_is_off(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    call_path = _install_stand_in(monkeypatch, tmp_path)

    await ClaudePrintBackend(model="sonnet").complete(role="worker", messages=_question("?"))

    argv = _read_call(call_path)["argv"]
    assert "--restricted" in argv
    assert "--strict-mcp-config" in argv
    assert argv[argv.index("--tools") + 1] == ""


async def test_subprocess_does_not_inherit_secrets(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    call_path = _install_stand_in(monkeypatch, tmp_path)
    secrets = ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "GEMINI_API_KEY"]
    for name in [*secrets, "AGENT_SYNEDRION_TOKEN"]:
        monkeypatch.setenv(name, "not-a-real-secret")

    await ClaudePrintBackend(model="sonnet").complete(role="worker", messages=_question("?"))

    env = _read_call(call_path)["env"]
    assert "not-a-real-secret" not in env.values()
    assert env["HOME"] == os.environ["HOME"]  # where Claude Code finds its own login


async def test_key_env_opts_in_to_an_api_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    call_path = _install_stand_in(monkeypatch, tmp_path)
    monkeypatch.setenv("MY_CLAUDE_KEY", "not-a-real-key")

    backend = ClaudePrintBackend(model="sonnet", key_env="MY_CLAUDE_KEY")
    await backend.complete(role="worker", messages=_question("?"))

    assert _read_call(call_path)["env"]["ANTHROPIC_API_KEY"] == "not-a-real-key"


async def test_unset_key_env_fails_instead_of_using_the_subscription(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    call_path = _install_stand_in(monkeypatch, tmp_path)
    monkeypatch.delenv("MY_CLAUDE_KEY", raising=False)

    backend = ClaudePrintBackend(model="sonnet", key_env="MY_CLAUDE_KEY")
    with pytest.raises(ClaudePrintError, match="MY_CLAUDE_KEY"):
        await backend.complete(role="worker", messages=_question("?"))

    assert not call_path.exists()


async def test_nonzero_exit_raises_with_stderr(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_subprocess(monkeypatch, _FakeProcess(b"", stderr=b"boom", returncode=1))

    backend = ClaudePrintBackend(model="sonnet")
    with pytest.raises(ClaudePrintError, match="boom"):
        await backend.complete(role="worker", messages=[BackendMessage(role="user", content="?")])


async def test_timeout_raises_and_leaves_no_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    call_path = _install_stand_in(monkeypatch, tmp_path, hang=True)

    backend = ClaudePrintBackend(model="sonnet", timeout=2)
    with pytest.raises(ClaudePrintError, match="did not respond"):
        await backend.complete(role="worker", messages=_question("?"))

    assert not _is_running(_read_call(call_path)["pid"])


async def test_cancelling_a_call_leaves_no_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    call_path = _install_stand_in(monkeypatch, tmp_path, hang=True)

    backend = ClaudePrintBackend(model="sonnet")
    call = asyncio.create_task(backend.complete(role="worker", messages=_question("?")))
    async with asyncio.timeout(10):
        while not call_path.exists():  # noqa: ASYNC110 -- the event is in another process
            await asyncio.sleep(0.02)
    pid = _read_call(call_path)["pid"]
    assert _is_running(pid)

    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call

    assert not _is_running(pid)


async def test_max_concurrent_one_runs_subprocess_calls_one_at_a_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    current = 0
    high_water_mark = 0

    class _TrackingProcess(_FakeProcess):
        async def communicate(self, _stdin: bytes | None = None) -> tuple[bytes, bytes]:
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
