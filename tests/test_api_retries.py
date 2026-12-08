import asyncio
import time

import pytest

from repometascore.abstract_api import RetriesExhausted
from repometascore.github_api import GithubAPI, NoTokensLeft

SECONDARY = {'message': 'You have exceeded a secondary rate limit. Please wait a few minutes before you try again.'}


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
    api.auth_tokens['Bearer t'].update(is_full=True, reset_time=int(time.time()) + 3600)
    with pytest.raises(NoTokensLeft):
        await api.get_random_token()


async def test_unknown_token_entry_uses_same_keys(monkeypatch):
    api = GithubAPI(session=object(), config={})

    async def stop(**kwargs):
        raise RuntimeError('stop')
    monkeypatch.setattr(api, 'request', stop)
    with pytest.raises(RuntimeError):
        await api.check_auth_token('Bearer new')
    assert {'is_good', 'reset_time', 'is_full'} <= set(api.auth_tokens['Bearer new'])
    assert await api.get_random_token() == 'Bearer new'


def test_github_api_accepts_no_config():
    api = GithubAPI(session=object())
    assert api.auth_tokens == {}


async def test_secondary_limit_honors_retry_after(fake_session, fake_response, no_backoff):
    session = fake_session(lambda n, **kw: fake_response(403, SECONDARY, {'retry-after': '30'}) if n == 1
                           else fake_response(200))
    api = GithubAPI(session=session, config={})
    resp = await api.request('GET', 'https://api.github.com/x', auth_check=True)
    assert resp.status == 200 and no_backoff == [30.0]


async def test_rate_limit_message_without_headers_waits_a_minute(fake_session, fake_response, no_backoff):
    session = fake_session(lambda n, **kw: fake_response(429, {}) if n == 1 else fake_response(200))
    api = GithubAPI(session=session, config={})
    await api.request('GET', 'https://api.github.com/x', auth_check=True)
    assert no_backoff == [GithubAPI.RATE_LIMIT_DEFAULT_WAIT]


async def test_exhausted_token_is_parked_and_another_used(fake_session, fake_response, monkeypatch):
    # always pick the first usable token, so token 'a' is tried before 'b'
    monkeypatch.setattr('repometascore.github_api.random.choice', lambda tokens: tokens[0])
    reset = int(time.time()) + 3600
    used = []

    def responder(n, headers, **kw):
        used.append(headers['Authorization'])
        if headers['Authorization'] == 'Bearer a':
            return fake_response(403, {'message': 'API rate limit exceeded for user ID 1.'},
                                 {'x-ratelimit-remaining': '0', 'x-ratelimit-reset': str(reset)})
        return fake_response(200, {'ok': 1})
    api = GithubAPI(session=fake_session(responder), config={'git_tokens': ['a', 'b']})
    for _ in range(5):
        resp = await api.request('GET', 'https://api.github.com/x')
        assert resp.status == 200
    assert api.auth_tokens['Bearer a']['is_full'] is True
    assert api.auth_tokens['Bearer a']['reset_time'] == reset
    assert used.count('Bearer a') == 1  # never picked again after being parked


async def test_forbidden_without_rate_limit_is_an_error(fake_session, fake_response):
    session = fake_session(lambda n, **kw: fake_response(403, {'message': 'Resource not accessible'}))
    api = GithubAPI(session=session, config={})
    with pytest.raises(Exception, match='Unpredicted response'):
        await api.request('GET', 'https://api.github.com/x', auth_check=True)


async def test_requests_send_api_version_and_bearer_token(fake_session, fake_response):
    sent = []
    session = fake_session(lambda n, **kw: sent.append(kw['headers']) or fake_response(200, {}))
    api = GithubAPI(session=session, config={'git_tokens': ['t']})
    await api.request('GET', 'https://api.github.com/x', headers={'X-Extra': '1'})
    assert sent[0] == {**GithubAPI.API_HEADERS, 'X-Extra': '1', 'Authorization': 'Bearer t'}


async def test_debug_output_does_not_show_tokens(capsys):
    class FailingSession:
        def request(self, **kwargs):
            raise asyncio.TimeoutError

    api = GithubAPI(session=FailingSession(), config={'request_max_retries': 0}, verbose=4)
    with pytest.raises(RetriesExhausted):
        await api.request('GET', 'https://api.github.com/x', headers={'Authorization': 'Bearer secret-token'},
                          auth_check=True)
    err = capsys.readouterr().err
    assert 'secret-token' not in err and '<redacted>' in err


async def test_stats_polling_does_not_spend_the_retry_budget(fake_session, fake_response):
    session = fake_session(lambda n, **kw: fake_response(202, {}))
    api = GithubAPI(session=session, config={'request_max_retries': 1})
    resp = await api.request('GET', 'https://api.github.com/repos/o/r/stats/contributors', auth_check=True)
    assert resp.status == 202
    assert session.calls == 6  # first answer + 5 polls, then the handler gives up
