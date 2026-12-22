"""The agent host process: `python -m agent_synedrion.agent`, started by `serve`.

One agent per entry in config/models.yaml. This is the only process that has model keys.
"""

import os
import signal

import uvicorn
from a2a.types import AgentCard

from agent_synedrion.agent.backends.base import Backend
from agent_synedrion.agent.backends.factory import build_backend_for_entry
from agent_synedrion.agent.card import build_agent_card
from agent_synedrion.agent.host import build_host_app
from agent_synedrion.agent.profile import build_profiles
from agent_synedrion.common.settings import (
    MODELS_PATH,
    SETTINGS_PATH,
    ModelEntry,
    Settings,
    load_model_entries,
    load_settings,
)


def build_agents(
    entries: list[ModelEntry], settings: Settings
) -> dict[str, tuple[AgentCard, Backend]]:
    """Every configured model's card and backend, keyed by agent id."""
    agents: dict[str, tuple[AgentCard, Backend]] = {}
    for entry, profile in zip(entries, build_profiles(entries), strict=True):
        base_url = f"{settings.agent_host.base_url}/agents/{entry.id}/"
        backend = build_backend_for_entry(entry, profile, timeout=settings.limits.subtask_timeout_s)
        agents[entry.id] = (build_agent_card(profile, base_url=base_url), backend)
    return agents


def main() -> None:
    # By default SIGTERM ends Python on the spot, and a `claude` started by the claude_print
    # backend would outlive us. As a KeyboardInterrupt, running calls get to clean up.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    settings = load_settings(SETTINGS_PATH)
    app = build_host_app(
        build_agents(load_model_entries(MODELS_PATH), settings),
        token=os.environ[settings.auth.token_env],
    )
    uvicorn.run(
        app,
        host=settings.agent_host.bind,
        port=settings.agent_host.port,
        log_level="warning",
        timeout_graceful_shutdown=3,
    )


if __name__ == "__main__":
    main()
