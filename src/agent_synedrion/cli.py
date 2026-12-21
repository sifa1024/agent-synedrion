"""Command-line entry point. The CLI is a client: it holds no task state.

V1 commands (docs/roadmap.md):

    agent-synedrion init         Detect keys and Ollama, write config/models.yaml (ADR-0002 §6)
    agent-synedrion doctor       One minimal call per model: reachable? price known? labels?
    agent-synedrion agent list   Every agent the leader may call, with its labels
    agent-synedrion agent add <card-url>
                                  Import an external A2A agent into config/registry.yaml (untrusted)
    agent-synedrion serve        Start the agent host and the leader, bound to 127.0.0.1
    agent-synedrion chat         Terminal chat: ask, watch subtasks stream, see the cost

`agent-synedrion chat` talks to the leader over A2A, exactly like any other A2A client would.
"""

import asyncio
from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from agent_synedrion.agent.backends.base import BackendMessage
from agent_synedrion.agent.backends.litellm_sdk import build_backend
from agent_synedrion.agent.profile import ModelProfile, build_profiles, price_map_source
from agent_synedrion.common.settings import ModelEntry, load_dotenv, load_model_entries

MODELS_PATH = Path("config/models.yaml")
ENV_PATH = Path(".env")

app = typer.Typer()
agent_app = typer.Typer()
app.add_typer(agent_app, name="agent")


def _price_detail(profile: ModelProfile) -> str:
    """Why `profile`'s price is unknown, with close-match suggestions. "" if it's known."""
    if profile.price_reason is None:
        return ""
    detail: str = profile.price_reason
    if profile.price_suggestions:
        detail = f"{detail} (did you mean: {', '.join(profile.price_suggestions)}?)"
    return detail


@agent_app.command("list")
def agent_list() -> None:
    """Every agent agent-synedrion would generate from config/models.yaml, with its labels."""
    if not MODELS_PATH.exists():
        typer.echo(f"No {MODELS_PATH} yet. Copy config/models.yaml.example to get started.")
        raise typer.Exit(code=1)

    entries = load_model_entries(MODELS_PATH)
    if not entries:
        typer.echo(f"No models configured in {MODELS_PATH}.")
        return

    typer.echo(price_map_source())
    table = Table("id", "provider", "pricing", "labels")
    for profile in build_profiles(entries):
        table.add_row(
            profile.id,
            profile.provider,
            profile.pricing_source or "unknown",
            ", ".join(profile.labels()),
        )
        detail = _price_detail(profile)
        if detail:
            typer.echo(f"  {profile.id}: {detail}")
    Console().print(table)


@app.command("doctor")
def doctor() -> None:
    """One minimal call per configured model: reachable? price known? labels? (ADR-0002 §2)."""
    if not MODELS_PATH.exists():
        typer.echo(f"No {MODELS_PATH} yet. Copy config/models.yaml.example to get started.")
        raise typer.Exit(code=1)

    load_dotenv(ENV_PATH)
    entries = load_model_entries(MODELS_PATH)
    if not entries:
        typer.echo(f"No models configured in {MODELS_PATH}.")
        return

    typer.echo(price_map_source())
    profiles = {profile.id: profile for profile in build_profiles(entries)}
    table = Table("id", "reachable", "price known", "pricing", "labels")
    for entry in entries:
        profile = profiles[entry.id]
        reachable, detail = asyncio.run(_check_reachable(entry, profile))
        price_known = "yes" if profile.input_price_per_mtok is not None else "no"
        table.add_row(
            entry.id,
            reachable,
            price_known,
            profile.pricing_source or "unknown",
            ", ".join(profile.labels()),
        )
        if detail:
            typer.echo(f"  {entry.id}: {detail}")
        price_detail = _price_detail(profile)
        if price_detail:
            typer.echo(f"  {entry.id}: {price_detail}")
    Console().print(table)


_DOCTOR_TIMEOUT_S = 15.0  # doctor is a fast per-model check, not a full task execution


async def _check_reachable(entry: ModelEntry, profile: ModelProfile) -> tuple[str, str]:
    backend = build_backend(entry, profile, timeout=_DOCTOR_TIMEOUT_S, num_retries=0)
    try:
        await backend.complete(
            role="doctor",
            messages=[BackendMessage(role="user", content="Reply with the single word: ok.")],
        )
    except Exception as error:  # noqa: BLE001 -- doctor must report every failure, not crash
        return "no", str(error)
    return "yes", ""


def main() -> None:
    app()
