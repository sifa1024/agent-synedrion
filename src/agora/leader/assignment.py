"""Role assignment, V1 core of ADR-0004 §6.

1. Filter candidates per slot by `requires` labels.
2. Order slots by scarcity (fewest candidates first).
3. score = Q(tier) - cost_weight * cost + diversity_weight * diversity
           + prefers_weight * prefers_matched
4. Apply user pins first; deterministic tie-break by agent id.
5. Return assignments with their score breakdown.

Deferred to V2: effort presets (tier_preferred term), conflict / reuse / capacity rules.
"""
