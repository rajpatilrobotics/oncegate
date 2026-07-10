# OnceGate

**Safe retries for irreversible agent actions.**

OnceGate is a small coordination API for agents that are about to send money, email a customer, book travel, deploy software, or trigger another side effect. An agent claims one stable business operation, follows one of five decisions, and records the known outcome.

> OnceGate coordinates retries and grants at most one active execution permission per stable business key. It detects conflicts, replays known results, and stops on uncertain outcomes. It does not make an arbitrary downstream API literally exactly-once.

## Why it exists

Agents retry after timeouts, crashes, and lost responses. Retrying an irreversible tool call blindly can duplicate the action. OnceGate gives every retry the same small protocol:

| Decision | Agent behavior |
|---|---|
| `EXECUTE` | Perform the external action once, then resolve this attempt. |
| `IN_PROGRESS` | Do not act; another execution permission is active. |
| `REPLAY` | Do not act; use the stored successful result. |
| `CONFLICT` | Do not act; the stable key was reused for different intent. |
| `AMBIGUOUS` | Do not act; reconcile the external outcome or ask a human. |

OnceGate itself never calls the payment, email, booking, deployment, or device API.

## Architecture

```text
Agent -> anonymous Vercel HTTPS -> FastAPI Python Function (iad1)
                                      |
                                      v
                               Neon PostgreSQL (US East)

/skill.md -> Vercel static public/skill.md
```

PostgreSQL uniqueness, transactions, and row locks are the correctness boundary. Vercel function memory, warm instances, and local files are not coordination state. Runtime traffic uses a pooled Neon connection; approval-gated Alembic migrations use the direct connection.

See [API contract](docs/API.md), [architecture](docs/ARCHITECTURE.md), [evaluations](docs/EVALS.md), and [product requirements](docs/PRD.md).

## Requirements

