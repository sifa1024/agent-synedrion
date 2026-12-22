"""Build an A2A Agent Card for each agent (ADR-0002 §2).

- One card per agent (model + tools), not per role (ADR-0001 §3).
- Labels go into the card's skill `tags` (ADR-0004 §4), the price into an extension.
- Never include keys, env var values or local file paths.
"""

from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentExtension,
    AgentInterface,
    AgentSkill,
    HTTPAuthSecurityScheme,
    SecurityRequirement,
    SecurityScheme,
    StringList,
)
from a2a.utils.constants import PROTOCOL_VERSION_CURRENT, TransportProtocol

from agent_synedrion.agent.profile import ModelProfile
from agent_synedrion.common.metadata import PRICING_EXTENSION_URI

SYNEDRION_VERSION = "0.0.1"
BEARER_SECURITY_SCHEME = "synedrion-bearer"
DEFAULT_MODE = "text/plain"


def build_agent_card(profile: ModelProfile, *, base_url: str) -> AgentCard:
    """Builds the Agent Card for one agent.

    `base_url` is where its A2A endpoint is served, e.g. `http://127.0.0.1:8701/agents/<id>`.
    """
    # The JSON-RPC route is mounted at "/" under the agent's path; without a trailing
    # slash here, clients get redirected there and most HTTP clients don't follow by default.
    rpc_url = base_url if base_url.endswith("/") else f"{base_url}/"
    skill = AgentSkill(
        id=profile.id,
        name=profile.id,
        description=f"Completes a task as the '{profile.id}' agent.",
        tags=profile.labels(),
        input_modes=[DEFAULT_MODE],
        output_modes=[DEFAULT_MODE],
    )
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
    return AgentCard(
        name=profile.id,
        description=(
            f"agent-synedrion agent for model '{profile.id}' (provider: {profile.provider})."
        ),
        version=SYNEDRION_VERSION,
        supported_interfaces=[
            AgentInterface(
                url=rpc_url,
                protocol_binding=TransportProtocol.JSONRPC.value,
                protocol_version=PROTOCOL_VERSION_CURRENT,
            )
        ],
        capabilities=AgentCapabilities(
            streaming=False, push_notifications=False, extensions=extensions
        ),
        default_input_modes=[DEFAULT_MODE],
        default_output_modes=[DEFAULT_MODE],
        skills=[skill],
        security_schemes={
            BEARER_SECURITY_SCHEME: SecurityScheme(
                http_auth_security_scheme=HTTPAuthSecurityScheme(scheme="bearer"),
            ),
        },
        security_requirements=[
            SecurityRequirement(schemes={BEARER_SECURITY_SCHEME: StringList(list=[])}),
        ],
    )
