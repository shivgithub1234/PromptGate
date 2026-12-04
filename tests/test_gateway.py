import asyncio
import json
import httpx
from openai import AsyncOpenAI
from sqlalchemy import select
from gateway.models import ApiKey, Tenant, RequestLog, ProviderKey
from gateway.security import Vault, digest
from .conftest import account, question


async def test_exact_semantic_and_sdk(client, app):
    admin, headers, key = await account(client)
    first = await client.post("/v1/chat/completions", headers=headers, json=question())
    assert first.status_code == 200, first.text
    assert first.headers["x-cache"] == "miss"
    second = await client.post("/v1/chat/completions", headers=headers, json=question())
    assert second.headers["x-cache"] == "exact"
    third = await client.post("/v1/chat/completions", headers=headers, json=question("Explain semantic caching in simple terms"))
    assert third.headers["x-cache"] == "semantic"
    assert first.json()["id"] != second.json()["id"]
    sdk = AsyncOpenAI(api_key=key["key"], base_url="http://test/v1", http_client=client)
    response = await sdk.chat.completions.create(model="auto", messages=[{"role": "user", "content": "What is semantic caching?"}], max_tokens=128, temperature=0)
    assert response.choices[0].message.content
    await app.state.db.queue.join()
    stats = (await client.get("/stats", headers=admin)).json()
    assert stats["requests"] == 4
    assert stats["cache_hits"] == 3
    assert stats["tokens_saved"] > 0


async def test_tenant_context_scope_and_options_isolation(client):
    a, h1, _ = await account(client)
    b, h2, _ = await account(client)
    await client.post("/v1/chat/completions", headers=h1, json=question())
    other = await client.post("/v1/chat/completions", headers=h2, json=question())
    assert other.headers["x-cache"] == "miss"
    payload = question()
    payload["messages"].insert(0, {"role": "system", "content": "Document A"})
    assert (await client.post("/v1/chat/completions", headers=h1, json=payload)).headers["x-cache"] == "miss"
    payload["messages"][0]["content"] = "Document B"
    assert (await client.post("/v1/chat/completions", headers=h1, json=payload)).headers["x-cache"] == "miss"
    scoped = {**h1, "X-Cache-Scope": "doc-v1"}
    await client.post("/v1/chat/completions", headers=scoped, json=payload)
    payload["messages"][0]["content"] = "Different retrieved passage"
    assert (await client.post("/v1/chat/completions", headers=scoped, json=payload)).headers["x-cache"] == "semantic"
    assert (await client.post("/v1/chat/completions", headers={**h1, "X-Cache-Scope": "doc-v2"}, json=payload)).headers["x-cache"] == "miss"
    assert (await client.post("/v1/chat/completions", headers=h1, json=question(max_tokens=64))).headers["x-cache"] == "miss"


async def test_cache_bypass(client):
    _, headers, _ = await account(client)
    for payload, extra in [(question(temperature=0.7), {}), (question("What happened today?"), {}), (question(), {"Cache-Control": "no-cache"}), (question(), {"Cache-Control": "no-store"})]:
        r = await client.post("/v1/chat/completions", headers={**headers, **extra}, json=payload)
        assert r.status_code == 200
        assert r.headers["x-cache"] == "bypass"


async def test_revocation_permissions_and_secret_storage(client, app):
    admin, headers, key = await account(client)
    other, _, _ = await account(client)
    assert (await client.delete("/keys/"+key["id"], headers=other)).status_code == 404
    assert (await client.get("/keys", headers=headers)).status_code == 401
    listing = await client.get("/keys", headers=admin)
    assert key["key"] not in listing.text
    async with app.state.db.session() as s:
        stored = await s.get(ApiKey, key["id"])
        assert stored.key_hash == digest(key["key"])
    await client.delete("/keys/"+key["id"], headers=admin)
    assert (await client.post("/v1/chat/completions", headers=headers, json=question())).status_code == 401
    await client.post("/auth/logout", headers=admin)
    assert (await client.get("/keys", headers=admin)).status_code == 401


