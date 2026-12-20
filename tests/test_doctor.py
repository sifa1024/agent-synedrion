"""`agent-synedrion doctor`: one minimal call per model, reachable? price known? labels? (M2).

- a model that answers is reported reachable, with its price-known flag and labels.
- a model whose call fails is reported not reachable, without crashing the whole command.
- missing config/models.yaml exits with a clear message instead of a traceback.
"""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import litellm
import pytest
from typer.testing import CliRunner

from agent_synedrion.cli import app

runner = CliRunner()


def _fake_response(content: str = "ok") -> SimpleNamespace:
    usage = SimpleNamespace(prompt_tokens=3, completion_tokens=1, completion_tokens_details=None)
    message = SimpleNamespace(content=content)
    return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)


@pytest.fixture(autouse=True)
def _fake_model_info(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_get_model_info(model: str, **_: object) -> dict[str, object]:
        return {
            "input_cost_per_token": 10e-6,
            "output_cost_per_token": 30e-6,
            "litellm_provider": "acme",
        }

    monkeypatch.setattr(litellm, "get_model_info", fake_get_model_info)
    monkeypatch.setattr(litellm, "completion_cost", lambda **_: 0.001)


def _write_models_yaml(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "models.yaml").write_text(
        "models:\n  - id: reachable-model\n    litellm: acme/good\n"
        "  - id: broken-model\n    litellm: acme/bad\n",
        encoding="utf-8",
    )


def test_doctor_reports_reachable_and_unreachable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _write_models_yaml(tmp_path)

    async def fake_acompletion(model: str, **_: Any) -> SimpleNamespace:
        if model == "acme/bad":
            raise RuntimeError("simulated provider outage")
        return _fake_response()

    monkeypatch.setattr(litellm, "acompletion", fake_acompletion)

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 0
    assert "reachable-model" in result.output
    assert "broken-model" in result.output
    assert "simulated provider outage" in result.output


def test_doctor_without_models_file_exits_cleanly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)

    result = runner.invoke(app, ["doctor"])

    assert result.exit_code == 1
    assert "models.yaml" in result.output
