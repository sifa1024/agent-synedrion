"""An external A2A agent's card, as somebody else's server would send it."""

from typing import Any

HOST = "https://agent.example"
CARD_URL = f"{HOST}/.well-known/agent-card.json"


def card_json(*, url: str = f"{HOST}/a2a", **fields: Any) -> dict[str, Any]:
    """The card of an agent that answers at `url`. `fields` adds to it or replaces parts."""
    return {
        "name": "remote-agent",
        "description": "Somebody else's agent.",
        "version": "1.0.0",
        "supportedInterfaces": [
            {"url": url, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
        ],
        "capabilities": {},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [{"id": "a", "name": "answer", "description": "Answers.", "tags": ["cap:x"]}],
        **fields,
    }
