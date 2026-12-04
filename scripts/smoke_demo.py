"""Exercise the running demo through the dashboard proxy; never prints tokens."""
import asyncio
import json
from collections import Counter
import httpx


async def main():
    async with httpx.AsyncClient(base_url="http://localhost:3000/api", timeout=60) as client:
        health = (await client.get("/health")).json()
        if not health.get("demo"):
            raise RuntimeError("This smoke test only runs in demo mode")
        session = (await client.post("/auth/demo")).json()
        admin = {"Authorization": "Bearer "+session["token"]}
        key_response = await client.post("/keys", headers=admin, json={"name": "Live smoke test", "rpm_limit": 100, "daily_token_budget": 100000})
        key_response.raise_for_status()
        key = key_response.json()
        headers = {"Authorization": "Bearer "+key["key"], "X-Debug": "true"}
        async def ask(text, extra=None):
            r = await client.post("/v1/chat/completions", headers={**headers, **(extra or {})}, json={"model": "auto", "temperature": 0, "max_tokens": 512, "messages": [{"role": "user", "content": text}]})
            r.raise_for_status()
            return r.json()["gateway"]
        paths = []
        paths.append(await ask("What is semantic caching?"))
        paths.append(await ask("Explain semantic caching in simple terms"))
        paths.append(await ask("Explain semantic caching in simple terms"))
        assert [p["cache"] for p in paths] == ["miss", "semantic", "exact"]
        outage = await ask("What is semantic caching?", {"X-Demo-Outage": "true"})
        assert outage["provider"] == "gemini"
        for _ in range(10):
            stats = (await client.get("/stats", headers=admin)).json()
            if stats["requests"] == 4:
                break
            await asyncio.sleep(.1)
        assert stats["requests"] == 4 and stats["cache_hits"] == 2
        await client.delete("/keys/"+key["id"], headers=admin)
        print(json.dumps({"proxy": "ok", "paths": [{k: p[k] for k in ("cache", "provider", "latency_ms")} for p in paths], "outage_provider": outage["provider"], "logged_requests": stats["requests"], "cache_hits": stats["cache_hits"], "temporary_key_revoked": True}, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
