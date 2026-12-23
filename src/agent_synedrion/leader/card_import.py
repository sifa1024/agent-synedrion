"""Agent Cards from the network: fetching one safely, and adding its agent to the registry.

A card says where its agent wants to be called, so it decides where questions and tokens go.
That is only accepted within the server the user registered (ADR-0008 §4).
"""

from collections.abc import Iterator
from pathlib import Path

import httpx
import yaml
from a2a.client import A2ACardResolver, AgentCardResolutionError
from a2a.types import AgentCard
from a2a.utils.errors import InvalidParamsError
from a2a.utils.proto_utils import validate_proto_required_fields
from google.protobuf.json_format import MessageToDict  # type: ignore[import-untyped]

from agent_synedrion.config import ExternalAgentEntry
from agent_synedrion.http_client import proxy_mounts
from agent_synedrion.middleware.loopback_auth import is_loopback_host


class CardImportError(Exception):
    """A card could not be safely fetched or validated for import."""


class CardNeedsToken(CardImportError):
    """The server only shows the card to somebody with a (valid) token."""


def _parse_url(url: str, name: str) -> httpx.URL:
    try:
        return httpx.URL(url)
    except httpx.InvalidURL as error:
        raise CardImportError(f"{name} is not a valid URL: {error}") from error


def _server(url: httpx.URL) -> str:
    """The part of `url` that is safe to show: no user name, password or query."""
    return f"{url.scheme}://{url.netloc.decode('ascii')}"


def _require_https(url: httpx.URL, name: str) -> None:
    if url.scheme != "https" and not (url.scheme == "http" and is_loopback_host(url.host)):
        raise CardImportError(
            f"{name} is on {_server(url)}: refusing anything but https to a non-loopback host"
        )


def _is_same_server(one: httpx.URL, other: httpx.URL) -> bool:
    """Same scheme, host and port. All names for this machine count as one host."""
    same_host = one.host == other.host or (
        is_loopback_host(one.host) and is_loopback_host(other.host)
    )
    return same_host and (one.scheme, one.port) == (other.scheme, other.port)


def _urls(part: object) -> Iterator[tuple[str, str]]:
    """Every URL anywhere in a card, with the name of its field."""
    if isinstance(part, list):
        for item in part:
            yield from _urls(item)
    elif isinstance(part, dict):
        for name, value in part.items():
            if isinstance(value, str) and name.lower().endswith("url"):
                yield name, value
            else:
                yield from _urls(value)


def _check_urls(card: AgentCard, *, registered: httpx.URL) -> None:
    for name, url in _urls(MessageToDict(card)):
        name = f"the card's {name}"
        _require_https(_parse_url(url, name), name)
    for interface in card.supported_interfaces:
        answers_at = _parse_url(interface.url, "the card's url")
        if not _is_same_server(answers_at, registered):
            raise CardImportError(
                f"the card sends questions to another server, {_server(answers_at)}, "
                f"instead of {_server(registered)}"
            )


def _check_required_fields(card: AgentCard) -> None:
    """The SDK accepts any JSON object as a card, and leaves out what it doesn't know."""
    try:
        validate_proto_required_fields(card)
    except InvalidParamsError as error:
        missing = ", ".join(problem["field"] for problem in (error.data or {})["errors"])
        raise CardImportError(f"not an Agent Card: missing or empty: {missing}") from error


async def fetch_card(
    card_url: str,
    *,
    bearer_token: str | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AgentCard:
    """Fetches and validates the card at `card_url`, sending `bearer_token` if there is one.

    Used by `agent add` and each time the leader starts, so both make the same checks.
    """
    registered = _parse_url(card_url, "the card's address")
    _require_https(registered, "the card")
    headers = {"authorization": f"Bearer {bearer_token}"} if bearer_token else {}
    try:
        async with httpx.AsyncClient(
            transport=transport, headers=headers, mounts=proxy_mounts(card_url)
        ) as httpx_client:
            resolver = A2ACardResolver(httpx_client, base_url=card_url, agent_card_path="")
            card = await resolver.get_agent_card()
    except AgentCardResolutionError as error:
        refused = error.status_code in (httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN)
        # Not the error's own text: it repeats the whole address, which can have a password in it.
        reason = f"HTTP {error.status_code}" if error.status_code else error.__cause__
        raise (CardNeedsToken if refused else CardImportError)(
            f"could not fetch or validate the card at {_server(registered)}: {reason}"
        ) from error
    _check_required_fields(card)
    _check_urls(card, registered=registered)
    return card


def write_external_agent(registry_path: Path, entry: ExternalAgentEntry) -> None:
    """Appends `entry` to config/registry.yaml's `external_agents` list.

    Creates the file if it doesn't exist yet. The caller has checked that the id is free.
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
