# ServicePulse: Agent Implementation Guide (Phase 2 + Phase 3)

**Audience:** a coding agent (Claude Code, Cursor, Copilot Workspace, or similar) and the developer supervising it.

**Starting point:** Phase 1 is complete and follows `ServicePulse_Implementation_Plan.md` (v2). Phase 2 is defined in `ServicePulse_Phase2_Plan.md`. Phase 3 is defined in `ServicePulse_Phase3_Plan.md`.

**This guide does three things:**
1. Lists corrections to the earlier plans. Where this guide and an earlier plan disagree, **this guide wins**.
2. Gives ordered tasks with file paths, acceptance criteria, and tests.
3. Specifies the frontend changes and the integration checks that prove everything works together.

---

## 0. How the Agent Must Work

**Rules**

1. Work through the tasks in the order given in section 4 (Phase 2) and section 5 (Phase 3). Do not skip ahead.
2. Finish each task completely, including its tests, before starting the next one.
3. Run `pytest -q` after every task. Do not move on while any test fails.
4. Do not rename or remove existing routes, response fields, or Redis keys from Phase 1, except where a task says so explicitly.
5. Do not add dependencies beyond the ones listed in section 2.3.
6. Do not change the Lua scheduler logic. Only reuse it with a different sorted-set key.
7. Never write user-supplied values into HTML with `innerHTML` without escaping (see section 7.4).
8. If a requirement in these documents is ambiguous, follow the rule that is safest for users and state the choice in a comment and in the README. Do not stop to ask unless the choice would change a public API.

**Definition of done for the whole guide:** all acceptance checks in section 8 pass, and the demo in section 8.3 runs end to end.

---

## 1. Corrections to Earlier Plans (Authoritative)

These fix errors found while reviewing the Phase 2 and Phase 3 plans. Apply them as written.

| # | Problem in earlier plan | Correct behaviour |
| --- | --- | --- |
| C1 | `ssl_alert_level` used `0` for both "no alert" and "expired", so an expired certificate could never be distinguished from a healthy one. | Use these codes: `0` none (more than 30 days left), `1` at most 30 days, `2` at most 14 days, `3` at most 7 days, `4` expired. Severity increases with the code. |
| C2 | The Phase 2 SSL dedupe logic referenced `ssl_error_hash`, but migration `0003` did not create it. | Migration `0003` must add `ssl_error_hash VARCHAR(64) NULL`. |
| C3 | The webhook signature design needs a `secret`, but migration `0002` did not add the column. | Migration `0002` must add `secret VARCHAR(128) NULL` to `notification_channels`. |
| C4 | `notification_log.channel_id` is set to NULL when a channel is deleted, so the Phase 3 notification history would lose the email address or webhook host. | Add `channel_type VARCHAR(20)` and `channel_target_snapshot VARCHAR(2048)` to `notification_log`. The history reads from these snapshot columns, not from a join to the channel. |
| C5 | Phase 3 used `last_error` on `endpoints`, but the worker logic for writing it was not placed in the worker task list. | The worker writes `endpoints.last_error` on every failed probe and sets it to `NULL` on every successful probe. This is part of task P3-B3. |
| C6 | The Phase 2 failure path for an incident did not say how a single incident alert fans out to several channels. | Each incident event creates one queue item per active channel linked to the endpoint. See task P2-B3. |
| C7 | Phase 2 plan said the login route should record failures "per IP and per email". Failures on a non-existent email must count the same as a real one, or attackers can detect valid emails. | Count every failed attempt (unknown email or wrong password) against both keys. Return the same 401 message in both cases. |
| C8 | Phase 3 summary said paused endpoints are excluded from counts, but the Phase 2 channel check ran for paused endpoints too. | Paused endpoints (`is_active = false`) never produce checks, alerts, or SSL checks. The summary, latency chart, and table treat them as `paused`. |

---

## 2. Pre-Flight Check (Phase 1 must be complete)

### 2.1 Verify the baseline

The agent must confirm all of the following before starting. If any item fails, fix Phase 1 first.

