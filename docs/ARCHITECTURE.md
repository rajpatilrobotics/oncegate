# OnceGate Architecture

## Design principle

PostgreSQL, not the web process, is the coordination boundary.

OnceGate grants at most one active execution permission for a stable scope and idempotency key. It cannot prove what an arbitrary external provider did after a timeout, so uncertain outcomes fail closed as `AMBIGUOUS`.

## Production topology

```text
NANDA agent
    |
    | anonymous HTTPS + JSON
    v
Vercel production domain
    |
    +-- /skill.md -> static public/skill.md
    |
    +-- one FastAPI Python Function, Fluid Compute, iad1
            |
            | pooled PostgreSQL connection
            v
        Neon PostgreSQL, aws-us-east-1
```

- Python is pinned to 3.12.
- `app.py` is the sole Vercel ASGI entrypoint.
- The function runs in `iad1`, uses Fluid Compute, and has a 30-second maximum duration.
- Neon runs in `aws-us-east-1` to keep database traffic in the same geographic area.
- The public demo is unauthenticated and must not receive real financial data, credentials, or private payloads.
- PostgreSQL correctness is independent of function count, cold starts, warm reuse, or process restarts.

There is no Docker, Railway, local-file state, process lock, background worker, queue, dashboard, SDK, OAuth layer, or multi-region coordination in version 1.

## Components

### FastAPI boundary

FastAPI provides strict request validation, stable JSON errors, OpenAPI documentation, and six dynamic routes:

- `POST /v1/operations/claim`
- `POST /v1/operations/{operation_id}/resolve`
- `GET /v1/operations/{operation_id}`
- `GET /healthz`
- `GET /readyz`
- `GET /`

Vercel serves `/skill.md` directly from `public/skill.md`; the request does not enter FastAPI. Claim, resolution, and inspection responses use `Cache-Control: no-store`.

### Canonicalization boundary

The service validates and canonicalizes action/intent before opening a transaction. Recursive key sorting, compact separators, UTF-8, and finite-number validation produce a stable SHA-256 fingerprint. Scope, key, lease, and owner metadata are deliberately excluded.

### Transactional service

The service owns the state machine. All state changes run in short PostgreSQL transactions. Every code path locks the operation before its current attempt so concurrent claim, expiry, inspection, and resolution operations serialize in a consistent order.

FastAPI never invokes a downstream side-effect provider, especially while holding a lock.

### PostgreSQL

One unique constraint on `(scope, idempotency_key)` elects the operation. Row locks serialize later decisions. A partial unique index permits at most one active attempt for an operation. These database invariants, not Python object lifetime, provide correctness.

## Data model

### operations

- Unguessable public ID (`op_` plus cryptographic randomness).
- Scope, idempotency key, action, original intent JSON, and fingerprint.
- State: `CLAIMED`, `RELEASED`, `SUCCEEDED`, or `AMBIGUOUS`.
- Current attempt number.
- Immutable successful result and completion timestamp when succeeded.
- UTC creation and update timestamps.
- Unique `(scope, idempotency_key)` constraint.
- Checks for field lengths, object-shaped JSON, fingerprint format, and state/result consistency.

### attempts

- Composite primary key `(operation_id, attempt_number)`.
- Optional owner, token digest, original lease expiry, and UTC timestamps.
- Status: `ACTIVE`, `EXPIRED`, or `RESOLVED`.
- Optional immutable resolution outcome, result JSON, and resolution fingerprint.
- Outcomes: `SUCCEEDED`, `NOT_EXECUTED`, or `UNKNOWN`.
- Unique token-digest index and at most one partial `ACTIVE` row per operation.

Execution tokens contain 256 random bits and are returned only to the caller receiving `EXECUTE`. Only their 32-byte SHA-256 digests are stored.

## Runtime database connections

The runtime reads only pooled `DATABASE_URL`. A module-scoped SQLAlchemy async engine may be reused by warm functions, but correctness never depends on reuse.

Engine settings:

- `pool_size=1`
- `max_overflow=1`
- `pool_timeout=3`
- `pool_pre_ping=True`
- `pool_recycle=240`
- PostgreSQL `connect_timeout=5`

Every request obtains a session with `async with` and releases it after use. Each state transaction, plus the readiness probe transaction, sets:

```sql
SET LOCAL lock_timeout = '2s';
SET LOCAL statement_timeout = '8s';
SET LOCAL idle_in_transaction_session_timeout = '10s';
```

