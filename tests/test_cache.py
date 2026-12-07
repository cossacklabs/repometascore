import asyncio

import pytest

from repometascore.cache import Cache


async def test_waiters_get_value_set_by_producer():
    cache = Cache()

    async def producer():
        present, _ = await cache.get_and_await('k', create_new_awaitable=True)
        assert present is False
        await asyncio.sleep(0.01)
        await cache.set('k', 'value')

    async def waiter():
        await asyncio.sleep(0)
        return await cache.get_and_await('k', create_new_awaitable=True)

    _, result = await asyncio.gather(producer(), waiter())
    assert result == (True, 'value')


async def test_get_without_value_returns_not_present():
    assert await Cache().get('missing') == (False, None)


async def test_pop_releases_waiters():
    cache = Cache()
    await cache.get_and_await('k', create_new_awaitable=True)
    waiter = asyncio.create_task(cache.get_and_await('k', create_new_awaitable=True, timeout=1))
    await asyncio.sleep(0)
    await cache.pop('k')
    present, value = await waiter
    assert present is True and value is None


async def test_waiter_times_out_if_producer_never_sets():
    cache = Cache()
    await cache.get_and_await('k', create_new_awaitable=True)
    with pytest.raises(asyncio.TimeoutError):
        await cache.get_and_await('k', timeout=0.01)
