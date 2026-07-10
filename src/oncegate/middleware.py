"""Small ASGI middleware enforcing OnceGate's HTTP safety boundaries."""

from __future__ import annotations

from typing import Final

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .errors import error_response, payload_too_large

MAX_REQUEST_BODY_BYTES: Final = 32 * 1024
OPERATIONS_PATH_PREFIX: Final = "/v1/operations/"


def _declared_content_length(scope: Scope) -> int | None:
    for name, value in scope.get("headers", []):
        if name.lower() != b"content-length":
            continue
        try:
            parsed = int(value)
        except ValueError:
            return None
        return parsed if parsed >= 0 else None
    return None


class RequestBodyLimitMiddleware:
    """Reject a request before JSON parsing once its raw body exceeds 32 KiB.

    The body is buffered only up to the configured limit. This avoids the
    unbounded allocation performed by calling ``Request.body()`` first while
    still replaying normal ASGI request messages unchanged to FastAPI.
    """

    def __init__(
        self,
        app: ASGIApp,
        max_body_bytes: int = MAX_REQUEST_BODY_BYTES,
    ) -> None:
        if max_body_bytes < 0:
            raise ValueError("max_body_bytes must be non-negative.")
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        declared_length = _declared_content_length(scope)
        if declared_length is not None and declared_length > self.max_body_bytes:
            await self._reject(scope, receive, send)
            return

        buffered: list[Message] = []
        received_bytes = 0

        while True:
            message = await receive()
            buffered.append(message)

            if message["type"] == "http.disconnect":
                break
            if message["type"] != "http.request":
                continue

            received_bytes += len(message.get("body", b""))
            if received_bytes > self.max_body_bytes:
                await self._reject(scope, receive, send)
                return
            if not message.get("more_body", False):
                break

        next_message = 0

        async def replay_receive() -> Message:
            nonlocal next_message
            if next_message < len(buffered):
                message = buffered[next_message]
                next_message += 1
                return message
            return await receive()

        await self.app(scope, replay_receive, send)

    @staticmethod
    async def _reject(scope: Scope, receive: Receive, send: Send) -> None:
        response = error_response(payload_too_large(), headers={"Cache-Control": "no-store"})
        await response(scope, receive, send)


class NoStoreMiddleware:
    """Prevent caches from storing claim, resolution, or inspection responses."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope.get("path", "").startswith(OPERATIONS_PATH_PREFIX):
            await self.app(scope, receive, send)
            return

        async def send_no_store(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_no_store)


# Alternate descriptive name retained for straightforward app integration.
RawBodyLimitMiddleware = RequestBodyLimitMiddleware