- macOS or Linux
- Python 3.12
- [`uv`](https://docs.astral.sh/uv/)
- PostgreSQL 14 or newer for local development and tests
- Vercel CLI only when verifying static routing or performing an approved deployment

## Local setup

Install project-local dependencies and create isolated databases:

```bash
uv sync --locked --all-groups
createdb oncegate_dev
createdb oncegate_test
```

Copy `.env.example` to `.env` only for local use. Never commit `.env` or a database URL.

Apply the tracked schema using the direct migration URL:

```bash
DATABASE_URL_UNPOOLED='postgresql+psycopg:///oncegate_dev' \
  uv run alembic upgrade head
```

Start the dynamic FastAPI routes:

```bash
DATABASE_URL='postgresql+psycopg:///oncegate_dev' \
PUBLIC_BASE_URL='http://127.0.0.1:8000' \
  uv run uvicorn src.oncegate.main:app --host 127.0.0.1 --port 8000
```

Then inspect:

```bash
curl -fsS http://127.0.0.1:8000/healthz
curl -fsS http://127.0.0.1:8000/readyz
open http://127.0.0.1:8000/docs
uv run python scripts/live_smoke.py --base-url http://127.0.0.1:8000
```

`/skill.md` is deliberately not mounted in FastAPI. Vercel serves `public/skill.md` statically. `vercel dev` requires an approved project link, so defer this check until the Vercel resource/linking gate has been approved:

```bash
vercel dev
curl -i http://127.0.0.1:3000/skill.md
```

## API workflow

Choose one stable scope and idempotency key for the business action. Reuse both for every retry; never add a timestamp or make a new key after a timeout.

```bash
BASE_URL='http://127.0.0.1:8000'

curl -sS -X POST "$BASE_URL/v1/operations/claim" \
  -H 'Content-Type: application/json' \
  -d '{
    "scope":"demo",
    "idempotency_key":"refund:ORD-1042",
    "action":"refund_order",
    "intent":{"order_id":"ORD-1042","amount_cents":2500,"currency":"USD"},
    "owner_id":"demo-agent",
    "lease_seconds":60
  }'
```

Only a response containing `"decision":"EXECUTE"` authorizes the caller to perform the external action. Keep its execution token private. After the provider outcome is known, send the token in `X-Execution-Token` to:

```text
POST /v1/operations/{operation_id}/resolve
```

Use `SUCCEEDED` after positive confirmation, `NOT_EXECUTED` only after positive proof that nothing happened, and `UNKNOWN` when the external result cannot be proven. Inspection at `GET /v1/operations/{operation_id}` never grants permission.

The complete request, response, error, and size contract is in [docs/API.md](docs/API.md). Agent-facing instructions are in [SKILL.md](SKILL.md).

## Verification

Run the local quality gate:

```bash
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

Run the HTTP concurrency demonstration against a disposable local or explicitly approved public environment:

```bash
uv run python scripts/concurrency_demo.py \
  --base-url http://127.0.0.1:8000 \
  --claims 20
```

Expected headline: **20 matching retries, 1 `EXECUTE`, 19 `IN_PROGRESS`; after success, 20 `REPLAY`.** The script randomizes demo identifiers, never invokes a real side effect, and never prints execution tokens.

After public demo writes are explicitly approved, run the production gates with the canonical, non-redirecting origin:

```bash
BASE_URL='https://<real-production-domain>'
uv run python scripts/live_smoke.py --base-url "$BASE_URL" --check-skill
uv run python scripts/concurrency_demo.py --base-url "$BASE_URL" --claims 20
cmp SKILL.md public/skill.md
```

The live smoke verifies anonymous root, docs, OpenAPI, health, readiness, static skill safety/headers, all five decisions, inspection, resolution, and first/warm latency below 30 seconds. Both scripts refuse redirects so an execution token cannot be forwarded to another origin.

## Static skill generation

Before deployment, `SKILL.md` and `public/skill.md` are identical local-development instructions with synthetic, explicitly redacted examples. Their localhost/example URLs are a hard deployment blocker, not publishable output.

After a production URL exists and public demo writes are approved, generate real examples:

```bash
uv run python scripts/generate_skill.py \
  --base-url https://oncegate.example.vercel.app \
  --github-raw-url https://raw.githubusercontent.com/rajpatilrobotics/oncegate/main/SKILL.md
```

The generator:

- requires HTTPS;
- uses a randomized harmless demo operation;
- captures `EXECUTE`, `IN_PROGRESS`, resolution, inspection, and `REPLAY` responses;
- keeps the execution token only in memory and resolves it immediately;
- replaces the captured token with an explicit redaction;
- renders `SKILL.md` and `public/skill.md` from one template and verifies identical bytes;
- refuses to write unresolved placeholders, localhost URLs, or raw tokens.

Review both outputs before any commit or deployment.

## Vercel + Neon deployment sequence

External actions are intentionally approval-gated. After explicit approval:

1. Use the connected Neon MCP to create `oncegate` in `aws-us-east-1`; use the Vercel Neon Marketplace integration only if MCP authentication fails. Keep pooled and direct URLs secret.
2. Create/link Vercel, keep one standard-size function in `iad1`, enable Fluid Compute, cap it at 30 seconds, and reserve the production domain.
3. Configure pooled `DATABASE_URL` and `PUBLIC_BASE_URL` for Preview and Production.
4. Run Alembic once against `DATABASE_URL_UNPOOLED`; never run migrations in a function import, invocation, or build.
5. Verify a Preview anonymously, including twenty-way concurrency, before promotion.
6. After separate approval for harmless public writes, generate the final skill from real Production responses, review it, deploy through another verified Preview, then promote.
7. Confirm `/skill.md` is static Markdown and `SKILL.md` equals `public/skill.md` byte-for-byte.

Do not commit, push, create cloud resources, migrate Production, deploy, perform public demo writes, or submit to the NANDA registry without the user’s explicit approval for that step.

## Security and limitations

- The hackathon service has no tenant authentication. Use demo data only.
- Never put passwords, API tokens, card data, or unnecessary personal data in keys, intent, or result objects.
- Raw execution tokens are returned once and stored only as SHA-256 digests.
- Logs omit tokens and complete payloads.
- An expired or uncertain attempt becomes `AMBIGUOUS`; OnceGate never silently grants another execution permission.
- Downstream reconciliation remains necessary when the provider outcome is unknown.

## Repository map

```text
app.py                 Vercel ASGI entrypoint
src/oncegate/          FastAPI, validation, and transactional service
migrations/            approval-gated Alembic schema
tests/                 contract, state, migration, and PostgreSQL concurrency tests
scripts/               safe smoke, concurrency, and skill-generation tools
public/skill.md         Vercel static skill
SKILL.md                repository copy of the exact same skill
docs/                   product, API, architecture, and evaluation references
```