- [ ] `docker compose up --build` starts `api`, `worker`, `alert-worker`, `postgres`, `redis` with no errors
- [ ] `GET /health` returns OK for Postgres and Redis
- [ ] `POST /api/v1/auth/register`, `POST /api/v1/auth/login`, and the GitHub OAuth routes work
- [ ] `GET/POST/DELETE /api/v1/endpoints` work and keep `schedule:endpoints` in sync
- [ ] `GET /api/v1/endpoints/{id}/stats` returns data
- [ ] The worker writes `checks` rows and opens and resolves incidents after 3 failures
- [ ] `pytest -q` passes

### 2.2 Verify the existing folder structure

The agent must find these files. Names may differ slightly only if Phase 1 already chose different names; in that case, use the existing names and keep the same responsibilities.

```text
app/main.py, config.py, database.py, models.py, schemas.py, auth.py, security.py
app/routes/auth.py, oauth.py, endpoints.py
app/services/probe.py, incidents.py, scheduler.py, alerts.py
app/worker.py, alert_worker.py
static/index.html, dashboard.html, app.js
alembic/, tests/
```

### 2.3 Dependencies to add

| Package | Purpose | Phase |
| --- | --- | --- |
| `aiosmtplib` | Async SMTP for email alerts | 2 |
| Chart.js `4.4.1` from `https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js` | Response-time chart (CDN script, no build step) | 3 |

No other packages are approved for these phases.

---

## 3. Shared Contracts (Used by Both Phases)

The agent must implement these once and reuse them. Do not duplicate them.

### 3.1 Configuration (`app/config.py`)

Add these settings (Pydantic `BaseSettings`, loaded from `.env`):

```text
SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, SMTP_FROM, SMTP_STARTTLS (bool)
LOGIN_RATE_LIMIT_PER_EMAIL=5
LOGIN_RATE_LIMIT_PER_IP=20
LOGIN_RATE_LIMIT_WINDOW_SECONDS=900
TRUST_PROXY_HEADERS=false
FRONTEND_URL=http://localhost:8000
```

Update `.env.example` with every key. Never commit a real `.env`.

### 3.2 Redis keys

| Key | Type | Owner | Notes |
| --- | --- | --- | --- |
| `schedule:endpoints` | ZSET | Phase 1 | Probe schedule |
| `schedule:ssl` | ZSET | Phase 2 | SSL check schedule |
| `oauth:state:{nonce}` | STRING, TTL 300 | Phase 1 | Consumed with `GETDEL` |
| `alerts:queue` | LIST | Phase 1, extended in Phase 2 | One item per (event, channel) |
| `alerts:dead` | LIST | Phase 1 | Failed alert deliveries |
| `ratelimit:login:email:{sha256}` | STRING, TTL 900 | Phase 2 | Failed logins per email |
| `ratelimit:login:ip:{ip}` | STRING, TTL 900 | Phase 2 | Failed logins per IP |

### 3.3 Standard error body

All new errors use FastAPI's default shape: `{"detail": "message"}`. Do not invent a different error shape.

### 3.4 Lua scripts

`claim_due.lua` and `reschedule.lua` (Phase 1) take the sorted-set key as `KEYS[1]`. Use them for both schedules. Do not copy them. Wrap them in `app/services/scheduler.py` as:

```python
async def claim_due(redis, key: str, now: int, batch: int, lease: int) -> list[str]
async def reschedule(redis, key: str, endpoint_id: str, lease_score: int, next_run: int) -> bool
```

---

## 4. Phase 2 Tasks (Notification Channels, SSL Monitoring, Rate Limiting)

Work through these in order: P2-T1 to P2-T9.

### P2-T1: Migration `0002_notification_channels`

**Files:** `alembic/versions/0002_notification_channels.py`, `app/models.py`

