"""Config files (config/*.yaml and .env): their shapes, how to read them, and adding a model.

Only the entry points read them: `cli.py` and the two `__main__.py`. Everything else is
given the values it needs as arguments, so it works the same wherever they came from.

Secrets: config files hold env var NAMES only. Values are read from the environment at the
moment a backend needs them (ADR-0002 §4). Nothing in this module may log a secret value.
"""

import ipaddress
import os
import re
from collections.abc import Collection, Container, Iterable
from pathlib import Path
from typing import Annotated, Any, Literal, Self

import yaml
from dotenv import dotenv_values
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    model_validator,
)

from agent_synedrion.common.schemas import Price

# Every command runs from the project folder, so these are relative on purpose.
ENV_PATH = Path(".env")
SETTINGS_PATH = Path("config/agent_synedrion.yaml")
MODELS_PATH = Path("config/models.yaml")
REGISTRY_PATH = Path("config/registry.yaml")
MODES_DIR = Path("config/modes")
ROLES_DIR = Path("config/roles")
USAGE_LOG_PATH = Path("data/usage.jsonl")


class ConfigError(Exception):
    """A config file is wrong. Says which file, line and field, and never what is written
    there: it could be a key pasted in the wrong place. Shown to the user as is.
    """


def _require_loopback(address: str) -> str:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:  # its own message repeats the value
        ip = None
    if ip is not None and ip.version == 6:
        raise ValueError("IPv6 is not supported, use 127.0.0.1 or another loopback address")
    if ip is None or not ip.is_loopback:
        raise ValueError("must be a loopback address such as 127.0.0.1")
    return address


_LABEL_NAMESPACES = ("billing", "cap", "provider", "role", "tier", "tool")


def validate_label(label: str) -> str:
    """Returns `label` unchanged if it is `namespace:value` with a known namespace, so that a typo
    fails loudly instead of silently never matching (ADR-0004 §3).

    Raises ValueError otherwise. The message leaves the label out: config errors show it,
    and must not repeat what is in a config file.
    """
    namespace, _, value = label.partition(":")
    if not namespace or not value:
        raise ValueError("not a label (expected 'namespace:value')")
    if namespace not in _LABEL_NAMESPACES:
        raise ValueError(f"unknown label namespace; known: {', '.join(_LABEL_NAMESPACES)}")
    return label


LoopbackAddress = Annotated[str, AfterValidator(_require_loopback)]  # AGENTS.md §7
Label = Annotated[str, AfterValidator(validate_label)]


class ServiceSettings(BaseModel):
    """Where one of our own servers listens."""

    model_config = ConfigDict(extra="forbid")

    bind: LoopbackAddress
    port: int

    @property
    def base_url(self) -> str:
        return f"http://{self.bind}:{self.port}"


class LeaderSettings(ServiceSettings):
    default_mode: Literal["auto", "single", "delegate"]


class AuthSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token_env: str


_Budget = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class Limits(BaseModel):
    """Hard stops for one question (AGENTS.md §7, ADR-0003)."""

    model_config = ConfigDict(extra="forbid")

    budget_cap_usd: _Budget | None = None  # None: the user sets no limit on money
    worker_budget_share: float = Field(gt=0, le=1)  # the rest is kept for the answer
    max_calls_per_question: int = Field(ge=1)
    max_subtasks: int = Field(ge=1)
    max_revise_rounds: int = Field(ge=0)  # how often results are sent back to who wrote them
    subtask_timeout_s: float = Field(gt=0, allow_inf_nan=False)
    question_timeout_s: float = Field(gt=0, allow_inf_nan=False)


def _as_list(value: Any) -> Any:
    return [value] if isinstance(value, str) else value


