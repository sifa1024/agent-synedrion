"""The planner's side of delegate mode: what it is told, and whether its plan can be used.

A plan is untrusted model output: nothing in it runs unless all of it is valid.
"""

import re
from collections.abc import Iterable, Sequence

from pydantic import ValidationError

from agent_synedrion.common.schemas import Plan
from agent_synedrion.config import RoleConfig

# The labels a subtask may ask for: what an agent is specialised in. Only plain names, since
# the planner reads them and an external agent's card may have been written to mislead it.
_PLANNABLE_LABEL = re.compile(r"(role|tool):[a-z0-9][a-z0-9_-]{0,39}")


class PlanError(Exception):
    """The plan can't be used. The message is meant for the planner and for the user."""


def plannable_labels(tags: Iterable[str]) -> list[str]:
    return sorted({tag for tag in tags if _PLANNABLE_LABEL.fullmatch(tag)})


def planner_role(role: RoleConfig, *, max_subtasks: int, labels: Sequence[str]) -> RoleConfig:
    """`role` with the blanks in its prompt filled in. Not with `str.format`: the prompt
    contains JSON.
    """
    prompt = role.prompt.replace("{max_subtasks}", str(max_subtasks))
    prompt = prompt.replace("{labels}", ", ".join(labels) or "none")
    return role.model_copy(update={"prompt": prompt})


def parse_plan(text: str, *, max_subtasks: int, labels: Sequence[str]) -> Plan:
    """The plan in the planner's answer. Models often put text or a code fence around it."""
    try:
        plan = Plan.model_validate_json(text[text.find("{") : text.rfind("}") + 1])
    except ValidationError as error:
        problem = error.errors()[0]
        where = ".".join(str(part) for part in problem["loc"])
        raise PlanError(f"{where}: {problem['msg']}" if where else problem["msg"]) from error

    if len(plan.subtasks) > max_subtasks:
        raise PlanError(f"it has {len(plan.subtasks)} subtasks, but at most {max_subtasks} allowed")
    unknown = {label for subtask in plan.subtasks for label in subtask.requires} - set(labels)
    if unknown:
        raise PlanError(f"no available agent has the label {', '.join(sorted(unknown))}")
    return plan
