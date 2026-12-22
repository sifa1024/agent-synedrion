"""Command-line entry point. The CLI is a client: it holds no task state.

V1 commands (docs/roadmap.md):

    agent-synedrion init         Detect keys and Ollama, write config/models.yaml (ADR-0002 §6)
    agent-synedrion doctor       One minimal call per model: reachable? price known? labels?
    agent-synedrion agent list   Every agent the leader may call, with its labels
    agent-synedrion agent add <card-url>
                                  Import an external A2A agent into config/registry.yaml (untrusted)
    agent-synedrion serve        Start the agent host and the leader, bound to 127.0.0.1
    agent-synedrion chat         Terminal chat: ask, get an answer, see the cost

`agent-synedrion chat` talks to the leader over A2A, exactly like any other A2A client would.
"""

import asyncio
import contextlib
import os
import re
from collections.abc import Iterator
from typing import TYPE_CHECKING

import httpx
import typer
from rich.console import Console
from rich.table import Table

from agent_synedrion.chat import ChatError, ask, cost_lines, fetch_leader_card
from agent_synedrion.common.labels import validate_label
from agent_synedrion.config import (
    ENV_PATH,
    MODELS_PATH,
    REGISTRY_PATH,
    SETTINGS_PATH,
    ConfigError,
    ExternalAgentEntry,
    ModelEntry,
    Settings,
    load_dotenv,
    load_external_agents,
    load_model_entries,
    load_settings,
    read_dotenv,
    require_unique_ids,
)
from agent_synedrion.http_client import proxy_mounts
from agent_synedrion.leader.card_import import (
    CardImportError,
    fetch_card,
    write_external_agent,
)
from agent_synedrion.serve import ServeError, leader_environment, run_services
from agent_synedrion.terminal import literal, markdown, printable

# `agent_synedrion.agent` imports LiteLLM, which can take 20 seconds. Only `agent list` and
# `doctor` need it, so they import it themselves and `chat` starts quickly.
if TYPE_CHECKING:
    from agent_synedrion.agent.profile import ModelProfile

app = typer.Typer()
agent_app = typer.Typer()
app.add_typer(agent_app, name="agent")


@contextlib.contextmanager
def _config_errors_explained() -> Iterator[None]:
    """Turns a wrong config file into a message and an exit."""
    try:
        yield
    except ConfigError as error:
        typer.echo(str(error))
        raise typer.Exit(code=1) from None


def _price_detail(profile: "ModelProfile") -> str:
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
    from agent_synedrion.agent.profile import build_profiles, price_map_source

    if not MODELS_PATH.exists():
        typer.echo(f"No {MODELS_PATH} yet. Copy config/models.yaml.example to get started.")
        raise typer.Exit(code=1)

    with _config_errors_explained():
        entries = load_model_entries(MODELS_PATH)
        require_unique_ids(entries, [])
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
    with _config_errors_explained():
        taken_ids = {entry.id for entry in load_model_entries(MODELS_PATH)}
        taken_ids |= {entry.id for entry in load_external_agents(REGISTRY_PATH)}
    try:
        card = asyncio.run(fetch_card(card_url))
    except CardImportError as error:
        typer.echo(printable(str(error)))
        raise typer.Exit(code=1) from error

    typer.echo(printable(f"Name: {card.name}"))
    typer.echo(printable(f"Description: {card.description}"))
    table = Table("skill", "tags")
    for skill in card.skills:
        table.add_row(literal(skill.name), literal(", ".join(skill.tags)))
    Console().print(table)

    agent_id = typer.prompt("Registry id for this agent", default=_slugify(card.name))
    if agent_id in taken_ids:
        typer.echo(
            f"You already have an agent called {agent_id!r}. Run this again with another id."
        )
        raise typer.Exit(code=1)

    typer.echo(
        "The card's own tier: and provider: tags don't count. Add them here if you want them."
    )
    labels_input = typer.prompt("Labels to add, comma-separated (blank for none)", default="")
    labels_add: list[str] = []
    for raw_label in (label.strip() for label in labels_input.split(",")):
        if not raw_label:
            continue
        try:
            labels_add.append(validate_label(raw_label))
        except ValueError as error:
            typer.echo(f"{raw_label!r}: {error}")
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


@app.command("doctor")
def doctor() -> None:
    """One minimal call per configured model: reachable? price known? labels? (ADR-0002 §2)."""
    # Before LiteLLM is imported: it loads `.env` by itself then, and expands `${...}` in it.
    load_dotenv(ENV_PATH)
    from agent_synedrion.agent.profile import build_profiles, price_map_source

    if not MODELS_PATH.exists():
        typer.echo(f"No {MODELS_PATH} yet. Copy config/models.yaml.example to get started.")
        raise typer.Exit(code=1)

    with _config_errors_explained():
        entries = load_model_entries(MODELS_PATH)
        require_unique_ids(entries, [])
    if not entries:
        typer.echo(f"No models configured in {MODELS_PATH}.")
        return

    typer.echo(price_map_source())
    profiles = {profile.id: profile for profile in build_profiles(entries)}
    table = Table("id", "reachable", "price known", "pricing", "labels")
    for entry in entries:
        profile = profiles[entry.id]
        reachable, detail = asyncio.run(_check_reachable(entry, profile))
        price_known = "yes" if profile.price is not None else "no"
        table.add_row(
            entry.id,
            reachable,
            price_known,
            profile.pricing_source or "unknown",
            ", ".join(profile.labels()),
        )
        if detail:
            typer.echo(printable(f"  {entry.id}: {detail}"))
        price_detail = _price_detail(profile)
        if price_detail:
            typer.echo(f"  {entry.id}: {price_detail}")
        if entry.backend == "claude_print":
            typer.echo(
                f"  {entry.id}: calls use your Claude Code login; costs reported for it are an "
                "equivalent API cost (list price), not a bill. Your remaining quota isn't "
                "visible to agent-synedrion."
            )
    Console().print(table)


