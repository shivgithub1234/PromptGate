import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError
from gateway.app import create_app
from gateway.config import Settings


def test_local_real_mode_requires_encryption_and_is_explicit():
    key = Fernet.generate_key().decode()
    with pytest.raises(ValidationError):
        Settings(_env_file=None, demo_mode=False, local_mode=True, master_key="", redis_url="", database_url="sqlite+aiosqlite:///:memory:")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, demo_mode=False, local_mode=False, master_key=key, redis_url="", database_url="sqlite+aiosqlite:///:memory:")
    cfg = Settings(_env_file=None, demo_mode=False, local_mode=True, master_key=key, redis_url="", database_url="sqlite+aiosqlite:///:memory:")
    assert not cfg.demo_mode


async def test_local_mode_rejects_remote_clients_and_demo_auth(tmp_path):
    cfg = Settings(_env_file=None, demo_mode=False, local_mode=True, master_key=Fernet.generate_key().decode(), redis_url="", database_url="sqlite+aiosqlite:///"+str(tmp_path/"local.db"))
    app = create_app(cfg)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("203.0.113.1", 123)), base_url="http://test") as remote:
            assert (await remote.get("/health")).status_code == 403
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 123)), base_url="http://test") as local:
            health = (await local.get("/health")).json()
            assert health["local"] and not health["demo"]
            assert health["embedding"] == "all-MiniLM-L6-v2"
            assert (await local.post("/auth/demo")).status_code == 404