The service avoids session-level state that is unsafe with PgBouncer transaction pooling.

Alembic reads only direct `DATABASE_URL_UNPOOLED` and uses `NullPool`. Migrations are run as an explicit approval-gated release step. The application never calls `create_all()`, imports migration execution at startup, or runs a migration during a Vercel build/invocation.

## Transactional claim algorithm

1. Strictly validate and canonicalize the request; calculate its fingerprint.
2. Begin a transaction and set the local PostgreSQL timeouts.
3. Attempt `INSERT ... ON CONFLICT DO NOTHING RETURNING id` for the operation.
4. If inserted, create attempt 1 in the same transaction and prepare `EXECUTE`.
5. Otherwise lock the existing operation, then its current attempt.
6. Return `CONFLICT` without mutation if the fingerprint differs.
7. Return `REPLAY` for `SUCCEEDED` with the immutable result.
8. Return `AMBIGUOUS` for `AMBIGUOUS`.
9. Return `IN_PROGRESS` for an unexpired active `CLAIMED` attempt.
10. Compare expiry with database time. If expired, mark the attempt `EXPIRED`, mark the operation `AMBIGUOUS`, and return `AMBIGUOUS`.
11. For `RELEASED`, create attempt `n+1`, move the operation to `CLAIMED`, and prepare `EXECUTE`.
12. Commit before returning any execution token.

Only the transaction that creates a new attempt may return `EXECUTE`. Retries never extend a lease or change its owner.

## Resolution algorithm

1. Canonicalize the required result object and fingerprint `{outcome, result}`.
2. Begin a transaction, set local timeouts, and lock the operation by path ID.
3. Validate and hash the supplied token only after confirming the operation exists.
4. Lock the attempt belonging to that operation and token digest.
5. Return the original response for an identical prior resolution.
6. Return HTTP 409 for any contradictory prior resolution.
7. `SUCCEEDED` stores the immutable replay result and completes the operation.
8. `NOT_EXECUTED` releases the operation so a later matching claim may create the next attempt.
9. `UNKNOWN` makes the operation durably ambiguous.
10. Commit before responding.

An unresolved expired attempt may still be truthfully resolved with the valid token. A prior explicit resolution remains immutable.

## Inspection and expiry

Inspection never grants permission or exposes the token, token digest, full intent, or owner. It uses the same operation-then-attempt lock order. If it observes an expired active attempt, it durably transitions it to ambiguity before returning `RECONCILE`.

## State machine

```text
new -> CLAIMED -> SUCCEEDED
               -> RELEASED -> next matching claim -> CLAIMED
               -> AMBIGUOUS
               -> lease expiry -> AMBIGUOUS

SUCCEEDED + matching claim  -> REPLAY
CLAIMED + active match      -> IN_PROGRESS
AMBIGUOUS + matching claim  -> AMBIGUOUS
any state + changed intent  -> CONFLICT
```

## Vercel and static skill

`vercel.json` declares Fluid Compute and `iad1`; the Vercel project setting caps the root FastAPI function at 30 seconds. `.vercelignore` excludes tests, scripts, migrations, docs, caches, and root skill sources from the deployment upload and function bundle.

Vercel maps `public/skill.md` to `/skill.md` and adds:

```text
Content-Type: text/markdown; charset=utf-8
Cache-Control: public, max-age=0, must-revalidate
```

The generation script renders the root and public skill files from one template and asserts identical bytes. It obtains real production examples using randomized demo identifiers, keeps the execution token only in memory, resolves the operation, redacts the token from the captured claim, and refuses to write placeholders or a raw token.

## Liveness and readiness

- `/healthz` proves only that the function is running and returns no database status.
- `/readyz` runs bounded `SELECT 1` and returns a sanitized 503 if PostgreSQL is unavailable.

This split lets Vercel check process liveness without making every health request consume a database connection, while public verification can explicitly test readiness.

## Observability and failure behavior

Safe structured metadata may include request ID, route, operation ID, decision/state, attempt, latency, and status code. Logs must exclude raw tokens, intent, result, database URLs, request headers, and credentials.

Database timeouts and unavailable connections map to stable retryable errors. Unexpected invariant failures return a sanitized internal error and fail closed; they never synthesize an execution permission.

## Honest guarantee

> OnceGate coordinates retries and grants at most one active execution permission per stable business key. It detects conflicts, replays known results, and stops on uncertain outcomes. It does not make an arbitrary downstream API literally exactly-once.
