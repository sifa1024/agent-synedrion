"""`agent-synedrion agent add <card-url>`: import an external A2A agent.

Fetch the card, validate it against the A2A 1.0 schema, show name / skills / tags to the user,
and write it to config/registry.yaml with `trust: external`. Refuse plain http to
non-loopback hosts. An optional `token_env` names the env var holding that agent's token.
"""
