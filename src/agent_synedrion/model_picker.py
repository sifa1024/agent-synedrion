"""Picking a model to add, from what the user's logins and keys offer (ADR-0010 §3)."""

import asyncio
import shutil
from collections.abc import Callable, Container, Mapping
from dataclasses import dataclass

from rich.console import Console

from agent_synedrion.agent.backends.claude_print import claude_models
from agent_synedrion.agent.backends.codex_account import codex_models
from agent_synedrion.config import ModelEntry
from agent_synedrion.terminal import literal

_KEY = "_API_KEY"  # how LiteLLM names the key of a provider: `<PROVIDER>_API_KEY`


@dataclass(frozen=True)
class _Source:
    models: Callable[[], list[str]]
    entry: Mapping[str, str]  # what the entry says besides its id and its model


def pick(options: Mapping[str, str], question: str, console: Console) -> str:
    """The option whose number the user types, or else what they typed. `options` maps each one
    to what to show next to it.
    """
    for number, (option, about) in enumerate(options.items(), start=1):
        console.print(literal(f"  {number}  {option}  {about}".rstrip()))
    typed = console.input(question).strip()
    numbered = dict(enumerate(options, start=1))
    return numbered.get(int(typed), typed) if typed.isdecimal() else typed


def pick_model(
    environment: Mapping[str, str], *, taken: Container[str], console: Console
) -> ModelEntry | None:
    """A new entry for `config/models.yaml`, or None if the user doesn't want one after all.
    `environment` is where the keys are; `taken` are the ids of the agents the user has.
    """
    sources = _sources(environment)
    if not sources:
        console.print(
            "Nothing to pick from: neither Claude Code nor Codex is installed, and no "
            "<PROVIDER>_API_KEY is set in .env."
        )
        return None
    source = sources.get(pick(dict.fromkeys(sources, ""), "Where is the model? ", console))
    if source is None:
        return None

    with console.status("Getting the list ..."):
        try:
            offered, problem = source.models(), ""
        except Exception as error:  # noqa: BLE001 -- without a list, the user can still type a name
            offered, problem = [], f": {error}"
    if not offered:
        console.print(literal(f"There is no list{problem}"))
    model = pick(dict.fromkeys(offered, ""), "Number, or the name of another model: ", console)
    if not model:
        return None

    default = model.rpartition("/")[2]
    prompt = literal(f"Id for this agent [{default}]: ")
    while (agent_id := console.input(prompt).strip() or default) in taken:
        console.print(literal(f"You already have an agent called {agent_id!r}."))
    return ModelEntry.model_validate({"id": agent_id, "litellm": model, **source.entry})


def _sources(environment: Mapping[str, str]) -> dict[str, _Source]:
    """What there is on this machine, by the name the user sees."""
    sources = {}
    if shutil.which("claude"):
        sources["Claude Code, with your login"] = _Source(
            lambda: asyncio.run(claude_models()), {"backend": "claude_print"}
        )
    if shutil.which("codex"):
        sources["Codex, with your ChatGPT login"] = _Source(
            lambda: asyncio.run(codex_models()), {"backend": "codex_exec"}
        )
    for name in sorted(environment):
        if name.endswith(_KEY) and environment[name]:
            sources[name] = _Source(_models_of(name, environment[name]), {"key_env": name})
    return sources


def _models_of(key_env: str, key: str) -> Callable[[], list[str]]:
    def models() -> list[str]:
        # It imports LiteLLM, which can take 20 seconds.
        from agent_synedrion.agent.backends.litellm_sdk import api_models

        return api_models(key_env.removesuffix(_KEY).lower(), key)

    return models
