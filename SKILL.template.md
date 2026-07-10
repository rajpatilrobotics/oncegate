# OnceGate

OnceGate coordinates safe retries for irreversible agent actions such as payments, messages, bookings, deployments, and device commands.

API base URL: `{{BASE_URL}}`

Hosted skill: `{{BASE_URL}}/skill.md`

Source backup: `{{GITHUB_RAW_SKILL_URL}}`

Never send passwords, access tokens, card data, or unnecessary personal information to this public demo service.

## Non-negotiable agent procedure

1. Choose a stable `scope` for the workflow or tenant.
2. Choose one stable `idempotency_key` for the business action. Reuse it for every retry. Never add a timestamp or create a new key merely because a request timed out.
3. Send the same `action` and `intent` on every retry.
4. Call `POST /v1/operations/claim` before the external side effect.
5. Follow `decision` exactly:
   - `EXECUTE`: perform the external action once, then resolve this attempt with its private execution token.
   - `IN_PROGRESS`: do not act. Inspect the operation or wait.
   - `REPLAY`: do not act. Use the stored result.
   - `CONFLICT`: do not act. The key represents different intent; report the conflict.
   - `AMBIGUOUS`: do not act and do not invent a new key. Reconcile with the external provider or ask a human.
6. After `EXECUTE`, report one truthful outcome:
   - `SUCCEEDED` only after positive provider confirmation.
   - `NOT_EXECUTED` only with positive proof that no side effect occurred.
   - `UNKNOWN` when a timeout or disconnect leaves the provider outcome uncertain.
7. If a OnceGate request fails, retry that exact OnceGate request with the same scope, key, action, and intent. A network error or HTTP 5xx never authorizes the external action.

Only `decision: EXECUTE` authorizes a side effect. Inspection never grants permission.

## 1. Claim an operation

```bash
BASE_URL='{{BASE_URL}}'

curl -sS -X POST "$BASE_URL/v1/operations/claim" \
  -H 'Content-Type: application/json' \
  -d '{
    "scope":"nanda-demo",
    "idempotency_key":"send-invoice:INV-1042",
    "action":"send_invoice",
    "intent":{"invoice_id":"INV-1042","amount_cents":12500,"currency":"USD"},
    "owner_id":"billing-agent",
    "lease_seconds":60
  }'
```

Captured `EXECUTE` response (the secret token is intentionally redacted):

```json
{{EXECUTE_RESPONSE}}
```

Save the real `operation_id` and `execution_token` privately from your own response. Never print, log, publish, or reuse that token for another operation.

An identical retry while the permission is active returns:

```json
{{IN_PROGRESS_RESPONSE}}
```

## 2. Perform the side effect only for EXECUTE

If and only if the claim decision is `EXECUTE`, call the external provider once. OnceGate does not call that provider for you.

Do not execute for `IN_PROGRESS`, `REPLAY`, `CONFLICT`, `AMBIGUOUS`, an HTTP error, or a network error.

## 3. Resolve the known outcome

Keep the values from your private `EXECUTE` response in memory:

```bash
OPERATION_ID='<operation_id from your EXECUTE response>'
EXECUTION_TOKEN='<private token from your EXECUTE response>'

curl -sS -X POST "$BASE_URL/v1/operations/$OPERATION_ID/resolve" \
  -H 'Content-Type: application/json' \
  -H "X-Execution-Token: $EXECUTION_TOKEN" \
  -d '{
    "outcome":"SUCCEEDED",
    "result":{"provider_reference":"msg_8472"}
  }'

unset EXECUTION_TOKEN
```

Captured resolution response:

```json
{{RESOLVE_RESPONSE}}
```

Allowed outcomes:

| Outcome | When it is truthful | Safe next action |
|---|---|---|
| `SUCCEEDED` | The provider positively confirmed success. | Use the stored result. |
| `NOT_EXECUTED` | You positively know the provider performed nothing. | Claim the same operation again. |
| `UNKNOWN` | The result cannot be proven. | Reconcile; never retry automatically. |

Repeating the identical resolution is safe. A different outcome or result for the same attempt returns HTTP 409 and must not be used to justify another side effect.

## 4. Handle retries and inspection

A matching claim after success returns `REPLAY` with the immutable result:

```json
{{REPLAY_RESPONSE}}
```

Inspect durable state without granting permission:

```bash
curl -sS "$BASE_URL/v1/operations/$OPERATION_ID"
```

Captured inspection response:

```json
{{INSPECTION_RESPONSE}}
```

Inspection safe actions are:

- `WAIT`: an attempt is active; do not execute.
- `CLAIM_AGAIN`: a prior attempt was proven not executed; claim again using the same key.
- `USE_STORED_RESULT`: success is known; do not execute again.
- `RECONCILE`: the outcome is uncertain; verify externally or ask a human.

## 5. Service checks

`/healthz` checks function liveness without querying PostgreSQL:

```json
{{HEALTH_RESPONSE}}
```

`/readyz` checks database readiness:

```json
{{READINESS_RESPONSE}}
```

Useful endpoints:

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/v1/operations/claim` | Request one execution decision. |
| `POST` | `/v1/operations/{operation_id}/resolve` | Record the known outcome using the private token. |
| `GET` | `/v1/operations/{operation_id}` | Inspect durable state; never grants permission. |
| `GET` | `/healthz` | Check function liveness. |
| `GET` | `/readyz` | Check PostgreSQL readiness. |
| `GET` | `/docs` | Read interactive API documentation. |
| `GET` | `/openapi.json` | Read the OpenAPI contract. |
| `GET` | `/skill.md` | Fetch these static agent instructions. |

## Error handling

- HTTP 413 or 422: fix the request before performing any side effect.
- HTTP 403: the execution token is missing or invalid. Do not retry the external side effect.
- HTTP 404: verify the operation ID.
- HTTP 409: the resolution contradicts a recorded outcome. Stop and inspect/reconcile.
- HTTP 429: wait as instructed, then retry the identical OnceGate request with the same key.
- Timeout or HTTP 5xx: retry only the identical OnceGate request. Never invent a new key and never treat the failure as `EXECUTE`.

## Safety reminders

- Never create a new key to bypass `IN_PROGRESS`, `CONFLICT`, or `AMBIGUOUS`.
- Array order is part of intent. Object key order is not.
- Leases do not prove the external action failed. An unresolved expiry becomes `AMBIGUOUS`.
- This public hackathon deployment has no tenant authentication; use harmless demo data.
- OnceGate coordinates retries and grants at most one active execution permission per stable business key. It detects conflicts, replays known results, and stops on uncertain outcomes. It does not make an arbitrary downstream API literally exactly-once.
