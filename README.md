# PromptGate

An OpenAI-compatible gateway with account-isolated exact and semantic caching, encrypted bring-your-own provider keys, per-key rate limits and token budgets, retries, circuit breakers, and a Next.js control panel.

The repository includes a **local demo** that runs without Docker or provider credentials and a **production configuration** using PostgreSQL 16/pgvector, Redis, and local MiniLM embeddings. Demo providers and embeddings are intentionally synthetic; demo timings and hit rates are not real-model benchmarks.

## Run the local demo

Requirements: Python 3.12+ and Node.js 22+. From this directory:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.lock
.\.venv\Scripts\python.exe -m pip install --no-deps -e .
.\scripts\demo.ps1
```

In a second terminal:

```powershell
cd dashboard
npm ci
npm run dev
```

Open **http://localhost:3000**, then **Open demo workspace**. Each demo session gets an isolated account and a 20 RPM playground key. Sessions and gateway keys are held in browser memory; refreshing requires signing in again. Demo account data is stored in local SQLite; limits and exact cache live in process memory.

On macOS/Linux, activate the virtual environment and start the API with:

```sh
DEMO_MODE=true DATABASE_URL=sqlite+aiosqlite:///./promptgate.db REDIS_URL='' \
  uvicorn gateway.app:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
```

Demo walkthrough:

1. Send **What is semantic caching?** in the playground. The inspector shows a miss and a simulated provider call.
2. Click **Ask in other words**. The synthetic demo embedder treats the three supplied sample phrasings as equivalent, producing a semantic hit. Repeat the same phrasing for an exact hit.
3. Click **Fire 30 requests**. A fresh temporary 20 RPM key demonstrates admission/rejection; it is revoked afterwards. Counts are measured, not hard-coded. Refill can admit additional requests if execution spans long enough.
4. Click **Simulate primary outage**. The cache is bypassed, simulated Groq fails twice, and simulated Gemini responds. Repeat failures open the circuit.
5. Open Overview to see your real request logs, cache hits, token savings, and latency. Dollar estimates stay zero until model prices are configured.

The burst and outage controls are disabled outside demo mode. Real provider keys cannot be entered or saved in demo mode.

## Run the full stack

### Local live calls without Docker

`LOCAL_MODE=true` with `DEMO_MODE=false` enables real provider calls using SQLite and in-process limits. A persistent `MASTER_KEY` is still required, requests are restricted to loopback clients, and synthetic embeddings/providers remain disabled. Use this only for single-process local development; production retains its PostgreSQL and Redis requirements.

Start it with `scripts/live.ps1`. Install real embeddings with `python -m pip install -e '.[embeddings]'`. Set `GROQ_MODEL` to a model available to your key; availability is verified against Groq's models endpoint during setup.

Set `WARM_EMBEDDINGS=true` to load MiniLM before the gateway starts accepting requests. This prevents a cold model load from exceeding the dashboard proxy's request timeout. Model import and loading run off the async event loop.

For Groq's GPT-OSS 20B/120B models, `GROQ_REASONING_EFFORT` defaults to `low` so short completion budgets are less likely to be consumed entirely by hidden reasoning. This option is included in cache partitioning. Groq documents the supported values in its [reasoning guide](https://console.groq.com/docs/reasoning). Very small completion limits can still yield no answer text.

Run `python scripts/connect_groq.py` to enter a key through a masked prompt. The script saves it through the encrypted provider-key endpoint and makes a short real completion request. Local sign-in credentials are written to ignored `.local/account.json`, and a gateway key to ignored `.local/gateway-key`. The Groq key itself is never saved as plaintext. Sign into the dashboard with that account, then paste the gateway key into the playground's Request configuration. Real requests count against your Groq quota.

### PostgreSQL and Redis deployment

Install Docker with Compose, copy `.env.example` to `.env`, and generate a persistent encryption key:

```sh
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Put the generated value in `MASTER_KEY`. Leave `DEMO_MODE=false`. Then:

```sh
docker compose up --build
```

Open http://localhost:3000, create an account, add provider keys under Provider settings, and create a gateway key. Provider keys are validated using the provider's models endpoint before encrypted storage. Choose lower priority numbers for preferred providers. `model="auto"` enables fallback; explicit configured model IDs never silently switch models.

Supported providers: Groq, Gemini's OpenAI-compatible endpoint, and OpenAI. Model IDs are configurable through `GROQ_MODEL`, `GEMINI_MODEL`, and `OPENAI_MODEL`; check availability for your account. Configure per-million-token input/output prices for the specific models you choose. Prices are estimates, not billing reconciliation.

The first semantic lookup downloads `sentence-transformers/all-MiniLM-L6-v2`. Model files persist in a Docker volume. Warm it before traffic to avoid first-request startup latency. The gateway creates its initial tables and pgvector extension at startup; deploy schema changes through reviewed migrations before evolving a live database.

