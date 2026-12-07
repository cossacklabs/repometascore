import asyncio
import random
import sys
from abc import ABC, abstractmethod
from typing import Dict

import aiohttp

from .cache import Cache


class RetriesExhausted(Exception):
    pass


class _CachedFailure:
    """Cache entry for a request that failed, so waiters get the error instead of waiting for a value."""

    def __init__(self, exception: Exception):
        self.exception = exception


class AbstractAPI(ABC):
    # A response handler returns True to retry the request (counted against max_retries),
    # RATE_LIMITED to wait and retry without counting, or a falsy value to accept the response.
    RATE_LIMITED = 'rate_limited'
    # the server is still preparing the answer (GitHub stats 202): wait and ask again without
    # spending a retry; the handler itself limits how many times it asks
    POLL = 'poll'
    max_retries: int
    min_await: float
    max_await: float
    verbose: int
    __session: aiohttp.ClientSession
    _response_handlers: Dict
    UNPREDICTED_RESPONSE_HANDLER_INDEX = -1
    _cache: Cache

    def __init__(self, session: aiohttp.ClientSession = None, config: Dict = None, verbose: int = 0):
        if config is None:
            config = {}
        if session:
            self.__session = session
        else:
            self.__session = aiohttp.ClientSession()
        self.max_retries = config.get('request_max_retries', 5)
        self.min_await = config.get('request_min_await', 5.0)
        self.max_await = config.get('request_max_await', 15.0)
        # requests in flight at once; GitHub answers bursts of concurrent requests with
        # secondary rate limits. A backoff before a retry does not hold a slot; a wait
        # for a rate limit (retry-after) does, as GitHub asks to pause all requests then.
        self._slots = asyncio.Semaphore(max(int(config.get('max_concurrent_requests', 10)), 1))
        self.verbose = verbose
        self._response_handlers = self.create_response_handlers()
        self.handle_unpredicted_response = self._response_handlers.pop(
            self.UNPREDICTED_RESPONSE_HANDLER_INDEX, self.handle_unpredicted_response
        )
        self._cache = Cache()

    @abstractmethod
    def create_response_handlers(self) -> Dict:
        raise NotImplementedError("You should implement this!")

    @abstractmethod
    async def initialize_tokens(self) -> bool:
        raise NotImplementedError("You should implement this!")

    # Run `producer` once per key; concurrent callers with the same key wait for its result.
    # If the producer fails, the error is cached too and re-raised for every waiter,
    # so nobody waits for a value that will never be set.
    async def cached_call(self, key, producer, timeout: float):
        try:
            is_result_present, cached_result = await self._cache.get_and_await(
                key, create_new_awaitable=True, timeout=timeout
            )
        except asyncio.TimeoutError:
            is_result_present = False
        if is_result_present:
            if isinstance(cached_result, _CachedFailure):
                raise cached_result.exception
            return cached_result
        try:
            result = await producer()
        except Exception as exception:
            await self._cache.set(key, _CachedFailure(exception))
            raise
        await self._cache.set(key, result)
        return result

    async def handle_unpredicted_response(self, url, params, resp, **kwargs) -> bool:
        raise Exception(
            f"Unpredicted response from server\n"
            f"Requested URL: {url}\n"
            f"Requested params: {params}\n"
            f"Status code: {resp.status}\n"
            f"Response:\n{await resp.text()}"
        )

    async def handle_response_200(self, **kwargs):
        return False

    async def request(self, method, url, params=None, data=None, headers=None) -> aiohttp.ClientResponse:
        # `retry` grows on every attempt and drives the backoff;
        # `counted_retries` grows only on retries limited by max_retries.
        retry = 0
        counted_retries = 0
        while True:
            retry += 1
            try:
                async with self._slots, self.__session.request(
                    method=method,
                    url=url,
                    headers=headers,
                    params=params,
                    data=data,
                ) as resp:
                    resp_data = await resp.read()
                    response_handler = self._response_handlers.get(
                        resp.status,
                        self.handle_unpredicted_response
                    )
                    need_retry = await response_handler(
                        retry=retry,
                        resp=resp,
                        method=method,
                        url=url,
                        params=params,
                        data=data,
                        headers=headers,
                        resp_data=resp_data
                    )
                # the slot and the connection are released here, before any wait
                if need_retry in (self.RATE_LIMITED, self.POLL):
                    await self.request_limit_timeout_and_await(retry_num=retry)
                    continue
                if need_retry:
                    counted_retries = self.__count_retry(counted_retries, method, url)
                    await self.request_limit_timeout_and_await(retry_num=retry)
                    continue
                break
            except (asyncio.TimeoutError, aiohttp.client_exceptions.ClientConnectorError,
                    aiohttp.client_exceptions.ServerDisconnectedError, aiohttp.client_exceptions.ClientOSError) \
                    as exception:
                self.print(f"AbstractAPI.request({method}, {url}, {params}, {data}, {self.redact_headers(headers)})."
                           f" Raised an exception: \n{exception}", verbose_level=4)
                counted_retries = self.__count_retry(counted_retries, method, url)
                await self.request_limit_timeout_and_await(retry_num=retry)
                continue
        return resp

    # headers that carry credentials, hidden in debug output
    SECRET_HEADERS = ('authorization', 'x-guest-token', 'cookie')

    @classmethod
    def redact_headers(cls, headers) -> Dict:
        return {
            key: '<redacted>' if key.lower() in cls.SECRET_HEADERS else value
            for key, value in (headers or {}).items()
        }

    def __count_retry(self, counted_retries: int, method, url) -> int:
        counted_retries += 1
        if counted_retries > self.max_retries:
            raise RetriesExhausted(f"{method} {url}: gave up after {self.max_retries} retries")
        return counted_retries

    # will sleep current async flow on time
    # based on retry number
    # and random value between self.min_await
    # and self.max_await
    async def request_limit_timeout_and_await(self, retry_num):
        await asyncio.sleep(self.request_limit_timeout(retry_num))

    # Exponential backoff with jitter: the wait is at least `min_await`, doubles with
    # every retry and is capped at `max_await`; jitter spreads concurrent retries.
    # retry 1: [min, 2*min], retry 2: [2*min, 4*min], ... all capped at max_await.
    def request_limit_timeout(self, retry_num) -> float:
        # the exponent is clamped: a request rate-limited for hours must not overflow a float
        base = min(self.min_await * 2 ** min(max(retry_num, 1) - 1, 32), self.max_await)
        return random.uniform(base, min(2 * base, self.max_await))

    # diagnostics go to stderr, stdout is kept for the report
    def print(self, *args, verbose_level: int = 1, **kwargs):
        if self.verbose >= verbose_level:
            print(*args, file=sys.stderr, **kwargs)
