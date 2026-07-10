# OnceGate Codex Instructions

## Mission

Build a small, reliable web service that helps AI agents retry irreversible actions without accidentally performing them twice.

The product promise is safe retry coordination. Never claim that OnceGate can guarantee literal exactly-once execution across arbitrary external systems.

## Read before editing

Read these files in order:

1. `AGENTS.md`
2. `docs/PRD.md`
3. `docs/API.md`
4. `docs/ARCHITECTURE.md`
5. `docs/EVALS.md`
6. `TASKS.md`
7. `SKILL.template.md`

If the files conflict, `docs/API.md` is the public contract and `docs/PRD.md` defines product intent.

## Non-negotiable behavior

- An agent may perform an external side effect only after `decision: EXECUTE`.
- Concurrent identical claims must produce exactly one `EXECUTE` decision.
- A matching active claim returns `IN_PROGRESS`.
- A matching completed claim returns `REPLAY` with the stored result.
- The same scope and idempotency key with different intent returns `CONFLICT`.
- An expired or explicitly unknown execution returns `AMBIGUOUS`. It must never automatically authorize another execution.
- Canonical-equivalent JSON objects must produce the same SHA-256 fingerprint.
- Array order remains significant. NaN and Infinity are rejected.
- Resolution requests are idempotent when their token, outcome, and result match.
- Persistent state must survive a process restart.

## Engineering constraints

- Build a standalone FastAPI service. Do not modify NANDA Town.
- Use PostgreSQL in production and enforce uniqueness in the database.
- Use transactions and row locking for decisions. Do not rely on an in-memory lock as the correctness boundary.
- Keep FastAPI OpenAPI docs enabled.
- Keep the dependency set small.
- Use UTC timestamps.
- Never log execution tokens or request secrets.
- Store only a SHA-256 hash of each execution token.
- Bound text lengths, JSON payload size, and lease duration.
- No dashboard, agent implementation, payment integration, OAuth system, SDK, or multi-region design in the initial version.

## Required endpoints

- `POST /v1/operations/claim`
- `POST /v1/operations/{operation_id}/resolve`
- `GET /v1/operations/{operation_id}`
- `GET /healthz`
- `GET /skill.md`
- `GET /` may return a small service manifest with links to docs and the skill.

## Quality gates

Before any deployment or publication:

- Run formatting and lint checks.
- Run type checking if configured.
- Run the entire automated test suite.
- Run the PostgreSQL concurrency test with at least 20 simultaneous identical claims.
- Run `git diff --check` and inspect the full diff.
- Verify no secrets, local database files, environment files, or generated caches are tracked.

Before hackathon submission:

- Test every endpoint on the public HTTPS URL.
- Fetch `/skill.md` from the public URL and confirm `Content-Type` is Markdown or plain text.
- Replace every placeholder in `SKILL.md` with the real base URL and real captured responses.
- Run the live smoke script twice with a fresh randomized scope.
- Confirm a service restart preserves a completed operation.
- Confirm the NANDA Town registry reports `link responded`.

## Git and external actions

- Do not commit, push, create a GitHub repository, deploy, or submit a registry entry until the user explicitly authorizes that step.
- When authorized, stage only intended files and report every external action.
- Never force-push or rewrite shared history.

## Definition of done

The initial version is done only when the public service, public source repository, hosted `SKILL.md`, live examples, concurrency evidence, and NANDA registry entry all work without help from the developer.
