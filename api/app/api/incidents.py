"""Endpoints de incidentes. La escritura la consume el sistema de alerting."""
from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Header, Path, Query, Response, status

from app.api.deps import OptionalTimeRange, PageSize, ReadDB, WriteDB
from app.core.cache import cache
from app.core.config import settings
from app.core.security import RequireReader, RequireWriter
from app.models.domain import IncidentSeverity, IncidentStatus
from app.schemas.common import CursorPagination, CursorResponse, Meta, SingleResponse
from app.schemas.incident import IncidentCreate, IncidentRead, IncidentUpdate
from app.services.events import IncidentService

router = APIRouter(prefix="/incidents", tags=["incidents"])


def _to_read(incident) -> IncidentRead:
    data = IncidentRead.model_validate(incident)
    data.duration_seconds = incident.duration_seconds
    return data


@router.get(
    "",
    response_model=CursorResponse[IncidentRead],
    summary="Listar incidentes",
    description="Serie temporal de incidentes con paginación por cursor.",
)
async def list_incidents(
    db: ReadDB,
    _: RequireReader,
    page_size: PageSize,
    time_range: OptionalTimeRange,
    service_id: Annotated[str | None, Query(max_length=64)] = None,
    severity: Annotated[IncidentSeverity | None, Query()] = None,
    status_filter: Annotated[IncidentStatus | None, Query(alias="status")] = None,
    cursor: Annotated[str | None, Query()] = None,
) -> CursorResponse[IncidentRead]:
    start, end = time_range
    rows, next_cursor, has_more = await IncidentService(db).list(
        service_id=service_id,
        severity=severity.value if severity else None,
        status=status_filter.value if status_filter else None,
        start=start,
        end=end,
        cursor=cursor,
        page_size=page_size,
    )
    return CursorResponse[IncidentRead](
        data=[_to_read(r) for r in rows],
        pagination=CursorPagination(
            next_cursor=next_cursor, has_more=has_more, page_size=page_size
        ),
        meta=Meta(),
    )


@router.post(
    "",
    response_model=SingleResponse[IncidentRead],
    status_code=status.HTTP_201_CREATED,
    summary="Abrir un incidente",
    description=(
        "Lo invoca el sistema de alerting (Alertmanager, PagerDuty). Requiere "
        "rol `writer` y soporta `Idempotency-Key`: un webhook que reintenta no "
        "debe abrir dos incidentes.\n\n"
        "Al crearse se busca automáticamente un deploy del mismo servicio en los "
        "30 minutos previos y se vincula en `related_deployment_id`."
    ),
)
async def create_incident(
    payload: IncidentCreate,
    db: WriteDB,
    _: RequireWriter,
    response: Response,
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> SingleResponse[IncidentRead]:
    incident, created = await IncidentService(db).create(payload, idempotency_key)
    if not created:
        response.status_code = status.HTTP_200_OK
        response.headers["X-Idempotent-Replay"] = "true"
    else:
        await cache.delete_prefix(f"avail:{payload.service_id}")
        await cache.delete_prefix("svc:list:")
    response.headers["Location"] = f"{settings.api_v1_prefix}/incidents/{incident.id}"
    return SingleResponse[IncidentRead](data=_to_read(incident))


@router.patch(
    "/{incident_id}",
    response_model=SingleResponse[IncidentRead],
    summary="Actualizar un incidente",
    description=(
        "Avanza el ciclo de vida del incidente. Las transiciones válidas son "
        "`open → mitigated → resolved`; no se puede retroceder ni reabrir un "
        "incidente resuelto (para eso se crea uno nuevo, así el uptime "
        "histórico no muta silenciosamente). Una transición inválida devuelve "
        "`409` con las transiciones permitidas en el cuerpo del error."
    ),
)
async def update_incident(
    incident_id: Annotated[str, Path(max_length=64)],
    payload: IncidentUpdate,
    db: WriteDB,
    _: RequireWriter,
) -> SingleResponse[IncidentRead]:
    incident = await IncidentService(db).update(incident_id, payload)
    # Resolver un incidente cambia el downtime del período: invalidamos.
    await cache.delete_prefix(f"avail:{incident.service_id}")
    await cache.delete_prefix("svc:list:")
    return SingleResponse[IncidentRead](data=_to_read(incident))
