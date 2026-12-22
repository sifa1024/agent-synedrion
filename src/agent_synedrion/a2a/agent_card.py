"""The parts every Agent Card of ours has in common: version, endpoint, bearer auth.

An Agent Card is the public description an A2A server gives of itself. The caller supplies
what differs: names, descriptions, tags and extensions.
"""

from collections.abc import Sequence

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

from agent_synedrion import __version__

_BEARER_SECURITY_SCHEME = "synedrion-bearer"
_TEXT_ONLY = ["text/plain"]


def build_card(
    *,
    name: str,
    description: str,
    skill_id: str,
    skill_description: str,
    tags: Sequence[str],
    base_url: str,
    extensions: Sequence[AgentExtension] = (),
) -> AgentCard:
    """An Agent Card with one skill, for the A2A server at `base_url`."""
    # The JSON-RPC route is mounted at "/" under the server's path; without a trailing
    # slash here, clients get redirected there and most HTTP clients don't follow by default.
    rpc_url = base_url if base_url.endswith("/") else f"{base_url}/"
    skill = AgentSkill(
        id=skill_id,
        name=skill_id,
        description=skill_description,
        tags=tags,
        input_modes=_TEXT_ONLY,
        output_modes=_TEXT_ONLY,
    )
    return AgentCard(
        name=name,
        description=description,
        version=__version__,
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
        default_input_modes=_TEXT_ONLY,
        default_output_modes=_TEXT_ONLY,
        skills=[skill],
        security_schemes={
            _BEARER_SECURITY_SCHEME: SecurityScheme(
                http_auth_security_scheme=HTTPAuthSecurityScheme(scheme="bearer"),
            ),
        },
        security_requirements=[
            SecurityRequirement(schemes={_BEARER_SECURITY_SCHEME: StringList(list=[])}),
        ],
    )
