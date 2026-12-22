"""Build an A2A Agent Card for each agent (ADR-0002 §2).

- One card per agent (model + tools), not per role (ADR-0001 §3).
- Labels go into the card's skill `tags` (ADR-0004 §4), the price into an extension.
- Never include keys, env var values or local file paths.
"""

from a2a.types import AgentCard, AgentExtension

from agent_synedrion.a2a.agent_card import build_card
from agent_synedrion.agent.profile import ModelProfile
from agent_synedrion.common.metadata import PRICING_EXTENSION_URI


def build_agent_card(profile: ModelProfile, *, base_url: str) -> AgentCard:
    """Builds the Agent Card for one agent.

    `base_url` is where its A2A endpoint is served, e.g. `http://127.0.0.1:8701/agents/<id>`.
    """
    # No extension at all when the price is unknown: a reader must not mistake it for 0.
    extensions = []
    if profile.price is not None:
        extensions.append(
            AgentExtension(
                uri=PRICING_EXTENSION_URI,
                description="List price in USD per 1M tokens.",
                params=profile.price.model_dump(),
            )
        )
    return build_card(
        name=profile.id,
        description=(
            f"agent-synedrion agent for model '{profile.id}' (provider: {profile.provider})."
        ),
        skill_id=profile.id,
        skill_description=f"Completes a task as the '{profile.id}' agent.",
        tags=profile.labels(),
        base_url=base_url,
        extensions=extensions,
    )
