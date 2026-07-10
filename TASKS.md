# OnceGate Delivery Plan

Initial Phase 2 submission deadline: Friday, July 10, 2026 at 9:30 PM IST.

Phase 2 edits, video, and final form deadline: Saturday, July 11, 2026 at 11:30 PM IST.

## Gate 0: local contract and setup

- [x] Keep this as a standalone repository; do not modify NANDA Town.
- [x] Pin Python 3.12 and install only project-local dependencies with `uv`.
- [x] Confirm Vercel in `iad1` and Neon in `aws-us-east-1` as the deployment architecture.
- [x] Keep PostgreSQL as the sole correctness boundary; never use process memory or local files for coordination.
- [x] Keep placeholder URLs in both skill copies until a real production URL exists.

## Gate 1: core implementation

- [x] Implement strict request validation, canonical JSON, and SHA-256 fingerprints.
- [x] Add the tracked Alembic migration for operations and immutable attempt history.
- [x] Implement the transactional claim state machine with unique constraints and row locks.
- [x] Implement token-protected, idempotent resolution and safe inspection.
- [x] Add stable error responses and 32 KiB raw / 16 KiB canonical object limits.
- [x] Add `/healthz` for process liveness and bounded `/readyz` for database readiness.
- [x] Set `Cache-Control: no-store` on claim, resolve, and inspection responses.
- [x] Keep FastAPI docs and OpenAPI enabled with the stable error models.

## Gate 2: local verification

- [x] Run Ruff formatting and lint checks.
- [x] Run strict mypy checks.
- [x] Upgrade a clean PostgreSQL test database with Alembic and run `alembic check`.
- [x] Run the entire test suite against PostgreSQL.
- [x] Run twenty simultaneous matching claims: exactly one `EXECUTE`, nineteen `IN_PROGRESS`.
- [x] Resolve the winner and prove twenty later claims all return the same `REPLAY` result.
- [x] Prove `NOT_EXECUTED` permits exactly one next-attempt winner.
- [x] Prove state persists across application/engine recreation.
- [x] Verify `SKILL.md` and `public/skill.md` are byte-for-byte identical.
- [x] Run local HTTP smoke tests. Defer static `/skill.md` verification until Vercel linking is approved.
- [x] Inspect every untracked deliverable and scan for secrets, tokens, environment files, forbidden artifacts, caches, and local databases.

## Gate 3: approval-gated source and infrastructure

Each item requires explicit user approval before it is performed.

- [ ] Create public GitHub repository `rajpatilrobotics/oncegate`, commit verified files, and push.
- [ ] Create Neon project `oncegate` in `aws-us-east-1` through the connected Neon MCP; use the Marketplace integration only if MCP authentication fails.
- [ ] Capture the pooled runtime URL and direct migration URL without committing either value.
- [ ] Create and link Vercel project `oncegate` with one standard-size Fluid Compute function in `iad1`, capped at 30 seconds.
- [ ] After linking, use `vercel dev` to prove `/skill.md` is static and does not invoke FastAPI.
- [ ] Configure pooled `DATABASE_URL` and `PUBLIC_BASE_URL` for Preview and Production.
- [ ] Keep `DATABASE_URL_UNPOOLED` only in the approved migration environment.
- [ ] Disable Production Deployment Protection and verify anonymous access.
- [ ] Run the tracked migration once against the direct Neon URL and inspect the resulting schema.

## Gate 4: approval-gated preview and production

- [ ] Deploy a preview and verify every dynamic endpoint, `no-store` headers, and static `/skill.md`.
- [ ] Run the twenty-way concurrency proof against the preview.
- [ ] Promote only the verified preview to Production.
- [ ] Obtain explicit approval for harmless randomized Production writes used by capture, smoke, and concurrency scripts.
- [ ] Capture anonymous production responses without printing or persisting an execution token.
- [ ] Generate identical final `SKILL.md` and `public/skill.md` files from those responses.
- [ ] Review, commit, and push the skill update only after approval.
- [ ] Deploy another preview, verify it, and promote that exact deployment.
- [ ] Run live smoke and concurrency scripts using randomized scopes under that public-write approval.
- [ ] Verify a completed operation still returns `REPLAY` after redeployment and a later cold request.

## Gate 5: approval-gated submission

- [ ] Submit the production `/skill.md` URL through the official NandaHack skill form.
- [ ] Use GitHub username `rajpatilrobotics` and list all live endpoint URLs.
- [ ] Confirm the form reports `Saved`.
- [ ] Inspect the stored API record and confirm the registry card reports `link responded`.
- [ ] Save the record URL and screenshot without exposing private credentials.

## Go/no-go and fallback

- Target a verified Vercel preview by 8:00 PM IST.
- At 8:15 PM IST, require anonymous health/readiness, smoke, and twenty-way concurrency to pass.
- If Vercel + Neon has not passed, report the exact blocker and request explicit approval before considering Railway. Never switch automatically.
- Finish hosted skill and registry work by 9:00 PM IST; reserve 9:00–9:30 PM for recovery.

## Scope cuts if time is short

Never cut migrations, database locking/uniqueness, canonical fingerprints, claim/resolve/inspection, ambiguity handling, stable errors, PostgreSQL concurrency proof, static hosted skill, or registry reachability.

Cut first:

1. Extra README diagrams and examples.
2. GitHub Actions and coverage reporting.
3. Additional logging polish beyond safe metadata.
4. Extended failure-injection runs and video polish.

Do not add a dashboard, SDK, OAuth, rate limiting, CORS, custom domain, Docker, Railway configuration, or multi-region behavior to the initial submission.