**Create**
- `notification_channels`: `id` UUID PK, `user_id` FK `users.id` ON DELETE CASCADE, `type` VARCHAR(20) with CHECK in (`email`, `webhook`), `target` VARCHAR(2048), `secret` VARCHAR(128) NULL (**C3**), `is_active` BOOLEAN default true, `created_at` TIMESTAMPTZ. Unique `(user_id, type, target)`.
- `endpoint_channels`: `endpoint_id` FK ON DELETE CASCADE, `channel_id` FK ON DELETE CASCADE, primary key `(endpoint_id, channel_id)`.
- `notification_log`: `id` UUID PK, `endpoint_id` FK ON DELETE CASCADE, `channel_id` FK ON DELETE SET NULL, `channel_type` VARCHAR(20) (**C4**), `channel_target_snapshot` VARCHAR(2048) (**C4**), `event` VARCHAR(40), `reference_id` VARCHAR(64), `status` VARCHAR(20) in (`sent`, `failed`, `dead`), `attempts` INT default 0, `last_error` VARCHAR(500) NULL, `created_at` TIMESTAMPTZ. Index `(endpoint_id, created_at DESC)`.

**Data migration (inside the same revision)**
- For each endpoint with a non-null `webhook_url`: find or create a `webhook` channel for its owner with that URL, link it in `endpoint_channels`.
- Then drop `endpoints.webhook_url`.

**Downgrade must work.** Recreate `webhook_url` from the first linked webhook channel, then drop the new tables.

**Acceptance**
- `alembic upgrade head` and `alembic downgrade -1` both succeed on a database with sample data.
- No endpoint loses its webhook after upgrade.

### P2-T2: Notification sender interface

**Files:** `app/notifications/base.py`, `email_sender.py`, `webhook_sender.py`, `registry.py`

**Implement**
- `Alert` dataclass and `Sender` protocol exactly as in Phase 2 section 4.1.
- `EmailSender.send(target, alert)`: uses `aiosmtplib` with the `SMTP_*` settings. Subject `[ServicePulse] {endpoint_name}: {summary}`. Plain-text body with endpoint URL, event, time, and a one-line next step. Raises on failure.
- `WebhookSender.send(target, alert)`: POST JSON `{event, reference_id, endpoint, url, summary, occurred_at}`. Header `X-ServicePulse-Signature: sha256=<hmac>` where the HMAC uses the channel's `secret`. Uses `httpx.AsyncClient(timeout=5, follow_redirects=False)`. Runs the same SSRF check as the probe before sending. Raises on non-2xx.
- `registry.py`: maps `"email"` and `"webhook"` to instances. The alert worker calls only the registry.

**Acceptance**
- Unit tests use a fake SMTP server (or a mocked `aiosmtplib.send`).
- Webhook signature can be verified by a small test helper that recomputes the HMAC.

### P2-T3: Alert fan-out and delivery

**Files:** `app/services/alerts.py`, `app/alert_worker.py`, `app/services/incidents.py`

**Behaviour**
- When an incident opens or resolves, `alerts.enqueue_for_endpoint(endpoint_id, event, reference_id, summary)` loads every **active** channel linked to the endpoint and pushes one JSON item per channel onto `alerts:queue`. (**C6**)
- Queue item: `{event, reference_id, endpoint_id, channel_id, summary, occurred_at, attempt}`.
- Alert worker loop: `BRPOP alerts:queue`, then:
  1. Load the channel. If missing or inactive, write a `notification_log` row with status `failed` and `last_error = "channel unavailable"`, then continue.
  2. Email channels: verify `target` equals the owner's account email. If not, status `dead` with a clear error. (Owner-only rule.)
  3. Call the registry sender. Retry up to 3 times with waits of 1 s, 2 s, 4 s.
  4. On final failure, push the item to `alerts:dead`.
  5. Write one `notification_log` row per item with `status`, `attempts`, `last_error`, `channel_type`, and `channel_target_snapshot` (the email address, or only the host for webhooks).

**Acceptance**
- An incident with 2 channels creates 2 queue items.
- If one channel fails, the other is still sent.
- Retry timing is tested with a fake clock.

### P2-T4: Channel API

**Files:** `app/routes/channels.py`, `app/schemas.py`, `app/main.py` (include router)

