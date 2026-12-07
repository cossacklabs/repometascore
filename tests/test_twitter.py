import asyncio

import pytest

from repometascore.contributor import Contributor
from repometascore.twitter_api import TwitterAPI

USER = {'data': {'id': '1', 'username': 'someone', 'name': 'Some One', 'location': 'Moscow',
                 'description': 'Backend developer'}}
ON = {'twitter_enabled': True, 'twitter_bearer_token': 'x-token'}


@pytest.fixture(autouse=True)
def no_env_token(monkeypatch):
    monkeypatch.delenv('TWITTER_BEARER_TOKEN', raising=False)


async def test_disabled_by_default_makes_no_requests(fake_session, fake_response):
    session = fake_session(lambda n, **kw: fake_response(200, USER))
    api = TwitterAPI(session=session, config={'twitter_bearer_token': 'x-token'})
    assert await api.initialize_tokens() is True
    assert await api.get_twitter_account_info('someone') == {}
    assert session.calls == 0


async def test_enabled_without_token_is_turned_off_without_aborting(fake_session, fake_response):
    session = fake_session(lambda n, **kw: fake_response(200, USER))
    api = TwitterAPI(session=session, config={'twitter_enabled': True})
    assert await api.initialize_tokens() is True
    assert api.enabled is False
    assert await api.get_twitter_account_info('someone') == {}
    assert session.calls == 0


async def test_lookup_uses_the_official_api_with_the_bearer_token(fake_session, fake_response):
    sent = []
    session = fake_session(lambda n, **kw: sent.append(kw) or fake_response(200, USER))
    api = TwitterAPI(session=session, config=ON)
    await api.initialize_tokens()
    assert await api.get_twitter_account_info('someone') == {
        'name': 'Some One', 'location': 'Moscow', 'bio': 'Backend developer'}
    [request] = sent
    assert request['url'] == 'https://api.x.com/2/users/by/username/someone'
    assert request['params'] == {'user.fields': 'name,location,description'}
    assert request['headers'] == {'Authorization': 'Bearer x-token'}


async def test_token_is_read_from_the_environment(fake_session, fake_response, monkeypatch):
    monkeypatch.setenv('TWITTER_BEARER_TOKEN', 'env-token')
    sent = []
    api = TwitterAPI(session=fake_session(lambda n, **kw: sent.append(kw) or fake_response(200, USER)),
                     config={'twitter_enabled': True})
    await api.initialize_tokens()
    await api.get_twitter_account_info('someone')
    assert sent[0]['headers'] == {'Authorization': 'Bearer env-token'}


async def test_unknown_account_is_empty_and_lookups_go_on(fake_session, fake_response):
    session = fake_session(lambda n, **kw: fake_response(404, {'title': 'Not Found Error'}) if n == 1
                           else fake_response(200, USER))
    api = TwitterAPI(session=session, config=ON)
    assert await api.get_twitter_account_info('gone') == {}
    assert api.enabled is True
    assert (await api.get_twitter_account_info('someone'))['location'] == 'Moscow'


@pytest.mark.parametrize('status', [401, 403])
async def test_refused_token_turns_lookups_off_for_the_run(fake_session, fake_response, status):
    session = fake_session(lambda n, **kw: fake_response(status, {'title': 'Unauthorized'}))
    api = TwitterAPI(session=session, config=ON)
    assert await api.get_twitter_account_info('someone') == {}
    assert await api.get_twitter_account_info('another') == {}
    assert api.enabled is False and session.calls == 1


async def test_long_rate_limit_turns_lookups_off(fake_session, fake_response):
    session = fake_session(lambda n, **kw: fake_response(429, {}, {'retry-after': '900'}))
    api = TwitterAPI(session=session, config=ON)
    assert await api.get_twitter_account_info('someone') == {}
    assert api.enabled is False and session.calls == 1


async def test_short_rate_limit_is_waited_out(fake_session, fake_response, no_backoff):
    session = fake_session(lambda n, **kw: fake_response(429, {}, {'retry-after': '20'}) if n == 1
                           else fake_response(200, USER))
    api = TwitterAPI(session=session, config=ON)
    assert (await api.get_twitter_account_info('someone'))['name'] == 'Some One'
    assert session.calls == 2
    assert no_backoff == [20]  # the wait X asked for, not the generic backoff


async def test_429_after_the_window_ended_gives_up(fake_session, fake_response):
    import time
    ended = str(int(time.time()) - 5)
    session = fake_session(lambda n, **kw: fake_response(429, {}, {'x-rate-limit-reset': ended}))
    api = TwitterAPI(session=session, config=ON)
    assert await api.get_twitter_account_info('someone') == {}
    assert api.enabled is False
    assert session.calls == TwitterAPI.MAX_RATE_LIMITED_IN_A_ROW + 1


async def test_missing_token_is_reported_at_default_verbosity(capsys):
    api = TwitterAPI(session=object(), config={'twitter_enabled': True})
    await api.initialize_tokens()
    assert 'bearer token' in capsys.readouterr().err


@pytest.mark.parametrize('handle', ['../users/me', 'name with space', 'a' * 16, ''])
async def test_handle_x_cannot_have_is_not_sent(fake_session, fake_response, handle):
    session = fake_session(lambda n, **kw: fake_response(200, USER))
    api = TwitterAPI(session=session, config=ON)
    assert await api.get_twitter_account_info(handle) == {}
    assert session.calls == 0


async def test_failed_lookup_returns_empty_and_releases_waiters(fake_session, fake_response):
    session = fake_session(lambda n, **kw: fake_response(500))
    api = TwitterAPI(session=session, config={**ON, 'request_max_retries': 0})
    results = await asyncio.gather(
        api.get_twitter_account_info('someone'),
        api.get_twitter_account_info('someone'),
    )
    assert results == [{}, {}] and session.calls == 1


async def test_profile_values_are_added_with_twitter_as_source(fake_session, fake_response):
    api = TwitterAPI(session=fake_session(lambda n, **kw: fake_response(200, USER)), config=ON)
    contributor = Contributor({'login': 'someone'})
    contributor.twitter_username = {'someone'}
    await contributor.fill_with_twitter_info(api)
    assert 'Moscow' in contributor.location and 'Backend developer' in contributor.bio
    assert contributor.sources_of('Moscow') == ['twitter']
