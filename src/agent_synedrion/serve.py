"""`agent-synedrion serve`: runs the agent host and the leader until Ctrl-C.

Two processes, so that the leader really holds no model keys (ADR-0002 §4): they are not
even in its environment. The agent host starts first, because the leader fetches every
agent's card when it starts (ADR-0008 §2).
"""

import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from types import FrameType

import httpx

from agent_synedrion.common.settings import (
    ExternalAgentEntry,
    ModelEntry,
    ServiceSettings,
    Settings,
)

# LiteLLM alone takes many seconds to import on a slow disk.
_START_TIMEOUT_S = 120.0
_STOP_TIMEOUT_S = 10.0


class ServeError(Exception):
    """A service could not be started or stopped unexpectedly. Shown to the user as is."""


def leader_environment(
    environment: Mapping[str, str],
    *,
    dotenv_names: Iterable[str],
    settings: Settings,
    models: Iterable[ModelEntry],
    external_agents: Iterable[ExternalAgentEntry],
) -> dict[str, str]:
    """`environment` without model keys: nothing from `.env` or a `key_env`, except the
    tokens the leader itself needs to call agents.
    """
    needed = {settings.auth.token_env, *(agent.token_env for agent in external_agents)}
    secret = {*dotenv_names, *(model.key_env for model in models)} - needed
    return {name: value for name, value in environment.items() if name not in secret}


def _require_free_port(name: str, service: ServiceSettings) -> None:
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((service.bind, service.port))
        except OSError as error:
            raise ServeError(
                f"the {name} can't listen on {service.bind}:{service.port} ({error.strerror}). "
                "Is `agent-synedrion serve` already running?"
            ) from error


def _wait_until_up(name: str, process: subprocess.Popen[bytes], service: ServiceSettings) -> None:
    deadline = time.monotonic() + _START_TIMEOUT_S
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise ServeError(f"the {name} stopped while starting (exit {process.returncode})")
        try:
            httpx.get(service.base_url, timeout=2)
        except httpx.TransportError:
            time.sleep(0.2)
        else:
            return  # any answer will do, including "401 missing token"
    raise ServeError(f"the {name} did not start within {_START_TIMEOUT_S:g}s")


def _stop(processes: list[subprocess.Popen[bytes]]) -> None:
    for process in processes:
        process.terminate()
    for process in processes:
        try:
            process.wait(timeout=_STOP_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def _interrupt(_signal: int, _frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def run_services(
    settings: Settings,
    *,
    agent_host_env: Mapping[str, str],
    leader_env: Mapping[str, str],
    say: Callable[[str], None],
) -> None:
    """Starts both services and waits. Returns on Ctrl-C or SIGTERM; raises `ServeError`
    if either service fails. Both are stopped in every case.
    """
    services = [
        ("agent host", "agent_synedrion.agent", settings.agent_host, agent_host_env),
        ("leader", "agent_synedrion.leader", settings.leader, leader_env),
    ]
    for name, _module, service, _env in services:
        _require_free_port(name, service)

    previous_handler = signal.signal(signal.SIGTERM, _interrupt)
    processes: list[subprocess.Popen[bytes]] = []
    try:
        for name, module, service, env in services:
            say(f"Starting the {name} on {service.base_url} ...")
            process = subprocess.Popen([sys.executable, "-m", module], env=dict(env))  # noqa: S603
            processes.append(process)
            _wait_until_up(name, process, service)
        say("Ready. Run `agent-synedrion chat` in another terminal. Ctrl-C stops everything.")

        while True:
            for (name, *_), process in zip(services, processes, strict=True):
                if process.poll() is not None:
                    raise ServeError(f"the {name} stopped (exit {process.returncode})")
            time.sleep(0.5)
    except KeyboardInterrupt:
        say("Stopping.")
    finally:
        _stop(processes)
        signal.signal(signal.SIGTERM, previous_handler)
