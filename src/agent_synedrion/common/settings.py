"""Load and validate config files (config/*.yaml) and the environment.

Secrets: config files hold env var NAMES only. Values are read from the environment at the
moment a backend needs them (ADR-0002 §4). Nothing in this module may log a secret value.
"""

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict


class PricingOverride(BaseModel):
    """A user-supplied price, overriding whatever LiteLLM's metadata says (ADR-0002 §2)."""

    model_config = ConfigDict(extra="forbid")

    input_per_mtok: float
    output_per_mtok: float


class ModelEntry(BaseModel):
    """One line of `config/models.yaml`: a model the user has added.

    `backend` picks which `Backend` implementation runs this entry (ADR-0007 §1). For
    `claude_print`, `litellm` holds the string passed to `claude --model` (e.g.
    `"sonnet"`), not a LiteLLM-resolvable id -- `pricing_ref` names one of those for
    tiering (ADR-0004 §2); this entry's actual cost comes from `claude -p` itself. Leave
    `key_env` unset to use the Claude Code login; setting it bills that API key instead.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    litellm: str
    backend: Literal["litellm", "claude_print"] = "litellm"
    key_env: str | None = None
    pricing: PricingOverride | None = None
    pricing_ref: str | None = None
    tier: str | None = None
    labels_add: list[str] = []


def load_model_entries(path: Path) -> list[ModelEntry]:
    """Parses `models.yaml`. Reads structure only: never touches an env var's value."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [ModelEntry.model_validate(item) for item in raw.get("models", [])]


class ExternalAgentEntry(BaseModel):
    """One line of `config/registry.yaml`: an external A2A agent added by `agent add`
    (ADR-0008). `token_env` names the env var holding that agent's own bearer token,
    never the value.
    """

    model_config = ConfigDict(extra="forbid")

    id: str
    card_url: str
    token_env: str | None = None
    trust: Literal["external"] = "external"
    labels_add: list[str] = []


def load_external_agents(path: Path) -> list[ExternalAgentEntry]:
    """Parses `registry.yaml`. Returns [] if it doesn't exist yet (created by `agent add`)."""
    if not path.exists():
        return []
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [ExternalAgentEntry.model_validate(item) for item in raw.get("external_agents", [])]


def load_dotenv(path: Path) -> None:
    """Loads `KEY=VALUE` lines from `.env` into the environment, without overriding
    a variable the shell already set. Never logs a value; silently does nothing if
    `path` doesn't exist.
    """
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        os.environ.setdefault(key.strip(), value.strip())
