"""Requests to this machine never go through a proxy (they carry the bearer token).

- with a proxy set in the shell, a loopback URL is still asked directly.
- any other URL still uses the proxy: it may be the only way out.
- every HTTP client we create follows this rule.
"""

import ast
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest

from agent_synedrion.chat import ChatError
from agent_synedrion.cli import _chat
from agent_synedrion.config import Settings
from agent_synedrion.http_client import proxy_mounts
from agent_synedrion.leader.card_import import CardImportError, fetch_card

SRC = Path(__file__).resolve().parents[1] / "src" / "agent_synedrion"


class _Refuse(BaseHTTPRequestHandler):
    """Stands in for a proxy: remembers what it was asked for."""

    def do_GET(self) -> None:
        assert isinstance(self.server, _Proxy)
        self.server.asked.append((self.path, self.headers.get("authorization")))
        self.send_error(502)

    def log_message(self, format: str, *args: object) -> None: ...


class _Proxy(HTTPServer):
    asked: list[tuple[str, str | None]]


@pytest.fixture
def proxy(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Proxy]:
    with _Proxy(("127.0.0.1", 0), _Refuse) as server:
        server.asked = []
        for name in ("HTTP_PROXY", "ALL_PROXY"):
            monkeypatch.setenv(name, f"http://127.0.0.1:{server.server_port}")
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        Thread(target=server.serve_forever, daemon=True).start()
        yield server
        server.shutdown()


def test_chat_does_not_send_its_token_to_a_proxy(settings: Settings, proxy: _Proxy) -> None:
    settings.leader.port = 9  # nothing listens there
    with pytest.raises(ChatError):
        _chat("hello", settings=settings, token="test-token", asked_for={})  # noqa: S106
    assert proxy.asked == []


async def test_card_on_this_machine_is_not_fetched_through_a_proxy(proxy: _Proxy) -> None:
    with pytest.raises(CardImportError):
        await fetch_card("http://127.0.0.1:9/card.json", bearer_token="test-token")  # noqa: S106
    assert proxy.asked == []


def test_other_servers_may_still_need_the_proxy() -> None:
    assert proxy_mounts("http://localhost:8700") == proxy_mounts("http://127.0.0.1:8700") != {}
    assert proxy_mounts("https://agent.example") == {}


def test_every_http_client_follows_the_rule() -> None:
    offenders = [
        f"{path.relative_to(SRC)}:{node.lineno}"
        for path in SRC.rglob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        if isinstance(node.func.value, ast.Name) and node.func.value.id == "httpx"
        if node.func.attr in {"AsyncClient", "Client", "get", "post", "request", "stream"}
        if "mounts" not in {keyword.arg for keyword in node.keywords}
    ]
    assert offenders == []
