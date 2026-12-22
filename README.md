# ServicePulse

ServicePulse is an uptime, latency, and TLS certificate monitor. Users can create HTTP(S) endpoints, review incidents and latency, and receive email or signed webhook notifications. The API uses FastAPI, PostgreSQL, and Redis; a static HTML dashboard is served from the same origin.

## Architecture

```text
Browser ── FastAPI API ── PostgreSQL
   │           │
   │           └── Redis sorted set ── probe workers ── monitored services
   │                    │
   └── GitHub OAuth     └── alert queue ── alert worker ── email / signed webhook
                         retention service ── PostgreSQL checks
```

PostgreSQL is the source of truth for users, endpoints, checks, incidents, and failure counts. Redis holds the due-time sorted set, short-lived OAuth state, alert queue, and minute check counters. On API startup, active endpoint schedules missing from Redis are restored from PostgreSQL.

## Run locally

1. Copy `.env.example` to `.env` and set `JWT_SECRET` to a long random value. Set PostgreSQL credentials if desired.
2. Optional GitHub sign-in: create a GitHub OAuth App. Set its homepage URL to `http://localhost:8000` and callback URL to `http://localhost:8000/api/v1/auth/github/callback`. Put its client ID and secret in `GITHUB_CLIENT_ID` and `GITHUB_CLIENT_SECRET`.
3. Start the stack with `docker compose up --build`. Mailpit receives local email on port 1025; open [http://localhost:8025](http://localhost:8025) to view messages.
4. Open [http://localhost:8000](http://localhost:8000). The API applies Alembic migrations before starting. GitHub sign-in is disabled with a clear 503 response until configured; email/password remains available.

To run two probe workers, use `docker compose up --build --scale worker=2`. The API, probe worker, alert worker, PostgreSQL, Redis, Mailpit, and one retention service start with the regular Compose command. The retention service deletes check records older than 30 days in batches of 5,000; incidents are kept indefinitely.

## Tests

Install the development dependencies and run the unit suite from the project root:

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest -q
```

The unit suite covers authentication helpers, GitHub OAuth decisions, URL validation, redirect handling, incident transitions, and alert retries. Scheduler tests use Redis Lua scripts and are skipped unless `TEST_REDIS_URL` points to a dedicated test Redis database. With the Compose Redis service running, use database 15 so the scheduler tests do not touch the application's database 0:

```powershell
$env:TEST_REDIS_URL = "redis://localhost:6379/15"
python -m pytest -q tests/test_scheduler.py
Remove-Item Env:TEST_REDIS_URL
```

The two-worker run was checked with 50 one-minute monitors; the duplicate-slot query returned no rows. The k6 results below were measured separately.

## API overview

- `POST /api/v1/auth/register` and `POST /api/v1/auth/login`
- `GET /api/v1/auth/github/login` and `/api/v1/auth/github/callback`
- Authenticated `GET`/`POST /api/v1/endpoints`, `DELETE /api/v1/endpoints/{id}`, and `GET /api/v1/endpoints/{id}/stats`
- `GET /health` checks PostgreSQL and Redis; `GET /metrics` reports checks in the last five minutes and alert queue lengths.
- Authenticated channel management, endpoint pause/edit, dashboard summary and latency, incident timeline, and notification history are available under `/api/v1`.

## Design choices and delivery behavior

- Lua claims due sorted-set members and advances their scores in one atomic Redis operation. The score is a 60-second lease; after a worker crash it expires and another worker can retry.
- Probe checks are **at least once**: a crash between the probe and database commit may cause another probe.
- PostgreSQL stores the consecutive failure count. The third consecutive failure opens an incident. A partial unique index allows at most one open incident per endpoint.
- Alert delivery is **at least once**. The alert worker retries after 1, 2, and 4 seconds, then stores the payload in `alerts:dead`. A crash after dequeue but before delivery can cause redelivery. Payloads include the incident ID and event for receiver-side deduplication.
- User-owned resources are filtered by the authenticated user; unknown or other-user IDs return 404.
- Email channels can only target the account email. Webhook channels receive a secret once at creation; each POST includes `X-ServicePulse-Signature: sha256=<hex HMAC-SHA256>` over the compact UTF-8 JSON request body. Verify it with `hmac.compare_digest('sha256=' + hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest(), header)`.
- Imported legacy webhook channels get a generated secret. Create a replacement webhook channel to receive a secret for existing integrations, then relink endpoints to it.
- TLS checks run daily after success and hourly after errors. Alerts are emitted as certificates reach 30, 14, and 7 days remaining, and once when expired. Repeated identical TLS errors are deduplicated.
- Login failures count against both the normalized email hash and client IP for 15 minutes by default. Proxy headers are ignored unless `TRUST_PROXY_HEADERS=true` is set behind a trusted proxy.
- The dashboard stores its JWT in `localStorage`; this is a documented demo tradeoff. A production deployment should use secure, HTTP-only cookies and a CSRF strategy.

Dashboard screenshot: a live screenshot is not included because Docker could not start in the current development environment. Capture `dashboard.html` after starting the stack and signing in.

## Security and limitations

- Endpoint and webhook URLs are resolved and checked at creation and again before each request. Redirects are not followed. Private, loopback, link-local, reserved, and other non-global IP addresses are rejected.
- There is a small DNS time-of-check/time-of-use window between address validation and the HTTP connection. Connecting directly to the validated IP while preserving TLS hostname verification is a future hardening step.
- Browser JWTs use `localStorage` for this small demo. A production deployment should use secure, HTTP-only cookies and a CSRF strategy.
- GitHub OAuth uses random one-time `state` values in Redis with a five-minute TTL, requires a verified primary email, and does not automatically link an existing email/password account.
- Use a strong JWT secret and non-default database credentials outside local development. Configure TLS and restrict service ports in a deployment environment.

## Load measurements

The k6 scripts were run locally with 50 virtual users for two minutes against the list and stats endpoints. Both runs had zero failed requests and met the configured p95 threshold of 500 ms:

| Endpoint | Requests | Request rate | p95 latency | Failed requests |
| --- | ---: | ---: | ---: | ---: |
| `GET /api/v1/endpoints` | 48,247 | 401.75/s | 258.63 ms | 0% |
| `GET /api/v1/endpoints/{id}/stats` | 41,674 | 346.96/s | 336.70 ms | 0% |

These are local results; machine specifications and the exact Docker resource limits were not recorded, so use them as a baseline rather than a cross-machine comparison. The `k6/` scripts can repeat the runs after obtaining a JWT and endpoint UUID:

```sh
k6 run -e BASE_URL=http://localhost:8000 -e TOKEN=<jwt> k6/endpoints_list.js
k6 run -e BASE_URL=http://localhost:8000 -e TOKEN=<jwt> -e ENDPOINT_ID=<uuid> k6/endpoint_stats.js
```

Each script uses 50 virtual users for two minutes and reports request rate, p95 latency, and failure rate. Record the host and data volume when comparing later runs.

## Next steps for production scale

Partition the checks table by month, pin probe connections to validated IP addresses, move browser auth to secure cookies, add Redis replication and periodic schedule reconciliation, and use a controlled migration rollout. A dedicated concurrency run with two workers and 50 endpoints should verify the check rate before deployment.
