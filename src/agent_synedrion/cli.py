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
import re
from pathlib import Path

import httpx
import typer
from a2a.types import AgentCard
from rich.console import Console
from rich.table import Table

from agent_synedrion.agent.backends.base import BackendMessage
from agent_synedrion.agent.backends.factory import build_backend_for_entry
from agent_synedrion.agent.profile import ModelProfile, build_profiles, price_map_source
from agent_synedrion.common.labels import validate_label
from agent_synedrion.common.settings import (
    ExternalAgentEntry,
    ModelEntry,
    load_dotenv,
    load_model_entries,
)
from agent_synedrion.leader.card_import import (
    CardImportError,
    fetch_card_for_import,
    write_external_agent,
)

MODELS_PATH = Path("config/models.yaml")
ENV_PATH = Path(".env")
REGISTRY_PATH = Path("config/registry.yaml")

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
    return f"{detail}. If it runs on your own machine, set `tier: local` to price it at 0."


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


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "external-agent"


@agent_app.command("add")
def agent_add(card_url: str) -> None:
    """Fetch an external agent's card and register it in config/registry.yaml (ADR-0008 §3)."""

    async def _fetch() -> AgentCard:
        async with httpx.AsyncClient() as httpx_client:
            return await fetch_card_for_import(card_url, httpx_client=httpx_client)

    try:
        card = asyncio.run(_fetch())
    except CardImportError as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from error

    typer.echo(f"Name: {card.name}")
    typer.echo(f"Description: {card.description}")
    table = Table("skill", "tags")
    for skill in card.skills:
        table.add_row(skill.name, ", ".join(skill.tags))
    Console().print(table)

    agent_id = typer.prompt("Registry id for this agent", default=_slugify(card.name))

    labels_input = typer.prompt("Labels to add, comma-separated (blank for none)", default="")
    labels_add: list[str] = []
    for raw_label in (label.strip() for label in labels_input.split(",")):
        if not raw_label:
            continue
        try:
            labels_add.append(validate_label(raw_label))
        except ValueError as error:
            typer.echo(str(error))
            raise typer.Exit(code=1) from error

    token_env = (
        typer.prompt("Env var name holding this agent's bearer token (blank if none)", default="")
        or None
    )

    entry = ExternalAgentEntry(
        id=agent_id, card_url=card_url, token_env=token_env, labels_add=labels_add
    )
    write_external_agent(REGISTRY_PATH, entry)
    typer.echo(f"Added {agent_id!r} to {REGISTRY_PATH}.")


def _claude_print_billing_note(entry: ModelEntry) -> str:
    """Who pays for a `claude_print` entry's calls (ADR-0007 §3)."""
    if entry.key_env is not None:
        return f"calls are billed to the API key in {entry.key_env}."
    return (
        "calls use your Claude Code login; costs reported for it are an equivalent API cost "
        "(list price), not a bill. Your remaining quota isn't visible to agent-synedrion."
    )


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
        if entry.backend == "claude_print":
            typer.echo(f"  {entry.id}: {_claude_print_billing_note(entry)}")
    Console().print(table)


_DOCTOR_TIMEOUT_S = 15.0  # doctor is a fast per-model check, not a full task execution


async def _check_reachable(entry: ModelEntry, profile: ModelProfile) -> tuple[str, str]:
    backend = build_backend_for_entry(entry, profile, timeout=_DOCTOR_TIMEOUT_S, num_retries=0)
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
