# OnceGate API Contract

This document is the authoritative public contract for version 1.

Development API base URL: `http://127.0.0.1:8000`

The production skill must use the real anonymous Vercel HTTPS URL. OnceGate coordinates permission; it never performs the downstream side effect.

## Common rules

- JSON request and response bodies use UTF-8.
- Domain decisions use HTTP 200 and a `decision` field.
- Claim, resolution, and inspection responses include `Cache-Control: no-store`.
- Timestamps use RFC 3339 UTC.
- Requests are strict: unknown fields and type coercion are rejected.
- POST bodies are limited to 32 KiB before JSON parsing.
- `intent` and resolution `result` must each be JSON objects no larger than 16,384 UTF-8 bytes after canonicalization. Empty objects are valid.
- NaN and Infinity are invalid JSON values.
- Execution tokens are bearer capabilities. They appear only in a new `EXECUTE` response, are stored only as SHA-256 digests, and must never be logged.

## Canonical fingerprint

Fingerprint exactly this object:

```json
{"action":"send_invoice","intent":{"amount_cents":12500,"currency":"USD","invoice_id":"INV-1042"}}
```

Rules:

1. Sort object keys recursively.
2. Preserve array order.
3. Use compact separators with no insignificant whitespace.
4. Encode as UTF-8 without ASCII escaping.
5. Reject non-finite numbers.
6. Calculate SHA-256 and format it as `sha256:<64 lowercase hexadecimal characters>`.

The example above produces:

```text
sha256:283fb6621e8634fe47c8940f0005474049970a61d061eb70b9c4d8f63054505b
```

`scope`, `idempotency_key`, `owner_id`, and `lease_seconds` are not fingerprint inputs. JSON numeric spelling is not normalized beyond parsing, so callers should reuse the same decoded values on retries.

## Decision model

| Decision | Meaning | Required agent behavior |
|---|---|---|
| `EXECUTE` | This attempt owns the only active execution permission. | Perform the action once, then resolve it. |
| `IN_PROGRESS` | A matching execution permission is active. | Do not act. Inspect or wait. |
| `REPLAY` | The operation already succeeded. | Do not act. Use `result`. |
| `CONFLICT` | The scope and key already represent different action or intent. | Do not act. Report the conflict. |
| `AMBIGUOUS` | The external outcome is not known. | Do not act. Reconcile externally or request human help. |

Only `EXECUTE` authorizes an external side effect. A timeout or infrastructure error is not authorization.

## POST /v1/operations/claim

Atomically claims one stable business operation.

### Request

```json
{
  "scope": "nanda-demo",
  "idempotency_key": "send-invoice:INV-1042",
  "action": "send_invoice",
  "intent": {
    "invoice_id": "INV-1042",
    "amount_cents": 12500,
    "currency": "USD"
  },
  "owner_id": "billing-agent",
  "lease_seconds": 60
}
```

Validation:

- `scope`: 3–100 characters matching `[A-Za-z0-9][A-Za-z0-9._:/-]*`.
- `idempotency_key`: 3–200 characters using the same safe character set.
- `action`: 1–100 printable characters with no leading/trailing whitespace or control characters.
- `intent`: required JSON object, maximum canonical size 16 KiB.
- `owner_id`: optional printable string, maximum 100 characters, no leading/trailing whitespace or control characters.
- `lease_seconds`: optional strict integer from 5 through 300; default 60. Booleans are not integers.

Never put credentials, card data, access tokens, or unnecessary personal data in these fields.

### Stable response shape

```json
{
  "operation_id": "op_example",
  "decision": "EXECUTE",
  "state": "CLAIMED",
  "attempt": 1,
  "fingerprint": "sha256:283fb6621e8634fe47c8940f0005474049970a61d061eb70b9c4d8f63054505b",
  "execution_token": "[returned only to this EXECUTE caller]",
  "lease_expires_at": "2026-07-10T12:01:00Z",
  "result": null,
  "instruction": "Perform the external action once, then resolve this attempt."
}
```

Response rules:

- `EXECUTE`: token and lease are present; result is null.
- `IN_PROGRESS`: the active lease is present; token and result are null.
- `REPLAY`: immutable success result is present; token and lease are null.
- `CONFLICT`: no token or result is disclosed. The existing operation is never mutated.
- `AMBIGUOUS`: no token or result is disclosed and a new attempt is not created.

Retries do not extend an active lease or replace its owner. Fingerprint mismatch takes precedence over the stored state, so a changed action or intent always returns `CONFLICT`.

## POST /v1/operations/{operation_id}/resolve

Records the known outcome for the attempt authorized by the token.

Header:

```text
X-Execution-Token: <token returned by EXECUTE>
```

Allowed bodies:

```json
{"outcome":"SUCCEEDED","result":{"provider_reference":"msg_8472"}}
```

