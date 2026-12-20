"""Delegate (collaboration) mode, V1.

1. Planner slot: split the question into at most `max_subtasks` Subtasks (validated Plan).
2. Assign each subtask to an agent (assignment.py), using the subtask's `requires`.
3. Run independent subtasks in parallel, dependent ones in order; stream progress.
4. Synthesizer slot: merge the SubtaskResults into one answer.
5. Attach the cost breakdown; respect the budget cap throughout.

The plan is untrusted model output: only Subtasks that fit the schema may run.
"""
