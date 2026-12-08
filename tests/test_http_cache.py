"""On-disk cache revalidated with ETags."""
import os
import stat

from repometascore.github_api import GithubAPI
from tests.conftest import FakeResponse, FakeSession

URL = 'https://api.github.com/users/bob'


async def test_unchanged_response_comes_from_cache(tmp_path):
    path = str(tmp_path / 'cache.sqlite')
    sent = []

    def responder(n, headers, **kw):
        sent.append(dict(headers))
        if headers.get('If-None-Match') == '"v1"':
            return FakeResponse(304)
        return BodyResponse(200, b'{"login": "bob"}', {'ETag': '"v1"'})

    api = GithubAPI(session=FakeSession(responder), config={'git_tokens': ['t'], 'http_cache_path': path})
    first = await api.request('GET', URL)
    assert await first.json() == {'login': 'bob'}
    api.http_cache.close()

    api = GithubAPI(session=FakeSession(responder), config={'git_tokens': ['t'], 'http_cache_path': path})
    second = await api.request('GET', URL)
    assert second.status == 200 and await second.json() == {'login': 'bob'}
    assert 'If-None-Match' not in sent[0] and sent[1]['If-None-Match'] == '"v1"'
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    api.http_cache.close()


async def test_changed_response_replaces_the_cached_one(tmp_path):
    path = str(tmp_path / 'cache.sqlite')
    bodies = iter([(b'{"v": 1}', '"a"'), (b'{"v": 2}', '"b"'), (b'{"v": 2}', '"b"')])

    def responder(n, headers, **kw):
        body, etag = next(bodies)
        if headers.get('If-None-Match') == etag:
            return FakeResponse(304)
        return BodyResponse(200, body, {'ETag': etag})

    api = GithubAPI(session=FakeSession(responder), config={'git_tokens': ['t'], 'http_cache_path': path})
    assert await (await api.request('GET', URL)).json() == {'v': 1}
    assert await (await api.request('GET', URL)).json() == {'v': 2}
    assert await (await api.request('GET', URL)).json() == {'v': 2}
    api.http_cache.close()


async def test_no_cache_file_without_the_option(tmp_path):
    api = GithubAPI(session=FakeSession(lambda n, **kw: FakeResponse(200, {})), config={'git_tokens': ['t']})
    await api.request('GET', URL)
    assert api.http_cache is None and list(tmp_path.iterdir()) == []


class BodyResponse(FakeResponse):
    def __init__(self, status, raw: bytes, headers=None):
        super().__init__(status, None, headers)
        self._raw = raw

    released = False

    async def __aexit__(self, *exc):
        self.released = True
        return False

    async def read(self):
        # like aiohttp: no read() once the connection is released
        if self.released:
            raise ConnectionError('Connection closed')
        return self._raw

    async def text(self):
        return self._raw.decode('utf-8')

    async def json(self):
        import json
        return json.loads(self._raw)


def test_existing_cache_file_is_made_private(tmp_path):
    path = tmp_path / 'cache.sqlite'
    path.touch(mode=0o644)
    os.chmod(path, 0o644)
    from repometascore.http_cache import HttpCache
    HttpCache(str(path)).close()
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


async def test_token_is_sent_only_to_the_github_api(tmp_path):
    import pytest
    session = FakeSession(lambda n, **kw: FakeResponse(200))
    api = GithubAPI(session=session, config={'git_tokens': ['t']})
    for url in ['https://evil.example/users/bob', 'http://api.github.com/users/bob',
                'https://api.github.com.evil.example/users/bob']:
        with pytest.raises(ValueError):
            await api.request('GET', url)
    assert session.calls == 0
