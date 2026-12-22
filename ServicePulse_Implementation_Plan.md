# ServicePulse: Implementation Plan (v2 Baseline)

**ServicePulse** is an API uptime and performance monitoring service. You register a URL, and the system checks it on a fixed interval, records status and latency, opens an incident after repeated failures, and sends webhook alerts. Users sign in with email and password or with GitHub OAuth.

**Core engineering problems this project demonstrates:**

- Scheduling work across multiple worker processes without duplicate execution
- Atomic claiming of jobs using Redis Lua scripts
- Safe lock/lease handling, including recovery after worker crashes
- A consistent incident state machine backed by PostgreSQL constraints
- Decoupled alert delivery with retries
- SSRF protection at probe time
- OAuth 2.0 authorization code flow with CSRF protection (`state`)

---

## 1. Changes from v1

| Area | v1 | v2 (this plan) | Why |
| --- | --- | --- | --- |
| Job claiming | `ZRANGEBYSCORE` then separate `SET NX` lock | Single Lua script claims due jobs and sets a lease in one atomic step | Removes the race between reading due IDs and taking the lock |
| Lock release | Plain `DEL` | Lease owned by a random token; release only via token-checked Lua | Prevents a slow worker from releasing another worker's lock |
| SSRF | Validated only at endpoint creation | Validated at creation **and** at every probe (resolved IP check, no redirects) | Blocks DNS rebinding |
| Alerts | Webhook retries inside worker loop | Alerts pushed to a Redis list; separate `alert-worker` sends with retries | A slow webhook can no longer delay checks |
| Failure counter | Redis `failures:{id}` | `endpoints.consecutive_failures` in PostgreSQL | Survives Redis restarts; Redis is used only for scheduling and leases |
| Data growth | Unbounded `checks` table | Daily retention job deletes checks older than 30 days | Keeps the table and indexes small |
| Delivery guarantees | Not stated | Documented as at-least-once checks, at-most-once incident rows | Honest, explainable tradeoff |
| Observability | None | Structured JSON logs and a `/metrics` endpoint | Makes the system debuggable |
| Auth | Email and password only | Email/password **plus GitHub OAuth** | Requested feature; standard login pattern |

---

## 2. Tech Stack

- **Backend API:** Python 3.11+, FastAPI
- **Database and ORM:** PostgreSQL 16, SQLAlchemy 2.0 (async), Alembic
- **Redis 7:** scheduling (sorted set), job leases, OAuth `state` storage, alert queue (via `redis.asyncio`)
- **HTTP client:** HTTPX (`AsyncClient`, 5 s timeout, `follow_redirects=False`)
- **Authentication:** JWT (PyJWT), `passlib[bcrypt]`, GitHub OAuth 2.0 (implemented with HTTPX, no OAuth library)
- **Frontend:** Static HTML, Tailwind CSS (CDN), vanilla JavaScript (`fetch`), served by FastAPI `StaticFiles`
- **Infrastructure:** Docker Compose
- **Testing:** Pytest (unit and integration), k6 (load testing)

---

## 3. Architecture

```text
 Browser (static HTML/JS + Tailwind)
        │  HTTP + JWT           │  Redirect to GitHub (OAuth)
        ▼                       ▼
 ┌───────────────────────────────────┐        ┌──────────────┐
 │  FastAPI API  (api container)     │◄──────►│ GitHub OAuth │
 │  auth, endpoints, stats, OAuth    │        └──────────────┘
 └───────────────┬───────────────────┘
                 │ ZADD / ZREM            ▲ INSERT checks, incidents
                 ▼                        │ UPDATE endpoints
 ┌───────────────────────────┐   ┌────────┴──────────────┐
 │ Redis                     │◄──┤ Worker pool (N)       │
 │ • schedule:endpoints ZSET │   │ 1. claim due (Lua)    │
 │ • oauth:state:{nonce}     │   │ 2. SSRF check + probe │
 │ • alerts:queue LIST       │   │ 3. write check        │
 └─────────────┬─────────────┘   │ 4. update incident    │
               │ BRPOP           │ 5. release lease      │
               ▼                 └───────────────────────┘
 ┌───────────────────────────┐
 │ Alert worker (1..N)       │──► Customer webhook (retries 1s, 2s, 4s)
 └───────────────────────────┘
```

