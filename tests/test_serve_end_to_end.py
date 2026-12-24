"""The whole thing for real: `serve` as processes, a question over the network, then stop (M3.5).

The one test that starts real processes, because these can only go wrong there:

- a question reaches the agent and its answer and cost come back.
- an agent that fails gives the user a reason, and the log no stack trace.
- the leader process has no model key in its environment, from `.env` or from the shell.
- a proxy set in the shell is not used between our own processes.
- Ctrl-C in `chat` stops the `claude` that was answering, and `serve` goes on.
- every call is in the usage log, without the question.
- stopping `serve` leaves nothing running, not even a `claude` in the middle of a call.

`claude` is a stand-in script: no real model, no subscription used.
"""

import asyncio
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from functools import partial
from pathlib import Path

import httpx
import pytest
import yaml
from processes import is_running

from agent_synedrion.chat import ChatError, ask, fetch_leader_card

CONFIG = Path(__file__).resolve().parents[1] / "config"
TOKEN = "test-token"  # noqa: S105 -- not a real secret, just this test's fixed bearer token
_PROC = Path("/proc")

pytestmark = pytest.mark.skipif(not _PROC.is_dir(), reason="inspects processes through /proc")

_STAND_IN = """#!{python}
import json, os, sys, time
question = json.loads(json.loads(sys.stdin.read())["message"]["content"][-1]["text"])["content"]
if "break" in question:
    sys.exit("simulated failure")
if "hang" in question:
    open({pid_path!r}, "w").write(str(os.getpid()))
    time.sleep(60)
usage = {{"input_tokens": 7, "output_tokens": 3}}
print(json.dumps({{"type": "result", "result": "echo " + question, "total_cost_usd": 0.01,
                  "usage": usage}}))
"""


def _free_ports() -> tuple[int, int]:
    with socket.socket() as one, socket.socket() as two:
        one.bind(("127.0.0.1", 0))
        two.bind(("127.0.0.1", 0))
        return one.getsockname()[1], two.getsockname()[1]


def _wait_for(condition: object, *, timeout_s: float) -> None:
    assert callable(condition)
    deadline = time.monotonic() + timeout_s
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.1)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    shutil.copytree(CONFIG / "modes", tmp_path / "config" / "modes")
    shutil.copytree(CONFIG / "roles", tmp_path / "config" / "roles")
    raw = yaml.safe_load((CONFIG / "agent_synedrion.yaml").read_text(encoding="utf-8"))
    raw["leader"]["port"], raw["agent_host"]["port"] = _free_ports()
    (tmp_path / "config" / "agent_synedrion.yaml").write_text(yaml.safe_dump(raw))
    (tmp_path / "config" / "models.yaml").write_text(
        "models:\n  - {id: worker, backend: claude_print, litellm: sonnet}\n"
    )
    (tmp_path / ".env").write_text(f"AGENT_SYNEDRION_TOKEN={TOKEN}\nSOME_API_KEY=not-a-real-key\n")
    stand_in = tmp_path / "bin" / "claude"
    stand_in.parent.mkdir()
    stand_in.write_text(
        _STAND_IN.format(python=sys.executable, pid_path=str(tmp_path / "claude.pid"))
    )
    stand_in.chmod(0o755)
    return tmp_path


@pytest.fixture
def serving(project: Path) -> Iterator[subprocess.Popen[bytes]]:
    environment = {
        name: value for name, value in os.environ.items() if name != "AGENT_SYNEDRION_TOKEN"
    }
    environment["OPENAI_API_KEY"] = "not-a-real-key"  # exported in the shell, in no config file
    # Nothing listens there: a request to our own servers that went through it would fail.
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        environment[name] = "http://127.0.0.1:9"
    environment["PATH"] = f"{project / 'bin'}{os.pathsep}{environment['PATH']}"
    log = project / "serve.log"
    with log.open("wb") as output:
        process = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", "from agent_synedrion.cli import main; main()", "serve"],
            cwd=project,
            env=environment,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    try:
        _wait_for(lambda: b"Ready." in log.read_bytes() or process.poll() is not None, timeout_s=90)
        assert process.poll() is None, log.read_text()
        yield process
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=30)


