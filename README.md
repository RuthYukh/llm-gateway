# LLM Gateway

A self-hosted gateway that sits between your apps and LLM providers and makes every call
production-ready: per-app API keys, streaming pass-through, and per-request cost and latency
tracking. Retries across providers, semantic caching, rate limits and evals are on the roadmap.

Apps keep using the official SDK. They only change the base URL:

```python
import anthropic

client = anthropic.Anthropic(base_url="http://localhost:8000", api_key="gw-...")
client.messages.create(
    model="claude-opus-5-5",
    max_tokens=1024,
    messages=[{"role": "user", "content": "Hello"}],
)
```

## Architecture

```mermaid
flowchart LR
    A[Client app<br/>official SDK] -- gw- key --> G[Gateway<br/>FastAPI]
    G -- provider key --> P[Anthropic API]
    G -- request log --> D[(Postgres)]
```

1. **Auth.** The client sends a gateway key (`x-api-key` or `Authorization: Bearer`). Only its
   SHA-256 hash is stored. The provider key never leaves the gateway.
2. **Proxy.** The request is forwarded with the official async SDK. Streaming responses are
   relayed event by event as Server-Sent Events, with no buffering.
3. **Record.** Token usage is read from the response (or from `message_start` and
   `message_delta` events when streaming), priced, and written to `request_logs` with total
   latency and time to first token. Requests the client abandons mid-stream are still
   recorded, because the provider still bills for them.

Provider errors are passed through unchanged (status code, body, `retry-after`), so client
SDKs behave exactly as they would against the provider directly.

## Quickstart

```bash
cp .env.example .env             # add your ANTHROPIC_API_KEY
docker compose up -d --build
docker compose exec gateway python -m gateway.cli create-key --name my-app
```

Then call it:

```bash
curl -N http://localhost:8000/v1/messages \
  -H "x-api-key: gw-..." -H "content-type: application/json" \
  -d '{"model": "claude-opus-5-5", "max_tokens": 256, "stream": true,
       "messages": [{"role": "user", "content": "Write a haiku about proxies"}]}'

curl http://localhost:8000/v1/usage -H "x-api-key: gw-..."
```

`/v1/usage` returns the calling key's request count, spend by model, and p50/p95 latency.

## Development

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest            # uses SQLite and a fake upstream: no API key or Docker needed
ruff check .
```

Run against a local Postgres without Docker for the app itself:

```bash
docker compose up -d postgres
uvicorn gateway.main:app --reload
```

## Roadmap

- [x] **M1: Pass-through.** Gateway keys, streaming relay, request logging, cost tracking
- [ ] **M2: Reliability.** Fallback across models and providers, retries with backoff,
      per-key rate limits and spend caps (token bucket in Redis)
- [ ] **M3: Semantic cache.** Embed prompts, serve near-duplicates from pgvector,
      benchmark hit rate against similarity threshold
- [ ] **M4: Evals.** Store test prompts, score model or prompt changes with an LLM judge
- [ ] **M5: Ship it.** Dashboard, load test results, live demo

## Notes

- Prices in `src/gateway/pricing.py` are per 1M tokens as of 2026-11. Check them against the
  provider's pricing page before trusting the cost numbers. Fast mode and 1-hour cache writes
  are currently priced at standard rates.
- Requests with an `anthropic-beta` header go through the SDK's beta endpoint, so
  parameters that exist only in beta work through the gateway.
- Tables are created on startup. Alembic migrations will replace this once the schema changes.
