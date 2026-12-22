"""Settings for every HTTP client this project creates."""

import httpx

from agent_synedrion.middleware.loopback_auth import is_loopback_host

# Replaces every proxy httpx takes from the environment. None means "connect directly".
_NO_PROXY: dict[str, None] = {"http://": None, "https://": None, "all://": None}


def proxy_mounts(url: str) -> dict[str, None]:
    """The `mounts` for an httpx client that will call `url`: no proxy if that is this
    machine. httpx itself makes no such exception, so with HTTP_PROXY set, a request to our
    own servers would hand the proxy the question and the bearer token.
    """
    return _NO_PROXY if is_loopback_host(httpx.URL(url).host) else {}
