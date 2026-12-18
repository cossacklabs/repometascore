"""Linked public profiles: fixed hosts only, strict ids, no redirects, bounded size."""
import re

import aiohttp
import pytest
from aioresponses import aioresponses

from repometascore.profile_providers import MAX_RESPONSE_BYTES, ProfileProviders
from tests.test_scan import API, REPO, mock_repo, scanner  # noqa: F401 (fixture)


@pytest.mark.parametrize('link, expected', [
    ('https://bsky.app/profile/alice.bsky.social', ('bluesky', 'alice.bsky.social')),
    ('bsky.app/profile/Alice.example.com/post/1', ('bluesky', 'alice.example.com')),
    ('https://dev.to/alice', ('devto', 'alice')),
    ('https://news.ycombinator.com/user?id=alice', ('hackernews', 'alice')),
    ('https://stackoverflow.com/users/123/alice', ('stackoverflow', '123')),
])
def test_links_give_a_platform_and_id(link, expected):
    provider, identifier = ProfileProviders.match(link)
    assert (provider.platform, identifier) == expected


@pytest.mark.parametrize('link', [
    'bsky.app/profile/x@evil',
    'bsky.app/profile/x.evil.com%2F..%2F',
    'https://bsky.app.evil.com/profile/x.bsky.social',
    'https://evil.com/bsky.app/profile/x.bsky.social',
    'dev.to/../../',
    'https://dev.to/alice/some-post',
    'stackoverflow.com/users/abc',
    'stackoverflow.com/users/١٢٣',
    'news.ycombinator.com/user?id=a&id=b',
    'news.ycombinator.com/user?id=../x',
    'http://169.254.169.254/',
    'ftp://dev.to/alice',
    'javascript:alert(1)',
])
def test_other_links_are_never_requested(link):
    assert ProfileProviders.match(link) is None


async def lookup(link, **mock):
    async with aiohttp.ClientSession() as session:
        providers = ProfileProviders(session)
        with aioresponses() as m:
            m.get(re.compile(r'.*'), **mock)
            result = await providers.lookup(link)
            urls = [str(k[1]) for k in m.requests]
    return result, urls


async def test_api_url_is_fixed_and_id_quoted():
    result, urls = await lookup('https://dev.to/alice', payload={'name': 'A', 'summary': 'hi', 'location': 'Kazan'})
    assert urls == ['https://dev.to/api/users/by_username?url=alice']
    assert result['location'] == 'Kazan' and result['profile_url'] == 'https://dev.to/alice'


async def test_redirects_are_not_followed():
    result, urls = await lookup('https://dev.to/alice', status=302, headers={'Location': 'http://169.254.169.254/'})
    assert result is None and len(urls) == 1


PROFILE = '{"name": "A", "location": "Kazan"}'


async def test_answer_up_to_the_limit_is_read():
    result, _ = await lookup('https://dev.to/alice', body=PROFILE.ljust(MAX_RESPONSE_BYTES))
    assert result['location'] == 'Kazan'


async def test_oversized_answer_is_dropped():
    # still valid JSON when cut at the limit, so only the size check can drop it
    result, _ = await lookup('https://dev.to/alice', body=PROFILE.ljust(MAX_RESPONSE_BYTES + 1))
    assert result is None


async def test_each_profile_is_fetched_once():
    async with aiohttp.ClientSession() as session:
        providers = ProfileProviders(session)
        with aioresponses() as m:
            m.get(re.compile(r'.*hacker-news.*'), payload='<p>Moscow &amp; Kazan</p>', repeat=True)
            first = await providers.lookup('news.ycombinator.com/user?id=bob')
            second = await providers.lookup('https://news.ycombinator.com/user?id=bob')
            calls = sum(len(v) for v in m.requests.values())
    assert first == second and first['bio'] == 'Moscow & Kazan' and calls == 1


async def test_linked_profile_feeds_the_rules(config_file, default_config):
    from repometascore.repo_meta_score import RepoMetaScore
    rms = RepoMetaScore(config=config_file({**default_config, 'git_tokens': ['t'], 'social_lookups': True}))
    try:
        with aioresponses() as m:
            m.get(re.compile(rf'{API}/users/bob/social_accounts\b.*'),
                  payload=[{'url': 'https://dev.to/bob'}])
            m.get('https://dev.to/api/users/by_username?url=bob',
                  payload={'name': 'Bob', 'summary': 'dev', 'location': 'Moscow', 'website_url': 'https://vk.com/bob'})
            mock_repo(m, {'bob': {'location': 'Berlin'}})
            [(ok, repo)] = await rms.scan_repos([f'https://github.com/{REPO}'])
    finally:
        await rms.close()
    [bob] = repo.contributors_list
    hits = {(r.rule_id, r.trigger): r.sources for r in bob.triggered_rules}
    assert hits[('location.strong', 'moscow')] == ['devto']
    assert hits[('social.vk_ok', 'vk.com')] == ['devto']
    assert bob.errors == []


async def test_no_lookups_by_default(scanner):
    with aioresponses() as m:
        m.get(re.compile(rf'{API}/users/bob/social_accounts\b.*'), payload=[{'url': 'https://dev.to/bob'}])
        mock_repo(m, {'bob': {'location': 'Berlin'}})
        await scanner.scan_repos([f'https://github.com/{REPO}'])
        assert not [k for k in m.requests if 'dev.to' in str(k[1])]


async def test_answer_split_across_chunks_is_read_whole(monkeypatch):
    class Content:
        def __init__(self):
            self.parts = [b'{"name": "A", ', b'"summary": "hi", ', b'"location": "Kazan"}']

        async def read(self, n=-1):
            return self.parts.pop(0) if self.parts else b''

    class Resp:
        status = 200
        content = Content()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class Session:
        def get(self, *args, **kwargs):
            return Resp()

    result = await ProfileProviders(Session()).lookup('https://dev.to/alice')
    assert result['location'] == 'Kazan'