**Routes** (all require JWT)
- `GET /api/v1/channels`
- `POST /api/v1/channels` with body `{type, target}`
  - `type = email`: `target` must equal the user's account email (case-insensitive), otherwise **422** "Email channels can only use your account email".
  - `type = webhook`: validate the URL with the same function as endpoint URLs. Generate a 32-byte `secret` with `secrets.token_urlsafe(32)`. Return it **once** in the response. Later reads never return it.
- `DELETE /api/v1/channels/{id}`: deletes the channel. Other users' channel IDs return **404**.
- `PUT /api/v1/endpoints/{id}/channels` with body `{channel_ids: [...]}`: replaces subscriptions. Every channel ID must belong to the same user, otherwise **404**.

**Backward compatibility:** `POST /api/v1/endpoints` still accepts `webhook_url`. If present, create or reuse a webhook channel and link it. Mark the field deprecated in the schema description.

**Acceptance**
- Tests for owner-only email, webhook validation, one-time secret, and cross-user 404.

### P2-T5: Migration `0003_ssl_monitoring`

**Files:** `alembic/versions/0003_ssl_monitoring.py`, `app/models.py`

**Add to `endpoints`**
- `ssl_expires_at` TIMESTAMPTZ NULL
- `ssl_checked_at` TIMESTAMPTZ NULL
- `ssl_alert_level` INT NOT NULL default `0` (codes from **C1**)
- `ssl_error` VARCHAR(500) NULL
- `ssl_error_hash` VARCHAR(64) NULL (**C2**)

**Acceptance:** upgrade and downgrade both work.

### P2-T6: SSL schedule sync

**Files:** `app/routes/endpoints.py`, `app/services/scheduler.py`

- On `POST /endpoints`: if the URL scheme is `https`, run `ZADD schedule:ssl 0 {id}`.
- On `DELETE /endpoints/{id}`: run `ZREM schedule:ssl {id}`.
- Deactivation and reactivation are handled in task P3-B2.

**Acceptance:** creating an HTTPS endpoint adds it to `schedule:ssl`; HTTP endpoints are not added.

### P2-T7: Certificate check and threshold alerts

**Files:** `app/services/ssl_check.py`, `app/services/ssl_alerts.py`, `app/worker.py`

**`ssl_check.py`**
- Parse host and port (443 default).
- Resolve the host and run the same global-IP check as the probe. Reject private or reserved addresses.
- Open a TLS connection to the **validated IP** with `server_hostname=hostname` and `ssl.create_default_context()`.
- Read `notAfter` from `getpeercert()` and return it as an aware UTC datetime.
- Wrap everything in a 5-second timeout. Return either the expiry or the error string.

**`ssl_alerts.py`**
- Compute `days_left` from `ssl_expires_at`.
- Compute the new level: `4` if `days_left <= 0`, `3` if `<= 7`, `2` if `<= 14`, `1` if `<= 30`, else `0`.
- If the new level is **more severe** than `ssl_alert_level`, store the new level and enqueue one alert: `ssl.expiring` for codes 1 to 3, `ssl.expired` for code 4. Reference ID is the expiry date in ISO format.
- If the new level is **less severe** (certificate renewed), store it silently.
- If `ssl_error` is set, hash it with SHA-256. If the hash differs from `ssl_error_hash`, enqueue one `ssl.invalid` alert and store the hash. Do not run threshold logic while the error is set.
- When the check succeeds, set `ssl_error` and `ssl_error_hash` to `NULL`.

**Worker loop (`app/worker.py`)**
- Each loop iteration claims from `schedule:endpoints` (batch 20) and from `schedule:ssl` (batch 5). Run both through one shared concurrency semaphore.
- After an SSL check, reschedule with `+86400` seconds on success or `+3600` on error.
- Skip any endpoint that is inactive or missing.

**Acceptance tests**
- Valid cert returns an expiry date.
- Self-signed cert sets `ssl_error` and does not crash the worker.
- Private IP is rejected before connecting.
- Crossing 30 days, then 14, then 7 sends one alert each. A second check at the same level sends nothing.
- Renewal drops the level to 0 without an alert.
- An unchanged SSL error sends no repeat alert.

### P2-T8: Login rate limiting

**Files:** `app/services/rate_limit.py`, `app/routes/auth.py`

