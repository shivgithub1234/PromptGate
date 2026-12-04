import asyncio
import random
import time
import uuid
import httpx

BASE_URLS = {
    "groq": "https://api.groq.com/openai/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
    "openai": "https://api.openai.com/v1",
}


class ProviderError(Exception):
    def __init__(self, status=502, message="Provider unavailable", retryable=True):
        self.status, self.message, self.retryable = status, message, retryable


class Providers:
    def __init__(self, config, state, vault):
        self.config, self.state, self.vault = config, state, vault
        self.client = httpx.AsyncClient(timeout=config.provider_timeout, follow_redirects=False)

    async def validate(self, provider, key):
        try:
            response = await self.client.get(BASE_URLS[provider] + "/models", headers={"Authorization": "Bearer " + key})
            return response.is_success
        except httpx.HTTPError:
            return False

    async def call(self, provider, key, body, outage=False):
        if self.config.demo_mode:
            await asyncio.sleep(0.25)
            if outage and provider == "groq":
                raise ProviderError(503, "Simulated primary outage")
            question = body["messages"][-1]["content"]
            answer = ("Semantic caching reuses a previous answer when a new question has the same meaning. "
                      "PromptGate first checks an exact match, then compares embeddings within your account and context. "
                      "Only a cache miss reaches an LLM provider.") if "cach" in question.lower() else (
                      "This is a simulated provider response for the local demo. Connect a provider in production mode to get a real model answer. Your question: " + question)
            completion_tokens = max(1, len(answer.encode())//4)
            answer = answer[:body["max_tokens"]*4]
            completion_tokens = min(completion_tokens, body["max_tokens"])
            prompt_tokens = sum(len(m["content"].encode())//4+4 for m in body["messages"])
            return {"id": "chatcmpl-"+uuid.uuid4().hex, "object": "chat.completion", "created": int(time.time()), "model": body["model"], "choices": [{"index": 0, "message": {"role": "assistant", "content": answer}, "finish_reason": "stop"}], "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens, "total_tokens": prompt_tokens+completion_tokens}}
        try:
            response = await self.client.post(BASE_URLS[provider] + "/chat/completions", json=body, headers={"Authorization": "Bearer " + self.vault.decrypt(key.encrypted_key)})
        except (httpx.TimeoutException, httpx.NetworkError):
            raise ProviderError(504, "Provider timed out or could not be reached") from None
        if not response.is_success:
            status = response.status_code
            if status == 404:
                raise ProviderError(400, "Configured provider model is unavailable; choose a model accessible to your provider key", False)
            # Never relay upstream bodies: some providers echo credentials or prompts.
            raise ProviderError(status if status in (400, 413, 422, 429) else 502, "Provider rejected the request" if status < 500 else "Provider unavailable", status == 429 or status >= 500)
        try:
            result = response.json()
            if not result.get("choices") or not isinstance(result["choices"][0]["message"], dict):
                raise ValueError()
            return result
        except (ValueError, KeyError, TypeError):
            raise ProviderError(502, "Invalid provider response") from None

    async def complete(self, keys, body, trace, outage=False):
        # Only the virtual model 'auto' falls back across models/providers.
        candidates = keys if body["model"] == "auto" else [k for k in keys if body["model"] == getattr(self.config, k.provider+"_model")]
        if not candidates:
            raise ProviderError(400, "No saved provider supports this model; use 'auto' or a configured model", False)
        try:
            async with asyncio.timeout(self.config.total_timeout):
                for key in candidates:
                    circuit = key.tenant_id+":"+key.id
                    if not await self.state.permit(circuit, self.config.circuit_cooldown):
                        trace.append({"step": key.provider, "status": "skipped", "detail": "Circuit open"})
                        continue
                    payload = {**body, "model": getattr(self.config, key.provider+"_model")}
                    if key.provider == "groq" and payload["model"] in {"openai/gpt-oss-20b", "openai/gpt-oss-120b"}:
                        payload["reasoning_effort"] = self.config.groq_reasoning_effort
                    for attempt in range(2):
                        try:
                            result = await self.call(key.provider, key, payload, outage)
                            await self.state.result(circuit, True, self.config.circuit_failures, self.config.circuit_cooldown)
                            trace.append({"step": key.provider, "status": "pass", "detail": "Provider response"})
                            return result, key.provider
                        except ProviderError as exc:
                            trace.append({"step": key.provider, "status": "retry" if exc.retryable and attempt == 0 else "failed", "detail": exc.message})
                            if not exc.retryable:
                                # Release a half-open lease, without counting request errors as outages.
                                await self.state.result(circuit, True, self.config.circuit_failures, self.config.circuit_cooldown)
                                raise
                            if attempt == 0:
                                await asyncio.sleep(0.15 + random.random()*0.15)
                    await self.state.result(circuit, False, self.config.circuit_failures, self.config.circuit_cooldown)
        except TimeoutError:
            raise ProviderError(504, "Gateway provider deadline exceeded") from None
        raise ProviderError(503, "All configured providers are unavailable")

    def cost(self, provider, usage):
        return (usage.get("prompt_tokens", 0)*getattr(self.config, provider+"_input_price", 0) + usage.get("completion_tokens", 0)*getattr(self.config, provider+"_output_price", 0))/1_000_000