**Division of responsibility:**

- **Redis** handles time-based scheduling, short-lived leases, OAuth `state`, and the alert queue. Everything in Redis can be rebuilt or safely lost.
- **PostgreSQL** is the source of truth for users, endpoints, check history, incidents, and failure counts.

---

## 4. Database Schema

### 4.1 `users`
| Column | Type | Notes |
| --- | --- | --- |
| `id` | UUID | PK |
| `email` | VARCHAR(255) | UNIQUE, NOT NULL |
| `password_hash` | VARCHAR(255) | **Nullable.** Null for accounts created only through GitHub |
| `created_at` | TIMESTAMPTZ | NOT NULL, default `now()` |

### 4.2 `oauth_accounts` (new)
| Column | Type | Notes |
| --- | --- | --- |
| `id` | UUID | PK |
| `user_id` | UUID | FK → `users.id`, ON DELETE CASCADE |
| `provider` | VARCHAR(20) | e.g. `github` |
| `provider_user_id` | VARCHAR(64) | GitHub numeric user ID, stored as string |
| `provider_email` | VARCHAR(255) | Verified primary email at time of login |
| `created_at` | TIMESTAMPTZ | NOT NULL |

**Constraint:** `UNIQUE (provider, provider_user_id)`

### 4.3 `endpoints`
| Column | Type | Notes |
| --- | --- | --- |
| `id` | UUID | PK |
| `user_id` | UUID | FK → `users.id`, ON DELETE CASCADE |
| `name` | VARCHAR(100) | NOT NULL |
| `url` | VARCHAR(2048) | NOT NULL, validated (see Section 8) |
| `interval_seconds` | INT | CHECK in (60, 300) |
| `webhook_url` | VARCHAR(2048) | Nullable, validated |
| `is_active` | BOOLEAN | NOT NULL, default true |
| `consecutive_failures` | INT | NOT NULL, default 0 (source of truth for incidents) |
| `created_at` | TIMESTAMPTZ | NOT NULL |

### 4.4 `checks`
| Column | Type | Notes |
| --- | --- | --- |
| `id` | UUID | PK (or BIGSERIAL for smaller index size) |
| `endpoint_id` | UUID | FK → `endpoints.id`, ON DELETE CASCADE |
| `checked_at` | TIMESTAMPTZ | NOT NULL |
| `status_code` | INT | Nullable |
| `latency_ms` | INT | Nullable |
| `is_up` | BOOLEAN | NOT NULL |
| `error_message` | VARCHAR(500) | Nullable |

**Index:** `CREATE INDEX idx_checks_endpoint_time ON checks (endpoint_id, checked_at DESC);`
Serves "latest checks for an endpoint" and 24h/7d uptime queries.

### 4.5 `incidents`
| Column | Type | Notes |
| --- | --- | --- |
| `id` | UUID | PK |
| `endpoint_id` | UUID | FK → `endpoints.id`, ON DELETE CASCADE |
| `started_at` | TIMESTAMPTZ | NOT NULL |
| `resolved_at` | TIMESTAMPTZ | Nullable |
| `duration_seconds` | INT | Nullable, set on resolve |
| `root_cause` | VARCHAR(500) | NOT NULL (last error message at opening) |

**Partial unique index:** `CREATE UNIQUE INDEX idx_one_open_incident ON incidents (endpoint_id) WHERE resolved_at IS NULL;`
Guarantees at most one open incident per endpoint, even if two workers race.

---

## 5. Redis Key Design

