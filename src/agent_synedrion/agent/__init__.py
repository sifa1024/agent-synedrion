"""Agent side: hosts agents (model + tools) behind A2A.

This is the only part of agent_synedrion that reads model API keys.
It must not import `agent_synedrion.leader`.
"""

import os

# Here because Python runs this file before any other module of the package, so before
# anything can import LiteLLM, which loads its price map while being imported. Left to
# itself it downloads one, and silently uses its bundled copy if that fails: the same
# models could get other tiers and costs from one run to the next (ADR-0004 §1a). Assigned,
# not `setdefault`: this is the project's policy, not something the shell decides.
os.environ["LITELLM_LOCAL_MODEL_COST_MAP"] = "True"
