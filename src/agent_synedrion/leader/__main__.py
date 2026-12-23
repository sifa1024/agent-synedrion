"""The leader process: `python -m agent_synedrion.leader`, started by `serve`.

Needs the agent host to be up: it fetches every agent's card once, here (ADR-0008 §2).
Holds no model keys: `serve` passes it only the variables it needs.
"""

import asyncio
import contextlib
import os

import uvicorn

from agent_synedrion.config import (
    MODELS_PATH,
    MODES_DIR,
    REGISTRY_PATH,
    ROLES_DIR,
    SETTINGS_PATH,
    USAGE_LOG_PATH,
    ConfigError,
    load_external_agents,
    load_mode,
    load_model_entries,
    load_roles,
    load_settings,
)
from agent_synedrion.leader.client_pool import ClientPool
from agent_synedrion.leader.modes.auto import AutoMode
from agent_synedrion.leader.modes.base import Mode
from agent_synedrion.leader.modes.delegate import DelegateMode
from agent_synedrion.leader.modes.single import SingleMode
from agent_synedrion.leader.registry import Registry, build_registry
from agent_synedrion.leader.server import build_leader_app
from agent_synedrion.leader.usage_log import UsageLog
from agent_synedrion.terminal import printable


def build_mode(default: str) -> Mode:
    """Every mode, with `default` for a question that doesn't ask for one."""
    modes: dict[str, Mode] = {}
    roles = load_roles(ROLES_DIR)
    for mode_id, mode in (("single", SingleMode), ("delegate", DelegateMode)):
        config = load_mode(MODES_DIR, mode_id)
        if missing := {slot.role for slot in config.slots} - roles.keys():
            raise ConfigError(f"{ROLES_DIR}: no {' or '.join(sorted(missing))}.yaml")
        modes[mode_id] = mode(config, roles)
    return AutoMode(modes, default=default)


def _print_agents(registry: Registry) -> None:
    for entry in registry.all():
        state = (
            f"tier {entry.tier}"
            if entry.available
            else f"NOT AVAILABLE: {entry.unavailable_reason}"
        )
        print(printable(f"  {entry.id} ({entry.trust}): {state}"), flush=True)


async def serve() -> None:
    settings = load_settings(SETTINGS_PATH)
    mode = build_mode(settings.leader.default_mode)
    token = os.environ[settings.auth.token_env]
    registry = await build_registry(
        models=load_model_entries(MODELS_PATH),
        external_agents=load_external_agents(REGISTRY_PATH),
        agent_host_base_url=settings.agent_host.base_url,
        internal_token=token,
    )
    _print_agents(registry)

    client_pool = ClientPool(registry, internal_token=token)
    app = build_leader_app(
        mode,
        registry,
        client_pool,
        settings,
        base_url=settings.leader.base_url,
        token=token,
        usage_log=UsageLog(USAGE_LOG_PATH),
    )
    config = uvicorn.Config(
        app,
        host=settings.leader.bind,
        port=settings.leader.port,
        log_level="warning",
        timeout_graceful_shutdown=3,
    )
    try:
        await uvicorn.Server(config).serve()
    finally:
        await client_pool.aclose()


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):  # Ctrl-C is the normal way to stop
        try:
            asyncio.run(serve())
        except ConfigError as error:
            raise SystemExit(str(error)) from None
