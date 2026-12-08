import asyncio
import os
import re
import time
from typing import Dict

import aiohttp

from .abstract_api import AbstractAPI
from .constants import HTTP_METHOD


class TwitterUnavailable(Exception):
    """X answered in a way that makes further lookups pointless in this run."""


class TwitterAPI(AbstractAPI):
    """Profiles of contributors' X (Twitter) accounts, read with the official X API v2.

    Lookups need a bearer token of an X developer app whose plan allows reading users
    (`twitter_bearer_token` in the config or the TWITTER_BEARER_TOKEN environment variable),
    and are off unless `twitter_enabled` is set (or --twitter is passed). Without a token,
    or once X refuses the token or the plan's limit is used up, the scan goes on without X.
    """
    USER_URL = 'https://api.x.com/2/users/by/username/{username}'
    USER_FIELDS = 'name,location,description'
    USERNAME_RE = re.compile(r'^[A-Za-z0-9_]{1,15}$')
    # a rate limit window ends this soon: wait for it; a later end disables lookups for the run
    MAX_RATE_LIMIT_WAIT = 60
    # 429s in a row after which lookups are disabled: X keeps refusing although the window ended
    MAX_RATE_LIMITED_IN_A_ROW = 3
    enabled: bool

    def __init__(self, session: aiohttp.ClientSession = None, config: Dict = None, verbose: int = 0):
        if config is None:
            config = {}
        super().__init__(session=session, config=config, verbose=verbose)
        self.bearer_token = (config.get('twitter_bearer_token') or os.environ.get('TWITTER_BEARER_TOKEN') or '').strip()
        self.enabled = bool(config.get('twitter_enabled', False))
        self.rate_limited_in_a_row = 0

    def create_response_handlers(self) -> Dict:
        return {
            self.UNPREDICTED_RESPONSE_HANDLER_INDEX: self.handle_unpredicted_response,
            200: self.handle_response_200,
            # an account that does not exist or is suspended
            404: self.handle_response_200,
            401: self.handle_refused,
            403: self.handle_refused,
            429: self.handle_response_429,
        }

    async def initialize_tokens(self) -> bool:
        if self.enabled and not self.bearer_token:
            # X is an optional source: continue the scan without it
            self.enabled = False
            # shown at every verbosity: the user asked for --twitter and gets no X data
            self.print("Twitter lookups need an X API bearer token (twitter_bearer_token or TWITTER_BEARER_TOKEN), "
                       "continuing without them", verbose_level=0)
        return True

    # 401: the token is wrong or revoked; 403: the app's plan does not include this endpoint
    async def handle_refused(self, resp, **kwargs):
        raise TwitterUnavailable(f"X API refused the request ({resp.status}): {await resp.text()}")

    async def handle_response_429(self, resp, **kwargs):
        retry_after = resp.headers.get('retry-after', '')
        reset = resp.headers.get('x-rate-limit-reset', '')
        if retry_after.isdigit():
            wait = int(retry_after)
        elif reset.isdigit():
            wait = int(reset) - time.time()
        else:
            wait = None
        if wait is None or wait > self.MAX_RATE_LIMIT_WAIT:
            raise TwitterUnavailable("X API rate limit or monthly cap reached")
        self.rate_limited_in_a_row += 1
        if self.rate_limited_in_a_row > self.MAX_RATE_LIMITED_IN_A_ROW:
            raise TwitterUnavailable("X API keeps answering 429 after its rate limit window ended")
        # wait until the window ends; retrying earlier only collects more 429s
        await self._sleep(max(wait, 1.0))
        return self.RATE_LIMITED

    async def handle_response_200(self, **kwargs):
        self.rate_limited_in_a_row = 0
        return await super().handle_response_200(**kwargs)

    async def _sleep(self, seconds: float):
        await asyncio.sleep(seconds)

    # {'name': ..., 'location': ..., 'bio': ...} of the account, {} if it does not exist or X is unavailable.
    # Response of the lookup:
    # {"data": {"id": "...", "name": "...", "username": "...", "location": "...", "description": "..."}}
    # or, for an unknown or suspended account, 404 with a problem object and no "data".
    # https://docs.x.com/x-api/users/get-user-by-username
    async def get_twitter_account_info(self, twitter_username) -> Dict:
        # a handle X cannot have is not sent at all
        if not self.enabled or not self.USERNAME_RE.match(twitter_username or ''):
            return {}

        async def fetch():
            try:
                response = await self.request(
                    method=HTTP_METHOD.GET,
                    url=self.USER_URL.format(username=twitter_username),
                    params={'user.fields': self.USER_FIELDS},
                    headers={'Authorization': f'Bearer {self.bearer_token}'},
                )
                user = (await response.json()).get('data') or {}
            except TwitterUnavailable as exception:
                self.enabled = False
                self.print(f"Twitter lookups are disabled for this run: {exception}", verbose_level=0)
                return {}
            except Exception as exception:
                self.print(f"TwitterAPI.get_twitter_account_info({twitter_username}). Raised an exception: "
                           f"\n{exception}", verbose_level=4)
                return {}
            return {key: user[field] for key, field in (('name', 'name'), ('location', 'location'),
                                                        ('bio', 'description'))
                    if isinstance(user.get(field), str) and user[field]}

        return await self.cached_call(('twitter', twitter_username.lower()), fetch, timeout=120)
