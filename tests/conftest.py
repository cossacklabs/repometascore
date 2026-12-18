import json
import os

import pytest

from repometascore.abstract_api import AbstractAPI
from repometascore.github_api import GithubAPI

DEFAULT_CONFIG = os.path.join(os.path.dirname(__file__), '..', 'repometascore', 'data', 'config.json')


def _let_aioresponses_build_responses():
    """aioresponses 0.7.9, the newest, does not work with aiohttp 3.14 as it is:
    - it builds ClientResponse without the `stream_writer` argument 3.14 requires; a mocked
      response sends nothing, so its writer only reports that no bytes went out;
    - it feeds the whole body into a stream with a 64 KiB limit, and 3.14 then asks the
      connection, which a mock does not have, to pause reading; the limit is raised."""
    import inspect
    from types import SimpleNamespace

    import aioresponses.core
    from aiohttp import ClientResponse, StreamReader
    from aiohttp.client_proto import ResponseHandler
    if 'stream_writer' not in inspect.signature(ClientResponse.__init__).parameters:
        return

    def stream_reader_factory(loop=None):
        return StreamReader(ResponseHandler(loop=loop), limit=2 ** 24, loop=loop)
    aioresponses.core.stream_reader_factory = stream_reader_factory

    class MockedResponse(ClientResponse):
        def __init__(self, *args, stream_writer=None, **kwargs):
            super().__init__(*args, stream_writer=stream_writer or SimpleNamespace(output_size=0), **kwargs)

    aioresponses.core.ClientResponse = MockedResponse


_let_aioresponses_build_responses()


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    """Retries and rate-limit waits must not sleep in tests; waits are recorded in `sleeps`."""
    monkeypatch.setattr(AbstractAPI, 'request_limit_timeout', lambda self, retry_num: 0)
    sleeps = []

    async def fake_sleep(self, seconds):
        sleeps.append(seconds)
    monkeypatch.setattr(GithubAPI, '_sleep', fake_sleep)
    return sleeps


@pytest.fixture
def default_config():
    with open(DEFAULT_CONFIG) as f:
        return json.load(f)


@pytest.fixture
def config_file(tmp_path):
    """Write a config with the given content and return its path."""
    def _write(content: dict) -> str:
        path = tmp_path / 'config.json'
        path.write_text(json.dumps(content))
        return str(path)
    return _write


class FakeResponse:
    def __init__(self, status, body=None, headers=None):
        self.status = status
        self._body = body if body is not None else {}
        self.headers = headers or {}

    async def read(self):
        return b''

    async def json(self):
        return self._body

    async def text(self):
        return json.dumps(self._body)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class FakeSession:
    """Minimal stand-in for aiohttp.ClientSession: `responder(call_number, **request_kwargs)` returns a FakeResponse."""

    closed = False

    def __init__(self, responder):
        self.responder = responder
        self.calls = 0

    def request(self, **kwargs):
        self.calls += 1
        return self.responder(self.calls, **kwargs)


@pytest.fixture
def fake_session():
    return FakeSession


@pytest.fixture
def fake_response():
    return FakeResponse
