import time

import pytest

from repometascore.abstract_api import RetriesExhausted
from repometascore.github_api import GithubAPI, NoTokensLeft

SECONDARY = {'message': GithubAPI.EXCEEDED_SECONDARY_MSG}


async def test_persistent_5xx_stops_after_max_retries(fake_session, fake_response):
    session = fake_session(lambda n, **kw: fake_response(503))
    api = GithubAPI(session=session, config={'request_max_retries': 3})
    with pytest.raises(RetriesExhausted):
        await api.request('GET', 'https://api.github.com/x', auth_check=True)
    assert session.calls == 4  # first attempt + 3 retries


async def test_transient_5xx_recovers(fake_session, fake_response):
    session = fake_session(lambda n, **kw: fake_response(503) if n <= 2 else fake_response(200, {'ok': 1}))
    api = GithubAPI(session=session, config={'request_max_retries': 3})
    resp = await api.request('GET', 'https://api.github.com/x', auth_check=True)
    assert resp.status == 200


async def test_secondary_rate_limit_does_not_consume_retry_budget(fake_session, fake_response):
    session = fake_session(lambda n, **kw: fake_response(403, SECONDARY) if n <= 10 else fake_response(200))
    api = GithubAPI(session=session, config={'request_max_retries': 3})
    resp = await api.request('GET', 'https://api.github.com/x', auth_check=True)
    assert resp.status == 200
    assert session.calls == 11


async def test_backoff_grows_while_rate_limited(fake_session, fake_response, monkeypatch):
    session = fake_session(lambda n, **kw: fake_response(403, SECONDARY) if n <= 4 else fake_response(200))
    api = GithubAPI(session=session, config={'request_max_retries': 3})
    seen = []
    monkeypatch.setattr(api, 'request_limit_timeout', lambda retry_num: seen.append(retry_num) or 0)
    await api.request('GET', 'https://api.github.com/x', auth_check=True)
    assert seen == [1, 2, 3, 4]


async def test_long_token_cooldown_raises_instead_of_waiting():
    api = GithubAPI(session=object(), config={'git_tokens': ['t']})
    api.allowed_time_to_wait = 60
    api.auth_tokens['token t'].update(is_full=True, reset_time=int(time.time()) + 3600)
    with pytest.raises(NoTokensLeft):
        await api.get_random_token()


async def test_unknown_token_entry_uses_same_keys(monkeypatch):
    api = GithubAPI(session=object(), config={})

    async def stop(**kwargs):
        raise RuntimeError('stop')
    monkeypatch.setattr(api, 'request', stop)
    with pytest.raises(RuntimeError):
        await api.check_auth_token('token new')
    assert {'is_good', 'reset_time', 'is_full'} <= set(api.auth_tokens['token new'])
    assert await api.get_random_token() == 'token new'


def test_github_api_accepts_no_config():
    api = GithubAPI(session=object())
    assert api.auth_tokens == {}
