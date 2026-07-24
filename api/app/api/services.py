"""Endpoints del catálogo de servicios, disponibilidad y timeline."""
from __future__ import annotations

import math
from typing import Annotated

from fastapi import APIRouter, Path, Query, Response, status

from app.api.deps import PageSize, ReadDB, TimeRange, WriteDB
from app.core.cache import cache, make_key
from app.core.config import settings
from app.core.observability import (
    availability_computations_total,
    cache_operations_total,
)
from app.core.security import RequireAdmin, RequireReader
from app.models.domain import ServiceStatus, ServiceTier
from app.schemas.availability import (
    AvailabilityEnvelope,
    AvailabilityMeta,
    AvailabilityResponse,
    Granularity,
)
from app.schemas.common import (
    Meta,
    OffsetPagination,
    PagedResponse,
    SingleResponse,
)
from app.schemas.service import (
    DeploymentSummary,
    IncidentSummary,
    ServiceCreate,
    ServiceDetail,
    ServiceRead,
)
from app.schemas.timeline import TimelineEnvelope
from app.services.availability import AvailabilityService
from app.services.catalog import CatalogService

router = APIRouter(prefix="/services", tags=["services"])

ServiceId = Annotated[str, Path(description="Identificador del servicio", max_length=64)]


@router.get(
    "",
    response_model=PagedResponse[ServiceRead],
    summary="Listar servicios",
    description=(
        "Catálogo de servicios con filtros por equipo, criticidad y estado. "
        "Usa paginación por offset: el catálogo es un set acotado y estable, "
        "donde saltar a una página concreta es un caso de uso real."
    ),
)
async def list_services(
    db: ReadDB,
    _: RequireReader,
    page_size: PageSize,
    team: Annotated[str | None, Query(max_length=64)] = None,
    tier: Annotated[ServiceTier | None, Query()] = None,
    status_filter: Annotated[ServiceStatus | None, Query(alias="status")] = None,
    page: Annotated[int, Query(ge=1)] = 1,
) -> PagedResponse[ServiceRead]:
    cache_key = make_key("svc:list", team, tier, status_filter, page, page_size)
    if cached := await cache.get(cache_key):
        cache_operations_total.labels("get", "hit").inc()
        return PagedResponse[ServiceRead].model_validate(cached)
    cache_operations_total.labels("get", "miss").inc()

    rows, total = await CatalogService(db).list(
        team=team,
        tier=tier.value if tier else None,
        status=status_filter.value if status_filter else None,
        page=page,
        page_size=page_size,
    )
    payload = PagedResponse[ServiceRead](
        data=[ServiceRead.model_validate(r) for r in rows],
        pagination=OffsetPagination(
            page=page,
            page_size=page_size,
            total=total,
            total_pages=math.ceil(total / page_size) if page_size else 0,
        ),
        meta=Meta(),
    )
    await cache.set(cache_key, payload.model_dump(mode="json"), settings.cache_ttl_catalog)
    return payload


@router.post(
    "",
    response_model=SingleResponse[ServiceRead],
    status_code=status.HTTP_201_CREATED,
    summary="Registrar un servicio",
    description="Alta en el catálogo. Requiere rol admin: no es un evento de máquina.",
)
async def create_service(
    payload: ServiceCreate,
    db: WriteDB,
    _: RequireAdmin,
    response: Response,
) -> SingleResponse[ServiceRead]:
    service = await CatalogService(db).create(payload)
    await cache.delete_prefix("svc:list:")
    response.headers["Location"] = f"{settings.api_v1_prefix}/services/{service.id}"
    return SingleResponse[ServiceRead](data=ServiceRead.model_validate(service))


