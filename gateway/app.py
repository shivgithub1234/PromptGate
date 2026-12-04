import asyncio
import copy
import logging
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
import numpy as np
from fastapi import FastAPI, Depends, Request, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select, delete, func
from sqlalchemy.exc import IntegrityError
from .config import settings
from .database import Database
from .models import Tenant, Session, ApiKey, ProviderKey, RequestLog
from .schemas import Credentials, KeyInput, ProviderInput, ChatRequest
from .security import Vault, digest, new_secret, password_hash, password_valid
from .state import State, StateUnavailable
from .cache import Embedder, SemanticCache, cache_identity, cacheable
from .providers import Providers, ProviderError

logger = logging.getLogger("promptgate")


def create_app(config=None):
    cfg = config or settings()
    db = Database(cfg.database_url)
    state = State(cfg.redis_url, cfg.demo_mode)
    vault = Vault(cfg.master_key)
    providers = Providers(cfg, state, vault)
    embedder = Embedder(cfg.demo_mode)
    cache = SemanticCache(db, cfg.semantic_threshold, cfg.cache_ttl)

    @asynccontextmanager
    async def lifespan(app):
        await db.start()
        try:
            if cfg.warm_embeddings and not cfg.demo_mode:
                await embedder.encode("warm up the local embedding model")
            yield
        finally:
            await db.stop()
            await providers.client.aclose()
            await state.close()

    app = FastAPI(title="PromptGate", version="0.1.0", lifespan=lifespan)
    app.state.db, app.state.limits, app.state.providers = db, state, providers
    app.add_middleware(CORSMiddleware, allow_origins=cfg.cors_origins, allow_methods=["GET", "POST", "DELETE", "PATCH"], allow_headers=["Authorization", "Content-Type", "Cache-Control", "X-Cache-Scope", "X-Debug", "X-Demo-Outage"], expose_headers=["X-Cache", "X-Request-ID", "Retry-After", "X-RateLimit-Remaining"])

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return JSONResponse({"error": {"message": str(exc.detail), "type": "gateway_error", "code": exc.status_code}}, status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Default FastAPI validation errors include input values (possibly secrets).
        return JSONResponse({"error": {"message": "Invalid request fields", "type": "invalid_request_error", "fields": [".".join(map(str, e["loc"])) for e in exc.errors()]}}, status_code=422)

    @app.exception_handler(Exception)
    async def internal_error(request, exc):
        logger.error("gateway_internal_error type=%s", type(exc).__name__)
        return JSONResponse({"error": {"message": "Gateway storage or service unavailable", "type": "gateway_error"}}, status_code=503)

    @app.middleware("http")
    async def body_limit(request, call_next):
        if cfg.local_mode and (not request.client or request.client.host not in {"127.0.0.1", "::1"}):
            return JSONResponse({"error": {"message": "Local mode accepts loopback clients only"}}, status_code=403)
        # Bound chunked bodies as well as requests with Content-Length.
        if request.method in ("POST", "PATCH"):
            body = bytearray()
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > 262144:
                    return JSONResponse({"error": {"message": "Request too large"}}, status_code=413)
            request._body = bytes(body)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def bearer(request):
        header = request.headers.get("authorization", "")
        if not header.startswith("Bearer "):
            raise HTTPException(401, "Bearer token required")
        return header[7:]

    async def admin(request: Request):
        async with db.session() as s:
            row = await s.get(Session, digest(bearer(request)))
            if not row or row.expires_at < time.time():
                raise HTTPException(401, "Sign in again")
            return row.tenant_id

    async def api_key(request: Request):
        async with db.session() as s:
            key = await s.scalar(select(ApiKey).where(ApiKey.key_hash == digest(bearer(request)), ApiKey.revoked == False))
            if not key:
                raise HTTPException(401, "Invalid gateway key")
            return key

    async def auth_limit(request):
        allowed, _, wait, _ = await state.rate("auth:" + digest(request.client.host if request.client else "unknown"), 10)
        if not allowed:
            raise HTTPException(429, "Too many authentication attempts", headers={"Retry-After": str(wait)})

    async def issue_session(s, tenant):
        token = new_secret("pg_session_")
        s.add(Session(token_hash=digest(token), tenant_id=tenant, expires_at=time.time()+86400))
        await s.commit()
        return {"token": token, "tenant_id": tenant}

    @app.get("/health")
    async def health():
        return {"status": "ok", "demo": cfg.demo_mode, "local": cfg.local_mode, "signup": cfg.allow_signup, "embedding": "synthetic-demo" if cfg.demo_mode else "all-MiniLM-L6-v2"}

    @app.post("/auth/signup")
    async def signup(body: Credentials, request: Request):
        if not cfg.allow_signup:
            raise HTTPException(403, "Registration is disabled")
        await auth_limit(request)
        hashed = await asyncio.to_thread(password_hash, body.password)
        async with db.session() as s:
            tenant = Tenant(email=body.email, password=hashed)
            s.add(tenant)
            try:
                await s.flush()
            except IntegrityError:
                raise HTTPException(409, "Account cannot be created with this address") from None
            return await issue_session(s, tenant.id)

    @app.post("/auth/login")
    async def login(body: Credentials, request: Request):
        await auth_limit(request)
        async with db.session() as s:
            tenant = await s.scalar(select(Tenant).where(Tenant.email == body.email))
            stored = tenant.password if tenant else password_hash("dummy-password-not-used", "00"*16)
            valid = await asyncio.to_thread(password_valid, body.password, stored)
            if not tenant or not valid:
                raise HTTPException(401, "Invalid email or password")
            return await issue_session(s, tenant.id)

    @app.post("/auth/logout")
    async def logout(request: Request, tenant=Depends(admin)):
        async with db.session() as s:
            await s.execute(delete(Session).where(Session.token_hash == digest(bearer(request))))
            await s.commit()
        return {"ok": True}

    @app.post("/auth/demo")
    async def demo(request: Request):
        if not cfg.demo_mode:
            raise HTTPException(404, "Not found")
        await auth_limit(request)
        async with db.session() as s:
            tenant = Tenant(email=uuid.uuid4().hex+"@demo.local", password="disabled")
            s.add(tenant)
            await s.flush()
            return await issue_session(s, tenant.id)

    @app.get("/keys")
    async def keys(tenant=Depends(admin)):
        async with db.session() as s:
            rows = (await s.scalars(select(ApiKey).where(ApiKey.tenant_id == tenant).order_by(ApiKey.created_at.desc()))).all()
            return [{k: getattr(r, k) for k in ("id", "name", "last4", "rpm_limit", "daily_token_budget", "revoked", "created_at")} for r in rows]

    @app.post("/keys", status_code=201)
    async def create_key(body: KeyInput, tenant=Depends(admin)):
        secret = new_secret()
        async with db.session() as s:
            row = ApiKey(tenant_id=tenant, key_hash=digest(secret), last4=secret[-4:], **body.model_dump())
            s.add(row)
            await s.commit()
            return {"id": row.id, "key": secret, "name": row.name}

    @app.patch("/keys/{key_id}")
    async def edit_key(key_id: str, body: KeyInput, tenant=Depends(admin)):
        async with db.session() as s:
            row = await s.get(ApiKey, key_id)
            if not row or row.tenant_id != tenant:
                raise HTTPException(404, "Key not found")
            for k, v in body.model_dump().items():
                setattr(row, k, v)
            await s.commit()
        return {"ok": True}

    @app.delete("/keys/{key_id}")
    async def revoke_key(key_id: str, tenant=Depends(admin)):
        async with db.session() as s:
            row = await s.get(ApiKey, key_id)
            if not row or row.tenant_id != tenant:
                raise HTTPException(404, "Key not found")
            row.revoked = True
            await s.commit()
        return {"ok": True}

    @app.get("/providers")
    async def list_providers(tenant=Depends(admin)):
        async with db.session() as s:
            rows = (await s.scalars(select(ProviderKey).where(ProviderKey.tenant_id == tenant).order_by(ProviderKey.priority))).all()
            return [{k: getattr(r, k) for k in ("id", "provider", "last4", "priority", "status", "last_checked_at")} for r in rows]

    @app.post("/providers")
    async def save_provider(body: ProviderInput, tenant=Depends(admin)):
        if cfg.demo_mode:
            raise HTTPException(400, "Demo uses simulated providers. Do not enter real keys in demo mode.")
        allowed, _, wait, _ = await state.rate("provider-test:"+tenant, 6)
        if not allowed:
            raise HTTPException(429, "Too many provider tests", headers={"Retry-After": str(wait)})
        if not await providers.validate(body.provider, body.key):
            raise HTTPException(400, "Provider validation failed; key was not saved")
        async with db.session() as s:
            # Rotation gets a fresh ID to invalidate provider-dependent caches/circuits.
            await s.execute(delete(ProviderKey).where(ProviderKey.tenant_id == tenant, ProviderKey.provider == body.provider))
            row = ProviderKey(tenant_id=tenant, provider=body.provider, encrypted_key=vault.encrypt(body.key), last4=body.key[-4:], priority=body.priority)
            s.add(row)
            await s.commit()
        return {"provider": body.provider, "last4": body.key[-4:], "status": "valid"}

    @app.delete("/providers/{provider_id}")
    async def remove_provider(provider_id: str, tenant=Depends(admin)):
        async with db.session() as s:
            await s.execute(delete(ProviderKey).where(ProviderKey.id == provider_id, ProviderKey.tenant_id == tenant))
            await s.commit()
        return {"ok": True}

    @app.get("/v1/models")
    async def models(key=Depends(api_key)):
        return {"object": "list", "data": [{"id": m, "object": "model", "created": 0, "owned_by": "promptgate"} for m in ("auto", cfg.groq_model, cfg.gemini_model, cfg.openai_model)]}

    @app.post("/v1/chat/completions")
    async def chat(body: ChatRequest, request: Request, key=Depends(api_key)):
        start = time.perf_counter()
        trace = [{"step": "Authentication", "status": "pass", "detail": "Gateway key ••••"+key.last4}]
        log = dict(tenant_id=key.tenant_id, api_key_id=key.id, model=body.model, provider="", cache_status="bypass", status_code=500, prompt_tokens=0, completion_tokens=0, cost_usd=0, saved_usd=0)
        ticket = None
        provider_started = False
        try:
            if body.stream:
                raise HTTPException(400, "Streaming is not supported in this version")
            allowed, left, wait, degraded = await state.rate(key.id, key.rpm_limit)
            if not allowed:
                raise HTTPException(429, "Rate limit exceeded", headers={"Retry-After": str(wait)})
            trace.append({"step": "Rate limit", "status": "pass", "detail": f"{left} / {key.rpm_limit} remaining" + (" · local fallback" if degraded else "")})
            payload = body.model_dump(exclude={"stream"})
            async with db.session() as s:
                provider_keys = (await s.scalars(select(ProviderKey).where(ProviderKey.tenant_id == key.tenant_id, ProviderKey.status == "valid").order_by(ProviderKey.priority, ProviderKey.id))).all()
            if cfg.demo_mode:
                provider_keys = [SimpleNamespace(id="demo-"+p, provider=p, tenant_id=key.tenant_id, priority=i) for i, p in enumerate(("groq", "gemini"))]
            if not provider_keys:
                raise HTTPException(400, "Add a provider key in Settings first")
            scope = request.headers.get("x-cache-scope", "")
            if len(scope) > 256:
                raise HTTPException(400, "Cache scope must be at most 256 characters")
            routing = [(p.id, p.priority, getattr(cfg, p.provider+"_model"), cfg.groq_reasoning_effort if p.provider == "groq" else "") for p in provider_keys]
            partition, exact, question = cache_identity(key.tenant_id, payload, scope, routing)
            can_cache, reason = cacheable(payload, request.headers.get("cache-control", ""))
            outage = cfg.demo_mode and request.headers.get("x-demo-outage") == "true"
            if outage:
                can_cache, reason = False, "Outage simulation bypasses cache"
            cached, vector = None, None
            if can_cache:
                cached = await state.get(exact)
                trace.append({"step": "Exact cache", "status": "hit" if cached else "miss", "detail": "Exact-match lookup"})
                log["cache_status"] = "exact" if cached else "miss"
                if not cached:
                    try:
                        vector = await embedder.encode(question)
                        match = await cache.find(key.tenant_id, partition, vector)
                    except Exception:
                        match = None
                        trace.append({"step": "Semantic cache", "status": "skipped", "detail": "Embedding or cache unavailable"})
                    else:
                        trace.append({"step": "Semantic cache", "status": "hit" if match else "miss", "detail": f"Similarity {match['similarity']:.3f}" if match else f"Threshold {cfg.semantic_threshold}"})
                    if match:
                        cached = match["response_json"]
                        log["cache_status"] = "semantic"
                        await state.put(exact, cached, max(1, int(match["expires_at"]-time.time())))
            else:
                trace.append({"step": "Cache", "status": "skipped", "detail": reason})
            if cached:
                response = copy.deepcopy(cached["response"])
                provider = cached["provider"]
                log["saved_usd"] = cached["cost"]
            else:
                # UTF-8 bytes + message overhead conservatively bound common tokenizer input.
                reserve = sum(len(m.content.encode())+16 for m in body.messages)+body.max_tokens
                try:
                    ticket = await state.reserve(key.id, reserve, key.daily_token_budget)
                except StateUnavailable:
                    raise HTTPException(503, "Budget store unavailable; paid calls are paused") from None
                if not ticket:
                    now = datetime.now(timezone.utc)
                    reset = 86400-(now.hour*3600+now.minute*60+now.second)
                    raise HTTPException(429, "Daily token budget exceeded", headers={"Retry-After": str(reset)})
                trace.append({"step": "Token budget", "status": "pass", "detail": f"Reserved {reserve} tokens"})
                provider_started = True
                response, provider = await providers.complete(provider_keys, payload, trace, outage)
                usage = response.get("usage") or {}
                # Missing usage stays conservatively charged at reservation size.
                actual = max(0, int(usage.get("total_tokens", reserve)))
                await state.settle(ticket, actual)
                ticket = None
                log["cost_usd"] = providers.cost(provider, usage)
                if can_cache and response["choices"][0].get("finish_reason") == "stop":
                    stored = {"response": response, "provider": provider, "cost": log["cost_usd"]}
                    await state.put(exact, stored, cfg.cache_ttl)
                    if vector is not None:
                        try:
                            await cache.put(key.tenant_id, partition, question, vector, stored)
                        except Exception:
                            logger.warning("semantic_cache_write_failed")
            usage = response.get("usage") or {}
            log.update(provider=provider, prompt_tokens=usage.get("prompt_tokens", 0), completion_tokens=usage.get("completion_tokens", 0), status_code=200)
            response["id"] = "chatcmpl-" + uuid.uuid4().hex
            response["created"] = int(time.time())
            if request.headers.get("x-debug") == "true":
                response["gateway"] = {"trace": trace, "cache": log["cache_status"], "provider": provider, "latency_ms": round((time.perf_counter()-start)*1000, 2), "saved_usd": log["saved_usd"], "demo": cfg.demo_mode}
            return JSONResponse(response, headers={"X-Cache": log["cache_status"], "X-Request-ID": response["id"], "X-RateLimit-Remaining": str(left)})
        except ProviderError as exc:
            log["status_code"] = exc.status
            raise HTTPException(exc.status, exc.message, headers={"Retry-After": "5"} if exc.status == 429 else None) from None
        except HTTPException as exc:
            log["status_code"] = exc.status_code
            raise
        finally:
            if ticket and not provider_started:
                await state.settle(ticket, 0)
            # Ambiguous upstream failures/cancellation retain reservation: provider may have billed.
            log["latency_ms"] = (time.perf_counter()-start)*1000
            db.log(log)

    @app.get("/stats")
    async def stats(days: int = 7, key_id: str = "", tenant=Depends(admin)):
        days = max(1, min(days, 90))
        cutoff = time.time()-days*86400
        async with db.session() as s:
            query = select(RequestLog).where(RequestLog.tenant_id == tenant, RequestLog.created_at >= cutoff)
            if key_id:
                query = query.where(RequestLog.api_key_id == key_id)
            rows = (await s.scalars(query.order_by(RequestLog.created_at.desc()).limit(10000))).all()
        successes = [r for r in rows if r.status_code == 200]
        hits = [r for r in successes if r.cache_status in ("exact", "semantic")]
        latency = [r.latency_ms for r in successes]
        daily = {}
        by_key = {}
        for r in rows:
            day = datetime.fromtimestamp(r.created_at, timezone.utc).strftime("%Y-%m-%d")
            for group, group_key in ((daily, day), (by_key, r.api_key_id)):
                entry = group.setdefault(group_key, {"requests": 0, "hits": 0, "cost_usd": 0, "saved_usd": 0})
                entry["requests"] += 1
                entry["hits"] += int(r.cache_status in ("exact", "semantic") and r.status_code == 200)
                entry["cost_usd"] += r.cost_usd
                entry["saved_usd"] += r.saved_usd
        return {"requests": len(rows), "successful_requests": len(successes), "cache_hits": len(hits), "hit_rate": len(hits)/len(successes) if successes else 0, "tokens_saved": sum(r.prompt_tokens+r.completion_tokens for r in hits), "cost_usd": sum(r.cost_usd for r in rows), "saved_usd": sum(r.saved_usd for r in rows), "p50_ms": float(np.percentile(latency, 50)) if latency else 0, "p95_ms": float(np.percentile(latency, 95)) if latency else 0, "daily": [{"date": d, **v} for d, v in sorted(daily.items())], "by_key": [{"id": k, **v} for k, v in by_key.items()], "recent": [{k: getattr(r, k) for k in ("id", "model", "provider", "cache_status", "latency_ms", "status_code", "created_at")} for r in rows[:20]], "sample_limit": 10000, "possibly_truncated": len(rows) == 10000, "demo": cfg.demo_mode, "prices_configured": any(getattr(cfg, p+"_input_price") or getattr(cfg, p+"_output_price") for p in ("groq", "gemini", "openai"))}

    return app
