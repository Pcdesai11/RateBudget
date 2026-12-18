# RateBudget

RateBudget is an LLM gateway. Every chat completion runs through one proxy that authenticates a team, enforces a Redis token-bucket rate limit, checks a monthly USD budget, then routes the call to OpenAI, Anthropic, or Ollama with automatic failover.

This is infrastructure for AI systems: the same request path, isolation, and observability you would put in front of any shared backend, applied to model providers.

## What it does

- OpenAI-compatible `POST /v1/chat/completions` and `GET /v1/models`
- Per-team API keys, model allow-lists, request/token rate limits
- Monthly budgets with reservation before the upstream call and settlement after usage is known
- Provider failover across OpenAI → Anthropic → Ollama (route order is per model)
- Streaming and non-streaming responses
- Prometheus metrics, OpenTelemetry traces, Grafana dashboard
- Operator console at `/`

## Architecture

```
Client
  │  Authorization: Bearer <team key>
  ▼
RateBudget gateway (FastAPI)
  ├─ auth → team
  ├─ Redis token bucket (requests + tokens)
  ├─ budget reservation (monthly USD)
  ├─ route + failover
  │    ├─ OpenAI
  │    ├─ Anthropic
  │    └─ Ollama
  └─ settle cost, emit metrics/traces
```

Redis holds two token buckets per team:

- request bucket: `burst` capacity, refill `requests_per_second`
- token bucket: `tokens_per_minute` capacity, refill continuously

A Lua script updates each bucket atomically so concurrent gateway replicas share one limit.

## Quick start (local, no Docker)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
copy .env.example .env
$env:REDIS_URL = "memory://"
uvicorn app.main:app --reload --port 8080
```

Open [http://localhost:8080](http://localhost:8080). Demo keys:

| Team | Key | Notes |
| --- | --- | --- |
| platform | `rb_live_platform_demo` | higher limits |
| research | `rb_live_research_demo` | mid limits |
| sandbox | `rb_live_sandbox_demo` | 1 rps, $1 budget |

```powershell
curl http://localhost:8080/v1/chat/completions `
  -H "Authorization: Bearer rb_live_platform_demo" `
  -H "Content-Type: application/json" `
  -d "{\"model\":\"gpt-4o-mini\",\"messages\":[{\"role\":\"user\",\"content\":\"hello\"}]}"
```

By default the gateway uses mock providers so you can exercise auth, limits, budgets, and failover without vendor keys. Set `RATEBUDGET_MOCK_PROVIDERS=false` and supply `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `OLLAMA_BASE_URL` to call real backends.

## Full stack (Redis, Prometheus, Grafana, Jaeger)

```powershell
docker compose up --build
```

| Service | URL |
| --- | --- |
| Gateway | http://localhost:8080 |
| Prometheus | http://localhost:9090 |
| Grafana | http://localhost:3000 (admin / admin) |
| Jaeger | http://localhost:16686 |

The Grafana dashboard **RateBudget Gateway** is provisioned automatically.

## Request headers

Successful responses include:

- `X-Request-Id`
- `X-RateBudget-Team`
- `X-RateBudget-Provider`
- `X-RateBudget-Failover-Count`
- `X-RateBudget-Cost-USD`
- `X-RateBudget-Remaining-USD`
- `X-RateLimit-Remaining-Requests`
- `X-RateLimit-Remaining-Tokens`

Rejected requests:

- `401` unknown or missing key
- `402` monthly budget exhausted
- `403` model not enabled for the team
- `429` token bucket empty (`Retry-After` is set)
- `502` every routed provider failed

## Configuration

Teams, prices, and model routes live in [`config/gateway.yaml`](config/gateway.yaml). Environment variables are listed in [`.env.example`](.env.example).

To demonstrate failover from the console, use **Fail OpenAI, then send**. The gateway records the 503, then serves the same model route from Anthropic.

## Deploy on Vercel

The FastAPI gateway can run on Vercel as a serverless function. Redis, Prometheus, Grafana, Jaeger, and a local Ollama daemon stay on the Docker Compose stack. On Vercel the demo uses the in-memory token bucket and mock providers unless you set `REDIS_URL` and provider keys.

```powershell
npx vercel deploy --prod
```

## Tests


```powershell
pytest
```

## Observability

Prometheus metrics include request rate, latency, tokens, USD spend, rate-limit rejects, budget rejects, failovers, and provider errors.

Traces are exported over OTLP when `OTEL_TRACES_EXPORTER=otlp`. Each request creates spans for budgeted completion and the upstream provider hop.
