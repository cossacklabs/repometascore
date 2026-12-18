"""Public profiles on other platforms, read from links the contributor gave.

Only the hosts below are ever contacted, at fixed API URLs: a link only supplies a
handle or id, which must match a strict pattern and is URL-quoted. Requests are
https, follow no redirects, have a timeout and a size limit, and nothing found in
a fetched profile is fetched in turn.
"""
import asyncio
import html
import json
import re
from typing import Dict, List, Optional
from urllib.parse import parse_qs, quote, urlparse

import aiohttp

from .domains import url_host

MAX_RESPONSE_BYTES = 256 * 1024
TIMEOUT_SECONDS = 10


def _path_parts(link: str) -> List[str]:
    url = link if '://' in link else '//' + link
    return [part for part in urlparse(url).path.split('/') if part]


def _query(link: str) -> Dict[str, List[str]]:
    url = link if '://' in link else '//' + link
    return parse_qs(urlparse(url).query)


def _strip_html(text) -> str:
    return html.unescape(re.sub(r'<[^>]+>', ' ', str(text or ''))).strip()


class Provider:
    platform: str
    host: str
    # JSON type of a valid answer
    BODY_TYPE = dict

    def identifier(self, link: str) -> Optional[str]:
        raise NotImplementedError

    def api_url(self, identifier: str) -> str:
        raise NotImplementedError

    def profile_url(self, identifier: str) -> str:
        raise NotImplementedError

    # -> {'name': ..., 'bio': ..., 'location': ..., 'links': [...]}
    def parse(self, body) -> Dict:
        raise NotImplementedError


class Bluesky(Provider):
    platform, host = 'bluesky', 'bsky.app'
    HANDLE = re.compile(r'^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$|^did:plc:[a-z2-7]{24}$')

    def identifier(self, link):
        parts = _path_parts(link)
        if len(parts) >= 2 and parts[0] == 'profile' and self.HANDLE.match(parts[1].lower()):
            return parts[1].lower()
        return None

    def api_url(self, handle):
        return f"https://public.api.bsky.app/xrpc/app.bsky.actor.getProfile?actor={quote(handle, safe='')}"

    def profile_url(self, handle):
        return f"https://bsky.app/profile/{handle}"

    def parse(self, body):
        return {'name': body.get('displayName'), 'bio': body.get('description'), 'location': None, 'links': []}


class DevTo(Provider):
    platform, host = 'devto', 'dev.to'
    USERNAME = re.compile(r'^[A-Za-z0-9_]{1,30}$')

    def identifier(self, link):
        parts = _path_parts(link)
        if len(parts) == 1 and self.USERNAME.match(parts[0]):
            return parts[0]
        return None

    def api_url(self, username):
        return f"https://dev.to/api/users/by_username?url={quote(username, safe='')}"

    def profile_url(self, username):
        return f"https://dev.to/{username}"

    def parse(self, body):
        return {'name': body.get('name'), 'bio': body.get('summary'), 'location': body.get('location'),
                'links': [body['website_url']] if body.get('website_url') else []}


class HackerNews(Provider):
    platform, host = 'hackernews', 'news.ycombinator.com'
    BODY_TYPE = str
    USER_ID = re.compile(r'^[A-Za-z0-9_-]{2,15}$')

    def identifier(self, link):
        if _path_parts(link) != ['user']:
            return None
        ids = _query(link).get('id', [])
        return ids[0] if len(ids) == 1 and self.USER_ID.match(ids[0]) else None

    # only the "about" field: the whole user lists every submission and gets large
    def api_url(self, user_id):
        return f"https://hacker-news.firebaseio.com/v0/user/{quote(user_id, safe='')}/about.json"

    def profile_url(self, user_id):
        return f"https://news.ycombinator.com/user?id={user_id}"

    def parse(self, body):
        bio = _strip_html(body) if isinstance(body, str) else None
        return {'name': None, 'bio': bio, 'location': None, 'links': []}


class StackOverflow(Provider):
    platform, host = 'stackoverflow', 'stackoverflow.com'

    def identifier(self, link):
        parts = _path_parts(link)
        if len(parts) >= 2 and parts[0] == 'users' and parts[1].isascii() and parts[1].isdigit():
            return str(int(parts[1]))
        return None

    def api_url(self, user_id):
        return f"https://api.stackexchange.com/2.3/users/{user_id}?site=stackoverflow"

    def profile_url(self, user_id):
        return f"https://stackoverflow.com/users/{user_id}"

    def parse(self, body):
        items = body.get('items') or [{}]
        user = items[0]
        return {'name': html.unescape(user.get('display_name') or '') or None, 'bio': None,
                'location': html.unescape(user.get('location') or '') or None,
                'links': [user['website_url']] if user.get('website_url') else []}


PROVIDERS = (Bluesky(), DevTo(), HackerNews(), StackOverflow())


class ProfileProviders:
    """Reads the public profiles a contributor links to; one fetch per (platform, id) per run."""

    def __init__(self, session: aiohttp.ClientSession, concurrency: int = 4):
        self._session = session
        self._slots = asyncio.Semaphore(concurrency)
        self._results: Dict = {}

    @staticmethod
    def match(link: str):
        host = url_host(link)
        scheme = urlparse(link).scheme if '://' in link else 'https'
        if scheme not in ('http', 'https'):
            return None
        for provider in PROVIDERS:
            if host == provider.host:
                identifier = provider.identifier(link)
                if identifier:
                    return provider, identifier
        return None

    async def lookup(self, link: str) -> Optional[Dict]:
        matched = self.match(link)
        if not matched:
            return None
        provider, identifier = matched
        key = (provider.platform, identifier)
        if key not in self._results:
            self._results[key] = asyncio.ensure_future(self._fetch(provider, identifier))
        return await self._results[key]

    async def _fetch(self, provider: Provider, identifier: str) -> Optional[Dict]:
        async with self._slots:
            async with self._session.get(
                provider.api_url(identifier), allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS),
                headers={'Accept': 'application/json', 'User-Agent': 'repometascore'},
            ) as resp:
                if resp.status != 200:
                    return None
                # read() returns what has arrived so far: read until the end or the size limit
                raw = b''
                while len(raw) <= MAX_RESPONSE_BYTES:
                    chunk = await resp.content.read(MAX_RESPONSE_BYTES + 1 - len(raw))
                    if not chunk:
                        break
                    raw += chunk
        if len(raw) > MAX_RESPONSE_BYTES:
            return None
        try:
            body = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(body, provider.BODY_TYPE):
            return None
        result = provider.parse(body)
        result.update(platform=provider.platform, profile_url=provider.profile_url(identifier))
        return result
