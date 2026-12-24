"""Guards for the architecture red lines in AGENTS.md. These run from day one."""

import ast
import importlib
import pkgutil
import subprocess
import sys
from pathlib import Path

import pytest

import agent_synedrion

SRC = Path(__file__).resolve().parents[1] / "src" / "agent_synedrion"


def _imported_modules(target: Path) -> set[str]:
    """Every absolute module name imported by a module, or anywhere under a package."""
    names: set[str] = set()
    for path in [target] if target.is_file() else target.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names.add(node.module)
    return names


def test_every_module_imports() -> None:
    for module in pkgutil.walk_packages(agent_synedrion.__path__, prefix="agent_synedrion."):
        importlib.import_module(module.name)


def test_leader_never_imports_agent() -> None:
    offenders = {
        m for m in _imported_modules(SRC / "leader") if m.startswith("agent_synedrion.agent")
    }
    assert not offenders, f"leader must talk to agents over A2A only, found: {offenders}"


def test_agent_never_imports_leader() -> None:
    offenders = {
        m for m in _imported_modules(SRC / "agent") if m.startswith("agent_synedrion.leader")
    }
    assert not offenders, f"agent must not depend on the leader, found: {offenders}"


def test_common_imports_no_package_with_logic() -> None:
    offenders = {
        m
        for m in _imported_modules(SRC / "common")
        if m.startswith("agent_synedrion.") and not m.startswith("agent_synedrion.common")
    }
    assert not offenders, f"common holds shared contracts only, found: {offenders}"


def test_common_holds_no_logic() -> None:
    """Shapes and constants only. What starts with `_` helps a shape to read its own values."""
    offenders = [
        f"{path.name}: {node.name}"
        for path in (SRC / "common").glob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and not node.name.startswith("_")
    ]
    assert not offenders, f"logic goes in a package named after its purpose, found: {offenders}"


@pytest.mark.parametrize("name", ["a2a", "middleware", "config.py", "pricing.py"])
def test_code_used_by_both_sides_imports_neither(name: str) -> None:
    offenders = {
        m
        for m in _imported_modules(SRC / name)
        if m.startswith(("agent_synedrion.agent", "agent_synedrion.leader"))
    }
    assert not offenders, f"{name} must not depend on either side, found: {offenders}"


def test_only_entry_points_read_config_files() -> None:
    readers = {
        str(path.relative_to(SRC))
        for path in SRC.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.ImportFrom) and node.module == "agent_synedrion.config"
        if any(alias.name.startswith(("load_", "read_")) for alias in node.names)
    }
    assert readers == {"cli.py", "agent/__main__.py", "leader/__main__.py"}


def test_cli_and_leader_start_without_litellm() -> None:
    """LiteLLM is slow to import, and only the agent host has any use for it."""
    code = (
        "import sys, agent_synedrion.cli, agent_synedrion.leader.__main__;"
        "sys.exit('litellm' in sys.modules)"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0  # noqa: S603
