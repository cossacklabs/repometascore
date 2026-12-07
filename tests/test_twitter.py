import asyncio

from repometascore.twitter_api import TwitterAPI


async def test_disabled_by_default_makes_no_requests(fake_session, fake_response):
    session = fake_session(lambda n, **kw: fake_response(200))
    api = TwitterAPI(session=session, config={})
    assert await api.initialize_tokens() is True
    assert await api.get_twitter_account_info('someone') == {}
    assert session.calls == 0


async def test_failed_token_init_disables_twitter_without_aborting(fake_session, fake_response):
    session = fake_session(lambda n, **kw: fake_response(404))
    api = TwitterAPI(session=session, config={'twitter_enabled': True})
    assert await api.initialize_tokens() is True
    assert api.enabled is False


async def test_failed_lookup_returns_empty_and_releases_waiters(fake_session, fake_response):
    session = fake_session(lambda n, **kw: fake_response(403))
    api = TwitterAPI(session=session, config={'twitter_enabled': True})
    api.twitter_guest_token = 'guest'
    results = await asyncio.gather(
        api.get_twitter_account_info('someone'),
        api.get_twitter_account_info('someone'),
    )
    assert results == [{}, {}]