Compose binds only to localhost and leaves databases on its internal network. For a public deployment: supply HTTPS and persistent managed services, choose strong database credentials, keep the master key in a secret manager, and configure appropriate registration controls. This repository does not provision a hosting account or publish a deployment. The demo must not be used for real credentials or public production traffic.

## Use the OpenAI SDK

```python
import os
from openai import OpenAI

client = OpenAI(
    base_url="http://localhost:8000/v1",
    api_key=os.environ["PROMPTGATE_API_KEY"],
)
response = client.chat.completions.create(
    model="auto",
    messages=[{"role": "user", "content": "What is semantic caching?"}],
    temperature=0,
    max_tokens=512,
)
print(response.choices[0].message.content)
```

This version supports text-only `system`, `user`, and `assistant` messages, `model`, `temperature`, and `max_tokens`. Unsupported parameters are rejected rather than silently ignored. Streaming, tools, images, structured outputs, and provider-specific sampling options are not implemented. The default temperature is 0 to make caching explicit and deterministic.

Useful headers:

| Header | Behavior |
| --- | --- |
| `Authorization: Bearer pg_live_…` | Gateway-key authentication |
| `Cache-Control: no-cache` or `no-store` | Bypass cache reads and writes |
| `X-Cache-Scope: hr-policy-v3` | Opt into semantic reuse across contexts in your account; update the version when documents change |
| `X-Debug: true` | Add the request inspector's `gateway` object to the JSON response |
| `X-Cache` (response) | `miss`, `exact`, `semantic`, or `bypass` |
| `Retry-After` (429 response) | Seconds until a rate-limit retry or UTC budget reset |

## Request path

```mermaid
flowchart LR
    App[App / OpenAI SDK] --> Auth[Hashed gateway key]
    Auth --> Rate[Atomic token bucket]
    Rate --> Exact[Redis exact cache]
    Exact -- miss --> Semantic[MiniLM + pgvector]
    Semantic -- miss --> Budget[Reserve daily tokens]
    Budget --> Router[Retry / circuit breaker / fallback]
    Router --> Provider[Encrypted BYOK providers]
    Provider --> Settle[Settle budget and populate caches]
    Exact -- hit --> Response[Response]
    Semantic -- hit --> Response
    Settle --> Response
    Response --> Logs[Bounded log queue → PostgreSQL]
    Logs --> Dashboard[Dashboard and stats]
```

### Cache correctness and privacy

Both cache layers partition by tenant, context, request options, and ordered provider configuration. Without a scope header, the entire conversation preceding the final user question is hashed. Provider-key rotation gets a new ID, invalidating old routing partitions. Revoked gateway keys fail authentication before touching the cache.

Exact lookup hashes the full message array, even when a scope is present. Semantic lookup embeds the final question and searches only its partition. Explicit scope headers replace the context hash for semantic reuse: the caller assumes responsibility for keeping a scope semantically consistent and versioning it. The gateway never retrieves or indexes documents.

Requests with nonzero temperature, common time-sensitive terms, client cache-bypass directives, or a final non-user message bypass caching. Only completed (`finish_reason="stop"`) responses are cached. These rules are conservative heuristics, not a general detector of freshness or semantic equivalence. Evaluate the 0.95 threshold on your domain before relying on it.

Cache entries expire after 24 hours by default. Exact hits populated from semantic hits preserve the original expiry instead of extending it. PostgreSQL cleanup runs hourly. HNSW supports vector lookup; filtering selective partitions may lower recall, which results in misses rather than cross-tenant answers. Simultaneous misses are not coalesced and can cause duplicate provider calls.

### Rate limits and budgets

The Redis token bucket refills continuously at `RPM / 60`, with capacity `RPM`. Lua performs refill and decrement atomically using Redis server time. The initial burst at one frozen instant admits exactly the capacity; a real multi-second test can admit extra requests from legitimate refill.

Budget reservations use separate atomic scripts and Redis hash tags so reservation and budget keys share a cluster slot. The budget day is UTC. Before a paid call, reserve UTF-8 prompt bytes plus message overhead and `max_tokens`; settle using reported total tokens after success. Settlement is idempotent. Cache hits consume request capacity but no provider-token budget.

Unknown usage and ambiguous upstream failures retain the reservation conservatively. Actual provider accounting can exceed the estimate, especially with hidden reasoning tokens or a retried request that was billed upstream. This is an admission budget, not a guaranteed billing cap. For strict money limits use provider-side spending caps and model-specific accounting.

Redis failure uses a per-process local rate limiter for availability. **New paid calls fail closed** because a local daily counter cannot protect a distributed budget. Cached semantic answers can still be served. If settlement fails, the reservation remains charged. This is a deliberate cost-protection deviation from a wholly fail-open design.

### Reliability

Transient timeouts, network errors, 429s and 5xx responses get one retry with backoff and jitter. An overall deadline bounds all provider attempts. Nonretryable 4xx errors are returned without switching providers. Upstream response bodies are never relayed as errors.

