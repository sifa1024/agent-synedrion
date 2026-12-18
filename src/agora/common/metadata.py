"""Keys agora puts into A2A message and task metadata.

Every key is namespaced `agora.*` so it never collides with other A2A extensions.

- agora.agent_id        which agent produced this
- agora.slot_id         which slot of the team this task fills (role + index)
- agora.role            role id for this slot (ADR-0001 §1)
- agora.role_prompt     role prompt sent by the leader
- agora.usage           token usage reported by the agent (ADR-0002 §5)
- agora.cost_usd        cost of the model call(s) behind this event; null = unknown
- agora.budget_limited  set by the leader when the budget cap stopped the run

Secrets never go into metadata.
"""

AGENT_ID = "agora.agent_id"
SLOT_ID = "agora.slot_id"
ROLE = "agora.role"
ROLE_PROMPT = "agora.role_prompt"
USAGE = "agora.usage"
COST_USD = "agora.cost_usd"
BUDGET_LIMITED = "agora.budget_limited"
