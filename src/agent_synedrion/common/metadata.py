"""Keys agent_synedrion puts into A2A message and task metadata.

Every key is namespaced `agent_synedrion.*` so it never collides with other A2A extensions.

- agent_synedrion.agent_id        which agent produced this
- agent_synedrion.slot_id         which slot of the team this task fills (role + index)
- agent_synedrion.role            role id for this slot (ADR-0001 §1)
- agent_synedrion.role_prompt     role prompt sent by the leader
- agent_synedrion.usage           token usage reported by the agent (ADR-0002 §5)
- agent_synedrion.cost_usd        cost of the model call(s) behind this event; null = unknown
- agent_synedrion.cost_billed     false when cost_usd is an equivalent, not a bill (ADR-0007 §3)
- agent_synedrion.cost_report     set by the leader on an answer: a CostReport
- agent_synedrion.team            set by the leader on an answer: its list of Assignments
- agent_synedrion.budget_limited  set by the leader when the budget cap stopped the run

Secrets never go into metadata.
"""

AGENT_ID = "agent_synedrion.agent_id"
SLOT_ID = "agent_synedrion.slot_id"
ROLE = "agent_synedrion.role"
ROLE_PROMPT = "agent_synedrion.role_prompt"
USAGE = "agent_synedrion.usage"
COST_USD = "agent_synedrion.cost_usd"
COST_BILLED = "agent_synedrion.cost_billed"
COST_REPORT = "agent_synedrion.cost_report"
TEAM = "agent_synedrion.team"
BUDGET_LIMITED = "agent_synedrion.budget_limited"

# Identifies the Agent Card extension that carries a model's `Price` (ADR-0004). An A2A
# extension is a named, optional addition to a card that other A2A clients can ignore.
PRICING_EXTENSION_URI = "urn:agent-synedrion:extension:pricing:v1"
