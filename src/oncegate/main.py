"""FastAPI application for OnceGate."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from . import __version__
from .config import get_settings
from .db import apply_transaction_timeouts, get_session
from .errors import database_unavailable, error_response, register_exception_handlers
from .middleware import NoStoreMiddleware, RequestBodyLimitMiddleware
from .schemas import (
    ClaimRequest,
    ClaimResponse,
    ErrorResponse,
    HealthResponse,
    ManifestResponse,
    OperationResponse,
    ReadinessResponse,
    ResolveRequest,
    ResolveResponse,
)
from .service import claim_operation, inspect_operation, resolve_operation


def _error_responses(*status_codes: int) -> dict[int | str, dict[str, Any]]:
    return {
        status_code: {"model": ErrorResponse, "description": "Stable OnceGate error"}
        for status_code in status_codes
    }


app = FastAPI(
    title="OnceGate",
    version=__version__,
    description="Safe retry coordination for irreversible AI-agent actions.",
)
app.add_middleware(NoStoreMiddleware)
app.add_middleware(RequestBodyLimitMiddleware, max_body_bytes=32 * 1024)
register_exception_handlers(app)


@app.exception_handler(SQLAlchemyError)
async def database_error_handler(request: Request, exc: SQLAlchemyError) -> JSONResponse:
    del request, exc
    return error_response(database_unavailable())


@app.get("/", response_model=ManifestResponse, responses=_error_responses(500))
async def manifest() -> ManifestResponse:
    settings = get_settings()
    base_url = settings.public_base_url.rstrip("/")
    return ManifestResponse(
        service="OnceGate",
        version=__version__,
        description="Safe retry coordination for irreversible AI-agent actions.",
        guarantee=(
            "OnceGate grants at most one active execution permission per stable business key. "
            "It does not make an arbitrary downstream API literally exactly-once."
        ),
        docs_url=f"{base_url}/docs",
        openapi_url=f"{base_url}/openapi.json",
        skill_url=f"{base_url}/skill.md",
        health_url=f"{base_url}/healthz",
        readiness_url=f"{base_url}/readyz",
    )


@app.get("/healthz", response_model=HealthResponse, responses=_error_responses(500))
async def health() -> HealthResponse:
    return HealthResponse(status="ok", version=__version__)


@app.get("/readyz", response_model=ReadinessResponse, responses=_error_responses(500, 503))
async def readiness(session: Annotated[AsyncSession, Depends(get_session)]) -> ReadinessResponse:
    async with session.begin():
        await apply_transaction_timeouts(session)
        await session.execute(text("SELECT 1"))
    return ReadinessResponse(status="ok", database="reachable", version=__version__)


@app.post(
    "/v1/operations/claim",
    response_model=ClaimResponse,
    responses=_error_responses(413, 422, 500, 503),
)
async def claim(
    body: ClaimRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ClaimResponse:
    return await claim_operation(session, body)


@app.post(
    "/v1/operations/{operation_id}/resolve",
    response_model=ResolveResponse,
    responses=_error_responses(403, 404, 409, 413, 422, 500, 503),
)
async def resolve(
    operation_id: str,
    body: ResolveRequest,
    session: Annotated[AsyncSession, Depends(get_session)],
    execution_token: Annotated[str | None, Header(alias="X-Execution-Token")] = None,
) -> ResolveResponse:
    return await resolve_operation(session, operation_id, execution_token, body)


@app.get(
    "/v1/operations/{operation_id}",
    response_model=OperationResponse,
    responses=_error_responses(404, 500, 503),
)
async def inspect(
    operation_id: str,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> OperationResponse:
    return await inspect_operation(session, operation_id)