| Key | Type | TTL | Purpose |
| --- | --- | --- | --- |
| `schedule:endpoints` | ZSET | none | Member = `endpoint_id`, score = next due Unix timestamp |
| `lease:endpoint:{id}` | (not used separately) | | Lease is encoded in the ZSET score (see Section 6.2) |
| `oauth:state:{nonce}` | STRING | 300 s | OAuth CSRF token, consumed on callback with `GETDEL` |
| `alerts:queue` | LIST | none | Pending webhook alerts (JSON), consumed with `BRPOP` |
| `alerts:dead` | LIST | none | Alerts that failed all retries (for inspection) |
| `metrics:checks:{minute}` | STRING (INCR) | 1 h | Per-minute check counters for `/metrics` |

**Note on leases:** a separate `lock:` key is not needed. The scheduled score is pushed forward when a worker claims a job. If the worker dies, the score expires naturally and another worker picks the job up after the lease window (see Section 6.2).

---

## 6. Scheduler and Worker Design

### 6.1 Lua claim script (`app/lua/claim_due.lua`)

Runs atomically inside Redis. It finds due endpoints and moves each one's score into the future (the lease) in the same step, so no two workers can claim the same endpoint.

```lua
-- KEYS[1] = schedule:endpoints
-- ARGV[1] = now (unix seconds), ARGV[2] = batch size, ARGV[3] = lease seconds
local due = redis.call('ZRANGEBYSCORE', KEYS[1], '-inf', ARGV[1], 'LIMIT', 0, ARGV[2])
local lease_until = tonumber(ARGV[1]) + tonumber(ARGV[3])
for _, id in ipairs(due) do
  redis.call('ZADD', KEYS[1], lease_until, id)
end
return due
```

**Why this design:**

- Claiming and leasing are one atomic operation, so there is no gap between "read" and "lock".
- If a worker crashes, the lease expires after `ARGV[3]` seconds and the endpoint becomes due again. Recovery is automatic.
- The lease length (60 s) is longer than the probe timeout (5 s), so a healthy worker never loses its lease mid-probe.

### 6.2 Reschedule after a probe (`app/lua/reschedule.lua`)

After probing, the worker sets the real next run time. It only updates the score if the lease still belongs to it (the score still equals the lease value it set). This avoids overwriting a newer schedule.

```lua
-- KEYS[1] = schedule:endpoints
-- ARGV[1] = endpoint_id, ARGV[2] = expected lease score, ARGV[3] = next run timestamp
local current = redis.call('ZSCORE', KEYS[1], ARGV[1])
if current and tostring(math.floor(tonumber(current))) == ARGV[2] then
  redis.call('ZADD', KEYS[1], ARGV[3], ARGV[1])
  return 1
end
return 0
```

Return value `0` means the lease was lost (another worker took over after expiry). The worker logs this and does not reschedule.

### 6.3 Worker loop (`app/worker.py`)

```text
loop forever:
    due_ids = claim_due(now, batch=20, lease=60)      # Lua
    if none: sleep 1 s; continue
    load endpoints from Postgres (active only)
    run probes concurrently, bounded by a semaphore of 10
    for each probe result:
        insert checks row
        update failure state (Section 7)
        reschedule(endpoint_id, lease_score, now + interval)   # Lua
        increment metrics counter
```

Endpoints that are deactivated or deleted are removed from the ZSET by the API. The worker also skips any ID that no longer exists in Postgres.

### 6.4 Probe function (`app/services/probe.py`)

1. Parse the URL and resolve the hostname with `asyncio.get_running_loop().getaddrinfo`.
2. Check every resolved IP with `ipaddress.ip_address(ip).is_global`. Reject loopback, private, link-local, multicast, and reserved ranges.
3. Send the request with `httpx.AsyncClient(timeout=5, follow_redirects=False)`.
4. Measure latency with `time.perf_counter()`.
5. Treat any status code from 200 to 399 as up. Treat timeouts, connection errors, and 4xx/5xx as down.
6. Return `(status_code, latency_ms, is_up, error_message)`.

### 6.5 Delivery guarantees (state these in the README)

- **Checks are at-least-once.** If a worker crashes after probing but before writing the row, the lease expires and the endpoint is probed again. This is acceptable for monitoring.
- **Incidents are at-most-once per outage.** The partial unique index means only one open incident can exist per endpoint, regardless of how many workers try to open one.
- **Alerts are at-least-once.** A crash between BRPOP and delivery can resend an alert. Include the `incident_id` and `event` in each payload so receivers can deduplicate.

