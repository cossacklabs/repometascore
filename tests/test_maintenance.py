"""Repository metadata and releases, and the maintenance signals computed from them."""
import re

import aiohttp
from aioresponses import aioresponses

from repometascore.github_api import GithubAPI

API = 'https://api.github.com'
BASE = f'{API}/repos/acme/widget'


async def call(method, *args, **kwargs):
    async with aiohttp.ClientSession() as session:
        api = GithubAPI(session=session, config={'git_tokens': ['test']})
        return await getattr(api, method)(*args, **kwargs)


async def test_repo_info_and_releases_are_read():
    with aioresponses() as m:
        m.get(BASE, payload={'full_name': 'acme/widget', 'archived': False})
        m.get(re.compile(rf'{BASE}/releases\?.*'), payload=[{'tag_name': 'v1', 'author': {'login': 'alice'}}])
        info = await call('get_repo_info', 'acme', 'widget')
        releases = await call('get_repo_releases', 'acme', 'widget')
    assert info['full_name'] == 'acme/widget'
    assert releases == [{'tag_name': 'v1', 'author': {'login': 'alice'}}]


async def test_repository_without_releases():
    with aioresponses() as m:
        m.get(re.compile(rf'{BASE}/releases\?.*'), payload=[])
        assert await call('get_repo_releases', 'acme', 'widget') == []
