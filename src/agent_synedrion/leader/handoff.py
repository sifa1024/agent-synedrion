"""How text travels from one agent to the next (ADR-0006 §1): in full, and marked as data.

What a user, a planner or a worker wrote can contain instructions. The next agent is told to
treat everything between the markers as material to work on.
"""

import secrets


def new_marker() -> str:
    """For one message. Random, so that no text can contain it and end its own block early."""
    return secrets.token_hex(6)


def marked(source: str, text: str, *, marker: str) -> str:
    return f"<<<{marker} {source}>>>\n{text}\n<<<end {marker}>>>"