async def test_auth_and_input_redaction(client, caplog):
    secret = "very-secret-password-123"
    body = {"email": "test@example.com", "password": secret}
    r = await client.post("/auth/signup", json=body)
    assert r.status_code == 200
    assert (await client.post("/auth/login", json=body)).status_code == 200
    assert (await client.post("/auth/login", json={**body, "password": "wrong-password-long"})).status_code == 401
    admin = {"Authorization": "Bearer "+r.json()["token"]}
    invalid = await client.post("/providers", headers=admin, json={"provider": secret, "key": secret})
    assert invalid.status_code == 422
    assert secret not in invalid.text
    assert secret not in caplog.text


async def test_rate_budget_stream_and_unknown_fields(client, app):
    admin, headers, _ = await account(client, rpm=2)
    for _ in range(2):
        assert (await client.post("/v1/chat/completions", headers=headers, json=question())).status_code == 200
    r = await client.post("/v1/chat/completions", headers=headers, json=question())
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    _, small, _ = await account(client, budget=1)
    r = await client.post("/v1/chat/completions", headers=small, json=question("Uncached distinct question"))
    assert r.status_code == 429 and "budget" in r.text
    assert (await client.post("/v1/chat/completions", headers=small, json=question(stream=True))).status_code == 400
    assert (await client.post("/v1/chat/completions", headers=small, json=question(tools=[]))).status_code == 422
    await app.state.db.queue.join()
    stats = (await client.get("/stats", headers=admin)).json()
    assert stats["requests"] == 3
    assert stats["successful_requests"] == 2


async def test_outage_retry_fallback(client):
    _, headers, _ = await account(client)
    r = await client.post("/v1/chat/completions", headers={**headers, "X-Demo-Outage": "true"}, json=question())
    assert r.status_code == 200
    trace = r.json()["gateway"]
    assert trace["provider"] == "gemini"
    assert any(t["status"] == "retry" for t in trace["trace"])
    assert trace["cache"] == "bypass"


async def test_logs_are_tenant_scoped(client, app):
    admin, headers, _ = await account(client)
    other, _, _ = await account(client)
    await client.post("/v1/chat/completions", headers=headers, json=question())
    await app.state.db.queue.join()
    assert (await client.get("/stats", headers=other)).json()["requests"] == 0


async def test_request_size_limit(client):
    r = await client.post("/auth/login", content=b"x"*262145)
    assert r.status_code == 413


def test_encryption():
    vault = Vault("")
    encrypted = vault.encrypt("provider-key-secret")
    assert "provider-key-secret" not in encrypted
    assert vault.decrypt(encrypted) == "provider-key-secret"


async def test_byok_validation_encryption_masking_and_delete(client, app, monkeypatch, caplog):
    admin, _, _ = await account(client)
    other, _, _ = await account(client)
    app.state.providers.config.demo_mode = False
    async def validate(provider, key):
        return key == "gsk-test-private-provider-key"
    monkeypatch.setattr(app.state.providers, "validate", validate)
    bad = await client.post("/providers", headers=admin, json={"provider": "groq", "key": "invalid-secret", "priority": 1})
    assert bad.status_code == 400
    assert (await client.get("/providers", headers=admin)).json() == []
    secret = "gsk-test-private-provider-key"
    saved = await client.post("/providers", headers=admin, json={"provider": "groq", "key": secret, "priority": 1})
    assert saved.status_code == 200
    assert secret not in saved.text
    rows = (await client.get("/providers", headers=admin)).json()
    assert secret not in json.dumps(rows)
    assert (await client.get("/providers", headers=other)).json() == []
    async with app.state.db.session() as s:
        stored = await s.get(ProviderKey, rows[0]["id"])
        assert stored.encrypted_key != secret
        assert app.state.providers.vault.decrypt(stored.encrypted_key) == secret
    await client.delete("/providers/"+rows[0]["id"], headers=other)
    assert len((await client.get("/providers", headers=admin)).json()) == 1
    await client.delete("/providers/"+rows[0]["id"], headers=admin)
    async with app.state.db.session() as s:
        assert await s.get(ProviderKey, rows[0]["id"]) is None
    assert secret not in caplog.text
