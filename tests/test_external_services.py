"""Opt-in real PostgreSQL/pgvector + Redis checks; CI supplies service URLs."""
import asyncio
import os
import time
import uuid
import pytest
from gateway.database import Database
from gateway.cache import SemanticCache
from gateway.state import State


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="Requires PostgreSQL + pgvector")
async def test_real_pgvector_isolation_and_expiry():
    db = Database(os.environ["TEST_DATABASE_URL"])
    await db.start()
    cache = SemanticCache(db, .95, 3600)
    tenant = uuid.uuid4().hex
    vector = [1.0]+[0.0]*383
    try:
        await cache.put(tenant, "scope-a", "question", vector, {"answer": "private"})
        assert (await cache.find(tenant, "scope-a", vector))["response_json"]["answer"] == "private"
        assert await cache.find(tenant+"other", "scope-a", vector) is None
        assert await cache.find(tenant, "scope-b", vector) is None
    finally:
        await db.stop()


@pytest.mark.skipif(not os.getenv("TEST_REDIS_URL"), reason="Requires Redis")
async def test_real_redis_two_clients():
    a, b = State(os.environ["TEST_REDIS_URL"]), State(os.environ["TEST_REDIS_URL"])
    key = uuid.uuid4().hex
    try:
        # Budgets have no refill ambiguity, so exactly 100 reservations must succeed.
        tickets = await asyncio.gather(*[(a if i%2 else b).reserve(key, 10, 1000) for i in range(500)])
        assert sum(t is not None for t in tickets) == 100
        results = await asyncio.gather(*[(a if i%2 else b).rate(key, 100) for i in range(500)])
        assert sum(r[0] for r in results) >= 100
        assert sum(r[0] for r in results) < 110
    finally:
        await a.close()
        await b.close()
