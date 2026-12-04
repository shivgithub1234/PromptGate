# Verification record

Verified locally on December 4, 2026.

## Live Groq follow-up

The gateway has subsequently been switched to local live mode with a separate SQLite database and persistent encryption key. The user's Groq credential passed validation and is stored encrypted. No provider secret is included in this repository's source files.

The original configured Llama model was unavailable to the key. Groq's authenticated models endpoint listed `openai/gpt-oss-20b`, which was selected instead. A real completion through the Next.js proxy succeeded, reporting 81 prompt tokens and 95 completion tokens (176 total). Simulation was disabled.

Browser verification subsequently succeeded as well: signed into the live account, confirmed the masked Groq connection, configured the gateway key, sent a real question, and repeated it. The concise real response took about 1,247 ms; the repeated response was an exact cache hit in 19 ms. The live playground remains open. GPT-OSS reasoning effort is explicitly set to low, and the unavailable-model error now identifies the configuration issue without exposing upstream error bodies.

The updated full local suite passed **22 tests with 2 external-service skips**. A source-file scan also confirmed that the provider secret does not occur in nonignored project files. Historical demo verification below is retained for comparison.

Real MiniLM was then installed and downloaded. `scripts/check_live_cache.py` verified 384-dimensional embeddings, cosine similarity **0.99588** for the test question with/without a trailing question mark, a semantic hit in **289.78 ms**, and an exact repeat in **8.35 ms**. The semantic hit was also observed in the browser inspector (441 ms). These are individual local checks, not workload benchmarks. A cold model import initially exceeded the Next.js proxy timeout; startup warm-up is now enabled for future local live launches, and imports run in a worker thread. `pip check` reported no broken requirements.

## Automated checks

- Backend: **19 passed, 2 skipped** (`pytest -q`).
- Frontend: `npm run build` passed with Next.js 16.5.0, including TypeScript checking and static generation.
- Separate `npm run typecheck` passed.
- Frontend dependency installation: npm reported **0 vulnerabilities** at installation time.
- Live API health, Next.js page, and Next.js `/api/health` proxy returned HTTP 200.
- `scripts/smoke_demo.py` passed through the running Next.js proxy, including account/session creation, gateway-key creation, three cache paths, provider-outage fallback, database logging, tenant stats, and key revocation.

## Observed demo trace

These are single local smoke-test measurements, with simulated providers and synthetic embeddings. They are not production performance or accuracy benchmarks.

| Path | Provider | Gateway latency |
| --- | --- | --- |
| Miss | Simulated Groq | 409.42 ms |
| Semantic hit | Cached simulated Groq | 76.56 ms |
| Exact hit | Cached simulated Groq | 60.04 ms |

Simulated primary outage returned a response from simulated Gemini. Four requests appeared in stats, including two cache hits. The temporary gateway key was revoked afterwards.

The 500-request atomicity test runs the actual Lua script against fakeredis with Redis time frozen: two gateway-state instances jointly admit exactly 100 requests. A separate test verifies refill after time advances. A reservation-concurrency test admits exactly ten 100-token reservations against a 1,000-token budget and verifies idempotent correction.

## Not verified in the initial demo build

- Docker is not installed here. The real PostgreSQL/pgvector and Redis service tests were skipped. CI is configured to run them, but CI has not been executed during this build.
- No real provider credentials were supplied, so paid upstream calls were tested with HTTP mocks, not live accounts.
- Production MiniLM embeddings have not been downloaded or measured here. Semantic accuracy remains to be calibrated on a labelled workload.
- Browser automation failed because the computer-use service timed out. No visual or browser-interaction verification is claimed. The live HTTP flow and production build passed.
- Public deployment, representative load measurements, direct-provider baselines, and a demo video remain operational follow-up work. Streaming and Prometheus metrics remain stretch features.

See README.md for setup, architecture, supported API scope, budget semantics, and known operational limits.
