"""Requests in flight are bounded, and profiles are fetched once per run."""
import asyncio
import re

from aioresponses import aioresponses

from repometascore.github_api import GithubAPI
from tests.conftest import FakeResponse, FakeSession
from tests.test_scan import API, REPO, mock_repo, scanner  # noqa: F401 (fixture)


class SlowResponse(FakeResponse):
    in_flight = 0
    peak = 0

    async def __aenter__(self):
        SlowResponse.in_flight += 1
        SlowResponse.peak = max(SlowResponse.peak, SlowResponse.in_flight)
        await asyncio.sleep(0.01)
        return self

    async def __aexit__(self, *exc):
        SlowResponse.in_flight -= 1
        return False


async def test_requests_in_flight_are_bounded():
    api = GithubAPI(session=FakeSession(lambda n, **kw: SlowResponse(200, {})),
                    config={'git_tokens': ['t'], 'max_concurrent_requests': 3})
    api.auth_tokens['Bearer t'].update(is_good=True)
    await asyncio.gather(*(api.request('GET', f'{API}/x/{i}') for i in range(12)))
    assert SlowResponse.peak == 3


async def test_backoff_does_not_hold_a_slot(no_backoff):
    # one request keeps failing with 500 while another one must still get through
    def responder(n, url, **kw):
        return FakeResponse(500) if url.endswith('/bad') else FakeResponse(200, {'ok': 1})
    api = GithubAPI(session=FakeSession(responder), config={'max_concurrent_requests': 1, 'request_max_retries': 2})
    bad = asyncio.ensure_future(api.request('GET', f'{API}/bad', auth_check=True))
    good = await api.request('GET', f'{API}/good', auth_check=True)
    assert good.status == 200
    await asyncio.gather(bad, return_exceptions=True)


async def test_profile_is_fetched_once_for_several_repositories(scanner):
    with aioresponses() as m:
        mock_repo(m, {'bob': {'location': 'Berlin'}})
        other = 'acme/other'
        m.get(re.compile(rf'{API}/repos/{other}/contributors\b.*'),
              payload=[{'login': 'bob', 'url': f'{API}/users/bob', 'type': 'User', 'contributions': 1}], repeat=True)
        m.get(f'{API}/repos/{other}/stats/contributors', payload=[], repeat=True)
        m.get(re.compile(rf'{API}/repos/{other}/commits\?.*'), payload=[], repeat=True)
        results = await scanner.scan_repos([f'https://github.com/{REPO}', f'https://github.com/{other}'])
        profile_calls = [k for k in m.requests if str(k[1]) == f'{API}/users/bob']
        orgs_calls = [k for k in m.requests if str(k[1]).startswith(f'{API}/users/bob/orgs')]
    assert all(ok for ok, _ in results)
    assert sum(len(m.requests[k]) for k in profile_calls) == 1
    assert sum(len(m.requests[k]) for k in orgs_calls) == 1
