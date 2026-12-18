"""A2A clients for registered agents.

- Parallel sends with a per-call timeout.
- Cancellation propagates: cancelling a question cancels all of its subtasks.
- Bounded concurrency per agent.
"""