---

## 7. Incident State Machine

Runs in the worker after each probe, inside one database transaction.

```text
on DOWN result:
    UPDATE endpoints SET consecutive_failures = consecutive_failures + 1
        WHERE id = :id RETURNING consecutive_failures
    if failures == 3:
        INSERT INTO incidents (...) ON CONFLICT DO NOTHING   -- partial unique index
        if inserted: enqueue alert {event: "incident.opened"}

on UP result:
    UPDATE endpoints SET consecutive_failures = 0 WHERE id = :id
    if an open incident exists:
        UPDATE incidents SET resolved_at = now(),
               duration_seconds = extract(epoch from now() - started_at)
        WHERE endpoint_id = :id AND resolved_at IS NULL
        enqueue alert {event: "incident.resolved"}
```

Alerts are enqueued only if `webhook_url` is set.

---

## 8. Security

### 8.1 SSRF protection
- **At creation:** scheme must be `http` or `https`; the hostname must resolve; every resolved IP must be global.
- **At every probe:** repeat the same check (Section 6.4). This blocks DNS rebinding, where a public domain later resolves to a private IP.
- **Redirects are not followed.** A redirect can point to an internal address.
- **Known residual risk (document it):** there is a small time gap between the IP check and the actual connection. The full fix is to connect directly to the validated IP with a `Host` header. Mention this in the README as a known limitation or as a future improvement.
- The same validation applies to `webhook_url`.

### 8.2 Passwords and JWT
- Passwords are hashed with bcrypt through passlib.
- JWTs use HS256 with a secret from `.env`, an expiry of 60 minutes, and a `sub` claim set to the user ID.
- Every endpoint query is filtered by `user_id` from the token. Requests for another user's resource return **404**, not 403, so resource existence is not leaked.

### 8.3 Frontend token storage
The JWT is stored in `localStorage` for simplicity. This is vulnerable to XSS. The README must state this tradeoff and name the production alternative: an httpOnly, Secure, SameSite cookie.

### 8.4 Secrets
- Secrets live in `.env`. Commit only `.env.example`.
- Add `.env` to `.gitignore`.

---

## 9. GitHub OAuth Integration

### 9.1 What it does
A user clicks **Sign in with GitHub**. After approval, the backend finds or creates a user, links the GitHub identity, and returns the same JWT used by email/password login. The rest of the app does not change.

### 9.2 One-time setup
1. In GitHub: **Settings → Developer settings → OAuth Apps → New OAuth App**.
2. Homepage URL: `http://localhost:8000`
3. Authorization callback URL: `http://localhost:8000/api/v1/auth/github/callback`
4. Copy the Client ID and generate a Client Secret.
5. Add to `.env`:

```text
GITHUB_CLIENT_ID=your_client_id
GITHUB_CLIENT_SECRET=your_client_secret
GITHUB_REDIRECT_URI=http://localhost:8000/api/v1/auth/github/callback
FRONTEND_URL=http://localhost:8000
```

For deployment, create a second OAuth app with the production callback URL. One OAuth app supports one callback URL.

### 9.3 Flow

```text
1. Browser → GET /api/v1/auth/github/login
   - Generate nonce = secrets.token_urlsafe(32)
   - SET oauth:state:{nonce} "1" EX 300
   - Redirect to https://github.com/login/oauth/authorize
       ?client_id=...&redirect_uri=...&scope=read:user user:email&state={nonce}

2. User approves on GitHub → GitHub redirects to
   GET /api/v1/auth/github/callback?code=...&state={nonce}

3. Backend validates state:
   - GETDEL oauth:state:{nonce}   (missing → 400, "invalid or expired state")
   - One-time use, so replay fails

4. Exchange code:
   POST https://github.com/login/oauth/access_token
   Headers: Accept: application/json
   Body: client_id, client_secret, code, redirect_uri

5. Fetch identity:
   GET https://api.github.com/user            → id, login, name
   GET https://api.github.com/user/emails     → list with primary, verified flags
   Pick the entry where primary == true AND verified == true.
   If none: return 400, "no verified email on GitHub account".

6. Resolve local user:
   a. If oauth_accounts has (github, id) → log in that user.
   b. Else if users has the same email:
        → do NOT auto-link. Return 409 with a message:
          "An account with this email already exists. Sign in with your password."
        Reason: local registration does not verify email, so auto-linking
        would let someone who registered first with an unverified address
        take over the GitHub identity's account.
   c. Else create users row (password_hash = NULL) and oauth_accounts row.

7. Issue JWT (same function as email/password login).

8. Redirect to FRONTEND_URL + "/index.html#token=<jwt>"
   - Fragment is used so the token is never sent to a server or written in logs.
   - index.html reads the fragment, stores the token, clears the URL, and goes to dashboard.html.
```

