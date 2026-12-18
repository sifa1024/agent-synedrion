"""To implement in M4 (delegate mode), end to end with the fake backend.

- question -> plan -> parallel workers -> synthesizer -> answer
- a plan with more than max_subtasks is rejected
- invalid planner JSON is rejected, nothing runs
- exceeding the budget cap stops new turns and marks the answer budget-limited
- cancelling the question cancels every running subtask
"""
