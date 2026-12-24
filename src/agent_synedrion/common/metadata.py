"""Names agent_synedrion uses in A2A messages, tasks and Agent Cards. First the metadata keys.

Every key is namespaced `agent_synedrion.*` so it never collides with other A2A extensions.

- agent_synedrion.role            role id for this slot (ADR-0001 §1)
- agent_synedrion.role_prompt     role prompt sent by the leader
- agent_synedrion.deadline        when the leader stops waiting, as Unix time; the agent stops
                                  then too, retries and queued calls included (ADR-0003)
- agent_synedrion.keep_until      when the agent can forget this conversation, as Unix time; left
                                  out for the one with the user, which has no end (ADR-0001)
- agent_synedrion.mode            the mode the user wants for this question (ADR-0005)
- agent_synedrion.main_agent      the agent the user wants as the main agent (ADR-0001)
- agent_synedrion.budget_usd      the most the user wants this question to cost (ADR-0003)
- agent_synedrion.check           whether another agent should look for faults in the answer; left
                                  out, the main agent decides (ADR-0009)
- agent_synedrion.usage           tokens and web searches the agent used (ADR-0002 §5)
- agent_synedrion.cost_usd        cost of the model call(s) behind this event; null = unknown
- agent_synedrion.cost_billed     false when cost_usd is an equivalent, not a bill (ADR-0007 §3)
- agent_synedrion.model           the model that answered, as its provider calls it
- agent_synedrion.instead_of      the configured model, if another one answered (ADR-0007 §2)
- agent_synedrion.cost_report     set by the leader on an answer: a CostReport
- agent_synedrion.notes           set by the leader on an answer: what the user should know
                                  about it, such as a missing part
- agent_synedrion.team            set by the leader on an answer: its list of Assignments

Secrets never go into metadata.
"""

ROLE = "agent_synedrion.role"
ROLE_PROMPT = "agent_synedrion.role_prompt"
DEADLINE = "agent_synedrion.deadline"
KEEP_UNTIL = "agent_synedrion.keep_until"
MODE = "agent_synedrion.mode"
MAIN_AGENT = "agent_synedrion.main_agent"
BUDGET = "agent_synedrion.budget_usd"
CHECK = "agent_synedrion.check"
USAGE = "agent_synedrion.usage"
COST_USD = "agent_synedrion.cost_usd"
COST_BILLED = "agent_synedrion.cost_billed"
MODEL = "agent_synedrion.model"
INSTEAD_OF = "agent_synedrion.instead_of"
COST_REPORT = "agent_synedrion.cost_report"
NOTES = "agent_synedrion.notes"
TEAM = "agent_synedrion.team"

# Identifies the Agent Card extension that carries a model's `Price` (ADR-0004). An A2A
# extension is a named, optional addition to a card that other A2A clients can ignore.
PRICING_EXTENSION_URI = "urn:agent-synedrion:extension:pricing:v1"

# The label on the card of an agent whose calls a subscription pays for, so that they don't cost
# extra (ADR-0003).
PAID_BY_SUBSCRIPTION = "billing:subscription"
