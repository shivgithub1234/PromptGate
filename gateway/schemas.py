from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=12, max_length=256)

    @field_validator("email")
    @classmethod
    def valid_email(cls, value):
        if "@" not in value:
            raise ValueError("Email address required")
        return value.strip().lower()


class KeyInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    rpm_limit: int = Field(20, ge=1, le=10000)
    daily_token_budget: int = Field(100000, ge=1, le=100000000)


class ProviderInput(BaseModel):
    provider: Literal["groq", "gemini", "openai"]
    key: str = Field(min_length=8, max_length=512)
    priority: int = Field(1, ge=1, le=100)


class Message(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1, max_length=32000)


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field("auto", max_length=120)
    messages: list[Message] = Field(min_length=1, max_length=64)
    temperature: float = Field(0.0, ge=0, le=2)
    max_tokens: int = Field(512, ge=1, le=8192)
    stream: bool = False
