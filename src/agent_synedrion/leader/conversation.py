"""What an agent has missed when it joins a conversation (ADR-0001, M4 amendments).

Agents keep their conversations themselves, by A2A `contextId`: the user's own agents share them
in the agent host, an external agent has its own. So the leader only sends what is new. It notes
what was said for one case: whoever is next keeps its conversations somewhere else, and was not
there for all of this one.
"""

import json
from dataclasses import dataclass, field

from agent_synedrion.leader.handoff import marked, new_marker


@dataclass
class Conversation:
    """`id` is its A2A `contextId`. `may_cost`: the user agreed that agents that cost money may
    take over in it. A `memory` is where an agent keeps its conversations
    (`RegistryEntry.memory`).
    """

    id: str
    may_cost: bool = False
    _turns: list[dict[str, str]] = field(default_factory=list)
    _heard: dict[str, int] = field(default_factory=dict)  # by memory: how many turns it has

    def message_for(self, memory: str, text: str) -> str:
        """`text`, after the turns that are not in `memory` yet. Those as JSON, so that no turn
        can fake another one.
        """
        missed = self._turns[self._heard.get(memory, 0) :]
        if not missed:
            return text
        turns = json.dumps(missed, ensure_ascii=False)
        block = marked("what was said while you were not here, as JSON", turns, marker=new_marker())
        return f"{block}\n\nWhat comes next:\n\n{text}"

    def add(self, asked: str, answered: str, *, memory: str) -> None:
        """A turn by an agent, which now has everything so far in its `memory`."""
        self._turns.append({"asked": asked, "answered": answered})
        self._heard[memory] = len(self._turns)

    def end_question(self, question: str, answer: str) -> None:
        """Notes an answer that no agent gave: results that could not be merged. One without the
        line that asks for a check (ADR-0009) is no other answer.
        """
        if not self._turns or answer not in self._turns[-1]["answered"]:
            self._turns.append({"asked": question, "answered": answer})