class AssignmentSettings(BaseModel):
    """Weights for scoring agents (ADR-0004 §6). `pins` is the user's own table: which agents
    play a role, in this order. It may name a single one.
    """

    model_config = ConfigDict(extra="forbid")

    cost_weight: float
    diversity_weight: float
    prefers_weight: float
    tier_quality: dict[str, float]
    pins: dict[str, Annotated[list[str], BeforeValidator(_as_list), Field(min_length=1)]]


class Settings(BaseModel):
    """`config/agent_synedrion.yaml`."""

    model_config = ConfigDict(extra="forbid")

    leader: LeaderSettings
    agent_host: ServiceSettings
    auth: AuthSettings
    limits: Limits
    assignment: AssignmentSettings


def _line_of(location: tuple[int | str, ...], root: yaml.Node | None) -> int:
    """The line of the deepest part of `location` that is in the file."""
    node, line = root, 0
    for part in location:
        if isinstance(node, yaml.MappingNode):
            found = next(((key, value) for key, value in node.value if key.value == part), None)
            if found is None:
                break
            line, node = found[0].start_mark.line, found[1]
        elif isinstance(node, yaml.SequenceNode) and isinstance(part, int):
            node = node.value[part]
            line = node.start_mark.line
        else:
            break
    return line + 1


def _field_name(location: tuple[int | str, ...]) -> str:
    """`location` as text. A name that looks like neither a field nor an env var is left
    out: a key can be pasted there too.
    """
    return ".".join(
        str(part) if isinstance(part, int) or re.fullmatch("[a-z_]+|[A-Z_]+", part) else "?"
        for part in location
    )


def _load[Shape: BaseModel](path: Path, shape: type[Shape]) -> Shape:
    """Reads the YAML file at `path`. Raises `ConfigError` if it doesn't fit `shape`."""
    text = path.read_text(encoding="utf-8")
    try:
        return shape.model_validate(yaml.safe_load(text) or {})
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)  # not every kind of error has one
        line = f", line {mark.line + 1}" if mark is not None else ""
        raise ConfigError(f"{path}{line}: not valid YAML") from None
    except ValidationError as error:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
        problems = [
            f"{path}, line {_line_of(problem['loc'], root)}: "
            f"{_field_name(problem['loc']) or 'the whole file'}: {problem['msg']}"
            for problem in error.errors()
        ]
        raise ConfigError("\n".join(problems)) from None


def load_settings(path: Path) -> Settings:
    return _load(path, Settings)


def with_budget(settings: Settings, budget_usd: object) -> Settings:
    """`settings` with a budget cap for one question. It can't switch off the one in the
    settings: only an amount will do. Raises `ConfigError`.
    """
    try:
        cap = TypeAdapter(_Budget).validate_python(budget_usd)
    except ValidationError as error:
        raise ConfigError(f"the budget of a question: {error.errors()[0]['msg']}") from None
    limits = settings.limits.model_copy(update={"budget_cap_usd": cap})
    return settings.model_copy(update={"limits": limits})


class SlotConfig(BaseModel):
    """One line of a mode's `slots` (ADR-0004 §5)."""

    model_config = ConfigDict(extra="forbid")

    role: str
    requires: list[Label]
    prefers: list[Label]


class ModeConfig(BaseModel):
    """`config/modes/<mode>.yaml`: the slots a mode needs filled."""

    model_config = ConfigDict(extra="forbid")

    slots: list[SlotConfig]


class RoleConfig(BaseModel):
    """`config/roles/<id>.yaml`: the prompt that makes an agent play this role."""

    model_config = ConfigDict(extra="forbid")

    id: str
    description: str  # of a subtask role: when to use it. The main agent chooses by this
    for_subtasks: bool  # whether the main agent may give this role to a subtask (ADR-0001, M4.1)
    prompt: str


def load_mode(modes_dir: Path, mode_id: str) -> ModeConfig:
    return _load(modes_dir / f"{mode_id}.yaml", ModeConfig)


