"""The main agent's side of delegate mode: what it is told, and whether it answered, handed out
work, or sent results back.

That is untrusted model output: nothing in it runs unless all of it is valid.
"""

import re
from collections.abc import Collection, Iterable, Sequence

from pydantic import ValidationError

from agent_synedrion.common.schemas import Plan, Revision
from agent_synedrion.config import RoleConfig

# The labels a subtask may ask for: what an agent is specialised in. Only plain names, since
# the main agent reads them and an external agent's card may have been written to mislead it.
_PLANNABLE_LABEL = re.compile(r"(role|tool):[a-z0-9][a-z0-9_-]{0,39}")

# Where work for others starts. An answer can contain JSON too, but hardly one of these lists.
_WORK_START = re.compile(r'\{[^{}\[\]]*"(?P<kind>subtasks|revise)"\s*:')


class PlanError(Exception):
    """The work can't be handed out. The message is meant for the main agent and for the user."""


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


def parse_work(
    text: str, *, max_subtasks: int, labels: Sequence[str], can_revise: Collection[int]
) -> Plan | Revision | None:
    """The work in the main agent's reply, or None if the reply is an answer. Models often put
    text or a code fence around it. `max_subtasks` is 0 if it can't hand out any, `can_revise`
    the numbers of the subtasks whose results it can send back.
    """
    start = _WORK_START.search(text)
    if start is None:
        return None
    kind = Plan if start["kind"] == "subtasks" else Revision
    try:
        work = kind.model_validate_json(text[start.start() : text.rfind("}") + 1])
    except ValidationError as error:
        problem = error.errors()[0]
        where = ".".join(str(part) for part in problem["loc"])
        raise PlanError(f"{where}: {problem['msg']}" if where else problem["msg"]) from error

    if isinstance(work, Plan):
        _check_subtasks(work, max_subtasks=max_subtasks, labels=labels)
    elif isinstance(work, Revision):
        for fault in work.revise:
            if fault.subtask not in can_revise:
                raise PlanError(f"no result of subtask {fault.subtask} can be sent back now")
    return work


def _check_subtasks(plan: Plan, *, max_subtasks: int, labels: Sequence[str]) -> None:
    if not max_subtasks:
        raise PlanError("no subtasks can be handed out now")
    if len(plan.subtasks) > max_subtasks:
        raise PlanError(f"it has {len(plan.subtasks)} subtasks, but at most {max_subtasks} allowed")
    unknown = {label for subtask in plan.subtasks for label in subtask.requires} - set(labels)
    if unknown:
        raise PlanError(f"`requires` takes only these labels: {', '.join(labels) or 'none'}")
