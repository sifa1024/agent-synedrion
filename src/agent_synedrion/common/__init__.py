"""Shared contracts between the leader and the agents.

Data shapes and constants only: no logic, no I/O, no network.
Red line: `agent_synedrion.leader` and `agent_synedrion.agent` may import
`agent_synedrion.common`, never each other.
A future Go leader must honour exactly these contracts, so keep them small and explicit.
"""
