"""Connect Groq to the local live workspace. Provider key is read, never saved as plaintext."""
import argparse
import asyncio
import getpass
import json
import secrets
import sys
from pathlib import Path
import httpx


async def connect(secret):
    async with httpx.AsyncClient(base_url="http://127.0.0.1:3000/api", timeout=60) as client:
        health = (await client.get("/health")).json()
        if health.get("demo") or not health.get("local"):
            raise RuntimeError("Start local live mode before connecting a real key")
        folder = Path(".local")
        folder.mkdir(exist_ok=True)
        account_file = folder / "account.json"
        if account_file.exists():
            account = json.loads(account_file.read_text(encoding="utf-8"))
            session = await client.post("/auth/login", json=account)
        else:
            account = {"email": "local@promptgate.local", "password": secrets.token_urlsafe(24)}
            session = await client.post("/auth/signup", json=account)
            if session.is_success:
                account_file.write_text(json.dumps(account, indent=2), encoding="utf-8")
        if not session.is_success:
            raise RuntimeError(f"Local account setup failed (HTTP {session.status_code})")
        admin = {"Authorization": "Bearer "+session.json()["token"]}
        saved = await client.post("/providers", headers=admin, json={"provider": "groq", "key": secret, "priority": 1})
        if not saved.is_success:
            raise RuntimeError(f"Groq key validation failed (HTTP {saved.status_code}); key was not saved")
        gateway = await client.post("/keys", headers=admin, json={"name": "Local Groq playground", "rpm_limit": 20, "daily_token_budget": 10000})
        gateway.raise_for_status()
        (folder / "gateway-key").write_text(gateway.json()["key"], encoding="utf-8")
        response = await client.post("/v1/chat/completions", headers={"Authorization": "Bearer "+gateway.json()["key"], "Cache-Control": "no-store", "X-Debug": "true"}, json={"model": "auto", "temperature": 0, "max_tokens": 512, "messages": [{"role": "user", "content": "In one sentence, explain why caching can reduce application latency."}]})
        if not response.is_success:
            raise RuntimeError(f"Key saved, but live request failed (HTTP {response.status_code}): " + response.json().get("error", {}).get("message", "Unknown error"))
        data = response.json()
        assert data["gateway"]["demo"] is False
        print(json.dumps({"connected": "groq", "model": data["model"], "response": data["choices"][0]["message"]["content"], "usage": data.get("usage"), "gateway": data["gateway"], "account_file": str(account_file), "gateway_key_file": str(folder / "gateway-key")}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stdin", action="store_true", help="Read provider key from stdin instead of a masked prompt")
    args = parser.parse_args()
    key = sys.stdin.readline().strip() if args.stdin else getpass.getpass("Groq API key: ")
    if not key:
        raise SystemExit("A provider key is required")
    asyncio.run(connect(key))
