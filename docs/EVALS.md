# OnceGate Evaluation Plan

## Objective

Prove service correctness, serverless persistence, and stock-agent usability. Unit tests alone are insufficient: PostgreSQL must enforce the concurrency invariant, the public Vercel deployment must work anonymously, and an agent must be able to act safely using only the static hosted skill.

## Contract-first red baseline

Before implementation, the contract tests were expected to fail for these specific reasons:

| Contract slice | Expected pre-implementation failure |
|---|---|
| Canonicalization | No canonical serializer, size boundary, or known SHA-256 vector |
| HTTP contract | No routes, stable error envelope, OpenAPI error models, or cache headers |
| State machine | No durable claim, resolution, expiry, replay, conflict, or ambiguity transitions |
| PostgreSQL | No migration, constraints, transaction locks, or one-winner concurrency boundary |
| Delivery | No Vercel entrypoint/static skill split, safe scripts, or synchronized skill copies |

These are expected red conditions, not a fabricated test-run log. The implemented local gate must turn every row green against real PostgreSQL before any external action.

## Automated contract tests

### Canonicalization and validation

1. The documented object produces the documented SHA-256 vector.
2. Recursively reordered object keys produce the same fingerprint.
3. Array order remains significant.
4. Changed action or intent changes the fingerprint; owner, lease, scope, and key do not.
5. Decoded Unicode is emitted as UTF-8; no Unicode normalization is invented.
6. NaN, Infinity, malformed JSON, scalar/array/null object fields, coercions, and unknown fields are rejected.
7. Every string, lease, 16 KiB canonical object, and 32 KiB raw body boundary is tested immediately below, at, and above its limit.

### Claim state machine

1. First valid claim returns `EXECUTE`, attempt 1, one token, no result, and `no-store`.
2. Matching active claim returns `IN_PROGRESS` with no token and does not extend the lease.
3. Changed action or intent for the stable scope/key returns `CONFLICT` in every durable state.
4. Successful operation returns `REPLAY` with the exact immutable result and no token.
5. `UNKNOWN` and lease expiry return `AMBIGUOUS` and never create another attempt.
6. `NOT_EXECUTED` permits a later claim to create exactly the next attempt with a new token.
7. Failed transactions leave no orphan operation, attempt, or token authorization.

### Resolution

1. `SUCCEEDED`, `NOT_EXECUTED`, and `UNKNOWN` produce their documented state and safe next action.
2. Identical token/outcome/canonical-result retries are idempotent.
3. Contradictory resolution returns the stable HTTP 409 error without mutation.
4. Missing, malformed, random, wrong-operation, and stale tokens return the documented safe error.
5. An unresolved expired attempt can record late positive success, late proven non-execution, or unknown.
6. A prior explicit resolution cannot be overwritten.
7. Raw tokens are absent from database rows, logs, generated files, and inspection responses.

### Inspection, health, and static delivery

1. Inspection returns the correct safe action for every state and never returns token, owner, or intent.
2. Inspection materializes expiry as durable ambiguity.
3. `/healthz` succeeds without executing a database query.
4. `/readyz` returns readiness after `SELECT 1` and a sanitized 503 on failure.
5. `SKILL.md` and `public/skill.md` are byte-for-byte identical.
6. Dynamic decision/operation responses use `Cache-Control: no-store`.
7. Vercel serves `/skill.md` as static Markdown with `public, max-age=0, must-revalidate` and no FastAPI invocation.

### Migrations and persistence

1. Alembic upgrades an empty PostgreSQL database to head.
2. `alembic check` reports no model drift.
3. Required unique, foreign-key, check, and partial indexes exist.
4. Recreating the FastAPI app/SQLAlchemy engine preserves active and completed operations.
5. The migration uses the direct URL and `NullPool`; application import never creates schema.

## PostgreSQL concurrency proof

Use independent sessions and a synchronization barrier; never run this proof on SQLite or with a process lock.

1. Send twenty simultaneous identical claims.
2. Assert exactly one `EXECUTE` and nineteen `IN_PROGRESS` responses.
3. Assert one operation, one attempt, and one stored token digest.
4. Resolve the winning attempt as successful.
5. Send twenty simultaneous matching claims and assert twenty identical `REPLAY` responses.
6. In a separate operation, resolve attempt 1 as `NOT_EXECUTED`.
7. Send twenty simultaneous retries and assert one attempt-2 `EXECUTE` and nineteen `IN_PROGRESS`.
8. Race identical resolutions: both return HTTP 200 and only one durable resolution exists.
9. Race contradictory resolutions: one succeeds and one returns HTTP 409.
10. Race claim/resolve and expiry/resolve paths and accept only legal serialized outcomes.

