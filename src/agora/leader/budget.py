"""Cost ledger and budget cap.

- Sum agora.cost_usd per answer and per agent; unknown stays unknown (ADR-0002 §5).
- Before launching each turn, check `limits.budget_cap_usd`. If the next turn would exceed it,
  launch nothing more, ask the synthesizer to conclude, and set agora.budget_limited
  (ADR-0003 §4-§5; the only part of ADR-0003 in V1).
"""
