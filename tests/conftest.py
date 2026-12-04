import pytest
import httpx
from gateway.app import create_app
from gateway.config import Settings


@pytest.fixture
async def app(tmp_path):
    cfg = Settings(_env_file=None, demo_mode=True, allow_signup=True, database_url="sqlite+aiosqlite:///"+str(tmp_path/"test.db"))
    app = create_app(cfg)
    async with app.router.lifespan_context(app):
        yield app


@pytest.fixture
async def client(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def account(client, rpm=1000, budget=100000):
    auth = (await client.post("/auth/demo")).json()
    headers = {"Authorization": "Bearer "+auth["token"]}
    key = (await client.post("/keys", headers=headers, json={"name": "Test", "rpm_limit": rpm, "daily_token_budget": budget})).json()
    return headers, {"Authorization": "Bearer "+key["key"], "X-Debug": "true"}, key


def question(text="What is semantic caching?", **kwargs):
    return {"model": "auto", "messages": [{"role": "user", "content": text}], "max_tokens": 128, **kwargs}