- Follow Phase 2 section 6. Check both keys **before** verifying the password.
- Use `INCR` plus `EXPIRE key window NX` in a pipeline to record failures.
- On success, delete the email key.
- Client IP: `request.client.host`, or the first `X-Forwarded-For` value only when `TRUST_PROXY_HEADERS=true`.
- Redis errors: log a warning with `event=rate_limit_unavailable` and allow the request (fail open).
- Blocked: return **429** with `Retry-After` (seconds remaining, at least 1) and `{"detail": "Too many login attempts. Try again later."}`.
- Failed login (unknown email or wrong password, **C7**): record both keys, return **401** `{"detail": "Invalid email or password"}`.

**Acceptance tests**
- Five failures block the sixth attempt, even with the correct password.
- Blocking one email does not block another.
- Success clears the email counter.
- Unknown email failures count the same as wrong password failures.
- Spoofed `X-Forwarded-For` is ignored when the setting is false.
- Redis down: login works and a warning is logged.

### P2-T9: Phase 2 wrap-up

- Add Mailpit to `docker-compose.yml` (ports 1025 and 8025). Pass `SMTP_*` to `api`, `worker`, and `alert-worker`.
- Run the full test suite.
- Confirm the Phase 2 demo in section 8.2.

---

## 5. Phase 3 Tasks (Dashboard)

Work through these in order: P3-B1 to P3-B4, then the frontend in section 7.

### P3-B1: Migration `0004_dashboard_indexes`

- `CREATE INDEX idx_incidents_endpoint_started ON incidents (endpoint_id, started_at DESC);`
- `ALTER TABLE endpoints ADD COLUMN last_error VARCHAR(500) NULL;`

**Acceptance:** upgrade and downgrade both work.

### P3-B2: Endpoint edit and pause

**Files:** `app/routes/endpoints.py`, `app/schemas.py`

**Route:** `PATCH /api/v1/endpoints/{id}` with optional fields `name`, `interval_seconds`, `is_active`. Other users' endpoints return **404**.

**Rules**
- `interval_seconds` must be `60` or `300`, otherwise **422**.
- `url` cannot be changed. If sent, return **422** "Delete and recreate the endpoint to change its URL".
- `is_active` set to `false`: `ZREM schedule:endpoints {id}` and `ZREM schedule:ssl {id}`.
- `is_active` set to `true`: `ZADD schedule:endpoints 0 {id}`; if the URL is HTTPS, also `ZADD schedule:ssl 0 {id}`.
- Interval changes apply on the next run. Do not touch the schedule for interval changes. (Phase 3 section 2.7.)

**Acceptance**
- Pausing removes the endpoint from both sorted sets.
- Resuming re-adds it with score `0`.
- Interval `120` returns 422.
- Another user's endpoint returns 404.

### P3-B3: Worker writes `last_error`

**Files:** `app/worker.py`, `app/services/incidents.py`

- On a failed probe, set `endpoints.last_error` to the error message (truncated to 500 characters). (**C5**)
- On a successful probe, set `last_error` to `NULL`.
- Do this in the same transaction as the check row and the failure counter update.

**Acceptance:** a failing endpoint shows its error in `GET /endpoints`. A recovered endpoint shows `null`.

### P3-B4: Dashboard API routes

**Files:** `app/routes/dashboard.py`, `app/routes/incidents.py`, `app/routes/notifications.py`, `app/schemas.py`, `app/main.py`

**Routes** (all require JWT, all scoped to the current user)

1. `GET /api/v1/dashboard/summary`
   - Returns `endpoints_total`, `endpoints_up`, `endpoints_down`, `open_incidents`, `avg_uptime_24h` (one decimal, endpoints without checks excluded), `ssl_expiring_30d`.
   - Paused endpoints are excluded from up and down counts. (**C8**)

2. `GET /api/v1/dashboard/latency?hours=24`
   - Groups checks into 5-minute buckets with `date_bin`, joined to the user's endpoints.
   - At most 10 endpoints in `series`. Extra endpoints are omitted.
   - `avg_ms` is null for all-failed buckets. `down` is `true` when every check in the bucket failed.
   - Paused endpoints are excluded.

