# Refund Agent

An AI agent that resolves e-commerce refund requests end to end: it reads a customer's message,
fetches the order from Shopify, checks it against a refund policy written in Python, and then
auto-refunds through Stripe (test mode), pauses for human review, or rejects. Every step is
logged to PostgreSQL.

> Work in progress — built in phases. Done: **Phase 0** (scaffold: FastAPI `/health`, Postgres schema, Docker Compose) and
> **Phase 1** (pure refund policy engine, 100% branch-covered).

## Requirements

- Docker Desktop (Compose v2)
- [uv](https://docs.astral.sh/uv/) and Python 3.12 for local development and tests

## Run

```bash
cp .env.example .env   # fill in test-mode keys; STRIPE_SECRET_KEY must start with sk_test_ or rk_test_
docker compose up -d --build
curl localhost:8000/health   # {"status":"ok","db":"ok","config":"ok"}
```

## Develop

```bash
uv sync
uv run pytest -q
uv run ruff check . && uv run ruff format --check .
uv run mypy agent api settings.py tests
```

Tests run offline; they need neither Docker nor API keys.

See [DECISIONS.md](DECISIONS.md) for design choices.
