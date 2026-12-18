"""Default backend: the LiteLLM Python SDK, embedded (ADR-0002 §3).

- Cost: `litellm.completion_cost()` on each response.
- Reasoning: pass `reasoning_effort` only to models whose profile has cap:reasoning.
- The proxy backend (`litellm-proxy`) is a later, optional variant.
"""
