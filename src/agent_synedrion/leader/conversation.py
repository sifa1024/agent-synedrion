"""What was said in a conversation, so that any agent can go on with it (ADR-0001, M4 amendments).

Agents remember nothing themselves. Whoever is next gets everything said before with the
message: another model, another provider's, or somebody else's agent.
"""

import json
from dataclasses import dataclass, field

from agent_synedrion.leader.handoff import marked, new_marker


@dataclass
class Conversation:
    """`may_cost`: the user agreed that agents that cost money may take over in it."""

    turns: list[dict[str, str]] = field(default_factory=list)
    may_cost: bool = False

    def add(self, asked: str, answered: str) -> None:
        self.turns.append({"asked": asked, "answered": answered})

    def next_message(self, text: str) -> str:
        """`text`, after everything said before. As JSON, so that no turn can fake another one."""
        if not self.turns:
            return text
        turns = json.dumps(self.turns, ensure_ascii=False)
        so_far = marked("the conversation so far, as JSON", turns, marker=new_marker())
        return f"{so_far}\n\nWhat comes next in it:\n\n{text}"
