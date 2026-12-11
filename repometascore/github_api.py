import asyncio
import datetime
import json
import os
import random
import time
from collections import namedtuple
from typing import Dict, List
from urllib.parse import urlparse

import aiohttp

from .abstract_api import AbstractAPI
from .constants import HTTP_METHOD
from .http_cache import CachedResponse, HttpCache


class BadToken(Exception):
    pass


class NoTokensLeft(Exception):
    pass


class TokenExceededRateLimit(Exception):
    pass


class PageNotFound(Exception):
    pass


class ContributorListTooLarge(Exception):
    pass


class StatsUnavailable(Exception):
    pass


class GithubAPI(AbstractAPI):
    # seconds to wait on a rate limit response that has no retry-after / reset headers
    RATE_LIMIT_DEFAULT_WAIT = 60.0
    # https://docs.github.com/en/rest/about-the-rest-api/api-versions
    API_HEADERS = {
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'User-Agent': 'repometascore',
    }
    auth_tokens: Dict[str, Dict]
    auth_tokens_checked: bool
    check_auth_token_lock: asyncio.Lock
    __print_timestamps: Dict
    ALLOWED_TIME_TO_WAIT_DEFAULT: float = 12000.0
    allowed_time_to_wait: float
    Handler202State = namedtuple("HandlerState202", ("lock", "retry_counter"))

    def __init__(self, session: aiohttp.ClientSession = None, config: Dict = None, verbose: int = 0):
        if config is None:
            config = {}
        super().__init__(session=session, config=config, verbose=verbose)
        self.auth_tokens = {}
        git_tokens = config.get('git_tokens', [])
        for git_token in git_tokens:
            self.auth_tokens[f'Bearer {git_token}'] = \
                {"is_good": False, "reset_time": -1, "is_full": False, "event": None}
        self.auth_tokens_checked = False
        self.check_auth_token_lock = asyncio.Lock()
        self.__print_timestamps = {}
        self.allowed_time_to_wait = int(os.environ.get('ALLOWED_TIME_TO_WAIT', self.ALLOWED_TIME_TO_WAIT_DEFAULT))
        self.http_cache = HttpCache(config['http_cache_path']) if config.get('http_cache_path') else None
        return

    async def initialize_tokens(self) -> bool:
        return await self.check_auth_tokens()

    def create_response_handlers(self) -> Dict:
        result = {
            self.UNPREDICTED_RESPONSE_HANDLER_INDEX: self.handle_unpredicted_response,
            # correct OK response
            200: self.handle_response_200,
            # no content: e.g. contributors of an empty repository
            204: self.handle_response_200,
            # occurred during a high load of GitHub API and
            # returned the correct result in case of repeating the same request
            202: self.handle_response_202,
            # returned only in cases of invalid GitHub Token
            401: self.handle_response_401,
            # returned in cases of exceeding secondary or primary token rate limits
            403: self.handle_response_403,
            # not modified: the cached response (sent with If-None-Match) is still current
            304: self.handle_response_200,
            # occurred in case of incorrect URL or deleted GitHub page
            404: self.handle_response_404,
            # returned for commits of an empty repository
            409: self.handle_response_409,
            # repository blocked for legal reasons (e.g. DMCA takedown)
            451: self.handle_response_451,
            # occurred rarely when exceeding the primary token rate limit
            429: self.handle_response_429,
            # occurred during a high load of GitHub API and
            # returned the correct result in case of repeating the same request
            500: self.handle_response_500,
            # occurred during a high load of GitHub API and
            # returned the correct result in case of repeating the same request
            502: self.handle_response_502,
            # occurred during a high load of GitHub API and
            # returned the correct result in case of repeating the same request
            503: self.handle_response_503
        }
        return result

    # Can occur during a high load of GitHub API and
    # returned the correct result in case of repeating the same request
    # also can occur in some weird repositories as these:
    # https://github.com/weiss/nsca-ng/graphs/contributors
    # https://github.com/crazy-canux/icinga2.vim/graphs/contributors
    # https://github.com/monitoring-plugins/monitoring-plugin-perl/graphs/contributors
    # We can see how web browser tries to retry `stats` request infinitely.
    # So if we get from GitHub 5 times of 202 response about some repository
    # we will assume, that `stats` response from this repository is empty.
    async def handle_response_202(self, resp: aiohttp.ClientResponse, url: str, **kwargs):
        key = f"{url} status code 202"
        cached_res: GithubAPI.Handler202State
        try:
            is_result_present, cached_res = await self._cache.get_and_await(
                key, create_new_awaitable=True
            )
        except asyncio.TimeoutError:
            is_result_present = False
        if is_result_present:
            async with cached_res.lock:
                is_result_present, cached_res = await self._cache.get_and_await(
                    key, create_new_awaitable=True
                )
                if cached_res.retry_counter >= 5:
                    return False
                else:
                    await self._cache.set(key, self.Handler202State(cached_res.lock, cached_res.retry_counter + 1))
                    return self.POLL
        else:
            await self._cache.set(key, self.Handler202State(asyncio.Lock(), 1))
            return self.POLL

    # returned only in cases of invalid GitHub Token
    async def handle_response_401(self, resp, **kwargs):
        raise BadToken(
            "Your GitHub token is not valid. Github returned err validation code!\n"
            f"Status code: {resp.status}\n"
            f"Response:\n{await resp.json()}"
        )

    # separate method so tests can skip real waiting
    async def _sleep(self, seconds: float):
        await asyncio.sleep(seconds)

    # 403 and 429 are used for both primary and secondary rate limits, see
    # https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api#exceeding-the-rate-limit
    # Decide by headers, the message text is only a fallback.
    async def handle_rate_limit(self, resp, headers=None, **kwargs):
        retry_after = resp.headers.get('retry-after')
        if retry_after is not None:
            # secondary rate limit: wait as long as GitHub asks
            await self._sleep(max(float(retry_after), 1.0))
            return self.RATE_LIMITED
        if resp.headers.get('x-ratelimit-remaining') == '0':
            # primary rate limit of this token: park it until reset, retry with another one
            token = (headers or {}).get('Authorization')
            reset_time = int(resp.headers.get('x-ratelimit-reset', 0))
            if token in self.auth_tokens and reset_time:
                self.auth_tokens[token].update(is_full=True, reset_time=reset_time)
            raise TokenExceededRateLimit(f"token exhausted until {reset_time}")
        resp_json = await resp.json()
        message = resp_json.get('message', '') if isinstance(resp_json, dict) else ''
        if 'rate limit' in message.lower():
            # rate limited without headers: GitHub asks to wait at least one minute
            await self._sleep(self.RATE_LIMIT_DEFAULT_WAIT)
            return self.RATE_LIMITED
        return None

    # returned in cases of exceeding secondary or primary token rate limits
    async def handle_response_403(self, resp, **kwargs):
        result = await self.handle_rate_limit(resp=resp, **kwargs)
        if result is not None:
            return result
        message = await self._message(resp)
        if 'too large' in message.lower():
            # "The history or contributor list is too large to list contributors for this repository via the API."
            raise ContributorListTooLarge(message)
        await self.handle_unpredicted_response(resp=resp, **kwargs)
        return False

    @staticmethod
    async def _message(resp) -> str:
        body = await resp.json()
        return body.get('message', '') if isinstance(body, dict) else ''

    # empty repository: accept the response, the getters turn it into an empty list
    async def handle_response_409(self, **kwargs):
        return False

    async def handle_response_451(self, url, resp, **kwargs):
        raise PageNotFound(f"Unavailable for legal reasons: {url}")

    # list body of a response; 204 (no content) and 409 (empty repository) have none
    @staticmethod
    async def _json_list(resp) -> List:
        if resp.status in (204, 409):
            return []
        body = await resp.json()
        return body if isinstance(body, list) else []

    # occurred in case of incorrect URL or deleted GitHub page
    async def handle_response_404(self, url, resp, **kwargs):
        raise PageNotFound(
            "Error, 404 status!\n"
            "Maybe your GitHub repository url is wrong!\n"
            f"Cannot find info on such url: {url}\n"
            f"Status code: {resp.status}\n"
            f"Response:\n{await resp.json()}"
        )

    # rate limits, like 403 above
    async def handle_response_429(self, resp, **kwargs):
        result = await self.handle_rate_limit(resp=resp, **kwargs)
        if result is not None:
            return result
        # 429 is a rate limit even when the response says nothing more
        await self._sleep(self.RATE_LIMIT_DEFAULT_WAIT)
        return self.RATE_LIMITED

    # occurred during a high load of GitHub API and
    # returned the correct result in case of repeating the same request
    async def handle_response_500(self, **kwargs):
        return True

    # occurred during a high load of GitHub API and
    # returned the correct result in case of repeating the same request
    async def handle_response_502(self, **kwargs):
        return True

    # occurred during a high load of GitHub API and
    # returned the correct result in case of repeating the same request
    async def handle_response_503(self, **kwargs):
        return True

    # Enter Lock
    # if token exist in tokens_dict -> if token is full and its reset time is in future -> return True
    #   -> get event from token dict -> if event is exists -> somebody is already requesting
    #                                   -> if event is not exist -> create event and add it to token dict
    # Exit Lock
    # if somebody is already requesting -> wait to event to be set and return result
    # else -> Usual logic
    async def check_auth_token(self, token) -> bool:
        is_already_requesting: bool
        async with self.check_auth_token_lock:
            is_already_requesting = False
            if token in self.auth_tokens:
                if self.auth_tokens[token]['is_full'] and self.auth_tokens[token]['reset_time'] > int(time.time()):
                    return True
                event: asyncio.Event = self.auth_tokens[token].get('event')
                if isinstance(event, asyncio.Event):
                    is_already_requesting = True
            else:
                self.auth_tokens[token] = {"is_good": False, "reset_time": -1, "is_full": False, "event": None}
            if not is_already_requesting:
                event = asyncio.Event()
                self.auth_tokens[token]["event"] = event
        if is_already_requesting:
            await event.wait()
            return token in self.auth_tokens
        try:
            resp = await self.request(
                method=HTTP_METHOD.GET,
                url='https://api.github.com/rate_limit',
                headers={**self.API_HEADERS, 'Authorization': token},
                auth_check=True
            )
        except BadToken:
            self.auth_tokens.pop(token, None)
            event.set()
            return False
        except Exception as exception:
            self.auth_tokens[token]['event'] = None
            event.set()
            raise exception

        if resp.status == 200:
            resp_json = await resp.json()
            self.auth_tokens[token]['is_good'] = True
            self.auth_tokens[token]['reset_time'] = resp_json['rate']['reset']
            self.auth_tokens[token]['is_full'] = resp_json['rate']['remaining'] <= 0
            # classic tokens list their scopes; fine-grained tokens send no such header
            self.auth_tokens[token]['scopes'] = {
                scope.strip() for scope in resp.headers.get('X-OAuth-Scopes', '').split(',') if scope.strip()
            }
            self.auth_tokens[token]['event'] = None
            event.set()
            return True
        else:
            # some other error occurred
            # currently redundant part of the code
            self.auth_tokens.pop(token, None)
            event.set()
            return False

    async def check_auth_tokens(self, ) -> bool:
        if self.auth_tokens_checked:
            return True
        self.print("Checking Auth tokens!")
        for index, token in enumerate(self.auth_tokens.copy()):
            if self.auth_tokens[token]['is_good']:
                continue
            if not await self.check_auth_token(token):
                self.print(f"Token #{index + 1} is not valid!")
        if len(self.auth_tokens) == 0:
            raise BadToken("All your github tokens are not valid!")
        self.print("Auth Tokens are valid!")
        self.auth_tokens_checked = True
        return True

    # get list of all contributors:
    # GitHub API expected data:
    # https://docs.github.com/en/rest/repos/repos#list-repository-contributors
    async def get_repo_contributors(self, repo_author, repo_name, anon=0) -> List:
        per_page = 100
        page_num = 1
        contributors_json = []
        while True:
            params = {
                'anon': anon,
                'per_page': per_page,
                'page': page_num
            }
            response = await self.request(
                method=HTTP_METHOD.GET,
                url=f"https://api.github.com/repos/{repo_author}/{repo_name}/contributors",
                params=params,
            )
            response_json = await self._json_list(response)
            if len(response_json) == 0:
                break
            contributors_json += response_json
            page_num += 1
            if len(response_json) < per_page:
                break
        return contributors_json

    # repository metadata: archived, pushed_at, full_name (the current owner/name after a move)
    # https://docs.github.com/en/rest/repos/repos#get-a-repository
    async def get_repo_info(self, repo_author, repo_name) -> Dict:
        response = await self.request(
            method=HTTP_METHOD.GET, url=f"https://api.github.com/repos/{repo_author}/{repo_name}"
        )
        body = await response.json()
        return body if isinstance(body, dict) else {}

    # the newest releases, drafts are not listed for other people's repositories
    # https://docs.github.com/en/rest/releases/releases#list-releases
    async def get_repo_releases(self, repo_author, repo_name, count: int = 10) -> List[Dict]:
        response = await self.request(
            method=HTTP_METHOD.GET,
            url=f"https://api.github.com/repos/{repo_author}/{repo_name}/releases",
            params={'per_page': count},
        )
        return [release for release in await self._json_list(response) if isinstance(release, dict)]

    # get contributors with stats: every commit author linked to a GitHub account
    # expected data
    # https://docs.github.com/en/rest/metrics/statistics#get-all-contributor-commit-activity
    async def get_repo_contributors_stats(self, repo_author, repo_name) -> List:
        contributors_resp = await self.request(
            method=HTTP_METHOD.GET,
            url=f"https://api.github.com/repos/{repo_author}/{repo_name}/stats/contributors",
        )
        if contributors_resp.status == 202:
            # still 202 after all retries: GitHub has not computed the statistics yet
            raise StatsUnavailable("GitHub has not computed contributor statistics yet, try again later")
        return await self._json_list(contributors_resp)

    # get commit by author login
    # returns only one commit
    # expected data
    # https://docs.github.com/en/rest/commits/commits#list-commits
    async def get_repo_commit_by_author(self, repo_author, repo_name, author, commit_num, per_page) -> List:
        params = {
            'author': author,
            'per_page': per_page,
            'page': commit_num
        }
        commit_info_resp = await self.request(
            method=HTTP_METHOD.GET,
            url=f"https://api.github.com/repos/{repo_author}/{repo_name}/commits",
            params=params,
        )
        return await self._json_list(commit_info_resp)

    # get user profile information
    # expected data
    # https://docs.github.com/en/rest/users/users#get-a-user
    # Cached for the run: a user who contributes to several scanned repositories
    # is fetched once. GitHub logins are case-insensitive, so is the key.
    async def get_user_profile_info(self, user_url) -> Dict:
        async def fetch():
            try:
                profile_info_resp = await self.request(
                    method=HTTP_METHOD.GET,
                    url=user_url,
                )
                return await profile_info_resp.json()
            except PageNotFound:
                return {}
        return await self.cached_call(('profile', user_url.lower()), fetch, timeout=self.allowed_time_to_wait)

    GRAPHQL_URL = 'https://api.github.com/graphql'
    GRAPHQL_BATCH = 50
    # the GraphQL `email` field needs one of these scopes, REST shows a public email without any
    EMAIL_SCOPES = {'user', 'read:user', 'user:email'}
    GRAPHQL_PROFILE_FIELDS = 'login name location email company websiteUrl bio twitterUsername createdAt'
    GRAPHQL_ORG_FIELDS = ('organizations(first: 100) { totalCount nodes { location } } '
                          'socialAccounts(first: 100) { totalCount nodes { url } }')

    # Whole profiles come from GraphQL only when every token may read the email field;
    # otherwise GraphQL gives organization locations and profiles come from REST.
    def graphql_reads_profiles(self) -> bool:
        return bool(self.auth_tokens) and all(
            self.EMAIL_SCOPES & info.get('scopes', set()) for info in self.auth_tokens.values()
        )

    @staticmethod
    def user_api_url(login: str) -> str:
        return f"https://api.github.com/users/{login}"

    # Fetch profiles and organization locations of many users with one GraphQL query
    # per GRAPHQL_BATCH logins, instead of 2+ REST requests per user, and put them in the
    # run cache in the REST shape. Users missing from the answer are fetched over REST.
    async def prefetch_profiles(self, logins: List[str]):
        logins = list(dict.fromkeys(logins))
        batches = [logins[i:i + self.GRAPHQL_BATCH] for i in range(0, len(logins), self.GRAPHQL_BATCH)]
        await asyncio.gather(*(self.__prefetch_batch(batch) for batch in batches))

    async def __prefetch_batch(self, logins: List[str]):
        variables = {f'l{i}': login for i, login in enumerate(logins)}
        with_profiles = self.graphql_reads_profiles()
        fields = (self.GRAPHQL_PROFILE_FIELDS + ' ' if with_profiles else 'login ') + self.GRAPHQL_ORG_FIELDS
        query = 'query(' + ', '.join(f'${name}: String!' for name in variables) + ') {\n' + '\n'.join(
            f'  u{i}: user(login: $l{i}) {{ {fields} }}' for i in range(len(logins))
        ) + '\n}'
        resp = await self.request(
            method=HTTP_METHOD.POST,
            url=self.GRAPHQL_URL,
            data=json.dumps({'query': query, 'variables': variables}),
            headers={'Content-Type': 'application/json'},
        )
        body = await resp.json()
        data = body.get('data') or {}
        # only "not found" errors are answers; other errors leave the user to REST
        not_found = {error['path'][0] for error in body.get('errors') or []
                     if error.get('type') == 'NOT_FOUND' and error.get('path')}
        for i, login in enumerate(logins):
            alias = f'u{i}'
            url = self.user_api_url(login).lower()
            user = data.get(alias)
            if user is None:
                if alias in not_found:
                    await self._cache.set(('profile', url), {})
                    await self._cache.set(('orgs', url), [])
                    await self._cache.set(('social', url), [])
                continue
            orgs = user.get('organizations') or {}
            nodes = orgs.get('nodes') or []
            if orgs.get('totalCount', 0) <= len(nodes):
                await self._cache.set(('orgs', url), [{'location': node.get('location')} for node in nodes if node])
            social = user.get('socialAccounts') or {}
            social_nodes = social.get('nodes') or []
            if social and social.get('totalCount', 0) <= len(social_nodes):
                await self._cache.set(('social', url), [{'url': node.get('url')} for node in social_nodes if node])
            if not with_profiles:
                continue
            await self._cache.set(('profile', url), {
                'login': user['login'],
                'url': self.user_api_url(user['login']),
                'name': user.get('name'),
                'location': user.get('location'),
                'email': user.get('email') or None,
                'created_at': user.get('createdAt'),
                'company': user.get('company'),
                'blog': user.get('websiteUrl') or '',
                'bio': user.get('bio'),
                'twitter_username': user.get('twitterUsername'),
            })

    # social accounts the user listed in the profile, e.g. [{'provider': 'generic', 'url': '...'}]
    # https://docs.github.com/en/rest/users/social-accounts#list-social-accounts-for-a-user
    async def get_user_social_accounts(self, user_url) -> List[Dict]:
        async def fetch():
            try:
                resp = await self.request(method=HTTP_METHOD.GET, url=user_url + "/social_accounts",
                                          params={'per_page': 100})
            except PageNotFound:
                return []
            return await self._json_list(resp)
        return await self.cached_call(('social', user_url.lower()), fetch, timeout=self.allowed_time_to_wait)

    # get companies (organizations) list of specific user
    # get companies (organizations) list of specific user
    # expected data
    # https://docs.github.com/en/rest/orgs/orgs#list-organizations-for-a-user
    async def get_user_companies_info(self, user_url) -> List[Dict]:
        return await self.cached_call(('orgs', user_url.lower()), lambda: self.__fetch_user_companies(user_url),
                                      timeout=self.allowed_time_to_wait)

    async def __fetch_user_companies(self, user_url) -> List[Dict]:
        # GitHub returns 30 organizations per page by default
        per_page = 100
        page_num = 1
        companies = []
        while True:
            companies_resp = await self.request(
                method=HTTP_METHOD.GET,
                url=user_url + "/orgs",
                params={'per_page': per_page, 'page': page_num},
            )
            page = await self._json_list(companies_resp)
            companies += page
            if len(page) < per_page:
                break
            page_num += 1
        tasks = []
        for company in companies:
            tasks.append(self.get_company_info(company['url']))
        companies_info = list(await asyncio.gather(*tasks))
        return companies_info

    # get company (organization) information
    # expected data
    # https://docs.github.com/en/rest/orgs/orgs#get-an-organization
    async def get_company_info(self, company_url) -> Dict:
        async def fetch():
            try:
                company_resp = await self.request(
                    method=HTTP_METHOD.GET,
                    url=company_url,
                )
            except PageNotFound:
                # deleted or renamed organization: nothing to collect
                return {}
            return await company_resp.json()
        # wait up to ALLOWED_TIME_TO_WAIT: the request filling the entry may itself be
        # waiting for a token reset; failures are passed to waiters right away
        return await self.cached_call(company_url, fetch, timeout=self.allowed_time_to_wait)

    async def get_random_token(self) -> str:
        remaining_tokens = []
        is_greater_than_allowed_time = True
        time_of_token_reset = 2**64
        for token, token_info in self.auth_tokens.copy().items():
            if token_info['is_full']:
                token_reset_time = token_info.get('reset_time', 0)
                if token_reset_time >= int(time.time()):
                    is_greater_than_allowed_time = \
                        is_greater_than_allowed_time and (token_reset_time - int(time.time())) > \
                        self.allowed_time_to_wait
                    time_of_token_reset = min(time_of_token_reset, token_reset_time)
                else:
                    self.auth_tokens[token]['is_full'] = False
                    remaining_tokens.append(token)
            else:
                remaining_tokens.append(token)
        if len(remaining_tokens) == 0:
            if is_greater_than_allowed_time:
                self.print("Timeout is too big")
                raise NoTokensLeft("Every token is on long cooldown right now!")
            # Let's wait an additional 1.1 seconds as GitHub sometimes would not allow
            # To run at the same time with token reset
            sleep_duration = max(float(time_of_token_reset) - time.time(), 1.0) + 1.1
            # We are using 5 seconds to wait between prints, as it seems like optimal value between such prints
            self.print(
                f"Let's wait till {datetime.datetime.fromtimestamp(time_of_token_reset)} and then back to work!",
                f"Requests to GitHub will not be done in the next {datetime.timedelta(seconds=sleep_duration)} seconds",
                signature="Let's wait till",
                time_to_wait=5.0
            )
            # We are doing while loop, because of computer (at least macOS) hibernation
            # If we want to wait, for example 20 minutes. But our PC was in hibernation for 5 minutes.
            # Real-life time of waiting would be `20 + 5 = 25` minutes
            # So to avoid such prolongation, we would make 1-minute sleeps and check if time
            # of token reset has come or not
            while int(time.time()) <= time_of_token_reset:
                await asyncio.sleep(60.0)
            # Randomization in the next method will allow us to make requests at slightly different time.
            await self.request_limit_timeout_and_await(5)
            # We are using 5 seconds to wait between prints, as it seems like optimal value between such prints
            self.print("GitHub's requests are running again!", signature="Running Again", time_to_wait=5.0)
            return await self.get_random_token()
        return random.choice(remaining_tokens)

    async def request(self, method, url, params=None, data=None, headers=None,
                      auth_check=False) -> aiohttp.ClientResponse:
        if auth_check:
            result = await super().request(method=method, url=url, params=params, data=data, headers=headers)
            return result
        headers = {**self.API_HEADERS, **(headers or {})}
        cache_key = cached = None
        if self.http_cache and method == HTTP_METHOD.GET:
            cache_key = HttpCache.key(method, url, params)
            cached = self.http_cache.get(cache_key)
            if cached:
                headers['If-None-Match'] = cached[0]
        # URLs also come from response bodies (and from the --cache file): the token goes to the API only
        parsed = urlparse(url)
        if parsed.scheme != 'https' or parsed.hostname != 'api.github.com':
            raise ValueError(f"refusing to send the GitHub token to {parsed.scheme}://{parsed.hostname}")
        while True:
            headers['Authorization'] = await self.get_random_token()
            try:
                result = await super().request(method=method, url=url, params=params, data=data, headers=headers)
                break
            except TokenExceededRateLimit:
                await self.check_auth_token(headers['Authorization'])
                continue
        if cache_key:
            if result.status == 304 and cached:
                return CachedResponse(cached[1], dict(result.headers))
            etag = result.headers.get('ETag') or result.headers.get('etag')
            if result.status == 200 and etag:
                # the connection is released by now: read() would refuse, text() uses the body read before
                self.http_cache.put(cache_key, etag, (await result.text()).encode('utf-8'))
        return result

    def print(self, *args, signature=None, time_to_wait: float = 1.0, **kwargs):
        if isinstance(signature, str):
            if signature in self.__print_timestamps:
                if (time.time() - self.__print_timestamps[signature]['last_print']) < \
                        self.__print_timestamps[signature]['time_to_wait']:
                    return
            else:
                self.__print_timestamps[signature] = {}
            self.__print_timestamps[signature]['last_print'] = time.time()
            self.__print_timestamps[signature]['time_to_wait'] = time_to_wait
        super().print(*args, **kwargs)
        return
