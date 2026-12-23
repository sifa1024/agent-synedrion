"""What the user's Codex login offers: its models, and how much of the plan is used (ADR-0010).

Asked through `codex app-server`, the interface behind OpenAI's own editor extensions: requests
and replies are JSON, one per line. No model is asked, so it costs nothing. Apart from
`codex_exec.py`, because that needs LiteLLM, which can take 20 seconds to import.
"""

import asyncio
import json
import tempfile
from datetime import datetime, timedelta
from typing import Any

from agent_synedrion.agent.backends.cli_process import (
    ACCOUNT_TIMEOUT_S,
    CliError,
    inherited_env,
    running_cli,
)

# Where Codex keeps the login. Its default, but the user's config.toml can name another place, and
# only some of its commands read that file: they could find one login and `codex exec` another.
LOGIN_PLACE = '--config=cli_auth_credentials_store="file"'

NO_ANALYTICS = "--config=analytics.enabled=false"


async def codex_models() -> list[str]:
    models = (await _ask("model/list"))["data"]
    return [model["model"] for model in models if not model.get("hidden")]


async def codex_usage() -> str:
    """The used share of each window of the user's plan, one per line."""
    limits = (await _ask("account/rateLimits/read"))["rateLimits"]
    windows = [limits.get(name) for name in ("primary", "secondary")]
    return "\n".join(_window(window) for window in windows if window) or "no limits reported"


def _window(window: dict[str, Any]) -> str:
    text = f"{window['usedPercent']}% used"
    if minutes := window.get("windowDurationMins"):
        length = timedelta(minutes=minutes)
        span = f"{length.days} days" if length.days else f"{length.seconds // 3600} hours"
        text = f"Current {span}: {text}"
    if resets_at := window.get("resetsAt"):
        text += f", resets {datetime.fromtimestamp(resets_at):%b %d, %H:%M}"
    return text


async def _ask(method: str) -> dict[str, Any]:
    requests = [
        {"id": 1, "method": "initialize", "params": {"clientInfo": _CLIENT}},
        {"method": "initialized"},
        {"id": 2, "method": method, "params": {}},
    ]
    with tempfile.TemporaryDirectory() as scratch_dir:
        command = [
            "codex",
            "app-server",
            LOGIN_PLACE,
            NO_ANALYTICS,
            f"--log-dir={scratch_dir}",
        ]
        env = inherited_env("CODEX_HOME")
        try:
            async with (
                asyncio.timeout(ACCOUNT_TIMEOUT_S),
                running_cli(command, cwd=scratch_dir, env=env) as process,
            ):
                assert process.stdin and process.stdout  # noqa: S101 -- they are pipes, for mypy
                process.stdin.write("".join(f"{json.dumps(it)}\n" for it in requests).encode())
                async for line in process.stdout:  # it also reports things nobody asked for
                    reply = json.loads(line)
                    if reply.get("id") == 2:
                        return _result(reply)
        except TimeoutError:
            raise CliError(f"codex did not respond within {ACCOUNT_TIMEOUT_S}s") from None
        except ValueError:
            raise CliError("codex app-server said something that is not JSON") from None
    raise CliError("codex app-server ended without an answer")


def _result(reply: dict[str, Any]) -> dict[str, Any]:
    if "error" in reply:
        raise CliError(f"codex: {reply['error'].get('message')}")
    result: dict[str, Any] = reply["result"]
    return result


_CLIENT = {"name": "agent-synedrion", "version": "0"}
