"""`agent-synedrion agent add <card-url>`: import an external A2A agent.

Fetch the card, validate it against the A2A 1.0 schema, show name / skills / tags to the user,
and write it to config/registry.yaml with `trust: external`. Refuse plain http to
non-loopback hosts. An optional `token_env` names the env var holding that agent's token.
"""

import ipaddress
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import yaml
from a2a.client import A2ACardResolver, AgentCardResolutionError
from a2a.types import AgentCard

from agent_synedrion.common.settings import ExternalAgentEntry


class CardImportError(Exception):
    """A card could not be safely fetched or validated for import."""


def _is_loopback_host(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


async def fetch_card_for_import(card_url: str, *, httpx_client: httpx.AsyncClient) -> AgentCard:
    """Fetches and validates the card at `card_url`.

    Refuses plain `http://` to a non-loopback host before making any request (ADR-0008
    §4): a card import is the one place V1 lets the user point at an arbitrary URL, and a
    plain-http request to a real host can be redirected or intercepted in transit.
    """
    parsed = urlsplit(card_url)
    if parsed.scheme == "http" and not _is_loopback_host(parsed.hostname or ""):
        raise CardImportError(f"refusing plain http to a non-loopback host: {card_url} (use https)")
    try:
        resolver = A2ACardResolver(httpx_client, base_url=card_url, agent_card_path="")
        return await resolver.get_agent_card()
    except AgentCardResolutionError as error:
        raise CardImportError(
            f"could not fetch or validate the card at {card_url}: {error}"
        ) from error


def write_external_agent(registry_path: Path, entry: ExternalAgentEntry) -> None:
    """Appends `entry` to config/registry.yaml's `external_agents` list.

    Creates the file if it doesn't exist yet. Does not dedupe by id -- re-running `agent
    add` for the same agent adds another entry; the registry simply keeps the last one
    (Registry is keyed by id), but the YAML file is left for the user to tidy up.
    """
    raw: dict[str, object] = {}
    if registry_path.exists():
        raw = yaml.safe_load(registry_path.read_text(encoding="utf-8")) or {}
    existing = raw.get("external_agents")
    external_agents: list[object] = list(existing) if isinstance(existing, list) else []
    external_agents.append(
        {key: value for key, value in entry.model_dump().items() if value not in (None, [])}
    )
    raw["external_agents"] = external_agents
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    registry_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
