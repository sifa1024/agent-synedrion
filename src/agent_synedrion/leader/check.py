"""What the main agent and the verifier say about a check (ADR-0009), and how it is read.

Both are model output. All that is read from it is whether to check, and whether anything was
found; the rest is text for the user or for another model.
"""

import re

# What the verifier has to know can follow on the same line. Models like to make it bold.
_CHECK_LINE = re.compile(
    r"\s*\**CHECK:\**[ \t]*(?P<context>[^\n]*)\n\s*(?P<answer>\S.*)", re.DOTALL
)
_NOTHING_FOUND = re.compile(r"\W*NO PROBLEMS\W*", re.IGNORECASE)


def split_check_line(reply: str) -> tuple[str | None, str]:
    """What the verifier has to know, or None if the main agent asks for no check, and the
    answer without that line.
    """
    match = _CHECK_LINE.fullmatch(reply)
    return (match["context"].strip(), match["answer"]) if match else (None, reply)


def found_nothing(verdict: str) -> bool:
    return _NOTHING_FOUND.fullmatch(verdict) is not None
