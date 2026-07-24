"""Errores de dominio + handlers RFC 7807 (application/problem+json)."""
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

PROBLEM_BASE = "https://api.infra-metrics.internal/errors"
CONTENT_TYPE = "application/problem+json"


class APIError(Exception):
    """Base de todos los errores de dominio."""

    status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    error_type: str = "internal-error"
    title: str = "Internal server error"

    def __init__(self, detail: str, extra: dict[str, Any] | None = None) -> None:
        self.detail = detail
        self.extra = extra or {}
        super().__init__(detail)


class NotFoundError(APIError):
    status_code = status.HTTP_404_NOT_FOUND
    error_type = "not-found"
    title = "Resource not found"


class ValidationError(APIError):
    status_code = status.HTTP_400_BAD_REQUEST
    error_type = "validation-error"
    title = "Invalid request"


class InvalidTimeRangeError(APIError):
    status_code = status.HTTP_400_BAD_REQUEST
    error_type = "invalid-time-range"
    title = "Invalid time range"


class ConflictError(APIError):
    status_code = status.HTTP_409_CONFLICT
    error_type = "conflict"
    title = "State conflict"


class InvalidStateTransitionError(ConflictError):
    error_type = "invalid-state-transition"
    title = "Invalid state transition"


class UnauthorizedError(APIError):
    status_code = status.HTTP_401_UNAUTHORIZED
    error_type = "unauthorized"
    title = "Authentication required"


class ForbiddenError(APIError):
    status_code = status.HTTP_403_FORBIDDEN
    error_type = "forbidden"
    title = "Insufficient permissions"


class RateLimitError(APIError):
    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    error_type = "rate-limit-exceeded"
    title = "Rate limit exceeded"


class DependencyUnavailableError(APIError):
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    error_type = "dependency-unavailable"
    title = "Dependency unavailable"


def _trace_id(request: Request) -> str:
    return getattr(request.state, "trace_id", "unknown")


def _problem(
    request: Request,
    *,
    status_code: int,
    error_type: str,
    title: str,
    detail: str,
    extra: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    body: dict[str, Any] = {
        "type": f"{PROBLEM_BASE}/{error_type}",
        "title": title,
        "status": status_code,
        "detail": detail,
        "instance": request.url.path,
        "trace_id": _trace_id(request),
    }
    if extra:
        body.update(extra)
    return JSONResponse(
        status_code=status_code,
        content=body,
        media_type=CONTENT_TYPE,
        headers=headers,
    )


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(APIError)
    async def _api_error(request: Request, exc: APIError) -> JSONResponse:
        headers = None
        if isinstance(exc, RateLimitError):
            headers = {"Retry-After": str(exc.extra.get("retry_after", 60))}
        return _problem(
            request,
            status_code=exc.status_code,
            error_type=exc.error_type,
            title=exc.title,
            detail=exc.detail,
            extra=exc.extra,
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {
                "field": ".".join(str(p) for p in e["loc"][1:]) or str(e["loc"][0]),
                "message": e["msg"],
            }
            for e in exc.errors()
        ]
        return _problem(
            request,
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            error_type="unprocessable-entity",
            title="Request body or parameters failed validation",
            detail=f"{len(errors)} campo(s) inválido(s)",
            extra={"errors": errors},
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return _problem(
            request,
            status_code=exc.status_code,
            error_type="http-error",
            title=str(exc.detail),
            detail=str(exc.detail),
        )

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        # No filtramos el mensaje interno al cliente: solo el trace_id.
        return _problem(
            request,
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            error_type="internal-error",
            title="Internal server error",
            detail="Ocurrió un error inesperado. Usá el trace_id para el diagnóstico.",
        )
