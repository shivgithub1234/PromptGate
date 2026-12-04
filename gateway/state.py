"""Atomic admission, reservation settlement, and circuit-breaker leases."""
import asyncio
import json
import math
import time
import uuid
from datetime import datetime, timezone
from redis.asyncio import Redis
from redis.exceptions import RedisError

RATE_LUA = """
local now = redis.call('TIME')
local t = tonumber(now[1]) + tonumber(now[2])/1000000
local limit = tonumber(ARGV[1])
local old = redis.call('HMGET', KEYS[1], 'tokens', 'time')
local tokens = math.min(limit, (tonumber(old[1]) or limit) + math.max(0, t-(tonumber(old[2]) or t))*limit/60)
local allowed = 0
local wait = 0
if tokens >= 1 then tokens = tokens - 1; allowed = 1 else wait = math.ceil((1-tokens)*60/limit) end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'time', t)
redis.call('EXPIRE', KEYS[1], 120)
return {allowed, math.floor(tokens), wait}
"""
RESERVE_LUA = """
local used = tonumber(redis.call('GET', KEYS[1]) or '0')
local amount = tonumber(ARGV[1])
if used + amount > tonumber(ARGV[2]) then return 0 end
redis.call('SET', KEYS[1], used + amount, 'EX', 172800)
redis.call('SET', KEYS[2], amount, 'EX', 172800)
return 1
"""
SETTLE_LUA = """
local reserved = redis.call('GET', KEYS[2])
if not reserved then return 0 end
local used = tonumber(redis.call('GET', KEYS[1]) or '0')
redis.call('SET', KEYS[1], math.max(0, used-tonumber(reserved)+tonumber(ARGV[1])), 'EX', 172800)
redis.call('DEL', KEYS[2])
return 1
"""
PERMIT_LUA = """
local now = tonumber(redis.call('TIME')[1])
local until_time = tonumber(redis.call('HGET', KEYS[1], 'until') or '0')
if until_time == 0 then return 1 end
if now < until_time then return 0 end
if redis.call('SET', KEYS[2], '1', 'NX', 'EX', ARGV[1]) then return 1 end
return 0
"""
FAIL_LUA = """
local n = redis.call('HINCRBY', KEYS[1], 'failures', 1)
if n >= tonumber(ARGV[1]) then
  redis.call('HSET', KEYS[1], 'until', tonumber(redis.call('TIME')[1])+tonumber(ARGV[2]))
end
redis.call('EXPIRE', KEYS[1], 86400)
redis.call('DEL', KEYS[2])
return n
"""


class StateUnavailable(Exception):
    pass


class State:
    def __init__(self, url="", demo=False):
        self.redis = Redis.from_url(url, decode_responses=True, socket_timeout=2, socket_connect_timeout=2) if url else None
        self.demo = demo
        self.lock = asyncio.Lock()
        self.rates, self.budgets, self.reservations, self.cache, self.circuits = {}, {}, {}, {}, {}

    async def close(self):
        if self.redis:
            await self.redis.aclose()

    async def rate(self, key, limit):
        if self.redis:
            try:
                a, left, wait = await self.redis.eval(RATE_LUA, 1, "rl:" + key, limit)
                return bool(a), left, wait, False
            except RedisError:
                pass  # Local fallback limits each instance; budgets still fail closed.
        async with self.lock:
            now = time.monotonic()
            tokens, last = self.rates.get(key, (limit, now))
            tokens = min(limit, tokens + (now-last)*limit/60)
            allowed = tokens >= 1
            if allowed:
                tokens -= 1
            self.rates[key] = (tokens, now)
            if len(self.rates) > 10000:
                self.rates = {k: v for k, v in self.rates.items() if now-v[1] < 120}
            return allowed, int(tokens), 0 if allowed else math.ceil((1-tokens)*60/limit), bool(self.redis)

    async def reserve(self, key, amount, limit):
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        budget = f"budget:{{{key}}}:{day}"
        reservation = f"reserve:{{{key}}}:{uuid.uuid4()}"
        if self.redis:
            try:
                ok = await self.redis.eval(RESERVE_LUA, 2, budget, reservation, amount, limit)
            except RedisError:
                raise StateUnavailable from None
        else:
            async with self.lock:
                used = self.budgets.get(budget, 0)
                ok = used + amount <= limit
                if ok:
                    self.budgets[budget] = used + amount
                    self.reservations[reservation] = amount
        return (budget, reservation) if ok else None

    async def settle(self, ticket, actual):
        if self.redis:
            try:
                await self.redis.eval(SETTLE_LUA, 2, *ticket, actual)
            except RedisError:
                # Keep the conservative reservation if settlement is unavailable.
                return False
        else:
            async with self.lock:
                amount = self.reservations.pop(ticket[1], None)
                if amount is not None:
                    self.budgets[ticket[0]] = max(0, self.budgets[ticket[0]] - amount + actual)
        return True

    async def get(self, key):
        if self.redis:
            try:
                value = await self.redis.get("exact:" + key)
                return json.loads(value) if value else None
            except (RedisError, ValueError):
                return None
        item = self.cache.get(key)
        if item and item[0] > time.time():
            return item[1]
        self.cache.pop(key, None)
        return None

    async def put(self, key, value, ttl):
        if self.redis:
            try:
                await self.redis.set("exact:" + key, json.dumps(value), ex=ttl)
            except RedisError:
                pass
        else:
            if len(self.cache) >= 10000:
                self.cache.pop(next(iter(self.cache)))
            self.cache[key] = (time.time()+ttl, value)

    async def permit(self, key, cooldown):
        if self.redis:
            try:
                return bool(await self.redis.eval(PERMIT_LUA, 2, f"cb:{{{key}}}", f"probe:{{{key}}}", cooldown))
            except RedisError:
                pass
        async with self.lock:
            failures, until, lease = self.circuits.get(key, (0, 0, 0))
            now = time.monotonic()
            if until and (now < until or now < lease):
                return False
            if until:
                self.circuits[key] = (failures, until, now+cooldown)
            return True

    async def result(self, key, success, threshold, cooldown):
        if self.redis:
            try:
                if success:
                    await self.redis.delete(f"cb:{{{key}}}", f"probe:{{{key}}}")
                else:
                    await self.redis.eval(FAIL_LUA, 2, f"cb:{{{key}}}", f"probe:{{{key}}}", threshold, cooldown)
                return
            except RedisError:
                pass
        async with self.lock:
            n, _, _ = self.circuits.get(key, (0, 0, 0))
            self.circuits[key] = (0, 0, 0) if success else (n+1, time.monotonic()+cooldown if n+1 >= threshold else 0, 0)