def load_roles(roles_dir: Path) -> dict[str, RoleConfig]:
    """Every role in `roles_dir`, by id. A new file there is a new role: nothing lists them."""
    roles: dict[str, RoleConfig] = {}
    for path in sorted(roles_dir.glob("*.yaml")):
        role = _load(path, RoleConfig)
        if role.id != path.stem:
            raise ConfigError(f"{path}: id: must be the same as the name of the file")
        roles[role.id] = role
    return roles


def _default_max_concurrent(entry: dict[str, Any]) -> int:
    """One call at a time through a provider's CLI: a subscription's limits are shared with the
    user's own work (ADR-0007 §3).
    """
    return 1 if entry.get("backend") in CLI_NAMES else 2


# The backends that use the user's own login in a provider's CLI, and what that CLI is called.
CLI_NAMES = {"claude_print": "Claude Code", "codex_exec": "Codex"}


class ModelEntry(BaseModel):
    """One line of `config/models.yaml`: a model the user has added.

    `backend` picks which `Backend` implementation runs this entry (ADR-0007 §1). For a
    provider's CLI, `litellm` holds the model name as that CLI knows it. LiteLLM knows the price
    of a full name such as `claude-sonnet-5-5`, for tiering (ADR-0004 §2); for an alias or a
    newer model, `pricing_ref` names one it does know.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    litellm: str
    backend: Literal["litellm", "claude_print", "codex_exec"] = "litellm"
    key_env: str | None = None
    pricing: Price | None = None  # overrides whatever LiteLLM's metadata says (ADR-0002 §2)
    pricing_ref: str | None = None
    tier: str | None = None
    max_concurrent: int = Field(default_factory=_default_max_concurrent, ge=1)
    tools: list[Literal["web-search"]] = []  # what the agent can use besides its model (ADR-0011)
    labels_add: list[Label] = []

    @model_validator(mode="after")
    def _only_a_cli_can_search(self) -> Self:
        if self.tools and self.backend not in CLI_NAMES:
            raise ValueError(
                "web search works with Claude Code and Codex only, for now: for an API model we "
                "can't tell yet what its searches cost (ADR-0011)"
            )
        return self

    @model_validator(mode="after")
    def _cli_takes_no_key(self) -> Self:
        if self.backend in CLI_NAMES and self.key_env is not None:
            raise ValueError(
                f"{self.backend} uses your {CLI_NAMES[self.backend]} login, so it takes no "
                "key_env. To pay with an API key instead, use `litellm: <provider>/<model-id>` "
                "without `backend`."
            )
        return self

    def shown_model(self) -> str:
        cli = CLI_NAMES.get(self.backend)
        return f"{self.litellm} ({cli})" if cli else self.litellm


class _ModelsFile(BaseModel):
    models: list[ModelEntry] | None = None


def load_model_entries(path: Path) -> list[ModelEntry]:
    """Parses `models.yaml`, or [] if there is none. Never touches an env var's value."""
    return _load(path, _ModelsFile).models or [] if path.exists() else []


