from functools import lru_cache
from typing import Literal
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic import Field, model_validator


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")
    demo_mode: bool = False
    local_mode: bool = False
    warm_embeddings: bool = False
    database_url: str = "sqlite+aiosqlite:///./promptgate.db"
    redis_url: str = ""
    master_key: str = ""
    allow_signup: bool = False
    cors_origins: list[str] = ["http://localhost:3000"]
    semantic_threshold: float = Field(0.95, ge=0, le=1)
    cache_ttl: int = Field(86400, ge=1)
    provider_timeout: float = Field(8, gt=0)
    total_timeout: float = Field(25, gt=0)
    circuit_failures: int = 3
    circuit_cooldown: int = 30
    groq_model: str = "llama-3.3-70b-versatile"
    groq_reasoning_effort: Literal["low", "medium", "high"] = "low"
    gemini_model: str = "gemini-2.5-flash"
    openai_model: str = "gpt-4o-mini"
    groq_input_price: float = 0
    groq_output_price: float = 0
    gemini_input_price: float = 0
    gemini_output_price: float = 0
    openai_input_price: float = 0
    openai_output_price: float = 0

    @model_validator(mode="after")
    def production_requirements(self):
        if not self.demo_mode:
            if not self.master_key:
                raise ValueError("Real provider calls require a persistent MASTER_KEY")
            if not self.local_mode and (not self.redis_url or not self.database_url.startswith("postgresql")):
                raise ValueError("Production requires MASTER_KEY, REDIS_URL and PostgreSQL DATABASE_URL. For local demo set DEMO_MODE=true.")
        return self


@lru_cache
def settings():
    return Settings()