def _children(process: subprocess.Popen[bytes]) -> dict[str, int]:
    """Module name -> pid, for the processes `serve` started."""
    listed = (_PROC / str(process.pid) / "task" / str(process.pid) / "children").read_text()
    pids = [int(pid) for pid in listed.split()]
    return {(_PROC / str(pid) / "cmdline").read_text().split("\0")[2]: pid for pid in pids}


def _start_chat(project: Path, question: str) -> subprocess.Popen[bytes]:
    # A shell starts background jobs, so perhaps this test run, with Ctrl-C switched off.
    code = """
import signal
signal.signal(signal.SIGINT, signal.default_int_handler)
from agent_synedrion.cli import main
main()
"""
    return subprocess.Popen(  # noqa: S603
        [sys.executable, "-c", code, "chat", question],
        cwd=project,
        env={key: value for key, value in os.environ.items() if key != "AGENT_SYNEDRION_TOKEN"},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )


async def _claude_pid(project: Path) -> int:
    """The process id of the stand-in `claude`, once it is in the middle of a call."""
    path = project / "claude.pid"
    await asyncio.to_thread(_wait_for, lambda: path.exists() and path.read_text(), timeout_s=30)
    pid = int(path.read_text())
    path.unlink()
    return pid


async def test_serve_answers_isolates_keys_and_leaves_nothing_running(
    project: Path, serving: subprocess.Popen[bytes]
) -> None:
    children = _children(serving)
    assert children.keys() == {"agent_synedrion.agent", "agent_synedrion.leader"}
    agent_env, leader_env = (
        (_PROC / str(children[name]) / "environ").read_text()
        for name in ("agent_synedrion.agent", "agent_synedrion.leader")
    )
    assert "SOME_API_KEY=" in agent_env
    for name in ("SOME_API_KEY", "OPENAI_API_KEY"):
        assert f"{name}=" not in leader_env

    raw = yaml.safe_load((project / "config" / "agent_synedrion.yaml").read_text())
    leader_url = f"http://127.0.0.1:{raw['leader']['port']}"
    headers = {"authorization": f"Bearer {TOKEN}"}
    async with httpx.AsyncClient(headers=headers, timeout=30) as httpx_client:
        card = await fetch_leader_card(httpx_client, leader_url=leader_url)
        ask_leader = partial(
            ask,
            card=card,
            httpx_client=httpx_client,
            context_id="c",
            asked_for={},
            on_progress=print,
        )
        answer = await ask_leader("- hello")
        assert (answer.failed, answer.text) == (False, "echo - hello")
        assert answer.cost is not None
        assert answer.cost.total_usd == 0.01
        assert not answer.cost.calls[0].billed

        failure = await ask_leader("break")
        assert failure.failed
        assert "worker: claude -p exited 1: simulated failure" in failure.text
        # Checked before stopping: cutting off a request below makes uvicorn log a trace.
        assert "Traceback" not in (project / "serve.log").read_text()

        chat = _start_chat(project, "hang")
        stopped_pid = await _claude_pid(project)
        chat.send_signal(signal.SIGINT)
        output, _ = await asyncio.to_thread(chat.communicate, timeout=20)
        assert (chat.returncode, b"No answer: stopped" in output) == (130, True), output
        assert not is_running(stopped_pid)
        usage_log = (project / "data" / "usage.jsonl").read_text()
        calls = [json.loads(line) for line in usage_log.splitlines()]
        assert [(call["mode"], call["outcome"]) for call in calls] == [
            ("single", "done"),
            ("single", "failed"),
            ("single", "stopped"),
        ]
        assert "hello" not in usage_log

        hanging = asyncio.create_task(ask_leader("hang"))
        claude_pid = await _claude_pid(project)
        assert is_running(claude_pid)

        serving.send_signal(signal.SIGTERM)
        assert await asyncio.to_thread(serving.wait, 30) == 0
        # Which one the user sees depends on which of the two processes stops first.
        [outcome] = await asyncio.gather(hanging, return_exceptions=True)
        assert isinstance(outcome, ChatError) or outcome.failed

    for pid in [claude_pid, *children.values()]:
        assert not is_running(pid)