_DOCTOR_TIMEOUT_S = 15.0  # doctor is a fast per-model check, not a full task execution


async def _check_reachable(entry: ModelEntry, profile: "ModelProfile") -> tuple[str, str]:
    from agent_synedrion.agent.backends.base import BackendMessage
    from agent_synedrion.agent.backends.factory import build_backend_for_entry

    backend = build_backend_for_entry(entry, profile, timeout=_DOCTOR_TIMEOUT_S, num_retries=0)
    try:
        await backend.complete(
            role="doctor",
            messages=[BackendMessage(role="user", content="Reply with the single word: ok.")],
        )
    except Exception as error:  # noqa: BLE001 -- doctor must report every failure, not crash
        return "no", str(error)
    return "yes", ""


def _load_settings_and_token() -> tuple[Settings, str]:
    """The settings and the shared bearer token, or a clear exit if either is missing."""
    try:
        with _config_errors_explained():
            settings = load_settings(SETTINGS_PATH)
    except FileNotFoundError:
        typer.echo(f"No {SETTINGS_PATH} here. Run this from the agent-synedrion folder.")
        raise typer.Exit(code=1) from None

    name = settings.auth.token_env
    token = os.environ.get(name) or read_dotenv(ENV_PATH).get(name)
    if not token:
        typer.echo(
            f"{name} is not set. Put a long random string in {ENV_PATH}; this prints one:\n"
            '  python -c "import secrets; print(secrets.token_urlsafe(32))"'
        )
        raise typer.Exit(code=1)
    return settings, token


@app.command("serve")
def serve() -> None:
    """Start the agent host and the leader on this machine. Ctrl-C stops both."""
    settings, token = _load_settings_and_token()
    with _config_errors_explained():
        models = load_model_entries(MODELS_PATH)
        external_agents = load_external_agents(REGISTRY_PATH)
        require_unique_ids(models, external_agents)
    if not models and not external_agents:
        typer.echo(f"No models yet. Add one to {MODELS_PATH} (see config/models.yaml.example).")
        raise typer.Exit(code=1)

    environment = {**read_dotenv(ENV_PATH), **os.environ, settings.auth.token_env: token}
    try:
        run_services(
            settings,
            agent_host_env=environment,
            leader_env=leader_environment(
                environment, settings=settings, external_agents=external_agents
            ),
            say=typer.echo,
        )
    except ServeError as error:
        typer.echo(f"Error: {error}")
        raise typer.Exit(code=1) from error


@app.command("chat")
def chat(question: str = typer.Argument("", help="Ask this one question, then exit.")) -> None:
    """Ask the leader questions. Needs `agent-synedrion serve` in another terminal."""
    settings, token = _load_settings_and_token()
    try:
        answered = asyncio.run(_chat(question, settings=settings, token=token))
    except ChatError as error:
        typer.echo(f"Error: {error}")
        raise typer.Exit(code=1) from error
    except KeyboardInterrupt:
        raise typer.Exit(code=130) from None
    if not answered:
        raise typer.Exit(code=1)


async def _chat(question: str, *, settings: Settings, token: str) -> bool:
    """Answers `question`, or keeps asking for one if it is empty. False if a single
    `question` got no answer.
    """
    console = Console()
    # The leader stops a question after `question_timeout_s`; waiting a little longer than
    # that means its explanation arrives, instead of a bare timeout here.
    timeout = httpx.Timeout(settings.limits.question_timeout_s + 30, connect=5)
    headers = {"authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(
        headers=headers, timeout=timeout, mounts=proxy_mounts(settings.leader.base_url)
    ) as httpx_client:
        card = await fetch_leader_card(httpx_client, leader_url=settings.leader.base_url)
        interactive = not question
        if interactive:
            console.print("Each question is answered on its own. An empty line quits.")
        while True:
            if interactive:
                try:
                    question = console.input("\n[bold]You:[/bold] ").strip()
                except EOFError:
                    return True
                if not question:
                    return True
            with console.status("Thinking ..."):
                answer = await ask(question, card=card, httpx_client=httpx_client)
            if answer.failed:
                console.print(literal(f"No answer: {answer.text}"), style="red")
            else:
                console.print(markdown(answer.text))
            if answer.cost is not None:
                console.print(literal("\n".join(cost_lines(answer.cost))), style="dim")
            if not interactive:
                return not answer.failed


def main() -> None:
    app()
