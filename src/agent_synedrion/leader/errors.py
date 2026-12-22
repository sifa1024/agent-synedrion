"""Reasons a question can fail that the user should read as they are."""


class QuestionError(Exception):
    """The question can't be answered. The message is shown to the user."""


class AssignmentError(QuestionError):
    """No agent can fill a slot (ADR-0004 §6 "Fallbacks")."""


class LimitReached(QuestionError):
    """A per-question limit stops any further call (ADR-0003)."""


class AgentCallFailed(QuestionError):
    """An agent the answer depends on failed, timed out or was unreachable."""
