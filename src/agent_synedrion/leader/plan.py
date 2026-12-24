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

# How work for others starts. It has to be the first thing in the reply: an answer can contain such
# JSON too, as an example (ADR-0005, M4.9). Models like to make it bold.
_WORK = re.compile(r"\s*\**(?P<kind>DELEGATE|REVISE):(?P<work>.*)", re.DOTALL)


class PlanError(Exception):
    """The work can't be handed out. The message is meant for the main agent and for the user."""


def plannable_labels(agents: Iterable[Collection[str]], *, work_roles: Iterable[str]) -> list[str]:
    """What a subtask may require, from the labels of each agent. Not a role that has a file: the
    subtask names that one itself (ADR-0004, M4.9).
    """
    named = {f"role:{role}" for role in work_roles}
    tags = {tag for agent in agents for tag in agent} - named
    return sorted(tag for tag in tags if _PLANNABLE_LABEL.fullmatch(tag))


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
    text: str,
    *,
    max_subtasks: int,
    labels: Sequence[str],
    agents: Sequence[Collection[str]],
    can_revise: Collection[int],
) -> Plan | Revision | None:
    """The work in the main agent's reply, or None if the reply is an answer. Models often put a
    code fence around the JSON. `max_subtasks` is 0 if it can't hand out any, `labels` what it was
    told it can require, `agents` the labels of each agent, `can_revise` the numbers of the
    subtasks whose results it can send back.
    """
    found = _WORK.fullmatch(text)
    if found is None:
        return None
    kind = Plan if found["kind"] == "DELEGATE" else Revision
    written = found["work"]
    try:
        work = kind.model_validate_json(written[written.find("{") : written.rfind("}") + 1])
    except ValidationError as error:
        problem = error.errors()[0]
        where = ".".join(str(part) for part in problem["loc"])
        raise PlanError(f"{where}: {problem['msg']}" if where else problem["msg"]) from error

    if isinstance(work, Plan):
        _check_subtasks(work, max_subtasks=max_subtasks, labels=labels, agents=agents)
    elif isinstance(work, Revision):
        for fault in work.revise:
            if fault.subtask not in can_revise:
                raise PlanError(f"no result of subtask {fault.subtask} can be sent back now")
    return work


def _check_subtasks(
    plan: Plan, *, max_subtasks: int, labels: Sequence[str], agents: Sequence[Collection[str]]
) -> None:
    if not max_subtasks:
        raise PlanError("no subtasks can be handed out now")
    if len(plan.subtasks) > max_subtasks:
        raise PlanError(f"it has {len(plan.subtasks)} subtasks, but at most {max_subtasks} allowed")
    unknown = {label for subtask in plan.subtasks for label in subtask.requires} - set(labels)
    if unknown:
        raise PlanError(f"`requires` takes only these labels: {', '.join(labels) or 'none'}")
    for number, subtask in enumerate(plan.subtasks, start=1):
        if not any(set(subtask.requires) <= set(agent) for agent in agents):
            raise PlanError(
                f"no agent has all the labels that subtask {number} requires "
                f"({', '.join(subtask.requires)}). Split it, or require less"
            )
