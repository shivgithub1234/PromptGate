import asyncio
import pytest
import fakeredis.aioredis
from gateway.state import State, StateUnavailable, RATE_LUA
from redis.exceptions import ConnectionError


@pytest.fixture
async def state():
    s = State(demo=True)
    s.redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    yield s
    await s.close()


async def test_atomic_lua_500_requests_two_instances(state, monkeypatch):
    from fakeredis.commands_mixins.server_mixin import ServerCommandsMixin
    monkeypatch.setattr(ServerCommandsMixin, "time", lambda self: [b"1700000000", b"0"])
    # Same Redis server, distinct State objects, as in separate gateway workers.
    other = State(demo=True)
    other.redis = state.redis
    results = await asyncio.gather(*[(state if i%2 else other).rate("shared", 100) for i in range(500)])
    assert sum(r[0] for r in results) == 100
    assert all(r[2] >= 1 for r in results if not r[0])


async def test_token_bucket_refills(state, monkeypatch):
    from fakeredis.commands_mixins.server_mixin import ServerCommandsMixin
    now = [1700000000]
    monkeypatch.setattr(ServerCommandsMixin, "time", lambda self: [str(now[0]).encode(), b"0"])
    assert (await state.rate("refill", 1))[0]
    assert not (await state.rate("refill", 1))[0]
    now[0] += 60
    assert (await state.rate("refill", 1))[0]


async def test_reservations_are_atomic_and_settlement_idempotent(state):
    tickets = await asyncio.gather(*[state.reserve("shared", 100, 1000) for _ in range(100)])
    admitted = [t for t in tickets if t]
    assert len(admitted) == 10
    await state.settle(admitted[0], 20)
    await state.settle(admitted[0], 20)
    assert int(await state.redis.get(admitted[0][0])) == 920
    assert await state.reserve("shared", 80, 1000)
    assert not await state.reserve("shared", 1, 1000)


async def test_circuit_single_half_open_probe(state):
    for _ in range(3):
        await state.result("tenant-provider", False, 3, 30)
    assert not await state.permit("tenant-provider", 30)
    await state.redis.hset("cb:{tenant-provider}", "until", 1)
    permits = await asyncio.gather(*[state.permit("tenant-provider", 30) for _ in range(20)])
    assert sum(permits) == 1
    await state.result("tenant-provider", True, 3, 30)
    assert await state.permit("tenant-provider", 30)
    assert await state.permit("different-tenant", 30)


async def test_redis_failure_uses_local_rate_but_blocks_budget(state, monkeypatch):
    async def fail(*args):
        raise ConnectionError()
    monkeypatch.setattr(state.redis, "eval", fail)
    assert (await state.rate("key", 1)) == (True, 0, 0, True)
    assert not (await state.rate("key", 1))[0]
    with pytest.raises(StateUnavailable):
        await state.reserve("key", 1, 100)


async def test_exact_cache_ttl(state):
    await state.put("cache", {"answer": "ok"}, 1)
    assert await state.get("cache") == {"answer": "ok"}
    assert await state.redis.ttl("exact:cache") in (0, 1)
    await asyncio.sleep(1.1)
    assert await state.get("cache") is None
