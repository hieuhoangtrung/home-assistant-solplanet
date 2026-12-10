"""Regression tests for dongle endpoint selection in the HTTP client."""

from unittest.mock import Mock

import pytest
from aiohttp import ClientConnectorError

from custom_components.solplanet.client import SolplanetClient


class FakeResponse:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeSession:
    """Session that only accepts connections on the given URL prefixes."""

    def __init__(self, open_prefixes=(), timeout_prefixes=()):
        self.open_prefixes = tuple(open_prefixes)
        self.timeout_prefixes = tuple(timeout_prefixes)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if url.startswith(self.timeout_prefixes):
            raise TimeoutError
        if not url.startswith(self.open_prefixes):
            raise ClientConnectorError(Mock(), OSError(61, "Connection refused"))
        return FakeResponse()


def client_for(session):
    client = SolplanetClient("dongle.test", session, request_retries=0)

    async def parse(response):
        return {"ok": True}

    client._parse_response = parse
    return client


@pytest.mark.asyncio
async def test_http_dongle_keeps_default_endpoint():
    session = FakeSession(open_prefixes=("http://dongle.test:8484/",))
    client = client_for(session)

    assert await client.get("getdev.cgi") == {"ok": True}

    assert (client.scheme, client.port) == ("http", 8484)
    assert [url for url, _ in session.calls] == ["http://dongle.test:8484/getdev.cgi"]


@pytest.mark.asyncio
async def test_https_only_dongle_is_used_after_http_port_refuses():
    session = FakeSession(open_prefixes=("https://dongle.test:443/",))
    client = client_for(session)

    assert await client.get("getdev.cgi") == {"ok": True}
    assert (client.scheme, client.port) == ("https", 443)
    # The dongle certificate is self-signed.
    assert session.calls[-1][1]["ssl"] is False

    session.calls.clear()
    assert await client.get("getdev.cgi") == {"ok": True}
    assert [url for url, _ in session.calls] == ["https://dongle.test:443/getdev.cgi"]


@pytest.mark.asyncio
async def test_unreachable_dongle_raises_original_error_and_keeps_endpoint():
    session = FakeSession()
    client = client_for(session)

    with pytest.raises(ClientConnectorError):
        await client.get("getdev.cgi")

    assert (client.scheme, client.port) == ("http", 8484)


@pytest.mark.asyncio
async def test_timeout_does_not_switch_endpoint():
    session = FakeSession(
        open_prefixes=("https://dongle.test:443/",),
        timeout_prefixes=("http://dongle.test:8484/",),
    )
    client = client_for(session)

    with pytest.raises(TimeoutError):
        await client.get("getdev.cgi")

    assert [url for url, _ in session.calls] == ["http://dongle.test:8484/getdev.cgi"]
