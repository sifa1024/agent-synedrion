"""Config files: the committed defaults load, and unsafe values are refused.

- `config/agent_synedrion.yaml`, every mode and every role it ships with are valid.
- models.yaml and registry.yaml may be missing or list nothing.
- a server can't be configured to listen beyond this machine (AGENTS.md §7).
- a limit can't be zero, negative or infinite, which would switch it off.
"""

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from agent_synedrion.config import (
    Settings,
    load_external_agents,
    load_mode,
    load_model_entries,
    load_role,
    load_settings,
)

CONFIG = Path(__file__).resolve().parents[1] / "config"


def test_committed_config_is_valid() -> None:
    settings = load_settings(CONFIG / "agent_synedrion.yaml")
    assert load_mode(CONFIG / "modes", settings.leader.default_mode).slots

    for path in (CONFIG / "modes").glob("*.yaml"):
        for slot in load_mode(CONFIG / "modes", path.stem).slots:
            assert load_role(CONFIG / "roles", slot.role).prompt


@pytest.mark.parametrize("content", [None, "", "models:\nexternal_agents:\n"])
def test_no_models_and_no_external_agents_is_valid(tmp_path: Path, content: str | None) -> None:
    path = tmp_path / "some.yaml"
    if content is not None:
        path.write_text(content, encoding="utf-8")

    assert load_model_entries(path) == []
    assert load_external_agents(path) == []


@pytest.mark.parametrize("address", ["0.0.0.0", "192.168.1.10", "::"])  # noqa: S104
def test_only_loopback_addresses_are_allowed(settings: Settings, address: str) -> None:
    raw = settings.model_dump()
    raw["leader"]["bind"] = address
    with pytest.raises(ValidationError, match="loopback"):
        Settings.model_validate(raw)


@pytest.mark.parametrize(
    ("limit", "value"),
    [
        ("budget_cap_usd", 0),
        ("budget_cap_usd", float("inf")),
        ("max_calls_per_question", 0),
        ("question_timeout_s", -1),
    ],
)
def test_limits_cannot_be_switched_off(settings: Settings, limit: str, value: Any) -> None:
    raw = settings.model_dump()
    raw["limits"][limit] = value
    with pytest.raises(ValidationError):
        Settings.model_validate(raw)