Circuits are isolated by tenant and provider-key ID. Three exhausted provider attempts open a circuit for 30 seconds. A Redis lease admits one half-open probe; success closes it and failure reopens it. Local circuit state is the degraded fallback when Redis is unavailable.

### Credentials and logging

Passwords use salted scrypt hashes. Gateway/session tokens are random, stored only as SHA-256 hashes, and sessions expire after 24 hours. Admin sessions and gateway keys have distinct permissions. BYOK credentials use Fernet authenticated encryption; only ciphertext, last four characters, and metadata are stored. Removing a key physically deletes its row. Keep `MASTER_KEY` stable across restarts; losing it makes saved keys unreadable. Automated master-key rotation is not included.

The gateway disables access logs in provided launch commands, sanitizes validation errors, and logs operational error types rather than exception bodies. Request logs contain metadata, not prompt text or keys. Prompts and answers do exist in the semantic cache; protect database access and backups accordingly.

Request logs are written by a bounded in-process batching queue. Up to three write attempts are made; failures or a full queue can drop logs. This is best-effort observability, not a durable billing ledger. Shutdown allows five seconds to drain. The stats endpoint returns at most 10,000 recent records and flags possible truncation. Replace it with database aggregates/materialized views for larger workloads.

## API routes

Interactive docs: http://localhost:8000/docs.

| Route | Authentication | Purpose |
| --- | --- | --- |
| `GET /health` | None | Liveness and demo configuration |
| `POST /auth/signup`, `/auth/login` | Email/password | Account registration and sessions |
| `POST /auth/logout` | Admin session | Invalidate session |
| `POST /auth/demo` | Demo only | New isolated demo workspace |
| `GET/POST /keys`, `PATCH/DELETE /keys/{id}` | Admin session | List, create, update limits, revoke |
| `GET/POST /providers`, `DELETE /providers/{id}` | Admin session | Masked BYOK management |
| `GET /stats?days=7&key_id=…` | Admin session | Tenant usage, daily/key aggregates, recent traces |
| `GET /v1/models` | Gateway key | Available configured model IDs |
| `POST /v1/chat/completions` | Gateway key | Text completion proxy |

Registration has no email verification or password recovery yet. Authentication is limited by source IP; configure trusted proxy handling carefully if placing it behind an ingress. Signup can be disabled with `ALLOW_SIGNUP=false` after provisioning accounts.

## Tests and measurements

```sh
pytest -q
cd dashboard
npm run typecheck
npm run build
```

Tests cover SDK requests, exact and semantic paths, account/context/scope isolation, options in cache identity, bypass rules, key revocation, permissions, encrypted BYOK lifecycle, secret redaction, token budget rejection, fallback, circuit leases, and 500 concurrent Lua admissions. Local tests use SQLite and fakeredis with Lua; they are not evidence of a deployed multi-process benchmark.

CI adds actual PostgreSQL/pgvector and Redis service tests. To run those locally, provide `TEST_DATABASE_URL` and `TEST_REDIS_URL` pointing to isolated test services. The tests create uniquely named records; do not use a production database.

Measurement tools are included but no real-model performance or savings numbers are claimed:

- `scripts/replay.py`: sequentially replay your JSONL questions and report status counts, cache split, and per-path p50/p95. Set `PROMPTGATE_API_KEY`. Cache misses can incur provider charges.
- `scripts/threshold_sweep.py`: evaluate actual MiniLM similarities on your labelled JSONL pairs, sweeping 0.85–0.99. Requires `pip install -e '.[embeddings]'`.
- `scripts/load.js`: k6 workload with completion/rate-limit checks.

Example dataset formats:

```json
{"question": "What is semantic caching?"}
```

```json
{"a": "What is semantic caching?", "b": "How does caching by meaning work?", "same": true}
```

Use independently labelled positive and negative pairs; demo synonym mappings are not an accuracy experiment. Direct-provider baselines, a representative 1,000-question workload, deployment, and the demo video require your real provider account and workload and remain operational follow-up work. SSE streaming and Prometheus metrics are stretch features and remain unimplemented.

## Project layout

```text
gateway/       FastAPI routes, persistence, cache, Lua state, provider adapters
dashboard/     Next.js + React + Tailwind + Recharts control panel
tests/         Functional, concurrency, SDK, and opt-in service integration tests
scripts/       Demo launcher, workload replay, threshold experiment, k6 test
compose.yaml   PostgreSQL/pgvector, Redis, gateway, and dashboard
```

Implementation references: [FastAPI lifespan](https://fastapi.tiangolo.com/advanced/events/), [Redis Lua scripting](https://redis.io/docs/latest/develop/programmability/eval-intro/), [Groq API](https://console.groq.com/docs/overview), [Gemini OpenAI compatibility](https://ai.google.dev/gemini-api/docs/openai), [Next.js installation](https://nextjs.org/docs/app/getting-started/installation).
