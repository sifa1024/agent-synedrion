"""Leader side: pure orchestration.

Holds no model API keys (ADR-0002 §4). Talks to agents only over A2A.
Must not import `agent_synedrion.agent`.
"""
