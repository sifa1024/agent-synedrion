"""What every call cost, kept on the user's own disk (ADR-0004): one JSON object per line.

Only numbers and names. Never a question, an answer or a reason for a failure: those can
repeat what the user wrote.
"""

import json
import logging
from datetime import UTC, datetime
from pathlib import Path

from agent_synedrion.leader.run import QuestionRun

_logger = logging.getLogger(__name__)


class UsageLog:
    """Appends to the file at `path`, and creates it when there is something to write."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def write(self, question_id: str, run: QuestionRun) -> None:
        """One line per call of `run`. A full disk is no reason to lose an answer, so a
        failure is only reported in the leader's own log.
        """
        common = {
            "time": datetime.now(UTC).isoformat(timespec="seconds"),
            "question_id": question_id,
            "mode": run.mode,
        }
        lines = [
            json.dumps({**common, **call.model_dump()}) + "\n" for call in run.cost_report().calls
        ]
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as file:
                file.writelines(lines)
        except OSError as error:
            _logger.warning("could not write %s: %s", self._path, error.strerror)
