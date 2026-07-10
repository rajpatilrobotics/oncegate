# OnceGate Product Requirements

## Product summary

OnceGate is a safety interlock for AI agent side effects.

Before an agent sends money, emails a customer, books travel, deploys software, or commands a device, it asks OnceGate whether that exact business operation is safe to execute. OnceGate coordinates retries, detects conflicting intent, replays completed results, and stops when the external outcome is uncertain.

Tagline: **Safe retries for irreversible agent actions.**

## Problem

Agents retry tool calls after timeouts, crashes, lost responses, and uncertain network failures. A blind retry can create a duplicate payment, booking, email, deployment, refund, or physical command.

Many downstream APIs do not provide a consistent idempotency interface. Even when one API does, an agent needs a predictable cross-domain procedure for deciding whether to execute, wait, replay a known result, or stop for reconciliation.

## Primary user

An autonomous agent that is about to invoke a tool which changes external state.

The hackathon judge uses a stock agent that receives only `SKILL.md`. The service must therefore be usable without private setup knowledge, a custom SDK, or human explanation.

## Value proposition

One short protocol gives an agent five deterministic decisions:

- `EXECUTE`: perform the external action once, then record its outcome.
- `IN_PROGRESS`: another execution permission is active, so do not act.
- `REPLAY`: the action already succeeded, so reuse the stored result.
- `CONFLICT`: the key was reused for different intent, so stop.
- `AMBIGUOUS`: the external outcome is unknown, so reconcile rather than retry.

## Goals

1. Prevent two concurrent retries from both receiving permission to execute.
2. Make retries deterministic across crashes and lost responses.
3. Detect accidental idempotency-key reuse with changed input.
4. Preserve successful results for replay.
5. Fail closed when the external outcome cannot be proven.
6. Be understandable and callable by a stock agent using only `SKILL.md`.
7. Provide real, public, copy-paste examples and clear limitations.

## Non-goals

- Executing the external payment, email, booking, deployment, or device command.
- Claiming literal exactly-once behavior across arbitrary third-party systems.
- Replacing downstream reconciliation or human review.
- Building a workflow engine, queue, scheduler, dashboard, or agent.
- Supporting multi-region active-active deployment in the hackathon version.
- Storing secrets or sensitive business payloads unnecessarily.

## Core workflow

1. The agent chooses a stable `scope` for its workflow or tenant.
2. The agent chooses one stable `idempotency_key` for the business action.
3. The agent sends the action and intent to the claim endpoint.
4. The agent follows the returned decision exactly.
5. Only after `EXECUTE`, the agent invokes the external side effect once.
6. The agent resolves the operation as `SUCCEEDED`, `NOT_EXECUTED`, or `UNKNOWN`.
7. All later retries reuse the same scope, key, action, and intent.

## Functional requirements

### Claims

- A new valid claim returns `EXECUTE`, a stable operation ID, an attempt number, a fingerprint, a lease expiry, and a one-time execution token.
- Only one concurrent claimant may receive `EXECUTE` for a scope and key.
- A matching claim with an unexpired active attempt returns `IN_PROGRESS`.
- A matching claim after success returns `REPLAY` and the original stored result.
- A matching claim after an unknown or expired attempt returns `AMBIGUOUS`.
- A changed action or intent for the same scope and key returns `CONFLICT`.

### Resolution

- `SUCCEEDED` stores an immutable result and causes future matching claims to return `REPLAY`.
- `NOT_EXECUTED` is allowed only when the caller positively knows the external action did not happen. It releases the operation so a later matching claim can receive a new execution permission and incremented attempt.
- `UNKNOWN` marks the operation ambiguous. Future claims must not return `EXECUTE` automatically.
- Resolution requires the execution token issued for that attempt.
- The same resolution can be retried safely. A contradictory resolution is rejected.

### Inspection

- A caller can retrieve an operation by its unguessable operation ID.
- Inspection never grants permission to perform a side effect.
- Execution tokens are never returned by inspection.

## Safety and privacy requirements

- Keys must not contain passwords, access tokens, card data, or unnecessary personal information.
- Intent and result bodies have strict size limits.
- Execution tokens are returned only once and stored only as hashes.
- Logs omit tokens and full payloads.
- The public hackathon deployment is explicitly a demo service without tenant authentication. Production authentication is a documented future requirement.

## Success measures

- Twenty simultaneous matching claims produce one `EXECUTE` and nineteen `IN_PROGRESS` decisions.
- A completed retry returns the exact stored result without granting execution.
- Changing one material field while reusing the key produces `CONFLICT`.
- Expiry without resolution produces `AMBIGUOUS`, not a new execution permission.
- State survives service restart.
- A stock agent can complete the golden workflow using only the hosted skill.
- The registry link checker reports `link responded`.

## Demo story

Use an invoice refund because the failure is immediately understandable:

1. Launch twenty concurrent claims for one refund.
2. Show one `EXECUTE` and nineteen safely blocked decisions.
3. Record a successful provider reference.
4. Retry and show `REPLAY` with the same reference.
5. Change the amount with the same key and show `CONFLICT`.
6. Simulate an accepted-then-timeout outcome and show `AMBIGUOUS`.

The headline evidence is: **20 retries, 1 execution permission, 19 safely blocked.**

## Competitive position

OnceGate is horizontal infrastructure. It is not another payment, escrow, identity, trust, or workflow product. It applies the same safety protocol to payments, email, bookings, deployments, IoT, robotics, and administrative changes.