@router.get(
    "/{service_id}",
    response_model=SingleResponse[ServiceDetail],
    summary="Detalle de un servicio",
    description=(
        "Devuelve el servicio junto con su último deploy, incidentes abiertos "
        "y uptime de 30 días. Es deliberadamente denormalizado: el consumidor "
        "típico necesita las tres cosas y forzarlo a tres llamadas sería peor."
    ),
)
async def get_service(
    service_id: ServiceId,
    db: ReadDB,
    _: RequireReader,
) -> SingleResponse[ServiceDetail]:
    catalog = CatalogService(db)
    service = await catalog.get(service_id)
    last_deployment, open_incidents = await catalog.get_detail_extras(service_id)
    uptime = await catalog.uptime_30d(service_id)

    slo_status = None
    if uptime is not None:
        slo_status = (
            "breaching"
            if uptime < service.slo_target
            else "at_risk"
            if uptime < service.slo_target + (100 - service.slo_target) * 0.25
            else "meeting"
        )

    detail = ServiceDetail(
        **ServiceRead.model_validate(service).model_dump(),
        last_deployment=(
            DeploymentSummary.model_validate(last_deployment) if last_deployment else None
        ),
        open_incidents=[IncidentSummary.model_validate(i) for i in open_incidents],
        uptime_30d=uptime,
        slo_status=slo_status,
    )
    return SingleResponse[ServiceDetail](data=detail)


@router.get(
    "/{service_id}/availability",
    response_model=AvailabilityEnvelope,
    summary="Disponibilidad de un servicio",
    description=(
        "Uptime agregado sobre un rango temporal.\n\n"
        "**Estrategia híbrida**: los días cerrados se leen de las ventanas "
        "precomputadas (inmutables, cache de 24h); el día en curso se calcula "
        "al vuelo (cache de 30s). El campo `meta.source` indica qué recibiste y "
        "`meta.is_partial` si algún período todavía puede cambiar.\n\n"
        "Si el rango pedido generaría más de "
        f"{settings.max_datapoints} puntos, la granularidad se degrada "
        "automáticamente y se informa en `meta.granularity_adjusted`."
    ),
)
async def get_availability(
    service_id: ServiceId,
    db: ReadDB,
    _: RequireReader,
    time_range: TimeRange,
    granularity: Annotated[Granularity, Query()] = Granularity.DAY,
) -> AvailabilityEnvelope:
    start, end = time_range
    # El prefijo incluye el service_id para poder invalidar por servicio
    # cuando llega un deploy o un incidente nuevo (ver delete_prefix).
    cache_key = make_key(
        f"avail:{service_id}", start.isoformat(), end.isoformat(), granularity.value
    )
    if cached := await cache.get(cache_key):
        cache_operations_total.labels("get", "hit").inc()
        envelope = AvailabilityEnvelope.model_validate(cached)
        envelope.meta.cache_hit = True
        return envelope
    cache_operations_total.labels("get", "miss").inc()

    data, meta = await AvailabilityService(db).get_availability(
        service_id, start, end, granularity
    )
    availability_computations_total.labels(meta.source.value).inc()
    envelope = AvailabilityEnvelope(data=data, meta=meta)

    # TTL según la naturaleza del dato: si hay una ventana abierta el resultado
    # cambia en minutos; si es todo histórico cerrado, es inmutable.
    ttl = (
        settings.cache_ttl_open_window
        if meta.is_partial
        else settings.cache_ttl_closed_window
    )
    await cache.set(cache_key, envelope.model_dump(mode="json", by_alias=True), ttl)
    return envelope


@router.get(
    "/{service_id}/timeline",
    response_model=TimelineEnvelope,
    summary="Timeline correlacionado de deploys e incidentes",
    description=(
        "Merge cronológico de deploys e incidentes en una sola respuesta, con "
        "correlación heurística: un incidente que arranca dentro de los 30 "
        "minutos posteriores a un deploy queda vinculado vía `correlated_with`. "
        "Es una hipótesis para acelerar el diagnóstico, no una causalidad probada."
    ),
)
async def get_timeline(
    service_id: ServiceId,
    db: ReadDB,
    _: RequireReader,
    time_range: TimeRange,
) -> TimelineEnvelope:
    start, end = time_range
    from app.services.availability import validate_range

    validate_range(start, end)
    data = await CatalogService(db).get_timeline(service_id, start, end)
    return TimelineEnvelope(data=data)
