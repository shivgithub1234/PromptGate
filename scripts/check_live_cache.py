"""Check real embeddings and cache behavior using the configured local gateway key."""
import asyncio
import json
from pathlib import Path
import httpx
from gateway.cache import Embedder


async def main():
    a = "In one sentence, what is semantic caching?"
    b = "In one sentence, what is semantic caching"
    encoder = Embedder(False)
    va = await encoder.encode(a)
    vb = await encoder.encode(b)
    similarity = sum(x*y for x, y in zip(va, vb))
    print(json.dumps({"embedding_dimensions": len(va), "pair_similarity": similarity}), flush=True)
    assert len(va) == 384 and similarity >= .95
    headers = {"Authorization": "Bearer "+Path(".local/gateway-key").read_text(), "X-Debug": "true", "X-Cache-Scope": "live-minilm-check-v1"}
    async with httpx.AsyncClient(base_url="http://127.0.0.1:3000/api", timeout=180) as client:
        health = (await client.get("/health")).json()
        assert not health["demo"]
        results = []
        for question in (a, b, b):
            response = await client.post("/v1/chat/completions", headers=headers, json={"model": "auto", "temperature": 0, "max_tokens": 512, "messages": [{"role": "user", "content": question}]})
            response.raise_for_status()
            data = response.json()
            assert data["choices"][0]["message"].get("content")
            results.append({"cache": data["gateway"]["cache"], "latency_ms": data["gateway"]["latency_ms"], "provider": data["gateway"]["provider"], "trace": data["gateway"]["trace"]})
        assert results[1]["cache"] == "semantic", results
        assert results[2]["cache"] == "exact", results
        report = {"demo": False, "embedding": "all-MiniLM-L6-v2", "similarity": similarity, "results": results}
        Path(".local/live-cache-test.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps(report, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
