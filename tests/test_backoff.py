from repometascore.abstract_api import AbstractAPI
from repometascore.github_api import GithubAPI

# captured at import time, before the autouse fixture replaces it with a no-op
backoff = AbstractAPI.request_limit_timeout


def test_backoff_starts_at_min_doubles_and_is_capped():
    api = GithubAPI(session=object(), config={'request_min_await': 10.0, 'request_max_await': 30.0})
    for retry, (low, high) in {1: (10, 20), 2: (20, 30), 3: (30, 30), 10: (30, 30)}.items():
        for _ in range(50):
            assert low <= backoff(api, retry) <= high


def test_backoff_does_not_overflow_after_many_rate_limited_attempts():
    api = GithubAPI(session=object(), config={'request_min_await': 10.0, 'request_max_await': 30.0})
    assert backoff(api, 5000) == 30