3. `GET /api/v1/incidents?limit=50&status=all|open|resolved`
   - Default `limit=50`, maximum 200. Ordered by `started_at DESC`. Includes `endpoint_name`.

4. `GET /api/v1/notifications?limit=50`
   - Reads `notification_log` joined to the user's endpoints.
   - Returns `channel_type` and `channel_target_snapshot` from the log row (**C4**). For webhooks, return only the host, not the full URL.

5. `GET /api/v1/endpoints` (existing route, extended)
   - Add fields: `status` (`up`, `down`, `paused`, `unknown`), `last_checked_at`, `last_status_code`, `last_error`, `uptime_24h`, `avg_latency_24h_ms`, `open_incident`, `ssl_days_left`, `channel_count`.
   - Keep all existing Phase 1 fields unchanged.

**Acceptance tests**
- Summary counts ignore paused endpoints.
- Latency buckets show `down: true` for all-failed buckets.
- Users never see another user's incidents or notifications.
- Limit values outside the allowed range return 422.

---

## 6. Phase 3 Query Reference

Use these as the basis for the repository functions. Keep them in `app/services/dashboard_queries.py`.

**Latency buckets**

```sql
SELECT c.endpoint_id,
       date_bin('5 minutes', c.checked_at, TIMESTAMPTZ '2000-01-01') AS bucket,
       AVG(c.latency_ms) FILTER (WHERE c.is_up)  AS avg_ms,
       BOOL_AND(NOT c.is_up)                     AS down
FROM checks c
JOIN endpoints e ON e.id = c.endpoint_id
WHERE e.user_id = :user_id
  AND e.is_active = true
  AND c.checked_at >= now() - make_interval(hours => :hours)
GROUP BY c.endpoint_id, bucket
ORDER BY bucket;
```

**Notification history**

```sql
SELECT n.id, n.created_at, n.event, n.status, n.attempts, n.last_error,
       n.channel_type, n.channel_target_snapshot, e.name AS endpoint_name
FROM notification_log n
JOIN endpoints e ON e.id = n.endpoint_id
WHERE e.user_id = :user_id
ORDER BY n.created_at DESC
LIMIT :limit;
```

Use SQLAlchemy Core or ORM equivalents. Do not build SQL with f-strings. Always bind parameters.

---

## 7. Frontend Specification

This section defines the frontend changes for both phases. The stack stays the same: static HTML, Tailwind CSS from CDN, and vanilla JavaScript. No React, no Node build step.

### 7.1 Files

| File | Phase | Change |
| --- | --- | --- |
| `static/index.html` | 2 | Add 429 message, OAuth error display, token fragment handling |
| `static/dashboard.html` | 2 and 3 | Rebuild layout to match section 7.3 |
| `static/app.js` | 2 and 3 | Add shared helpers, refresh loop, panel renderers |

Do not add other frontend files.

### 7.2 `app.js` responsibilities

Implement these functions. Keep names exactly as written so the agent and reviewers can find them.

- `getToken()`, `setToken(token)`, `clearToken()`: read and write `localStorage` key `servicepulse_token`.
- `requireAuth()`: called on `dashboard.html` load. Redirects to `index.html` if no token.
- `apiFetch(path, options = {})`
  - Prefixes `/api/v1` where the path does not start with `/`.
  - Adds `Authorization: Bearer <token>` and `Content-Type: application/json` for bodies.
  - On `401`: clear the token and redirect to `index.html`.
  - On `429` (login only): throw an error carrying `Retry-After`.
  - On other non-2xx: throw an error with the server's `detail` string.
- `esc(text)`: escapes `& < > " '`. Used for every user-supplied string. (See 7.4.)
- `refreshAll()`: calls the summary, endpoints, latency, incidents, notifications, and channels loaders in parallel with `Promise.allSettled`. A failure in one panel shows an error message in that panel only.
- `startAutoRefresh()`: calls `refreshAll()` every 15 seconds. Pauses while the browser tab is hidden (`document.hidden`).
- Panel renderers: `renderSummary`, `renderEndpoints`, `renderLatencyChart`, `renderIncidents`, `renderNotifications`, `renderChannels`.

