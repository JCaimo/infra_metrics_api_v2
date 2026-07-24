"""Dependencias compartidas de los endpoints."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Annotated

from fastapi import Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_read_session, get_write_session

ReadDB = Annotated[AsyncSession, Depends(get_read_session)]
WriteDB = Annotated[AsyncSession, Depends(get_write_session)]


def page_size_param(
    page_size: Annotated[
        int, Query(ge=1, le=settings.max_page_size, description="Elementos por página")
    ] = settings.default_page_size,
) -> int:
    return page_size


PageSize = Annotated[int, Depends(page_size_param)]


# Granularidad a la que se redondea el extremo "ahora" de un rango abierto.
# Ver la nota sobre cache más abajo.
OPEN_RANGE_BUCKET_SECONDS = 60


def _floor_to_bucket(value: datetime, seconds: int) -> datetime:
    """Trunca un datetime al múltiplo inferior de `seconds`."""
    epoch = int(value.timestamp())
    return datetime.fromtimestamp(epoch - (epoch % seconds), tz=timezone.utc)


def time_range(
    from_: Annotated[
        datetime | None,
        Query(alias="from", description="Inicio del rango (ISO 8601, UTC)"),
    ] = None,
    to: Annotated[
        datetime | None, Query(description="Fin del rango (ISO 8601, UTC)")
    ] = None,
) -> tuple[datetime, datetime]:
    """Rango temporal con default de 30 días y normalización a UTC.

    Un datetime naive se interpreta como UTC en vez de rechazarse: el consumidor
    típico manda '2026-06-01' y esperar tzinfo explícito sería hostil.

    **El extremo abierto se redondea al minuto.** Sin esto, `to = now()` incluye
    microsegundos y cada request produce una clave de cache distinta: el caso
    más común ("disponibilidad de los últimos 30 días") tendría 0% de hit rate.
    Redondear al minuto hace que todas las requests dentro del mismo minuto
    compartan clave, que es exactamente el TTL de 30 s de la ventana abierta.
    """
    now = datetime.now(timezone.utc)

    if to is not None:
        end = to.replace(tzinfo=timezone.utc) if to.tzinfo is None else to
    else:
        end = _floor_to_bucket(now, OPEN_RANGE_BUCKET_SECONDS)

    if from_ is not None:
        start = from_.replace(tzinfo=timezone.utc) if from_.tzinfo is None else from_
    else:
        start = end - timedelta(days=30)

    return start, end


TimeRange = Annotated[tuple[datetime, datetime], Depends(time_range)]


def optional_time_range(
    from_: Annotated[datetime | None, Query(alias="from")] = None,
    to: Annotated[datetime | None, Query()] = None,
) -> tuple[datetime | None, datetime | None]:
    if from_ and from_.tzinfo is None:
        from_ = from_.replace(tzinfo=timezone.utc)
    if to and to.tzinfo is None:
        to = to.replace(tzinfo=timezone.utc)
    return from_, to


OptionalTimeRange = Annotated[
    tuple[datetime | None, datetime | None], Depends(optional_time_range)
]
