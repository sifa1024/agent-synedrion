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
from collections.abc import Container, Iterator, Mapping
from typing import TYPE_CHECKING
from uuid import uuid4

import httpx
import typer
from a2a.types import AgentCard
from rich.console import Console
from rich.table import Table

from agent_synedrion.chat import Answer, ChatError, ask, fetch_leader_card, stop
from agent_synedrion.common.labels import validate_label
from agent_synedrion.common.metadata import BUDGET, CHECK, MAIN_AGENT, MODE
from agent_synedrion.common.schemas import Price
from agent_synedrion.config import (
    CLI_NAMES,
    ENV_PATH,
    MODELS_PATH,
    REGISTRY_PATH,
    ROLES_DIR,
    SETTINGS_PATH,
    UNKNOWN_MODEL,
    ConfigError,
    ExternalAgentEntry,
    ModelEntry,
    RoleConfig,
    Settings,
    add_model_entry,
    load_dotenv,
    load_external_agents,
    load_model_entries,
    load_roles,
    load_settings,
    own_secrets,
    read_dotenv,
    require_known_pins,
    require_own_tokens,
    require_unique_ids,
    with_budget,
)
from agent_synedrion.http_client import proxy_mounts
from agent_synedrion.interactive import InteractiveChat, show_answer
from agent_synedrion.leader.card_import import (
    CardImportError,
    CardNeedsToken,
    fetch_card,
    write_external_agent,
)
from agent_synedrion.model_picker import pick_model
from agent_synedrion.serve import ServeError, leader_environment, run_services
from agent_synedrion.terminal import literal, printable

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


def _login_notes(entry: ModelEntry) -> list[str]:
    """What the user should know about a model that uses their login in a CLI (ADR-0007)."""
    from agent_synedrion.agent.backends.claude_print import is_alias, may_be_billed

    cli = CLI_NAMES.get(entry.backend)
    if cli is None:
        return []
    notes = []
    if entry.backend == "claude_print" and is_alias(entry.litellm):
        notes.append(
            f"`{entry.litellm}` always means the newest model of its kind, so its tier can be "
            "wrong after a release. Write the full name instead, such as claude-sonnet-5-5."
        )
    if may_be_billed(entry.litellm):
        notes.append(
            "calls use your Claude Code login, but some plans pay for Fable with usage credits. "
            "That is real money, and Claude Code doesn't ask first. Check your plan."
        )
    else:
        notes.append(
            f"calls use your {cli} login; costs reported for it are an equivalent API cost "
            "(list price), not a bill. `/usage` in `chat` shows how much of your plan is used."
        )
    if entry.backend == "codex_exec":
        notes.append(
            "after your plan's limit, Codex goes on with credits if you bought any. That is real "
            "money, and Codex doesn't ask first."
        )
        notes.append("Codex also gives the model your own ~/.codex/AGENTS.md, if you have one.")
    return notes


@agent_app.command("list")
def agent_list() -> None:
    """Every agent agent-synedrion would generate from config/models.yaml, with its labels."""
    from agent_synedrion.agent.profile import build_profiles, price_map_source

    if not MODELS_PATH.exists():
        typer.echo(f"No {MODELS_PATH} yet. Copy config/models.yaml.example to get started.")
        raise typer.Exit(code=1)

    with _config_errors_explained():
        entries, _external_agents = _load_agents()
    if not entries:
        typer.echo(f"No models configured in {MODELS_PATH}.")
        return

    typer.echo(price_map_source())
    table = Table("id", "model", "provider", "pricing", "labels")
    for entry, profile in zip(entries, build_profiles(entries), strict=True):
        table.add_row(
            profile.id,
            entry.shown_model(),
            profile.provider,
            profile.pricing_source or "unknown",
            ", ".join(profile.labels()),
        )
        detail = _price_detail(profile)
        if detail:
            typer.echo(f"  {profile.id}: {detail}")
        for note in _login_notes(entry):
            typer.echo(f"  {entry.id}: {note}")
    Console().print(table)


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug or "external-agent"


def _environment_value(name: str) -> str | None:
    """`name` from the shell, or else from `.env`."""
    return os.environ.get(name) or read_dotenv(ENV_PATH).get(name)


def _refuse_own_secret(token_env: str, secrets: Container[str]) -> None:
    """Stops if the user named one of their own `secrets` as an external agent's token."""
    if token_env in secrets:
        typer.echo(
            f"{token_env} is your own: a model's key, or the token between your own servers. It "
            "would be sent to this agent's server. Nothing was added."
        )
        raise typer.Exit(code=1)