### 9.4 Code layout
- `app/oauth/github.py`: builds the authorize URL, exchanges the code, fetches the user and verified email. Pure HTTPX, no OAuth library.
- `app/routes/oauth.py`: `GET /login` and `GET /callback`. Handles state, user resolution, and the redirect.
- `app/auth.py`: shared `create_access_token(user_id)` used by both login paths.

### 9.5 Security checklist for OAuth
- [x] `state` is random, stored in Redis with a 5-minute TTL, and consumed once.
- [x] Only verified emails are used.
- [x] Client secret stays server-side and is never sent to the browser.
- [x] Token is passed in the URL fragment, not the query string.
- [x] No automatic account linking to unverified local accounts.
- [x] `scope` is minimal: `read:user user:email`.

---

## 10. API Contract

**Auth**
- `POST /api/v1/auth/register`: email and password → user
- `POST /api/v1/auth/login`: email and password → JWT
- `GET /api/v1/auth/github/login`: redirect to GitHub
- `GET /api/v1/auth/github/callback`: completes OAuth, redirects to the frontend with the JWT in the fragment

**Endpoints (all require JWT)**
- `GET /api/v1/endpoints`: list the user's endpoints with current status (`is_up` from latest check), `consecutive_failures`, and `open_incident` flag
- `POST /api/v1/endpoints`: create endpoint, validate URL, insert row, `ZADD schedule:endpoints 0 {id}` (due immediately)
- `DELETE /api/v1/endpoints/{id}`: delete row, `ZREM schedule:endpoints {id}`
- `GET /api/v1/endpoints/{id}/stats`: 24 h and 7 d uptime %, average latency, last 20 checks, incident history

**System**
- `GET /health`: checks Postgres (`SELECT 1`) and Redis (`PING`)
- `GET /metrics`: JSON counters: checks in the last 5 minutes, alert queue length, dead-letter length

---

## 11. Data Retention

- A daily job (run by a small `scheduler` command or an extra loop in the worker) deletes `checks` rows older than 30 days in batches of 5,000.
- Incidents are kept indefinitely.
- Note for the README: at larger scale, partition `checks` by month. This is the next step, not a current requirement.

---

## 12. Observability

- **Structured logs:** JSON lines with `ts`, `level`, `component` (api, worker, alert-worker), `endpoint_id`, and `event`.
- **Key events logged:** lease claimed, lease lost on reschedule, probe result, incident opened, incident resolved, alert sent, alert dead-lettered.
- **Metrics:** available through `GET /metrics` (Section 10).

---

## 13. Folder Structure

