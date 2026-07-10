"""Stable public error envelope and FastAPI exception handlers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import JSONResponse
from starlette.status import (
    HTTP_403_FORBIDDEN,
    HTTP_404_NOT_FOUND,
    HTTP_409_CONFLICT,
    HTTP_413_CONTENT_TOO_LARGE,
    HTTP_422_UNPROCESSABLE_CONTENT,
    HTTP_429_TOO_MANY_REQUESTS,
    HTTP_500_INTERNAL_SERVER_ERROR,
    HTTP_503_SERVICE_UNAVAILABLE,
)

from .canonical import CanonicalizationError, CanonicalPayloadTooLarge

VALIDATION_ERROR_MESSAGE: Final = "The request is invalid."
PAYLOAD_TOO_LARGE_MESSAGE: Final = "The request payload exceeds the allowed size."
OPERATION_NOT_FOUND_MESSAGE: Final = "The operation was not found."
INVALID_EXECUTION_TOKEN_MESSAGE: Final = "The execution token is invalid for this attempt."
CONTRADICTORY_RESOLUTION_MESSAGE: Final = (
    "This attempt has already been resolved with a different outcome or result."
)
RATE_LIMITED_MESSAGE: Final = "Too many requests. Retry the same OnceGate request later."
DATABASE_UNAVAILABLE_MESSAGE: Final = "The database is temporarily unavailable."
INTERNAL_ERROR_MESSAGE: Final = "The service could not safely complete the request."


class OnceGateError(Exception):
    """A domain-safe error whose fields may be returned to an API caller."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        retryable: bool,
    ) -> None:
        self.status_code = status_code
        self.code = code
        self.message = message
        self.retryable = retryable
        super().__init__(message)


# Compatibility name for code that describes these as domain errors.
DomainError = OnceGateError


def validation_error() -> OnceGateError:
    return OnceGateError(
        HTTP_422_UNPROCESSABLE_CONTENT,
        "VALIDATION_ERROR",
        VALIDATION_ERROR_MESSAGE,
        False,
    )


def payload_too_large() -> OnceGateError:
    return OnceGateError(
        HTTP_413_CONTENT_TOO_LARGE,
        "PAYLOAD_TOO_LARGE",
        PAYLOAD_TOO_LARGE_MESSAGE,
        False,
    )


def operation_not_found() -> OnceGateError:
    return OnceGateError(
        HTTP_404_NOT_FOUND,
        "OPERATION_NOT_FOUND",
        OPERATION_NOT_FOUND_MESSAGE,
        False,
    )


def endpoint_not_found() -> OnceGateError:
    return OnceGateError(
        HTTP_404_NOT_FOUND,
        "ENDPOINT_NOT_FOUND",
        "The requested endpoint was not found.",
        False,
    )


def method_not_allowed() -> OnceGateError:
    return OnceGateError(
        405,
        "METHOD_NOT_ALLOWED",
        "The HTTP method is not allowed for this endpoint.",
        False,
    )


def invalid_execution_token() -> OnceGateError:
    return OnceGateError(
        HTTP_403_FORBIDDEN,
        "INVALID_EXECUTION_TOKEN",
        INVALID_EXECUTION_TOKEN_MESSAGE,
        False,
    )


def contradictory_resolution() -> OnceGateError:
    return OnceGateError(
        HTTP_409_CONFLICT,
        "CONTRADICTORY_RESOLUTION",
        CONTRADICTORY_RESOLUTION_MESSAGE,
        False,
    )


def rate_limited() -> OnceGateError:
    """Reserved v1 error; the initial deployment does not rate-limit."""

    return OnceGateError(
        HTTP_429_TOO_MANY_REQUESTS,
        "RATE_LIMITED",
        RATE_LIMITED_MESSAGE,
        True,
    )


def database_unavailable() -> OnceGateError:
    return OnceGateError(
        HTTP_503_SERVICE_UNAVAILABLE,
        "DATABASE_UNAVAILABLE",
        DATABASE_UNAVAILABLE_MESSAGE,
        True,
    )


def internal_error() -> OnceGateError:
    return OnceGateError(
        HTTP_500_INTERNAL_SERVER_ERROR,
        "INTERNAL_ERROR",
        INTERNAL_ERROR_MESSAGE,
        True,
    )


def error_response(
    error: OnceGateError,
    *,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    """Render the sole public error shape without leaking exception details."""

    return JSONResponse(
        status_code=error.status_code,
        content={
            "error": {
                "code": error.code,
                "message": error.message,
                "retryable": error.retryable,
            }
        },
        headers=headers,
    )


def _contains_payload_too_large(validation: RequestValidationError) -> bool:
    for item in validation.errors():
        context: Any = item.get("ctx")
        if isinstance(context, Mapping) and isinstance(
            context.get("error"), CanonicalPayloadTooLarge
        ):
            return True
    return False


async def oncegate_exception_handler(_request: Request, exc: OnceGateError) -> JSONResponse:
    return error_response(exc)


async def request_validation_exception_handler(
    _request: Request,
    exc: RequestValidationError,
) -> JSONResponse:
    if _contains_payload_too_large(exc):
        return error_response(payload_too_large())
    return error_response(validation_error())


async def http_exception_handler(
    _request: Request,
    exc: StarletteHTTPException,
) -> JSONResponse:
    # Starlette can raise 400 before Pydantic sees malformed UTF-8 JSON. Keep
    # it in the same stable validation contract as other malformed bodies.
    if exc.status_code == 400:
        return error_response(validation_error())
    if exc.status_code == HTTP_404_NOT_FOUND:
        return error_response(endpoint_not_found())
    if exc.status_code == 405:
        return error_response(method_not_allowed(), headers=exc.headers)
    return error_response(
        OnceGateError(
            exc.status_code,
            "HTTP_ERROR",
            "The HTTP request could not be completed.",
            False,
        ),
        headers=exc.headers,
    )


async def canonical_payload_exception_handler(
    _request: Request,
    _exc: CanonicalPayloadTooLarge,
) -> JSONResponse:
    return error_response(payload_too_large())


async def canonicalization_exception_handler(
    _request: Request,
    _exc: CanonicalizationError,
) -> JSONResponse:
    return error_response(validation_error())


async def unhandled_exception_handler(_request: Request, _exc: Exception) -> JSONResponse:
    # Do not interpolate the exception: it may contain an execution token or a
    # request fragment. Platform error reporting can still record the status.
    return error_response(internal_error())


def register_exception_handlers(app: FastAPI) -> None:
    """Install stable handlers in most-specific to most-general order."""

    # Starlette's public handler type is intentionally broader than its
    # exception-specific runtime dispatch, so static typing needs narrowing.
    app.add_exception_handler(
        OnceGateError,
        oncegate_exception_handler,  # type: ignore[arg-type]
    )
    app.add_exception_handler(
        RequestValidationError,
        request_validation_exception_handler,  # type: ignore[arg-type]
    )
    app.add_exception_handler(
        StarletteHTTPException,
        http_exception_handler,  # type: ignore[arg-type]
    )
    app.add_exception_handler(
        CanonicalPayloadTooLarge,
        canonical_payload_exception_handler,  # type: ignore[arg-type]
    )
    app.add_exception_handler(
        CanonicalizationError,
        canonicalization_exception_handler,  # type: ignore[arg-type]
    )
    app.add_exception_handler(Exception, unhandled_exception_handler)