def add_model_entry(path: Path, entry: ModelEntry) -> None:
    """Adds one line at the end of `models.yaml`, and touches nothing else: the user's comments
    are in there. Raises `ConfigError` with that line if it wouldn't mean the same there.
    """
    flow = yaml.safe_dump(
        entry.model_dump(exclude_unset=True), default_flow_style=True, sort_keys=False, width=1000
    )
    line = f"- {flow.strip()}"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    first = re.search(r"^( *)- ", text, re.MULTILINE)
    added = "" if text.endswith("\n") or not text else "\n"
    if not re.search(r"^models:", text, re.MULTILINE):
        added += "models:\n"
    added += f"{first[1] if first else '  '}{line}\n"
    expected = [*load_model_entries(path), entry]
    try:
        models = _ModelsFile.model_validate(yaml.safe_load(text + added)).models
    except (yaml.YAMLError, ValidationError):
        models = None
    if models != expected:
        raise ConfigError(f"{path} is written in another way. Add this to its models:\n  {line}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as file:
        file.write(added)


UNKNOWN_MODEL = "unknown"  # what the user types if they can't find out (ADR-0008, M4)


class ExternalAgentEntry(BaseModel):
    """One line of `config/registry.yaml`: an external A2A agent added by `agent add`
    (ADR-0008). `token_env` names the env var holding that agent's own bearer token,
    never the value. `model` and `pricing` are what the user said: its card could claim
    anything.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    card_url: str
    token_env: str | None = None
    trust: Literal["external"] = "external"
    model: str = UNKNOWN_MODEL
    pricing: Price | None = None  # None: unknown
    labels_add: list[Label] = []


class _RegistryFile(BaseModel):
    external_agents: list[ExternalAgentEntry] | None = None


def load_external_agents(path: Path) -> list[ExternalAgentEntry]:
    """Parses `registry.yaml`, which `agent add` creates, or [] if there is none."""
    return _load(path, _RegistryFile).external_agents or [] if path.exists() else []


def own_secrets(models: Iterable[ModelEntry], settings: Settings) -> set[str]:
    """The env vars with the user's model keys and the token between our own servers."""
    return {settings.auth.token_env, *(model.key_env for model in models if model.key_env)}


def require_own_tokens(
    external_agents: Iterable[ExternalAgentEntry], secrets: Container[str]
) -> None:
    """Raises `ConfigError` if an external agent's `token_env` names one of our `secrets`: the
    leader would get it, and send it to that agent's server.
    """
    for i, agent in enumerate(external_agents):
        if agent.token_env in secrets:
            raise ConfigError(
                f"external_agents.{i}.token_env in {REGISTRY_PATH} names a key of your own, which "
                "would be sent to that agent's server. Name the variable with its own token."
            )


def require_unique_ids(
    models: Iterable[ModelEntry], external_agents: Iterable[ExternalAgentEntry]
) -> None:
    """Raises `ConfigError` if two agents have the same id. The leader finds agents by id, so
    one of them, possibly the external one, would silently answer for the other.
    """
    entries = [
        *((f"models.{i} in {MODELS_PATH}", entry.id) for i, entry in enumerate(models)),
        *(
            (f"external_agents.{i} in {REGISTRY_PATH}", entry.id)
            for i, entry in enumerate(external_agents)
        ),
    ]
    first_with: dict[str, str] = {}
    for place, agent_id in entries:
        first = first_with.setdefault(agent_id, place)
        if first != place:
            raise ConfigError(f"{place} has the same id as {first}. Give one of them another id.")


def require_known_pins(
    settings: Settings, *, roles: Collection[str], agent_ids: Collection[str]
) -> None:
    """Raises `ConfigError` if `assignment.pins` names a role or an agent that doesn't exist."""
    problems = []
    for role, listed in settings.assignment.pins.items():
        if role not in roles:
            place = _field_name(("assignment", "pins", role))
            problems.append(f"{place}: there is no such role. Roles: {', '.join(roles)}")
        problems += [
            f"{_field_name(('assignment', 'pins', role, i))}: there is no agent with this id. "
            f"Yours: {', '.join(agent_ids)}"
            for i, agent_id in enumerate(listed)
            if agent_id not in agent_ids
        ]
    if problems:
        raise ConfigError("\n".join(f"{SETTINGS_PATH}: {problem}" for problem in problems))


def read_dotenv(path: Path) -> dict[str, str]:
    """The variables in `.env`, or nothing if `path` doesn't exist. `${...}` in a value is
    kept as it is: a key can contain it.
    """
    values = dotenv_values(path, interpolate=False)
    return {name: value for name, value in values.items() if value is not None}


def load_dotenv(path: Path) -> None:
    """Loads `.env` into the environment, without overriding a variable the shell already
    set. Never logs a value.
    """
    for key, value in read_dotenv(path).items():
        os.environ.setdefault(key, value)
