"""Replay user-supplied JSONL prompts. This calls providers on cache misses."""
import argparse
import asyncio
import json
import os
import time
from collections import Counter
from pathlib import Path
import httpx
import numpy as np


async def main(args):
    key = os.environ["PROMPTGATE_API_KEY"]
    questions = [json.loads(line)["question"] for line in Path(args.input).read_text(encoding="utf-8").splitlines() if line.strip()]
    results = []
    async with httpx.AsyncClient(base_url=args.url, timeout=60) as client:
        for question in questions:
            start = time.perf_counter()
            response = await client.post("/v1/chat/completions", headers={"Authorization": "Bearer "+key}, json={"model": "auto", "temperature": 0, "max_tokens": 256, "messages": [{"role": "user", "content": question}]})
            results.append({"status": response.status_code, "cache": response.headers.get("x-cache", "error"), "latency_ms": (time.perf_counter()-start)*1000})
            if args.delay:
                await asyncio.sleep(args.delay)
    output = {"workload": str(args.input), "requests": len(results), "statuses": dict(Counter(r["status"] for r in results)), "cache": dict(Counter(r["cache"] for r in results)), "latency": {}}
    for path in ("miss", "exact", "semantic", "bypass"):
        values = [r["latency_ms"] for r in results if r["cache"] == path]
        if values:
            output["latency"][path] = {"n": len(values), "p50_ms": float(np.percentile(values, 50)), "p95_ms": float(np.percentile(values, 95))}
    Path(args.output).write_text(json.dumps(output, indent=2), encoding="utf-8")
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("input", help='JSONL file with {"question":"..."} rows')
    p.add_argument("--url", default="http://127.0.0.1:8000")
    p.add_argument("--delay", type=float, default=3.1, help="Delay between calls; keep under key RPM")
    p.add_argument("--output", default="benchmark-results.json")
    asyncio.run(main(p.parse_args()))
