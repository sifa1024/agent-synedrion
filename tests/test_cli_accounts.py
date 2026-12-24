"""What the official CLIs say about the user's login (ADR-0010): models, and how much is used.

- Claude Code's own `/usage` text is shown without its tips; the full name of the newest model of
  each kind is what `claude` says it would use.
- Codex's windows are shown with the used share and the reset time; hidden models are left out.
- both run with the few environment variables a CLI needs, and never with a key.
- a CLI that fails, says something else or nothing at all is a `CliError`, with its reason.

No real CLI, no login, no network: stand-in scripts take their place on PATH. What they print was
recorded from Claude Code 2.1.355 and Codex 0.180.0.
"""

import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from agent_synedrion.agent.backends.claude_print import claude_models, claude_usage
from agent_synedrion.agent.backends.cli_process import CliError
from agent_synedrion.agent.backends.codex_account import codex_models, codex_usage

_CLAUDE = """#!{python}
import json, os, sys
assert sys.stdin.read() == "/usage" and "OPENAI_API_KEY" not in os.environ
arguments = sys.argv[1:]
assert arguments[arguments.index("--tools") + 1] == ""
if "stream-json" in arguments:
    kind = arguments[arguments.index("--model") + 1]
    print(json.dumps({{"type": "system", "subtype": "hook"}}))
    print(json.dumps({{"type": "system", "subtype": "init", "model": f"claude-{{kind}}-9"}}))
print(json.dumps({{"type": "result", "result": {usage!r}}}))
"""

_CODEX = """#!{python}
import json, os, sys, time
assert sys.argv[1] == "app-server" and "OPENAI_API_KEY" not in os.environ
for line in sys.stdin:
    request = json.loads(line)
    if request.get("id") == 1:
        print(json.dumps({{"id": 1, "result": {{}}}}), flush=True)
        print(json.dumps({{"method": "remoteControl/status/changed", "params": {{}}}}), flush=True)
    if request.get("id") == 2:
        print(json.dumps({{"id": 2, **{replies!r}.get(request["method"], {{}})}}), flush=True)
        time.sleep(30)  # it waits for more requests: the caller has to stop it
"""


@pytest.fixture
def install(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[..., None]:
    def put(name: str, script: str, **values: Any) -> None:
        path = tmp_path / name
        path.write_text(script.format(python=sys.executable, **values), encoding="utf-8")
        path.chmod(0o755)
        monkeypatch.setenv("PATH", str(tmp_path))
        monkeypatch.setenv("OPENAI_API_KEY", "secret")

    return put


async def test_claude_usage_and_models(install: Callable[..., None]) -> None:
    install("claude", _CLAUDE, usage="Current session: 8% used\n\nWhat's contributing to it?\n...")

    assert await claude_usage() == "Current session: 8% used"
    assert await claude_models() == [
        "claude-opus-9",
        "claude-sonnet-9",
        "claude-haiku-9",
        "claude-fable-9",
    ]


async def test_codex_usage_and_models(
    install: Callable[..., None], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TZ", "UTC")
    limits = {
        "primary": {"usedPercent": 12, "windowDurationMins": 300, "resetsAt": None},
        "secondary": {"usedPercent": 8, "windowDurationMins": 10080, "resetsAt": 1798628483},
    }
    models = [{"model": "gpt-a", "hidden": False}, {"model": "gpt-b", "hidden": True}]
    replies = {
        "account/rateLimits/read": {"result": {"rateLimits": limits}},
        "model/list": {"result": {"data": models}},
    }
    install("codex", _CODEX, replies=replies)

    first, second = (await codex_usage()).splitlines()
    assert first == "Current 5 hours: 12% used"
    assert second.startswith("Current 7 days: 8% used, resets Dec 3")
    assert await codex_models() == ["gpt-a"]


_LOG_IN = """print('{{"type": "result", "result": "log in"}}'); exit(1)"""
_REFUSED = """print('{{"id": 2, "error": {{"message": "log in"}}}}')"""


@pytest.mark.parametrize(
    ("name", "script", "ask", "reason"),
    [
        ("claude", "print('oops')", claude_usage, "didn't say how much"),
        ("claude", "print('oops')", claude_models, "didn't say which model"),
        ("claude", _LOG_IN, claude_usage, "log in"),
        ("codex", "print('oops')", codex_usage, "not JSON"),
        ("codex", "pass", codex_usage, "without an answer"),
        ("codex", _REFUSED, codex_models, "log in"),
    ],
)
async def test_reason_is_shown(
    install: Callable[..., None],
    name: str,
    script: str,
    ask: Callable[[], Awaitable[object]],
    reason: str,
) -> None:
    install(name, "#!{python}\n" + script)

    with pytest.raises(CliError, match=reason):
        await ask()
