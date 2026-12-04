import httpx
import json
import pytest
from types import SimpleNamespace
from cryptography.fernet import Fernet
from gateway.config import Settings
from gateway.security import Vault
from gateway.providers import Providers, ProviderError
from gateway.state import State


@pytest.fixture
async def provider():
    config = Settings(_env_file=None, demo_mode=True)
    config.demo_mode = False
    vault = Vault(Fernet.generate_key().decode())
    p = Providers(config, State(demo=True), vault)
    yield p
    await p.client.aclose()


async def test_400_is_not_retried_and_body_is_redacted(provider):
    count = 0
    def handler(request):
        nonlocal count
        count += 1
        return httpx.Response(400, json={"error": "sk-secret-sensitive-credential"})
    await provider.client.aclose()
    provider.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    key = SimpleNamespace(provider="groq", id="one", tenant_id="a", encrypted_key=provider.vault.encrypt("sk-secret-sensitive-credential"))
    with pytest.raises(ProviderError) as exc:
        await provider.complete([key], {"model": "auto", "messages": [{"role": "user", "content": "Hi"}], "max_tokens": 10}, [])
    assert count == 1
    assert exc.value.status == 400
    assert "sk-secret" not in exc.value.message


async def test_retries_and_fallback_actual_adapter(provider):
    hosts = []
    def handler(request):
        hosts.append(request.url.host)
        if request.url.host == "api.groq.com":
            return httpx.Response(503)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}], "usage": {"total_tokens": 3}})
    await provider.client.aclose()
    provider.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    keys = [SimpleNamespace(provider=p, id=p, tenant_id="a", encrypted_key=provider.vault.encrypt("test-secret")) for p in ("groq", "gemini")]
    result, name = await provider.complete(keys, {"model": "auto", "messages": [], "max_tokens": 10}, [])
    assert name == "gemini"
    assert hosts == ["api.groq.com", "api.groq.com", "generativelanguage.googleapis.com"]


async def test_groq_reasoning_effort_and_unavailable_model(provider):
    provider.config.groq_model = "openai/gpt-oss-20b"
    def handler(request):
        assert json.loads(request.content)["reasoning_effort"] == "low"
        return httpx.Response(404, json={"error": {"message": "sensitive-upstream-body"}})
    await provider.client.aclose()
    provider.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    key = SimpleNamespace(provider="groq", id="reasoning", tenant_id="a", encrypted_key=provider.vault.encrypt("test-secret"))
    with pytest.raises(ProviderError) as exc:
        await provider.complete([key], {"model": "auto", "messages": [], "max_tokens": 512}, [])
    assert exc.value.status == 400
    assert "model is unavailable" in exc.value.message
    assert "sensitive" not in exc.value.message
