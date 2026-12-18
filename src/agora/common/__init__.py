"""Shared contracts between the leader and the agents.

Data shapes and constants only: no logic, no I/O, no network.
Red line: `agora.leader` and `agora.agent` may import `agora.common`, never each other.
A future Go leader must honour exactly these contracts, so keep them small and explicit.
"""