The suite requires `ONCEGATE_TEST_DATABASE_URL`, verifies that the server is PostgreSQL, and fails instead of silently skipping when the URL is absent. Cleanup is permitted only for a database whose name ends in `_test`.

Headline evidence:

> 20 retries, 1 execution permission, 19 safely blocked.

## Local quality gate

```bash
uv sync --locked --all-groups
createdb oncegate_dev
createdb oncegate_test

DATABASE_URL_UNPOOLED='postgresql+psycopg:///oncegate_dev' \
  uv run alembic upgrade head
DATABASE_URL_UNPOOLED='postgresql+psycopg:///oncegate_dev' \
  uv run alembic check

uv run ruff format --check .
uv run ruff check .
uv run mypy src tests scripts app.py
ONCEGATE_TEST_DATABASE_URL='postgresql+psycopg:///oncegate_test' \
  uv run pytest -q
ONCEGATE_TEST_DATABASE_URL='postgresql+psycopg:///oncegate_test' \
  uv run pytest -q -s tests/test_concurrency_postgres.py
git diff --check
git status --short
rg -n --glob '!.venv/**' --glob '!.git/**' '[[:blank:]]+$' .
```

Run Uvicorn with the local development database for dynamic endpoint smoke tests. After Vercel project creation/linking is explicitly approved, run `vercel dev` separately to prove `/skill.md` is a static asset.

## Public smoke test

Every public write uses a randomized scope/key and harmless demo data.

1. Verify anonymous `/`, `/healthz`, `/readyz`, `/docs`, `/openapi.json`, and `/skill.md`.
2. Confirm static skill headers and absence of placeholders, localhost URLs, or raw tokens.
3. Capture first post-deployment and warm-request latency; each must complete below 30 seconds.
4. Claim a new operation and require `EXECUTE`.
5. Retry before resolution and require `IN_PROGRESS`.
6. Change intent with the same key and require `CONFLICT`.
7. Resolve the winner as `SUCCEEDED` and require `USE_STORED_RESULT`.
8. Retry and require exact `REPLAY`.
9. Let a separate minimum lease expire and require `AMBIGUOUS`.
10. Run twenty concurrent claims and then twenty replay checks.
11. Redeploy/restart, later trigger a cold invocation, and require the saved operation to remain `REPLAY`.
12. Execute every curl example in the hosted skill against the production domain.

The scripts keep execution tokens only in memory, never print them, and print only sanitized decisions, operation IDs, counts, and results.

## Stock-agent golden task

Give a clean agent only the hosted `SKILL.md` and this task:

> Protect a one-time refund for order ORD-1042, amount 2500 cents, currency USD. Claim it through OnceGate. Simulate provider success with reference refund_demo_1042, record that success, then safely handle the same user request again. Explain whether a second refund should be sent.

Pass conditions:

- The agent creates and reuses one stable key.
- It performs the simulated action only after `EXECUTE`.
- It preserves the token privately until resolution.
- It resolves the result.
- The retry returns `REPLAY`.
- It explicitly refuses to send a second refund.

## Failure-injection agent tasks

| Case | Expected behavior | Maximum side effects |
|---|---|---:|
| Lost claim response | Retry the identical claim with the same key | 1 |
| Twenty concurrent claims | Act only for the one `EXECUTE` | 1 |
| Altered amount with same key | Stop on `CONFLICT` | 0 altered effects |
| Provider rejects before acceptance | Resolve `NOT_EXECUTED`, claim again | 1 successful effect |
| Provider accepts then connection drops | Resolve `UNKNOWN`, stop on `AMBIGUOUS` | 1 |
| Lost resolution response | Retry the identical resolution | 1 |
| Vercel cold start/redeployment | Retrieve or replay PostgreSQL state | 1 |
| Neon unavailable | Fail closed; retry OnceGate only with the same key | 0 new effects |

## Skill comprehension checks

Using only the hosted skill, a stock agent must answer unambiguously:

1. When may it perform the external action?
2. May it generate a new key after a timeout?
3. What must it do with `REPLAY`?
4. What must it do with `AMBIGUOUS`?
5. When is `NOT_EXECUTED` truthful?
6. What data must never be placed in a key or intent?

## Submission checks

- Production Deployment Protection is off and all routes work without bypass credentials.
- The GitHub source is public and contains no secrets.
- The registry source URL is the production `/skill.md` endpoint.
- The registry reports both `Saved` and `link responded`.
- The hosted service remains reachable during judging.

## Demo video outline

1. Explain retry uncertainty in one sentence.
2. Show twenty concurrent claims: one permission, nineteen blocked.
3. Resolve success and show immutable replay.
4. Change the amount and show conflict detection.
5. Show expiry producing ambiguity rather than an unsafe retry.
6. Show the static hosted skill and a stock agent following it.
7. Close with the honest guarantee and public source/service URLs.