```text
servicepulse/
├── app/
│   ├── main.py                 # FastAPI app, routers, StaticFiles mount, /health, /metrics
│   ├── config.py               # Pydantic Settings loaded from .env
│   ├── database.py             # Async SQLAlchemy engine and session dependency
│   ├── models.py               # User, OAuthAccount, Endpoint, Check, Incident
│   ├── schemas.py              # Pydantic request and response models
│   ├── auth.py                 # Password hashing, JWT creation and verification
│   ├── security.py             # URL and IP validation (SSRF protection)
│   ├── redis_client.py         # Redis connection and Lua script registration
│   ├── lua/
│   │   ├── claim_due.lua
│   │   └── reschedule.lua
│   ├── oauth/
│   │   └── github.py           # GitHub OAuth helpers (HTTPX)
│   ├── routes/
│   │   ├── auth.py             # register, login
│   │   ├── oauth.py            # github login and callback
│   │   └── endpoints.py        # CRUD, stats
│   ├── services/
│   │   ├── probe.py            # HTTPX probe with SSRF check
│   │   ├── incidents.py        # Failure counter and incident transitions
│   │   ├── scheduler.py        # claim, reschedule wrappers around Lua
│   │   └── alerts.py           # enqueue alerts, send alerts with retries
│   ├── worker.py               # Probe worker loop
│   ├── alert_worker.py         # Alert delivery loop (BRPOP)
│   ├── retention.py            # Daily cleanup of old checks
│   └── logging_config.py       # JSON logger setup
├── static/
│   ├── index.html              # Login, register, GitHub button, token fragment handling
│   ├── dashboard.html          # Add endpoint form, status table, stats panel
│   └── app.js                  # apiFetch() wrapper: Bearer token, 401 redirect, 15 s refresh
├── alembic/                    # Migrations (including partial unique index and oauth_accounts)
├── tests/
│   ├── test_auth.py
│   ├── test_oauth.py           # state validation, verified email selection, no auto-link
│   ├── test_ownership.py       # users cannot access other users' endpoints
│   ├── test_ssrf.py            # private IP, loopback, redirect, DNS rebinding simulation
│   ├── test_scheduler.py       # Lua claim, lease expiry, reschedule token check
│   ├── test_incidents.py       # 3-strike open, resolve, duplicate open prevented
│   └── test_alerts.py          # retry sequence and dead-letter
├── k6/
│   ├── endpoints_list.js
│   └── endpoint_stats.js
├── .env.example
├── .gitignore
├── docker-compose.yml
├── Dockerfile
├── requirements.txt
└── README.md
```

---

## 14. Docker Compose Services

- `api`: FastAPI with Uvicorn. Runs `alembic upgrade head` on start.
- `worker`: probe worker. Scale with `docker compose up --scale worker=2`.
- `alert-worker`: alert delivery worker.
- `postgres`: PostgreSQL 16 with a named volume.
- `redis`: Redis 7 with a named volume and `appendonly yes`.

All services read `.env`. Health checks are defined for `postgres` and `redis`, and `api`, `worker`, and `alert-worker` wait for them.

---

## 15. Frontend Plan (Static, No Build Step)

Served from `static/` by FastAPI, so the frontend and API share one origin and CORS is not needed.

1. **`index.html`**
   - Email and password login and register forms
   - "Sign in with GitHub" button, which links to `/api/v1/auth/github/login`
   - On load: if the URL fragment contains `token=`, store it in `localStorage`, clear the fragment, and redirect to `dashboard.html`
2. **`dashboard.html`**
   - Top bar: form to add an endpoint (name, URL, interval 1 min or 5 min, optional webhook URL)
   - Table: name, URL, status badge (UP or DOWN), 24 h uptime %, average latency, open incident indicator, delete button
   - Click a row: stats panel with the last 20 checks and incident history
3. **`app.js`**
   - `apiFetch(url, options)` attaches `Authorization: Bearer <token>`
   - On 401, clear the token and redirect to `index.html`
   - Refreshes the table every 15 seconds with `setInterval`

---

## 16. Testing and Benchmarks

**Pytest**
- Auth: register, login, bad password, expired JWT
- OAuth: missing or reused `state` is rejected, unverified email is rejected, existing local email is not auto-linked, new GitHub user is created with `password_hash = NULL`, returning GitHub user is matched by provider ID
- Ownership: user A gets 404 for user B's endpoint
- SSRF: `127.0.0.1`, `10.x`, `169.254.169.254`, and redirects are blocked
- Scheduler: two concurrent claims never return the same ID; an expired lease is claimed again; a stale reschedule returns 0
- Incidents: 2 failures → no incident, 3 failures → one incident, further failures → no duplicate, recovery → incident resolved with duration
- Alerts: retry delays are 1 s, 2 s, 4 s; after 3 failures the alert goes to `alerts:dead`

