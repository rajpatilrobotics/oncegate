# Prompt to paste into Codex Plan Mode

You are working in a new standalone repository for NandaHack Phase 2. The product is OnceGate, a safe-retry coordination service for irreversible AI-agent actions.

First, locate the repository root and read these files completely in this order:

1. `AGENTS.md`
2. `docs/PRD.md`
3. `docs/API.md`
4. `docs/ARCHITECTURE.md`
5. `docs/EVALS.md`
6. `TASKS.md`
7. `SKILL.template.md`

Then inspect the current repository state, installed tools, Git status, and available environment. Do not modify files during planning.

Prepare an implementation plan for a production-deployable but tightly scoped version of OnceGate. The plan must cover:

1. Exact repository structure and dependencies.
2. Contract-first tests and their expected fail-before behavior.
3. Canonical JSON fingerprinting.
4. PostgreSQL schema, unique constraints, attempt history, transactions, and row locks.
5. The complete claim decision state machine.
6. Token-protected, idempotent resolution.
7. FastAPI endpoints and stable error responses.
8. PostgreSQL concurrency testing with twenty simultaneous matching claims.
9. Vercel FastAPI Function and Neon PostgreSQL deployment configuration, with the function in `iad1`, the database in `aws-us-east-1`, Fluid Compute enabled, and no Docker or Railway configuration.
10. Hosted `SKILL.md` generation using real public responses after deployment.
11. Local and public smoke-test commands.
12. GitHub publication and deployment as later approval-gated steps.

Required product behavior:

- Exactly one concurrent matching claim receives `EXECUTE`.
- Active matching retries receive `IN_PROGRESS`.
- Completed matching retries receive `REPLAY` and the immutable result.
- Reusing the same scope and key with different intent receives `CONFLICT`.
- Expired or unknown attempts receive `AMBIGUOUS` and never auto-retry.
- Canonical-equivalent JSON gets the same fingerprint.
- External side effects are never executed by OnceGate itself.
- Product copy never claims literal exactly-once execution.

Keep the initial build focused. Do not propose a frontend dashboard, custom agent, SDK, OAuth system, real payment integration, multi-region design, or unrelated polish.

The initial hosted service and registry entry must be ready before 9:30 PM IST today. Prioritize correctness, agent usability, deployment, and the hosted skill.

In Plan Mode, return:

- assumptions and blockers;
- the proposed file list;
- the data model and state transitions;
- the precise test matrix;
- the implementation order;
- the deployment sequence;
- scope cuts if time becomes tight;
- external actions that will require explicit approval.

Do not implement, commit, push, create a repository, deploy, or submit anything until the plan is approved.