```json
{"outcome":"NOT_EXECUTED","result":{"reason":"provider rejected before acceptance"}}
```

```json
{"outcome":"UNKNOWN","result":{"reason":"connection lost after request upload"}}
```

`result` is required and must be a JSON object within the canonical 16 KiB limit.

### Response

```json
{
  "operation_id": "op_example",
  "state": "SUCCEEDED",
  "attempt": 1,
  "safe_next_action": "USE_STORED_RESULT",
  "result": {"provider_reference":"msg_8472"},
  "instruction": "The operation is complete. Future matching claims will replay this result."
}
```

Safe next actions:

- `USE_STORED_RESULT` after `SUCCEEDED`.
- `CLAIM_AGAIN` after `NOT_EXECUTED`.
- `RECONCILE` after `UNKNOWN`.

An identical token/outcome/canonical-result retry returns the original response. A different result or outcome for an already resolved attempt returns HTTP 409 without mutation.

An unresolved expired attempt may still be resolved with its valid token when the caller later obtains positive evidence. `SUCCEEDED` records confirmed success, `NOT_EXECUTED` releases the operation, and `UNKNOWN` keeps it ambiguous. A prior explicit resolution cannot be overwritten.

## GET /v1/operations/{operation_id}

Returns durable state without granting execution permission.

```json
{
  "operation_id": "op_example",
  "scope": "nanda-demo",
  "idempotency_key": "send-invoice:INV-1042",
  "action": "send_invoice",
  "state": "SUCCEEDED",
  "attempt": 1,
  "fingerprint": "sha256:283fb6621e8634fe47c8940f0005474049970a61d061eb70b9c4d8f63054505b",
  "lease_expires_at": null,
  "result": {"provider_reference":"msg_8472"},
  "safe_next_action": "USE_STORED_RESULT"
}
```

Inspection never returns an execution token, owner, or full intent. Its safe actions are `WAIT`, `CLAIM_AGAIN`, `USE_STORED_RESULT`, and `RECONCILE`. Inspection may durably materialize an expired active attempt as `AMBIGUOUS`; it never creates a new attempt.

## GET /healthz

Lightweight function liveness. It deliberately does not query PostgreSQL.

```json
{"status":"ok","version":"1.0.0"}
```

## GET /readyz

Database readiness. It runs a bounded `SELECT 1` through the runtime pool.

```json
{"status":"ok","database":"reachable","version":"1.0.0"}
```

A database failure returns HTTP 503 with the stable `DATABASE_UNAVAILABLE` envelope and no connection details.

## GET /

Returns a small JSON manifest containing the service name/version, the honest guarantee, and links to `/docs`, `/openapi.json`, `/healthz`, `/readyz`, and `/skill.md`.

## GET /skill.md

Vercel serves `public/skill.md` as a static asset. It must not invoke FastAPI. The response headers are:

```text
Content-Type: text/markdown; charset=utf-8
Cache-Control: public, max-age=0, must-revalidate
```

The repository-root `SKILL.md` and `public/skill.md` must be byte-for-byte identical.

## Error schema

Every HTTP error uses exactly this envelope:

```json
{
  "error": {
    "code": "INVALID_EXECUTION_TOKEN",
    "message": "The execution token is invalid for this attempt.",
    "retryable": false
  }
}
```

| HTTP | Code | Stable message | Retryable |
|---:|---|---|---|
| 422 | `VALIDATION_ERROR` | `The request is invalid.` | false |
| 413 | `PAYLOAD_TOO_LARGE` | `The request payload exceeds the allowed size.` | false |
| 404 | `OPERATION_NOT_FOUND` | `The operation was not found.` | false |
| 404 | `ENDPOINT_NOT_FOUND` | `The requested endpoint was not found.` | false |
| 405 | `METHOD_NOT_ALLOWED` | `The HTTP method is not allowed for this endpoint.` | false |
| 403 | `INVALID_EXECUTION_TOKEN` | `The execution token is invalid for this attempt.` | false |
| 409 | `CONTRADICTORY_RESOLUTION` | `This attempt has already been resolved with a different outcome or result.` | false |
| 429 | `RATE_LIMITED` | `Too many requests. Retry the same OnceGate request later.` | true |
| 503 | `DATABASE_UNAVAILABLE` | `The database is temporarily unavailable.` | true |
| 500 | `INTERNAL_ERROR` | `The service could not safely complete the request.` | true |

Other framework-level HTTP failures use code `HTTP_ERROR` with the sanitized message `The HTTP request could not be completed.` Malformed JSON and non-UTF-8 JSON are normalized to the documented 422 validation error.

`RATE_LIMITED` is reserved for compatibility and is not emitted by the initial deployment. Infrastructure failures fail closed and never synthesize `EXECUTE`.