def _fetch_card_for_user(card_url: str, secrets: Container[str]) -> tuple[AgentCard, str | None]:
    """The card, and the env var name of the token it took to read it, if it took one."""
    try:
        return asyncio.run(fetch_card(card_url)), None
    except CardNeedsToken:
        typer.echo("This server only shows its card to somebody with a token.")
    token_env = typer.prompt("Env var name holding this agent's bearer token")
    _refuse_own_secret(token_env, secrets)
    token = _environment_value(token_env)
    if not token:
        raise CardImportError(
            f"that variable is not set. Put the token in {ENV_PATH}, then run this again."
        )
    return asyncio.run(fetch_card(card_url, bearer_token=token)), token_env


def _ask_price(model: str) -> Price | None:
    """The price of a model that LiteLLM doesn't have one for. None if the user leaves it."""
    typer.echo(f"What does {model} cost, in USD per million tokens?")
    answer = typer.prompt("Input and output price, e.g. 2 10 (blank if you don't know)", default="")
    if not answer.strip():
        return None
    try:
        input_price, output_price = (float(part) for part in answer.split())
        return Price(input_per_mtok=input_price, output_per_mtok=output_price)
    except ValueError:  # Pydantic's own is one too
        typer.echo("That is not two prices. Nothing was added.")
        raise typer.Exit(code=1) from None


def _ask_model() -> tuple[str, Price | None, list[str]]:
    """The model an external agent runs, its price, and a label for its provider if known
    (ADR-0008, M4 amendment). Asked, never read from the card: it could claim anything.
    """
    from agent_synedrion.agent.profile import build_profiles

    typer.echo("Its model decides its tier and its cost. Look it up in the agent's own docs.")
    model = typer.prompt(f"Which model does it run? ({UNKNOWN_MODEL!r} if you can't find out)")
    kept = None
    while model != UNKNOWN_MODEL:
        [profile] = build_profiles([ModelEntry(id="external", litellm=model)])
        if (price := profile.price) is not None:
            typer.echo(
                f"{model}: ${price.input_per_mtok:g} in, ${price.output_per_mtok:g} out "
                "per million tokens"
            )
            return model, price, [f"provider:{profile.provider}"]
        if model == kept:
            return model, _ask_price(model), []
        typer.echo(f"LiteLLM has no price for {model}.")
        if profile.price_suggestions:
            typer.echo(f"Did you mean: {', '.join(profile.price_suggestions)}?")
        kept = model
        model = typer.prompt("Type the right name, or press Enter to keep yours", default=model)
    typer.echo("Then it only works on subtasks, and what it costs stays unknown.")
    return UNKNOWN_MODEL, None, []


@agent_app.command("add")
def agent_add(card_url: str) -> None:
    """Fetch an external agent's card and register it in config/registry.yaml (ADR-0008 §3)."""
    settings = _load_settings()
    with _config_errors_explained():
        models, external_agents = _load_agents()
    taken_ids = {*(model.id for model in models), *(agent.id for agent in external_agents)}
    secrets = own_secrets(models, settings)
    try:
        card, token_env = _fetch_card_for_user(card_url, secrets)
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

    model, price, model_labels = _ask_model()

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

    if not any(label.startswith("provider:") for label in labels_add):
        labels_add += model_labels

    if token_env is None:
        prompt = "Env var name holding this agent's bearer token (blank if none)"
        token_env = typer.prompt(prompt, default="") or None
        if token_env is not None:
            _refuse_own_secret(token_env, secrets)

    entry = ExternalAgentEntry(
        id=agent_id,
        card_url=card_url,
        token_env=token_env,
        model=model,
        pricing=price,
        labels_add=labels_add,
    )
    write_external_agent(REGISTRY_PATH, entry)
    typer.echo(f"Added {agent_id!r} to {REGISTRY_PATH}.")


@app.command("doctor")
def doctor() -> None:
    """One minimal call per configured model: reachable? price known? labels? (ADR-0002 §2)."""
    # Before LiteLLM is imported: it loads `.env` by itself then, and expands `${...}` in it.
    load_dotenv(ENV_PATH)

    settings = _load_settings()
    with _config_errors_explained():
        models, _external_agents, roles = _load_team(settings)
    if models:  # the user can also have external agents only
        _check_models(models)
    Console().print(_who_does_what(settings, roles))
    typer.echo(
        "Several agents take turns, and the next one takes over if one fails. After them, and for "
        "every other role, the best score decides. To change it: assignment.pins in "
        f"{SETTINGS_PATH}."
    )