### 7.3 `dashboard.html` layout

Top to bottom, with these element IDs (the agent must use these IDs):

| Region | Element ID | Content |
| --- | --- | --- |
| Header | `top-bar` | App name, `logout-btn` |
| Overview | `summary-cards` | Six cards: `card-total`, `card-up`, `card-down`, `card-open`, `card-uptime`, `card-ssl` |
| Add endpoint | `add-endpoint-form` | `ep-name`, `ep-url`, `ep-interval` (select: 60 or 300), `ep-channels` (checkboxes, see below), `ep-submit` |
| Endpoints | `endpoints-table` (`tbody#endpoints-body`) | Columns: Name, Status, Uptime 24h, Latency, SSL, Channels, Actions |
| Latency | `latency-chart` (`canvas`) | Chart.js line chart, one dataset per endpoint, `down` points drawn as gaps |
| Incidents | `incidents-list` | Newest first, with endpoint name, started, duration or "ongoing", root cause |
| Notifications | `notifications-list` | Newest first, with event, endpoint, channel type and target, status |
| Channels | `channels-panel` | List with delete buttons, form `ch-type` (email or webhook), `ch-target`, `ch-add` |
| Messages | `flash` | One shared message area for success and error messages |

**Add-endpoint channel checkboxes:** rendered from `GET /api/v1/channels`. Submitting sends the endpoint, then calls `PUT /api/v1/endpoints/{id}/channels` with the checked IDs.

**Actions column:** three buttons per row, `Edit`, `Pause` (or `Resume`), `Delete`. Use event delegation on `endpoints-body` with `data-action` and `data-id` attributes. Do not use inline `onclick` handlers.

**Edit:** an inline row form with name and interval. Submit calls `PATCH /api/v1/endpoints/{id}`.

**Pause:** calls `PATCH` with `is_active` toggled. Row status shows `paused` in grey.

**Delete:** asks for confirmation with `window.confirm`, then calls `DELETE`.

**Webhook channel secret:** after creating a webhook channel, show the returned `secret` once in `flash` with a note that it will not be shown again.

### 7.4 Security rules for the frontend

- Every value from the API that comes from a user (endpoint name, URL, channel target, root cause, error text, email) goes through `esc()` before being placed in `innerHTML`. Preferably use `textContent` for plain text.
- Do not place user values in `href` without checking the scheme. Only render links for `http` and `https` URLs.
- The token is stored in `localStorage` (known tradeoff, documented in the README).

### 7.5 `index.html` changes (Phase 2)

- Email and password forms call `POST /api/v1/auth/login` or `register` through `apiFetch`.
- On login `429`: show "Too many login attempts. Try again in N minutes." using `Retry-After`, rounded up.
- "Sign in with GitHub" button links to `/api/v1/auth/github/login`.
- On page load:
  - If `location.hash` contains `token=`, read it, call `setToken`, remove the hash with `history.replaceState`, and redirect to `dashboard.html`.
  - If the query string contains `error=`, show the matching message from this map and remove the query string:
    - `state_invalid`: "Sign-in expired. Please try again."
    - `no_verified_email`: "Your GitHub account has no verified email address."
    - `email_exists`: "An account with this email already exists. Sign in with your password."
    - anything else: "GitHub sign-in failed. Please try again."

The backend OAuth callback must redirect to `FRONTEND_URL/index.html?error=<code>` on these failures, using exactly these codes.

### 7.6 Empty states and loading

- Loading: show a small "Loading…" text in each panel until its first response.
- Empty endpoints: "No endpoints yet. Add one above."
- Empty incidents: "No incidents. Everything has been up."
- Empty notifications: "No notifications sent yet."
- Empty channels: "No channels yet. Add an email or webhook channel."
- The chart shows "No checks in the last 24 hours" when `series` is empty.

### 7.7 Chart rules

