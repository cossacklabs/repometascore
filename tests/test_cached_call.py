import asyncio

import pytest

from repometascore.abstract_api import RetriesExhausted
from repometascore.github_api import GithubAPI

ORG = 'https://api.github.com/orgs/acme'


def api_with(fake_session, responder):
    session = fake_session(responder)
    api = GithubAPI(session=session, config={'git_tokens': ['t'], 'request_max_retries': 1})
    return api, session


async def test_concurrent_callers_share_one_request(fake_session, fake_response):
    api, session = api_with(fake_session, lambda n, **kw: fake_response(200, {'location': 'Berlin'}))
    results = await asyncio.gather(*(api.get_company_info(ORG) for _ in range(5)))
    assert results == [{'location': 'Berlin'}] * 5
    assert session.calls == 1


async def test_waiters_get_the_error_instead_of_hanging(fake_session, fake_response):
    api, session = api_with(fake_session, lambda n, **kw: fake_response(503))
    api.allowed_time_to_wait = 3600  # the old behaviour would hang for an hour
    results = await asyncio.wait_for(
        asyncio.gather(*(api.get_company_info(ORG) for _ in range(3)), return_exceptions=True), timeout=2)
    assert all(isinstance(r, RetriesExhausted) for r in results)
    assert session.calls == 2  # one producer: first attempt + 1 retry


async def test_failure_is_remembered_for_the_run(fake_session, fake_response):
    api, session = api_with(fake_session, lambda n, **kw: fake_response(503))
    with pytest.raises(RetriesExhausted):
        await api.get_company_info(ORG)
    calls = session.calls
    with pytest.raises(RetriesExhausted):
        await api.get_company_info(ORG)
    assert session.calls == calls