def _check_models(entries: list[ModelEntry]) -> None:
    from agent_synedrion.agent.profile import build_profiles, price_map_source

    typer.echo(price_map_source())
    profiles = {profile.id: profile for profile in build_profiles(entries)}
    table = Table("id", "model", "reachable", "price known", "pricing", "labels")
    for entry in entries:
        profile = profiles[entry.id]
        reachable, detail = asyncio.run(_check_reachable(entry, profile))
        price_known = "yes" if profile.price is not None else "no"
        table.add_row(
            entry.id,
            entry.shown_model(),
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
        for note in _login_notes(entry):
            typer.echo(f"  {entry.id}: {note}")
    Console().print(table)


def _load_agents() -> tuple[list[ModelEntry], list[ExternalAgentEntry]]:
    """The user's agents. Raises `ConfigError` if two of them have the same id."""
    models = load_model_entries(MODELS_PATH)
    external_agents = load_external_agents(REGISTRY_PATH)
    require_unique_ids(models, external_agents)
    return models, external_agents


def _load_team(
    settings: Settings,
) -> tuple[list[ModelEntry], list[ExternalAgentEntry], dict[str, RoleConfig]]:
    """The user's agents, and every role. Raises `ConfigError` if there are no agents, or if the
    files don't fit together.
    """
    models, external_agents = _load_agents()
    if not models and not external_agents:
        raise ConfigError(f"No models yet. Add one to {MODELS_PATH} (see {MODELS_PATH}.example).")
    require_own_tokens(external_agents, own_secrets(models, settings))
    roles = load_roles(ROLES_DIR)
    agent_ids = [*(model.id for model in models), *(agent.id for agent in external_agents)]
    require_known_pins(settings, roles=roles, agent_ids=agent_ids)
    return models, external_agents, roles


def _who_does_what(settings: Settings, roles: Mapping[str, RoleConfig]) -> Table:
    """The user's table, with the roles they left open (ADR-0004, M4.1)."""
    table = Table("role", "agents")
    for role_id in roles:
        listed = settings.assignment.pins.get(role_id, [])
        table.add_row(role_id, ", ".join(listed) or "best score")
    return table


_DOCTOR_TIMEOUT_S = 15.0  # doctor is a fast per-model check, not a full task execution


async def _check_reachable(entry: ModelEntry, profile: "ModelProfile") -> tuple[str, str]:
    from agent_synedrion.agent.backends.base import BackendMessage
    from agent_synedrion.agent.backends.factory import build_backend_for_entry

    backend = build_backend_for_entry(entry, profile, timeout=_DOCTOR_TIMEOUT_S, num_retries=0)
    try:
        reply = await backend.complete(
            role="doctor",
            messages=[BackendMessage(role="user", content="Reply with the single word: ok.")],
        )
    except Exception as error:  # noqa: BLE001 -- doctor must report every failure, not crash
        return "no", str(error)
    if reply.instead_of:
        return "yes", f"answered by {reply.model} instead of {reply.instead_of}"
    return "yes", f"answered by {reply.model}" if reply.model else ""


def _load_settings() -> Settings:
    """The settings, or a clear exit if they are missing or wrong."""
    try:
        with _config_errors_explained():
            return load_settings(SETTINGS_PATH)
    except FileNotFoundError:
        typer.echo(f"No {SETTINGS_PATH} here. Run this from the agent-synedrion folder.")
        raise typer.Exit(code=1) from None


def _load_settings_and_token() -> tuple[Settings, str]:
    """The settings and the shared bearer token, or a clear exit if either is missing."""
    settings = _load_settings()
    name = settings.auth.token_env
    token = _environment_value(name)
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
        _models, external_agents, _roles = _load_team(settings)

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
def chat(
    question: str = typer.Argument("", help="Ask this one question, then exit."),
    mode: str = typer.Option(
        "", help="auto, single or delegate. Without it: leader.default_mode in the settings."
    ),
    main: str = typer.Option("", help="The id of the agent that should be the main agent."),
    budget: float | None = typer.Option(
        None,
        help="The most each question may cost, in USD. Without it: limits.budget_cap_usd in the "
        "settings, which is no limit unless you set one. A subscription's calls don't count.",
    ),
    check: bool | None = typer.Option(
        None,
        "--check/--no-check",
        help="Whether another agent looks for faults in the answer first. Without it, the main "
        "agent decides.",
    ),
) -> None:
    """Ask the leader questions. Needs `agent-synedrion serve` in another terminal. Without a
    question, `chat` keeps asking for the next one, and has commands: /help lists them.

    Ctrl-C stops the question that is being answered.
    """
    settings, token = _load_settings_and_token()
    try:
        asked_for: dict[str, str | float] = {
            key: value for key, value in ((MODE, mode), (MAIN_AGENT, main)) if value
        }
        if budget is not None:
            with _config_errors_explained():
                with_budget(settings, budget)  # refuses a number that is no limit
            asked_for[BUDGET] = budget
        if check is not None:
            asked_for[CHECK] = check
        answered = _chat(question, settings=settings, token=token, asked_for=asked_for)
    except ChatError as error:
        typer.echo(f"Error: {error}")
        raise typer.Exit(code=1) from error
    except KeyboardInterrupt:
        raise typer.Exit(code=130) from None
    if not answered:
        raise typer.Exit(code=1)


def _chat(
    question: str, *, settings: Settings, token: str, asked_for: Mapping[str, str | float]
) -> bool:
    """Answers `question`, or starts an interactive chat if it is empty. False if a single
    `question` got no answer.

    Waits for the user outside asyncio, which would hold back a Ctrl-C until they press Enter.
    """
    console = Console()
    progress = Console(stderr=True)  # so that only the answer goes to `chat "..." > file`

    def leader() -> httpx.AsyncClient:
        # The leader stops a question after `question_timeout_s`; waiting a little longer than
        # that means its explanation arrives, instead of a bare timeout here.
        return httpx.AsyncClient(
            headers={"authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(settings.limits.question_timeout_s + 30, connect=5),
            mounts=proxy_mounts(settings.leader.base_url),
        )

    async def fetch_card_of_leader() -> AgentCard:
        async with leader() as httpx_client:
            return await fetch_leader_card(httpx_client, leader_url=settings.leader.base_url)

    async def ask_leader(
        question: str, conversation: str, asked_for: Mapping[str, str | float], task_id: str = ""
    ) -> Answer:
        async with leader() as httpx_client:
            with progress.status("Thinking ... (Ctrl-C stops)"):
                return await ask(
                    question,
                    card=card,
                    httpx_client=httpx_client,
                    context_id=conversation,
                    task_id=task_id,
                    asked_for=asked_for,
                    on_progress=lambda step: progress.print(literal(step), style="dim"),
                )

    async def stop_leader(task_id: str) -> Answer:
        async with leader() as httpx_client:
            return await stop(task_id, card=card, httpx_client=httpx_client)

    def answer_to(question: str, conversation: str, asked_for: Mapping[str, str | float]) -> Answer:
        answer = asyncio.run(ask_leader(question, conversation, asked_for))
        while answer.asks_in_task:
            task_id = answer.asks_in_task
            progress.print(literal(answer.text), style="yellow")
            try:
                reply = progress.input("> ")
            except EOFError:  # nobody is there to agree
                reply = "no"
            except KeyboardInterrupt:
                answer = asyncio.run(stop_leader(task_id))
                continue
            answer = asyncio.run(ask_leader(reply, conversation, asked_for, task_id))
        return answer

    card = asyncio.run(fetch_card_of_leader())
    if question:
        answer = answer_to(question, str(uuid4()), asked_for)
        show_answer(answer, console)
        if answer.stopped:
            raise KeyboardInterrupt  # there is no other question to go on with
        return not answer.failed

    with _config_errors_explained():
        models, external_agents = _load_agents()
    InteractiveChat(
        answer_to,
        settings=settings,
        models=models,
        external_agents=external_agents,
        asked_for=asked_for,
        add_model=lambda: _add_model(console),
        console=console,
    ).run()
    return True


def _add_model(console: Console) -> None:
    """Lets the user pick a model, and adds it to config/models.yaml (ADR-0010 §3)."""
    try:
        models, external_agents = _load_agents()  # there can be more than when `chat` started
        taken = {*(model.id for model in models), *(agent.id for agent in external_agents)}
        entry = pick_model({**read_dotenv(ENV_PATH), **os.environ}, taken=taken, console=console)
        if entry is None:
            return
        add_model_entry(MODELS_PATH, entry)
    except ConfigError as error:
        console.print(literal(str(error)))
        return
    for note in _login_notes(entry):
        console.print(literal(f"{entry.id}: {note}"))
    console.print(
        literal(
            f"Added {entry.id!r} to {MODELS_PATH}. `agent-synedrion doctor` says whether it can be "
            "reached and its price is known. Then restart `agent-synedrion serve` to use it."
        )
    )


def main() -> None:
    app()
