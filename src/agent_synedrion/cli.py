"""Command-line entry point. The CLI is a client: it holds no task state.

V1 commands (docs/roadmap.md):

    agent-synedrion init         Detect keys and Ollama, write config/models.yaml (ADR-0002 §6)
    agent-synedrion doctor       One minimal call per model: reachable? price known? labels?
    agent-synedrion agent list   Every agent the leader may call, with its labels
    agent-synedrion agent add <card-url>
                                  Import an external A2A agent into config/registry.yaml (untrusted)
    agent-synedrion serve        Start the agent host and the leader, bound to 127.0.0.1
    agent-synedrion chat         Terminal chat: ask, watch subtasks stream, see the cost

`agent-synedrion chat` talks to the leader over A2A, exactly like any other A2A client would.
"""

from pathlib import Path

import typer
from rich.console import Console
from rich.table import Table

from agent_synedrion.agent.profile import build_profiles
from agent_synedrion.common.settings import load_model_entries

MODELS_PATH = Path("config/models.yaml")

app = typer.Typer()
agent_app = typer.Typer()
app.add_typer(agent_app, name="agent")


@agent_app.command("list")
def agent_list() -> None:
    """Every agent agent-synedrion would generate from config/models.yaml, with its labels."""
    if not MODELS_PATH.exists():
        typer.echo(f"No {MODELS_PATH} yet. Copy config/models.yaml.example to get started.")
        raise typer.Exit(code=1)

    entries = load_model_entries(MODELS_PATH)
    if not entries:
        typer.echo(f"No models configured in {MODELS_PATH}.")
        return

    table = Table("id", "provider", "labels")
    for profile in build_profiles(entries):
        table.add_row(profile.id, profile.provider, ", ".join(profile.labels()))
    Console().print(table)


def main() -> None:
    app()
