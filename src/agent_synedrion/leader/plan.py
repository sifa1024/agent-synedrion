"""The main agent's side of delegate mode: what it is told, and whether it answered or handed out
work.

A plan is untrusted model output: nothing in it runs unless all of it is valid.
"""

import re
from collections.abc import Iterable, Mapping, Sequence

from pydantic import ValidationError

from agent_synedrion.common.schemas import Plan
from agent_synedrion.config import RoleConfig

# The labels a subtask may ask for: what an agent is specialised in. Only plain names, since
# the main agent reads them and an external agent's card may have been written to mislead it.
_PLANNABLE_LABEL = re.compile(r"(role|tool):[a-z0-9][a-z0-9_-]{0,39}")

# Where a plan starts. An answer can contain JSON too, but hardly a list of subtasks.
_PLAN_START = re.compile(r'\{[^{}\[\]]*"subtasks"\s*:')


class PlanError(Exception):
    """The plan can't be used. The message is meant for the main agent and for the user."""


def plannable_labels(tags: Iterable[str]) -> list[str]:
    return sorted({tag for tag in tags if _PLANNABLE_LABEL.fullmatch(tag)})


def main_role(
    role: RoleConfig, *, max_subtasks: int, labels: Sequence[str], work_roles: Iterable[RoleConfig]
) -> RoleConfig:
    """`role` with the blanks in its prompt filled in. Not with `str.format`: the prompt
    contains JSON. `work_roles` are those a subtask can have.
    """
    prompt = role.prompt.replace("{max_subtasks}", str(max_subtasks))
    prompt = prompt.replace("{labels}", ", ".join(labels) or "none")
    offered = "\n".join(f"  - {work.id}: {work.description}" for work in work_roles)
    prompt = prompt.replace("{roles}", offered)
    return role.model_copy(update={"prompt": prompt})


def parse_plan(
    text: str, *, max_subtasks: int, labels: Sequence[str], can_continue: Mapping[int, str]
) -> Plan | None:
    """The plan in the main agent's reply, or None if the reply is an answer. Models often put
    text or a code fence around a plan. `can_continue`: the worker's slot of each subtask, by
    number, that has a result.
    """
    start = _PLAN_START.search(text)
    if start is None:
        return None
    try:
        plan = Plan.model_validate_json(text[start.start() : text.rfind("}") + 1])
    except ValidationError as error:
        problem = error.errors()[0]
        where = ".".join(str(part) for part in problem["loc"])
        raise PlanError(f"{where}: {problem['msg']}" if where else problem["msg"]) from error

    if len(plan.subtasks) > max_subtasks:
        raise PlanError(f"it has {len(plan.subtasks)} subtasks, but at most {max_subtasks} allowed")
    unknown = {label for subtask in plan.subtasks for label in subtask.requires} - set(labels)
    if unknown:
        raise PlanError(f"`requires` takes only these labels: {', '.join(labels) or 'none'}")
    continued = [subtask.continues for subtask in plan.subtasks if subtask.continues is not None]
    for number in continued:
        if number not in can_continue:
            raise PlanError(f"there is no result of subtask {number} to continue")
    if len({can_continue[number] for number in continued}) < len(continued):
        raise PlanError("two subtasks go on with the same worker, which does one thing at a time")
    return plan
