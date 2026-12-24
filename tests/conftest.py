"""Shared fixtures. Tests never call a real model API: use agent_synedrion.agent.backends.fake."""

import pytest

# First, before any test module imports LiteLLM: this pins its price map to the bundled one,
# which would otherwise be downloaded.
import agent_synedrion.agent  # noqa: F401
from agent_synedrion.config import Settings


@pytest.fixture
def settings() -> Settings:
    """Fixed values, so that editing config/agent_synedrion.yaml never breaks a test."""
    return Settings.model_validate(
        {
            "leader": {"bind": "127.0.0.1", "port": 8700, "default_mode": "single"},
            "agent_host": {"bind": "127.0.0.1", "port": 8701},
            "auth": {"token_env": "AGENT_SYNEDRION_TOKEN"},
            "limits": {
                "budget_cap_usd": 0.25,
                "worker_budget_share": 0.7,
                "max_calls_per_question": 3,
                "max_subtasks": 5,
                "max_revise_rounds": 1,
                "subtask_timeout_s": 5,
                "question_timeout_s": 10,
            },
            "assignment": {
                "cost_weight": 0.5,
                "diversity_weight": 0.3,
                "prefers_weight": 0.2,
                "tier_quality": {
                    "frontier": 1.0,
                    "standard": 0.6,
                    "local": 0.4,
                    "fast": 0.3,
                    "unclassified": 0.3,
                },
                "pins": {},
            },
        }
    )