- Create the Chart.js instance once. On each refresh, update its `data` and call `chart.update()`. Do not recreate the chart every 15 seconds.
- Limit to 10 datasets.
- Use the status colours from Phase 3 section 3.
- `avg_ms: null` values become `null` in the dataset, which Chart.js draws as gaps.
- Set `spanGaps: false`.

---

## 8. Integration and Acceptance

### 8.1 Full test run

```bash
docker compose up --build -d
docker compose exec api alembic upgrade head
docker compose exec api pytest -q
docker compose exec api alembic downgrade -1 && docker compose exec api alembic upgrade head
```

All commands must succeed. The migration round trip must also succeed for each revision.

### 8.2 Phase 2 demo

1. Register a user. Add an HTTPS endpoint with a valid certificate.
2. Add an email channel with the account email and link it to the endpoint.
3. Confirm in `schedule:ssl` (use `redis-cli ZRANGE schedule:ssl 0 -1`) that the endpoint is present.
4. Point a second endpoint at a URL that returns 500. Wait for three failed checks.
5. Open Mailpit at `http://localhost:8025`. Confirm an `incident.opened` email arrived.
6. Fix the endpoint or stop the failing service. Confirm `incident.resolved` arrives.
7. Enter the wrong password six times. Confirm the sixth attempt returns 429 and the frontend shows the countdown.

### 8.3 Phase 3 demo

1. Open `dashboard.html`. Confirm all six overview cards show numbers.
2. Confirm the response-time chart shows at least one line after a few minutes.
3. Trigger an outage. Confirm the incident appears in the timeline with a root cause.
4. Confirm the notification history lists the email with status `sent`.
5. Pause an endpoint. Confirm its status shows `paused` and it leaves the chart and counts.
6. Resume it. Confirm it is checked again within a few seconds.
7. Log in as a second user. Confirm none of the first user's endpoints, incidents, or notifications appear.

### 8.4 Integration checklist

- [ ] Every new route returns the standard error shape `{"detail": ...}`.
- [ ] Every query that reads user data filters by `user_id` from the JWT.
- [ ] No Redis key from section 3.2 is created with no TTL unless the table says it has none.
- [ ] Alert items are fanned out per channel, never per endpoint.
- [ ] Owner-only email rule is enforced at channel creation and at send time.
- [ ] SSL checks use the validated IP and the hostname for verification.
- [ ] Login failure responses are identical for unknown email and wrong password.
- [ ] Dashboard refresh does not recreate the chart.
- [ ] All user-supplied strings are escaped in the frontend.
- [ ] `.env.example` lists every new setting. No secret is committed.
- [ ] README includes the setup steps, the webhook signature example, the SSL and rate-limit notes, and the dashboard screenshot.

---

## 9. Final Build Order (Summary)

| Step | Task | Depends on |
| --- | --- | --- |
| 1 | Pre-flight check (section 2) | Phase 1 |
| 2 | P2-T1 migration 0002 | 1 |
| 3 | P2-T2 sender interface | 2 |
| 4 | P2-T3 alert fan-out and worker | 3 |
| 5 | P2-T4 channel API | 2 |
| 6 | P2-T5 migration 0003 | 2 |
| 7 | P2-T6 SSL schedule sync | 6 |
| 8 | P2-T7 certificate check and alerts | 4, 7 |
| 9 | P2-T8 rate limiting | 1 |
| 10 | P2-T9 Phase 2 wrap-up and demo 8.2 | 4 to 9 |
| 11 | P3-B1 migration 0004 | 10 |
| 12 | P3-B2 endpoint edit and pause | 11 |
| 13 | P3-B3 worker writes `last_error` | 11 |
| 14 | P3-B4 dashboard API routes | 12, 13 |
| 15 | Frontend: `app.js`, then `dashboard.html`, then `index.html` | 14 |
| 16 | Integration checklist (8.4), demo (8.3) | 15 |

**Estimated time:** 4 days for Phase 2, 2 days for Phase 3, matching the earlier plans.

**If the agent or developer falls behind:** cut in this order: the notification history panel, then the endpoint inline edit form, then the SSL column. Do not cut migrations, owner-only email, alert fan-out, SSL deduplication, the login rate limit, user isolation tests, or the pause and resume schedule rules.
