"""Endpoints de deployments. La escritura la consume el pipeline de CI/CD."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, Query, Response, status

from app.api.deps import OptionalTimeRange, PageSize, ReadDB, WriteDB
from app.core.cache import cache
from app.core.config import settings
from app.core.security import RequireReader, RequireWriter
from app.models.domain import DeploymentStatus
from app.schemas.common import CursorPagination, CursorResponse, Meta, SingleResponse
from app.schemas.deployment import DeploymentCreate, DeploymentRead
from app.services.events import DeploymentService

router = APIRouter(prefix="/deployments", tags=["deployments"])


@router.get(
    "",
    response_model=CursorResponse[DeploymentRead],
    summary="Listar deployments",
    description=(
        "Serie temporal de deploys, más recientes primero.\n\n"
        "Usa **paginación por cursor** (keyset) y no offset: es una tabla que "
        "crece indefinidamente, y un `OFFSET 250000` obligaría a Postgres a "
        "escanear y descartar esas filas en cada request."
    ),
)
async def list_deployments(
    db: ReadDB,
    _: RequireReader,
    page_size: PageSize,
    time_range: OptionalTimeRange,
    service_id: Annotated[str | None, Query(max_length=64)] = None,
    status_filter: Annotated[DeploymentStatus | None, Query(alias="status")] = None,
    environment: Annotated[str | None, Query(max_length=32)] = None,
    cursor: Annotated[str | None, Query(description="Cursor opaco de la página previa")] = None,
) -> CursorResponse[DeploymentRead]:
    start, end = time_range
    rows, next_cursor, has_more = await DeploymentService(db).list(
        service_id=service_id,
        status=status_filter.value if status_filter else None,
        environment=environment,
        start=start,
        end=end,
        cursor=cursor,
        page_size=page_size,
    )
    return CursorResponse[DeploymentRead](
        data=[DeploymentRead.model_validate(r) for r in rows],
        pagination=CursorPagination(
            next_cursor=next_cursor, has_more=has_more, page_size=page_size
        ),
        meta=Meta(),
    )


@router.post(
    "",
    response_model=SingleResponse[DeploymentRead],
    status_code=status.HTTP_201_CREATED,
    summary="Registrar un deployment",
    description=(
        "Lo invoca el pipeline de CI/CD al terminar un deploy. Requiere rol "
        "`writer`.\n\n"
        "**Idempotencia**: mandá el header `Idempotency-Key`. Un reintento del "
        "pipeline devuelve el registro original con `200` en vez de duplicarlo. "
        "Además existe una unique constraint natural sobre "
        "`(service_id, commit_sha, environment)` que cubre a los clientes que "
        "no mandan el header."
    ),
)
async def create_deployment(
    payload: DeploymentCreate,
    db: WriteDB,
    _: RequireWriter,
    response: Response,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> SingleResponse[DeploymentRead]:
    deployment, created = await DeploymentService(db).create(payload, idempotency_key)

    if not created:
        response.status_code = status.HTTP_200_OK
        response.headers["X-Idempotent-Replay"] = "true"
    else:
        # El nuevo deploy cambia el detalle del servicio y su timeline.
        await cache.delete_prefix(f"svc:detail:{payload.service_id}")
        await cache.delete_prefix(f"avail:{payload.service_id}")

    response.headers["Location"] = f"{settings.api_v1_prefix}/deployments/{deployment.id}"
    return SingleResponse[DeploymentRead](data=DeploymentRead.model_validate(deployment))
