"""Normalización de datetimes.

El problema: la base puede devolver datetimes SIN timezone (naive) mientras que
los que vienen de Pydantic o de datetime.now(timezone.utc) SÍ la tienen (aware).
Compararlos o restarlos lanza:

    TypeError: can't compare offset-naive and offset-aware datetimes

Ocurre con SQLite (que descarta tzinfo por completo) y puede ocurrir con
PostgreSQL según cómo esté configurada la columna y el driver.

La regla del proyecto: **toda la lógica de negocio trabaja en UTC aware**.
Un datetime naive que sale de la base se interpreta como UTC, porque es como
se escribió (todas las escrituras usan datetime.now(timezone.utc)).

Se normaliza en la frontera —al leer de la base— y no en cada comparación:
poner un `.replace(tzinfo=...)` en cada sitio es frágil, porque el próximo
lugar que compare datetimes va a olvidarse.
"""
from __future__ import annotations

from datetime import datetime, timezone


def ensure_utc(value: datetime | None) -> datetime | None:
    """Devuelve el datetime como UTC aware. None pasa sin cambios.

    - naive  -> se asume UTC y se le adjunta tzinfo
    - aware  -> se convierte a UTC (por si viniera en otro offset)
    """
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def utcnow() -> datetime:
    """Ahora, en UTC aware. Único punto donde se toma la hora actual."""
    return datetime.now(timezone.utc)