**Concurrency test:** start 2 worker containers against 50 endpoints and count checks per endpoint per interval. Expect exactly one check per interval per endpoint.

**k6 load test:** run against `GET /api/v1/endpoints` and `GET /api/v1/endpoints/{id}/stats` with 50 virtual users for 2 minutes. Record requests per second, p95 latency, and error rate in the README. Only publish numbers you measured.

---

## 17. Build Roadmap (7 Days)

- **Day 1: Infrastructure and database.** Docker Compose (api, postgres, redis), SQLAlchemy models, Alembic migrations with the partial unique index and `oauth_accounts`, `/health`.
- **Day 2: Auth and endpoint CRUD.** Register and login, user-scoped CRUD, URL validation (SSRF at creation), `ZADD` and `ZREM` sync.
- **Day 3: Scheduler and worker.** Lua claim and reschedule scripts, probe service with SSRF check, worker loop, check rows. Test with 2 worker containers.
- **Day 4: Incidents and alerts.** Failure counter in Postgres, incident transitions, Redis alert queue, alert worker with 1 s / 2 s / 4 s retries and dead-letter list.
- **Day 5: Stats API and frontend.** `GET /stats`, `index.html`, `dashboard.html`, `app.js`.
- **Day 6: GitHub OAuth.** `state` handling in Redis, GitHub token exchange, verified-email selection, account resolution, fragment redirect, GitHub button. Add OAuth tests.
- **Day 7: Testing, benchmark, README.** Pytest suite, concurrency test, k6 run, retention job, README with architecture diagram, tradeoffs, and measured numbers.

**If you fall behind:** cut the stats drawer first, then the `/metrics` endpoint. Do not cut the Lua scheduler, the incident logic, or the SSRF tests. Those are the parts interviewers ask about.

---

## 18. README Checklist

- [ ] One-paragraph summary and architecture diagram
- [ ] Setup: `.env` from `.env.example`, `docker compose up`, GitHub OAuth app setup
- [ ] Design decisions: Lua claim, leases, Postgres as source of truth for incidents
- [ ] Delivery guarantees (Section 6.5)
- [ ] Security notes: SSRF residual risk, `localStorage` tradeoff, no auto-linking
- [ ] Benchmark results with the exact test conditions
- [ ] Known limitations and next steps: partitioning, pinned-IP connections, cookie-based sessions, horizontal scaling of Redis

---

## 19. Interview Preparation

1. **"What happens if a worker crashes mid-check?"** The lease expires after 60 seconds and another worker re-runs the probe. The check may run twice, which is acceptable for monitoring. Alerts can also repeat, so payloads carry an `incident_id` for deduplication.
2. **"Why not a separate lock key?"** The lease is encoded in the sorted-set score, so claiming and leasing happen in one atomic Lua call. A separate lock would reintroduce the race between reading and locking.
3. **"Why is the failure counter in Postgres?"** Incidents are business data. A Redis restart should not reset outage tracking or create false incidents.
4. **"How do you prevent duplicate incidents?"** The partial unique index on open incidents enforces it in the database, so it holds even under concurrent workers.
5. **"How does OAuth stay secure?"** A random `state` stored in Redis prevents CSRF and is consumed once. Only verified emails are accepted. The client secret stays server-side. The token is passed in the URL fragment. Local accounts are not auto-linked, so an unverified email cannot be used to take over an account.
6. **"What is the SSRF residual risk?"** Resolution and connection are two steps, so a DNS change between them is theoretically possible. The fix is to connect to the validated IP directly, which I would add next.
7. **"Why Redis sorted sets instead of Celery or cron?"** Sorted sets give time-ordered scheduling with atomic claims in one data structure. Celery adds infrastructure this problem does not need. At larger scale I would consider a dedicated scheduler service or a message broker with delayed delivery.
8. **"What would you change for production?"** Cookie-based sessions instead of `localStorage`, partitioned `checks` table, pinned-IP probes, Redis with replication, and a proper migration rollout process.
