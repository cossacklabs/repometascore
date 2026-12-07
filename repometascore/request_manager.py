import os
from typing import Dict

import aiohttp

from .github_api import GithubAPI
from .infrastructure import Infrastructure
from .profile_providers import ProfileProviders
from .twitter_api import TwitterAPI


class RequestManager:
    github_api: GithubAPI
    twitter_api: TwitterAPI
    __session: aiohttp.ClientSession

    def __init__(self, config: Dict = None, verbose: int = 0):
        if config is None:
            config = {}

        HTTP_REQUEST_TIMEOUT = int(os.environ.get('HTTP_REQUEST_TIMEOUT', 20))
        self.__session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=HTTP_REQUEST_TIMEOUT))

        self.github_api = GithubAPI(session=self.__session, config=config, verbose=verbose)
        self.twitter_api = TwitterAPI(session=self.__session, config=config, verbose=verbose)
        # other platforms are contacted only when asked for
        self.profile_providers = ProfileProviders(self.__session) if config.get('social_lookups') else None
        self.infrastructure = Infrastructure() if config.get('infra_lookups') else None

        return

    async def initialize_tokens(self) -> bool:
        return await self.github_api.initialize_tokens() and await self.twitter_api.initialize_tokens()

    async def close_session(self):
        if self.__session and not self.__session.closed:
            await self.__session.close()
        if self.github_api.http_cache:
            self.github_api.http_cache.close()
        return
